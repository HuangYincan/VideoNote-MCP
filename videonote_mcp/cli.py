"""videonote 命令行入口（console script 指向本模块的 main）。

- `videonote providers ...` → 轻量 CLI：只导入 provider 相关模块
  （不加载下载器/转写器，启动快、无 import 噪音），在终端直接管理 LLM 供应商。
- 其余参数（含无参数，MCP stdio 模式）→ 懒加载并启动完整 MCP server。

API key 的设计原则：key 由用户在独立终端写入（不经过 agent 对话，
避免泄露给 agent 的 LLM 上游），见 README「安全说明」。
"""
import argparse
import builtins
import json
import os
import sys
from pathlib import Path
from typing import List

from videonote_mcp.config import (
    get_app_config,
    remove_app_config,
    resolve_default_export_formats,
    resolve_int_config,
    set_app_config,
    setup_environment,
    update_app_config,
)
from videonote_mcp.task_artifacts import (
    read_task_status,
    read_transcript,
    validate_task_id,
)
from videonote_mcp.terminal_ui import BACK_KEYS, ansi, prompts

# 提前初始化运行时环境（数据目录、DB、输出目录）——必须在 import provider_probe / app.*
# 之前执行。provider_probe 会连累 app.utils.logger（其日志目录依赖 VIDEONOTE_DATA_DIR），
# 若 setup 在其后，LOG_DIR 会落到 CWD/logs。
DATA_DIR = setup_environment()

from videonote_mcp.provider_probe import probe_chat, probe_models

# 轻量 CLI 不该被 import 时的裸 print 污染 stdout，先进程级重定向到 stderr
_orig_print = builtins.print


def _print_to_stderr(*args, **kwargs):
    kwargs.setdefault("file", sys.stderr)
    _orig_print(*args, **kwargs)


builtins.print = _print_to_stderr

# 只导入 provider 相关（不触发 app.downloaders / app.transcriber 的 import 噪音）
from app.db.init_db import init_db
from app.db.model_dao import get_model_by_provider_and_name, insert_model
from app.db.provider_dao import seed_default_providers
from app.services.provider import ProviderService
from app.services.proxy_config_manager import ProxyConfigManager
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.utils.local_paths import coerce_local_path
from app.utils.url_safety import sanitize_url

init_db()
seed_default_providers()

_BUILTIN_PROVIDERS = {
    "1": ("deepseek", "DeepSeek", "https://api.deepseek.com"),
    "2": ("openai", "OpenAI", "https://api.openai.com/v1"),
    "3": ("qwen", "Qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "4": ("groq", "Groq", "https://api.groq.com/openai/v1"),
    "5": ("ollama", "Ollama（本地免费，无需 key）", "http://127.0.0.1:11434/v1"),
}
_WHISPER_SIZES = ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo")


def _ask(prompt: str, default: str = "") -> str:
    """交互式提问；非交互环境（管道）下返回默认值。"""
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{prompt}{suffix}: ")
    except EOFError:
        return default
    val = val.strip()
    return val or default


def _ask_secret(prompt: str) -> str:
    """隐藏输入的 API key（不经任何对话/日志）。"""
    import getpass

    try:
        return getpass.getpass(f"{prompt}: ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _tqdm_bar():
    """构造带统一格式的 tqdm 类（snapshot_download 的 tqdm_class 用）。"""
    from tqdm import tqdm

    class _Bar(tqdm):
        def __init__(self, *a, **k):
            k.setdefault("bar_format", "{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]")
            super().__init__(*a, **k)

    return _Bar


def _with_model_download_state(key: str, work) -> None:
    """CLI 下载接线进程内下载态，供 health_check / cleanup 看见 downloading（#145 C2）。"""
    from app.transcriber import model_download_state as dl

    if not dl.try_mark(key):
        raise RuntimeError(f"模型 {key} 正在下载中，请稍候再试")
    try:
        work()
    except Exception as exc:
        dl.mark_failed(key, str(exc))
        raise
    else:
        dl.mark_done(key)


def _download_whisper(size: str) -> None:
    """在终端下载 fast-whisper 模型（阻塞，带进度条）。"""
    from huggingface_hub import snapshot_download

    from app.transcriber.whisper_models import (
        is_local_target,
        resolve_whisper_model,
        resolve_whisper_revision,
    )
    from app.utils.path_helper import get_model_dir

    target = resolve_whisper_model(size)
    model_dir = get_model_dir("whisper")
    if is_local_target(target):
        print(f"（{target} 为本地路径，无需下载）", file=sys.stdout)
        return
    # 固定 revision（#142 A2）：与运行时加载（whisper._build_model）指向同一快照，
    # 否则 CLI 下 main、运行时下 main 变化快照，cache 内出现两份且加载取到新内容
    revision = resolve_whisper_revision(size)
    print(f"正在下载 whisper-{size}（{target}）…", file=sys.stdout)

    def _work() -> None:
        snapshot_download(
            repo_id=target, revision=revision, cache_dir=model_dir, tqdm_class=_tqdm_bar()
        )
        from faster_whisper import WhisperModel

        WhisperModel(
            model_size_or_path=target,
            device="cpu",
            compute_type="int8",
            download_root=model_dir,
            revision=revision,
        )
        print(f"✓ whisper-{size} 下载完成", file=sys.stdout)

    _with_model_download_state(size, _work)


def _download_mlx_model(size: str) -> None:
    """在终端下载 mlx-whisper 模型（仅 macOS，阻塞，带进度条）。

    下载只需 huggingface_hub，**不 import mlx_whisper** —— 其依赖链（numba 等）
    有循环导入风险，且下载模型根本不需要 mlx 运行时。
    """
    from huggingface_hub import snapshot_download

    from app.utils.model_status import MLX_REPO_MAP, MLX_REPO_REVISIONS
    from app.utils.path_helper import get_model_dir

    repo_id = MLX_REPO_MAP.get(size)
    if not repo_id:
        raise ValueError(f"未找到 mlx 模型映射: {size}（可选: {', '.join(MLX_REPO_MAP.keys())}）")
    print(f"正在下载 mlx-whisper-{size}（{repo_id}）…", file=sys.stdout)

    def _work() -> None:
        snapshot_download(
            repo_id=repo_id,
            # 固定 revision（#142 A2）：与 MLXWhisperTranscriber 下载同一快照，见 model_status
            revision=MLX_REPO_REVISIONS.get(size),
            local_dir=os.path.join(get_model_dir("mlx-whisper"), repo_id),
            tqdm_class=_tqdm_bar(),
        )
        print(f"✓ mlx-whisper-{size} 下载完成", file=sys.stdout)

    _with_model_download_state(f"mlx-{size}", _work)


def _model_dir(engine: str, size: str) -> "str | None":
    """返回 fast-whisper / mlx 模型的实际目录（用于显示位置 / 卸载）。"""
    from app.utils.path_helper import get_model_dir

    if engine == "mlx-whisper":
        from app.utils.model_status import MLX_REPO_MAP

        repo = MLX_REPO_MAP.get(size)
        return os.path.join(get_model_dir("mlx-whisper"), repo) if repo else None
    from app.transcriber.whisper_models import (
        hf_cache_dirname,
        is_local_target,
        resolve_whisper_model,
    )

    try:
        target = resolve_whisper_model(size)
    except Exception:
        return None
    if is_local_target(target):
        return target
    return os.path.join(get_model_dir("whisper"), hf_cache_dirname(target))


def _show_uninstall_option(inq, pick: str, size: str, label: str) -> None:
    """显示模型位置 + 询问是否卸载（已下载 / 下载完成后用）。"""
    model_path = _model_dir(pick, size)
    if model_path and os.path.exists(model_path):
        print(f"  位置：{model_path}", file=sys.stdout)
        if inq.confirm(message="卸载该模型？", default=False, keybindings=_KB).execute():
            import shutil

            from app.utils.path_helper import get_model_dir

            shutil.rmtree(model_path, ignore_errors=True)
            if pick == "fast-whisper":
                # 老布局 whisper-{size} 一并清
                shutil.rmtree(os.path.join(get_model_dir("whisper"), f"whisper-{size}"), ignore_errors=True)
            print(f"{_YELLOW}已卸载 {label}{_RESET}", file=sys.stdout)
        else:
            print(f"{_DIM}（保留）{_RESET}", file=sys.stdout)
    else:
        print(f"{_DIM}（未找到模型目录）{_RESET}", file=sys.stdout)


# 交互配色（ANSI）
_CYAN = ansi("title")
_YELLOW = ansi("warning")
_GREEN = ansi("success")
_RED = ansi("error")
_DIM = ansi("muted")
_RESET = ansi("reset")
# 自定义 interrupt 会覆盖默认列表，必须同时保留左键和 Ctrl-C。
_KB = BACK_KEYS


def _show_header(section: str = "") -> None:
    """清屏并重绘标题，避免历史信息堆积。"""
    from videonote_mcp import __version__
    from videonote_mcp.terminal_ui import header

    header(f"配置向导 v{__version__}", section)


def _setup_cli() -> None:
    """交互式配置向导：主菜单 + 各配置区，方向键选择、左键返回、随时可反复进入修改。"""
    inquirer = prompts()
    if inquirer is None:
        print("（未安装 InquirerPy，使用纯文本提示；`uv sync` 后可启用方向键/高亮选择）", file=sys.stderr)
        _setup_cli_fallback()
        return
    _show_header()
    print("    API key 为隐藏输入，不经过 agent 对话。", file=sys.stdout)
    try:
        _wizard(inquirer)
    except (EOFError, KeyboardInterrupt):
        print(f"{_GREEN}✔ 已退出{_RESET}", file=sys.stdout)


def _wizard(inq) -> None:
    while True:
        _show_header()
        choice = inq.select(
            message="选择要配置的项目",
            choices=[
                {"name": "① Agent 客户端", "value": "agents"},
                {"name": "② 语音转写引擎", "value": "transcriber"},
                {"name": "③ 平台登录", "value": "cookies"},
                {"name": "④ 其他", "value": "other"},
                {"name": "⑤ 任务管理", "value": "data"},
                {"name": "⑥ 关于与更新", "value": "about"},
                {"name": "✔ 完成 / 退出", "value": "exit"},
            ],
            default="agents",
            keybindings=_KB,
        ).execute()
        if choice == "agents":
            from videonote_mcp.client_management import wizard

            wizard(Path(os.environ["VIDEONOTE_CONFIG_DIR"]), inq)
        elif choice == "transcriber":
            _wizard_transcriber(inq)
        elif choice == "cookies":
            _wizard_cookies(inq)
        elif choice == "other":
            _wizard_other(inq)
        elif choice == "data":
            _wizard_data(inq)
        elif choice == "about":
            _wizard_about(inq)
        else:
            print(f"{_GREEN}✔ 配置完成。验证：`videonote providers list`、`videonote transcriber list`{_RESET}", file=sys.stdout)
            return


def _wizard_about(inq=None) -> None:
    from videonote_mcp import __version__
    from videonote_mcp.installer import source_root
    from videonote_mcp.setup_about import (
        PROJECT_LINKS,
        UpdateCheckError,
        check_update,
        open_project_link,
    )
    from videonote_mcp.terminal_ui import field, message

    source = source_root() is not None
    result = "尚未检查；仅选择“检查更新”时联网。"
    try:
        while True:
            _show_header("⑥ 关于与更新")
            field("当前 setup 版本", f"v{__version__}")
            field("运行方式", "源码工作区" if source else "安装包")
            field("项目网址", PROJECT_LINKS["repository"])
            message("  此版本属于当前 setup；已运行的 MCP 版本请在 Agent 中查看 get_config。", "muted")
            message(f"  {result}")
            if source:
                message("  更新源码：在仓库中 git pull --ff-only，再运行 uv sync --frozen。", "muted")
            else:
                message("  升级 / 更新注册：uvx videonote@latest install", "muted")
                message("  默认 @latest 注册在 MCP 重启 / 重连后获取新版；旧固定注册需确认更新一次。", "muted")
            pick = _task_select(inq, "关于与更新（← 返回）", [
                {"name": "检查更新（PyPI）", "value": "check"},
                {"name": "打开项目主页", "value": "repository"},
                {"name": "打开发行说明", "value": "releases"},
                {"name": "打开使用手册", "value": "manual"},
                {"name": "← 返回主菜单", "value": "back"},
            ])
            if pick == "back":
                return
            if pick == "check":
                message("正在检查 PyPI 最新发布版本…")
                try:
                    update = check_update()
                    if update.comparison > 0:
                        result = f"发现新版本 v{update.latest}（当前 v{__version__}），可按上方方式升级。"
                    elif update.comparison == 0:
                        result = f"当前已是 PyPI 最新发布版本 v{update.latest}。"
                    else:
                        result = f"当前版本 v{__version__} 高于 PyPI 最新发布版本 v{update.latest}。"
                except UpdateCheckError as exc:
                    result = str(exc)
            else:
                opened = open_project_link(pick)
                result = ("已请求浏览器打开：" if opened else "无法自动打开浏览器，请手动访问：") + PROJECT_LINKS[pick]
    except (EOFError, KeyboardInterrupt):
        return


_COOKIE_LABELS = {
    "bilibili": "B 站",
    "youtube": "YouTube",
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaoyuzhou": "小宇宙",
    "xiaohongshu": "小红书",
}
_COOKIE_PLATFORMS = ("youtube", "bilibili", "douyin", "kuaishou", "xiaoyuzhou", "xiaohongshu")
_BROWSER_COOKIE_PLATFORMS = ("youtube", "bilibili", "douyin", "kuaishou")


def _cookie_status_text(cookie_mgr, platform: str) -> str:
    """返回 setup 中用于展示的平台登录态，不暴露 Cookie 内容。

    这里展示的是本地是否保存了可用的登录凭证；不会在进入 setup 时发起
    网络验证，避免向导打开就阻塞或把 Cookie 发往平台。
    """
    cookie = cookie_mgr.get(platform) or ""
    browser = cookie_mgr.get_browser(platform)
    if browser:
        detail = f"浏览器 {browser}"
        if cookie:
            detail += " + 手动 Cookie"
        return f"✓ 已登录（{detail}）"
    if cookie:
        return f"✓ 已登录（手动 Cookie，{len(cookie)} 字符）"
    return "✗ 未登录"


def _cookie_platform_name(platform: str) -> str:
    return _COOKIE_LABELS.get(platform, platform)


def _llm_status_text() -> str:
    """返回供应商配置摘要，不暴露 API key 内容。"""
    providers = ProviderService.get_all_providers_safe()
    if not providers:
        return "未配置供应商"
    with_key = sum(bool(provider.get("api_key")) for provider in providers)
    with_default = sum(
        bool(get_app_config().get(f"default_model:{provider['id']}"))
        for provider in providers
    )
    return f"供应商 {len(providers)} 个 / Key {with_key} 个 / 默认模型 {with_default} 个"


def _wizard_cookies(inq) -> None:
    """平台登录配置入口，独立于其它 setup 默认项并显示当前登录态。"""
    from app.services.cookie_manager import CookieConfigManager

    try:
        while True:
            mgr = CookieConfigManager()
            _show_header("③ 平台登录")
            print(f"{_DIM}状态仅表示本地已保存登录凭证；需要时可在平台菜单中重新扫码或粘贴。{_RESET}", file=sys.stdout)
            choices = [
                {
                    "name": f"{_cookie_platform_name(platform):<8} {_cookie_status_text(mgr, platform)}",
                    "value": platform,
                }
                for platform in _COOKIE_PLATFORMS
            ]
            choices += [
                {"name": "＋ 手动输入其他平台 Cookie", "value": "custom"},
                {"name": "← 返回主菜单", "value": "back"},
            ]
            pick = inq.select(message="选择平台（← 返回）", choices=choices, keybindings=_KB).execute()
            if pick == "back":
                return
            if pick == "custom":
                _show_header("平台登录 · 其他平台")
                platform = inq.text(message="平台名（留空取消）", keybindings=_KB).execute().strip()
                if platform:
                    _save_cookie_manually(inq, platform)
                continue
            _wizard_cookie_platform(inq, pick)
    except KeyboardInterrupt:
        return


def _save_cookie_manually(inq, platform: str) -> None:
    from app.services.cookie_manager import CookieConfigManager

    cookie = inq.secret(message=f"{_cookie_platform_name(platform)} Cookie 值（留空取消）", keybindings=_KB).execute()
    if cookie:
        CookieConfigManager().set(platform, cookie.strip())
        print(f"{_GREEN}✓ 已保存 {_cookie_platform_name(platform)} 的 Cookie（登录态已记录）{_RESET}", file=sys.stdout)
    else:
        print(f"{_YELLOW}⚠ 未保存（Cookie 为空）{_RESET}", file=sys.stdout)


def _wizard_cookie_platform(inq, platform: str) -> None:
    """管理一个平台的扫码、浏览器登录态、手动 Cookie 与清除。"""
    from app.services.cookie_manager import CookieConfigManager

    qr_platforms = {"bilibili", "xiaoyuzhou", "xiaohongshu", "douyin"}
    try:
        while True:
            mgr = CookieConfigManager()
            label = _cookie_platform_name(platform)
            status = _cookie_status_text(mgr, platform)
            _show_header(f"③ 平台登录 · {label}")
            print(f"当前状态：{status}", file=sys.stdout)
            choices = []
            if platform in qr_platforms:
                choices.append({"name": "扫码登录（推荐）", "value": "login"})
            if platform in _BROWSER_COOKIE_PLATFORMS:
                choices.append({"name": "读取浏览器登录态", "value": "browser"})
            choices.append({"name": "手动输入 Cookie", "value": "manual"})
            if mgr.get(platform) or mgr.get_browser(platform):
                choices.append({"name": "清除当前登录态", "value": "clear"})
            choices.append({"name": "← 返回平台列表", "value": "back"})
            pick = inq.select(message=f"管理 {label}（← 返回）", choices=choices, keybindings=_KB).execute()
            if pick == "back":
                return
            if pick == "login":
                _login_cli([platform], exit_on_fail=False)
            elif pick == "manual":
                if platform == "xiaoyuzhou":
                    _login_cli([platform, "--token"], exit_on_fail=False)
                elif platform in {"xiaohongshu", "douyin"}:
                    _login_cli([platform, "--cookie"], exit_on_fail=False)
                else:
                    _save_cookie_manually(inq, platform)
            elif pick == "browser":
                browser = inq.select(
                    message="选择浏览器",
                    choices=[{"name": name, "value": name} for name in ("safari", "chrome", "edge", "firefox")],
                    keybindings=_KB,
                ).execute()
                if platform == "youtube":
                    _login_cli(["youtube", "--browser", browser], exit_on_fail=False)
                else:
                    mgr.set_browser(platform, browser)
                    print(f"{_GREEN}✓ 已保存 {label} 的浏览器登录态（{browser}）{_RESET}", file=sys.stdout)
            elif pick == "clear":
                confirmed = inq.confirm(message=f"确认清除 {label} 的登录态？", default=False, keybindings=_KB).execute()
                if confirmed:
                    mgr.delete(platform)
                    print(f"{_GREEN}✓ 已清除 {label} 的登录态{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        return


def _wizard_llm(inq) -> None:
    try:
        while True:
            _show_header("MLLM供应商")
            provs = ProviderService.get_all_providers_safe()
            choices = []
            for p in provs:
                default_model = get_app_config().get(f"default_model:{p['id']}")
                suffix = f"  ⤷默认={default_model}" if default_model else ""
                choices.append(
                    {
                        "name": f"{p['id']:<10} {p['name']:<12} key={'✓已填' if p['api_key'] else '空'}  {sanitize_url(p['base_url'])}{suffix}",
                        "value": ("open", p["id"]),
                    }
                )
            choices += [
                {"name": "＋ 新增供应商（中转站/自建）", "value": ("add", None)},
                {"name": "← 返回主菜单", "value": ("back", None)},
            ]
            pick = inq.select(message="选择要管理的供应商（← 返回）", choices=choices, keybindings=_KB).execute()
            if pick[0] == "back":
                return
            if pick[0] == "add":
                _show_header("新增供应商")
                name = inq.text(message="供应商名称", keybindings=_KB).execute()
                base_url = inq.text(message="base_url（如 https://relay.example.com/v1）", keybindings=_KB).execute()
                key = inq.secret(message="API key（隐藏输入）", keybindings=_KB).execute()
                if name and base_url and key:
                    try:
                        new_id = ProviderService.add_provider(name=name, api_key=key, base_url=base_url, logo="custom", type_="custom")
                        print(f"{_GREEN}✓ 已新增 {name} → id={new_id}{_RESET}", file=sys.stdout)
                    except ValueError as exc:
                        # 重名等校验错误就地消化，向导不崩（已填的 key/base_url 不浪费，#120）
                        print(f"{_YELLOW}⚠ {exc}（未新增）{_RESET}", file=sys.stdout)
                else:
                    print(f"{_YELLOW}⚠ 信息不完整，未新增{_RESET}", file=sys.stdout)
                continue
            _wizard_llm_provider(inq, pick[1])
    except KeyboardInterrupt:
        return  # 左键/Ctrl-C → 返回主菜单


def _wizard_llm_provider(inq, pid) -> None:
    """单个供应商的子菜单：编辑 key/base_url / 检测连接→列模型→设默认 / 返回。"""
    try:
        while True:
            _show_header(f"管理供应商 {pid}")
            cur = get_app_config().get(f"default_model:{pid}")
            pick = inq.select(
                message=f"管理 {pid}（默认模型：{cur or '未设置'}）",
                choices=[
                    {"name": "✏ 编辑 API key / base_url", "value": "edit"},
                    {"name": "🔌 检测连接 → 列出模型 → 设默认", "value": "test"},
                    {"name": "← 返回供应商列表", "value": "back"},
                ],
                keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            if pick == "edit":
                _edit_provider(inq, pid)
            else:
                _test_and_set_default(inq, pid)
    except KeyboardInterrupt:
        return  # 左键/Ctrl-C → 返回供应商列表（只退一级）


def _edit_provider(inq, pid) -> None:
    """编辑供应商的 API key / base_url（key 为空=保持不变）。"""
    _show_header(f"编辑供应商 {pid}")
    key = inq.secret(message="新的 API key（直接回车保持不变）", keybindings=_KB).execute()
    if key:
        # #123 B8：update_provider 对不存在返回 None、对真实异常（DB 锁等）抛
        # ValueError——后者必须如实报出原因，不能伪装成「不存在」。
        try:
            updated = ProviderService.update_provider(pid, {"api_key": key})
        except ValueError as e:
            print(f"{_YELLOW}⚠ {e}{_RESET}", file=sys.stdout)
            updated = None
        if updated:
            print(f"{_GREEN}✓ 已更新 {pid} 的 key{_RESET}", file=sys.stdout)
        elif updated is None:
            print(f"{_YELLOW}⚠ 更新 {pid} 的 key 失败（供应商不存在？）{_RESET}", file=sys.stdout)
    base_url = inq.text(message="base_url（直接回车保持不变）", keybindings=_KB).execute()
    if base_url:
        try:
            updated = ProviderService.update_provider(pid, {"base_url": base_url})
        except ValueError as e:
            print(f"{_YELLOW}⚠ {e}{_RESET}", file=sys.stdout)
            updated = None
        if updated:
            print(f"{_GREEN}✓ 已更新 {pid} 的 base_url{_RESET}", file=sys.stdout)
        elif updated is None:
            print(f"{_YELLOW}⚠ 更新 {pid} 的 base_url 失败（供应商不存在？）{_RESET}", file=sys.stdout)


def _test_and_set_default(inq, pid) -> None:
    """检测连接 → 列出可用模型 → 选择默认模型。"""
    _show_header(f"检测连接 {pid}")
    provider = ProviderService.get_provider_by_id(pid)
    if not provider:
        print(f"{_YELLOW}⚠ 供应商 {pid} 不存在{_RESET}", file=sys.stdout)
        return
    if not provider.get("api_key"):
        print(f"{_DIM}（该供应商未填 key；Ollama 可无 key 直测）{_RESET}", file=sys.stdout)
    r = probe_models(provider.get("api_key"), provider.get("base_url"), name=provider.get("name", ""))
    if r["ok"]:
        print(f"{_GREEN}✓ 连接成功：{len(r['models'])} 个模型{_RESET}", file=sys.stdout)
        for m in sorted(set(r["models"]))[:30]:
            print(f"  {_DIM}{m}{_RESET}", file=sys.stdout)
        if len(r["models"]) > 30:
            print(f"{_DIM}… 共 {len(r['models'])} 个，仅显示前 30{_RESET}", file=sys.stdout)
        _pick_default_model(inq, pid, r["models"])
        return
    # /v1/models 失败 → 提示 + 可选降级 chat 探测
    print(f"{_YELLOW}✗ 无法从 /v1/models 获取模型列表：{r['error']}{_RESET}", file=sys.stdout)
    print(f"{_DIM}部分中转站 / 自建网关不实现 /v1/models，可改用「最小对话请求」检测。{_RESET}", file=sys.stdout)
    try:
        if inq.confirm(message="改用「最小对话请求」检测？需要输入一个模型名", default=True, keybindings=_KB).execute():
            model = inq.text(message="模型名（如 deepseek-chat / llama3 / qwen-plus）", keybindings=_KB).execute()
            if model:
                c = probe_chat(provider.get("api_key"), provider.get("base_url"), model)
                if c["ok"]:
                    print(f"{_GREEN}✓ 连接成功（model={model}）{_RESET}", file=sys.stdout)
                    _set_default_model(pid, model)
                else:
                    print(f"{_YELLOW}✗ chat 检测失败：{c['error']}{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        return  # 左键/Ctrl-C → 回子菜单


def _pick_default_model(inq, pid, models) -> None:
    """让用户从探测到的模型里选一个默认（或手动输入 / 清除 / 取消）。"""
    cur = get_app_config().get(f"default_model:{pid}")
    unique = sorted(set(models))[:30]
    choices = []
    if cur and cur not in unique:
        choices.append({"name": f"● {cur}（当前默认）", "value": cur})
    choices += [{"name": f"● {m}", "value": m} for m in unique]
    choices += [
        {"name": "⌨ 手动输入模型名", "value": "__manual__"},
        {"name": "不设置（清除默认）", "value": "__clear__"},
        {"name": "← 取消", "value": "__cancel__"},
    ]
    pick = inq.select(message=f"选择 {pid} 的默认模型（← 取消）", choices=choices, keybindings=_KB).execute()
    if pick == "__cancel__":
        return
    if pick == "__clear__":
        _set_default_model(pid, None)
        return
    if pick == "__manual__":
        model = inq.text(message="模型名", keybindings=_KB).execute()
        if model:
            _set_default_model(pid, model)
        return
    _set_default_model(pid, pick)


def _set_default_model(pid: str, model_name: "str | None") -> None:
    """设置 / 清除某供应商的默认模型。

    持久化到 app_config.json（default_model:{pid}），同时 dedup 写回 models 表
    （供 list_models 本地回退用）；清除时只删配置、不删 DB 行。
    """
    if model_name:
        set_app_config(f"default_model:{pid}", model_name)
        if not get_model_by_provider_and_name(pid, model_name):
            insert_model(provider_id=pid, model_name=model_name)
        print(f"{_GREEN}✓ 已设置 {pid} 的默认模型：{model_name}{_RESET}", file=sys.stdout)
    else:
        remove_app_config(f"default_model:{pid}")
        print(f"{_YELLOW}✓ 已清除 {pid} 的默认模型{_RESET}", file=sys.stdout)


def _wizard_transcriber(inq) -> None:
    try:
        while True:
            cfg = TranscriberConfigManager().get_config()
            cur = f"{cfg['transcriber_type']} / {cfg['whisper_model_size']}"
            _show_header("② 语音转写引擎")
            cur_engine = cfg["transcriber_type"]
            choices = []
            for val, base in (
                ("fast-whisper", "fast-whisper"),
                ("groq", "groq"),
                ("bcut", "bcut"),
                ("kuaishou", "kuaishou"),
                ("mlx-whisper", "mlx-whisper"),
                ("funasr", "funasr"),
            ):
                # 注意：InquirerPy 选择项 name 里不能嵌 ANSI 转义码（会原样显示），用纯文本
                if val == cur_engine:
                    mark = "（当前"
                    if val in ("fast-whisper", "mlx-whisper"):
                        mark += f" / 尺寸 {cfg['whisper_model_size']}"
                    mark += "）"
                else:
                    mark = ""
                choices.append({"name": base + mark, "value": val})
            choices.append(
                {"name": f"音频预处理（{'开' if cfg.get('enable_preprocess') else '关'}）", "value": "preprocess"}
            )
            choices.append(
                {"name": f"说话人分离（{'开' if cfg.get('diarization') else '关'}）", "value": "diarization"}
            )
            choices.append({"name": "← 返回主菜单", "value": "back"})
            pick = inq.select(
                message=f"当前引擎：{cur}",
                choices=choices,
                # 与 _TRANSCRIBER_ENGINES 同源：漏 funasr 会让当前引擎为 funasr 的用户
                # 回车确认时被光标默认位切回 fast-whisper（#124 A1）
                default=cur_engine if cur_engine in _TRANSCRIBER_ENGINES else "fast-whisper",
                keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            if pick == "preprocess":
                _show_header("音频预处理")
                print(
                    f"{_DIM}转写前先把音频归一化为 16kHz mono wav；超长音频自动分块（云端引擎受益；"
                    f"faster-whisper 自带 VAD 也有帮助）。零额外依赖。{_RESET}",
                    file=sys.stdout,
                )
                cur_on = bool(cfg.get("enable_preprocess", False))
                on = inq.confirm(message="启用音频预处理？", default=cur_on, keybindings=_KB).execute()
                TranscriberConfigManager().update_config(cfg["transcriber_type"], enable_preprocess=bool(on))
                print(f"{_GREEN}✓ 音频预处理：{'开' if on else '关'}{_RESET}", file=sys.stdout)
                continue
            if pick == "diarization":
                _show_header("说话人分离")
                print(
                    f"{_DIM}用 pyannote 给转写标说话人（会议纪要/多人口播）。需要 torch + HF_TOKEN + 在"
                    f"huggingface.co 同意模型授权（重依赖，可选安装）。{_RESET}",
                    file=sys.stdout,
                )
                cur_on = bool(cfg.get("diarization", False))
                on = inq.confirm(message="启用说话人分离？", default=cur_on, keybindings=_KB).execute()
                if on:
                    import importlib.util

                    if importlib.util.find_spec("pyannote") is None:
                        print(
                            f"{_YELLOW}⚠ 当前环境未装 pyannote（可选依赖）。{_RESET}",
                            file=sys.stdout,
                        )
                        print(
                            f"{_DIM}`uv tool install --with pyannote.audio --with torch videonote`，或用 `uvx --with pyannote.audio --with torch videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
                    hf = inq.secret(message="HuggingFace token（HF_TOKEN，留空跳过）", keybindings=_KB).execute()
                    if hf:
                        set_app_config("hf_token", hf)
                TranscriberConfigManager().update_config(cfg["transcriber_type"], diarization=bool(on))
                print(f"{_GREEN}✓ 说话人分离：{'开' if on else '关'}{_RESET}", file=sys.stdout)
                continue
            if pick in ("fast-whisper", "mlx-whisper"):
                _show_header(f"选择 {pick} 模型尺寸")
                sizes = [{"name": s, "value": s} for s in _WHISPER_SIZES]
                sizes.append({"name": "← 取消", "value": "back"})
                size = inq.select(message="模型尺寸", choices=sizes, default=cfg["whisper_model_size"], keybindings=_KB).execute()
                if size == "back":
                    continue
                TranscriberConfigManager().update_config(pick, size)
                print(f"{_GREEN}✓ 已切换 {pick} / {size}{_RESET}", file=sys.stdout)
                print(f"{_DIM}（检查模型是否已下载…）{_RESET}", file=sys.stdout)
                # 本地引擎：检查模型是否已下载，未下载则询问是否现在下载
                from app.utils.model_status import (
                    check_mlx_whisper_model_exists,
                    check_whisper_model_exists,
                )

                if pick == "fast-whisper":
                    downloaded = check_whisper_model_exists(size, "whisper")
                    dl_fn = lambda: _download_whisper(size)
                    label = f"whisper-{size}"
                    mlx_missing = False
                else:  # mlx-whisper
                    # mlx-whisper 是可选依赖；用 find_spec 轻量判断（避免 import mlx_whisper 卡顿）
                    import importlib.util

                    mlx_missing = importlib.util.find_spec("mlx_whisper") is None
                    if mlx_missing:
                        print(
                            f"{_YELLOW}⚠ 当前环境未装 mlx-whisper（可选依赖）。{_RESET}"
                            f"{_DIM}想用 mlx：`uv tool install --with mlx-whisper videonote`，"
                            f"或用 `uvx --with mlx-whisper videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
                        if inq.confirm(message="改用 fast-whisper（当前环境可用）？", default=True, keybindings=_KB).execute():
                            TranscriberConfigManager().update_config("fast-whisper", size)
                            pick, mlx_missing = "fast-whisper", False
                            downloaded = check_whisper_model_exists(size, "whisper")
                            dl_fn = lambda: _download_whisper(size)
                            label = f"whisper-{size}"
                        else:
                            continue  # 回引擎选择
                    else:
                        downloaded = check_mlx_whisper_model_exists(size)
                        dl_fn = lambda: _download_mlx_model(size)
                        label = f"mlx-whisper-{size}"
                if downloaded:
                    # 已下载：显示位置 + 可卸载 + 暂留
                    _show_header(f"{label} 已下载")
                    print(f"{_GREEN}✓ {label} 已下载{_RESET}", file=sys.stdout)
                    _show_uninstall_option(inq, pick, size, label)
                    try:
                        input("（按回车返回）", )
                    except (EOFError, KeyboardInterrupt):
                        pass
                    continue
                elif inq.confirm(message=f"本地模型 {label} 尚未下载，现在下载？（约几十MB~数GB）", default=False, keybindings=_KB).execute():
                    # 专门的下载界面：进度条 + 完成后停留 + 位置/卸载，避免立刻跳回
                    _show_header(f"下载 {label}")
                    print("", file=sys.stdout)
                    try:
                        dl_fn()
                        print(f"{_GREEN}✓ {label} 下载完成{_RESET}", file=sys.stdout)
                        _show_uninstall_option(inq, pick, size, label)
                    except Exception as e:
                        print(f"{_YELLOW}⚠ 下载失败：{e}（可稍后 `videonote transcriber download {size}` 重试）{_RESET}", file=sys.stdout)
                    try:
                        input("（按回车返回）", )
                    except (EOFError, KeyboardInterrupt):
                        pass
            else:
                TranscriberConfigManager().update_config(pick)
                print(f"{_GREEN}✓ 已切换 {pick}{_RESET}", file=sys.stdout)
                if pick == "funasr":
                    import importlib.util

                    if importlib.util.find_spec("funasr") is None:
                        print(
                            f"{_YELLOW}⚠ 当前环境未装 funasr（可选重依赖）。{_RESET}",
                            file=sys.stdout,
                        )
                        print(
                            f"{_DIM}`uv tool install --with funasr --with torch videonote`，或用 `uvx --with funasr --with torch videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
    except KeyboardInterrupt:
        return  # 左键/Ctrl-C → 返回主菜单


def _wemm_choices():
    from app.video_providers import wemm_models as models

    return [(f"WeMM-Video-{size} · {models.total_size(size)/1e9:.2f} GB · "
             f"{'已下载' if models.installed(size) else '未下载或不完整'}", size)
            for size in models.BUNDLES]


def _wemm_cli(argv) -> None:
    from app.video_providers import wemm_models as models

    parser = argparse.ArgumentParser(prog="videonote wemm")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="查看 GGUF 规格与本机运行程序状态")
    for action in ("download", "verify", "use"):
        cmd = actions.add_parser(action)
        cmd.add_argument("size", type=str.upper, choices=list(models.BUNDLES))
        if action != "download":
            cmd.add_argument("--directory", default="", help="已有三份 GGUF 文件的目录")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            print(f"wemm-native  {'已找到' if models.runner() else '未找到，请先安装官方运行程序'}", file=sys.stdout)
            cfg = get_app_config()
            for label, size in _wemm_choices():
                print(label, file=sys.stdout)
            if cfg.get("video_deployment") == "native":
                print(f"已选 {cfg.get('video_native_model')} · {cfg.get('video_native_dir') or '内置下载目录'}", file=sys.stdout)
        elif args.action == "download":
            print(f"下载并验证约 {models.total_size(args.size)/1e9:.2f} GB", file=sys.stdout)
            print(models.download(args.size), file=sys.stdout)
        else:
            if not models.installed(args.size, args.directory, verify=True):
                parser.error("权重缺失或校验失败，请先使用 videonote wemm download 或指定匹配目录")
            if args.action == "use":
                if not models.runner():
                    parser.error("未找到 wemm-native，请添加到 PATH 或设置 VIDEONOTE_WEMM_RUNNER")
                directory = str(models.model_dir(args.size, args.directory)) if args.directory else ""
                update_app_config({"video_deployment":"native", "video_native_model":args.size,
                                   "video_native_dir":directory})
                print(f"已切换至本地 WeMM-Video-{args.size}", file=sys.stdout)
            else:
                print("三份权重 SHA-256 校验通过", file=sys.stdout)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


def _wizard_native(inq, cfg, select):
    from app.video_providers import VideoSettings
    from app.video_providers import wemm_models as models

    if not models.runner():
        raise ValueError("未找到 wemm-native。官方提供 Linux CPU/CUDA 构建说明，请先安装并加入 PATH，"
                         "或设置 VIDEONOTE_WEMM_RUNNER。仅下载权重可用 videonote wemm download 2B")
    size = select("选择本地 GGUF 权重（显示三份文件的总大小）", _wemm_choices(), cfg.get("video_native_model", "2B"))
    previous = cfg.get("video_native_dir", "") if cfg.get("video_native_model") == size else ""
    folder = inq.text(message="已下载的权重目录（留空使用内置下载目录）",
                      default=previous, keybindings=_KB).execute().strip()
    if folder:
        folder = str(models.model_dir(size, folder))
    print("正在核对权重版本及 SHA-256…", file=sys.stdout)
    if not models.installed(size, folder, verify=True):
        if folder:
            raise ValueError("指定目录中的权重不完整或与固定版本不匹配，原文件未改动")
        if not inq.confirm(message=f"从腾讯 Hugging Face 仓库下载或修复 {size}（全量约 {models.total_size(size)/1e9:.2f} GB）？",
                           default=False, keybindings=_KB).execute():
            return None
        models.download(size)
    return VideoSettings("native", "gguf", model=size, weights_dir=folder)


def _wizard_video(inq) -> None:
    """Keep local and remote credentials separate, and switch the profile atomically."""
    from app.video_providers import VideoSettings

    cfg = get_app_config()

    def select(label, choices, default):
        return inq.select(message=label, choices=[{"name": n, "value": v} for n, v in choices],
                          default=default, keybindings=_KB).execute()

    mode = select("默认素材策略", [("自动判断", "auto"), ("只读字幕或缓存文字", "speed"),
                              ("质量优先，获取音视频", "quality")], cfg.get("media_mode", "auto"))
    deployment = select("视频理解引擎", [("本地抽帧拼图", "grid"), ("本机 HTTP 服务", "local"),
                                   ("通用 API / 中转站（地址 + API Key + 模型）", "remote"),
                                   ("WeMM 本地 GGUF 权重（需 wemm-native）", "native"),
                                   ("Google Gemini API（在线）", "gemini")], cfg.get("video_deployment", "grid"))
    values = {"media_mode": mode, "video_deployment": deployment, "video_understanding": False}
    try:
        if deployment == "native":
            settings = _wizard_native(inq, cfg, select)
            if settings is None:
                return
            values.update(video_native_model=settings.model, video_native_dir=settings.weights_dir)
        elif deployment == "gemini":
            from videonote_mcp.video_config import GEMINI_DEFAULT

            model = inq.text(message="Gemini 视频模型 ID", default=cfg.get("video_gemini_model", GEMINI_DEFAULT),
                             keybindings=_KB).execute().strip()
            key = inq.secret(message="Google Gemini API Key（留空保留原密钥）", keybindings=_KB).execute().strip()
            key = key or cfg.get("video_gemini_api_key", "")
            settings = VideoSettings("gemini", "generateContent", model=model, api_key=key)
            values.update(video_gemini_model=model, video_gemini_api_key=key)
        elif deployment != "grid":
            prefix = f"video_{deployment}_"
            from app.video_providers.gateway import Gateway, normalize_url

            protocol = select("API 协议", [
                ("自动 · Chat / Responses，抽帧 + 字幕", "auto"),
                ("Chat Completions · 抽帧 + 字幕", "frames"),
                ("Responses · 抽帧 + 字幕", "responses"),
                ("Chat Completions · 仅字幕", "text"),
                ("Responses · 仅字幕", "responses_text"),
                ("Chat Completions · 原生视频 video_url", "video_url"),
                ("WeMM · video_url.use_audio", "wemm")],
                cfg.get(prefix + "protocol", "auto"))
            default = "http://127.0.0.1:8000/v1" if deployment == "local" else ""
            url = inq.text(message="API 地址（站点根地址自动补 /v1，无凭证）",
                           default=cfg.get(prefix + "base_url", default), keybindings=_KB).execute().strip()
            url = normalize_url(url)
            same = url == cfg.get(prefix + "base_url")
            key = inq.secret(message="API Key（留空保留同地址的密钥，输入 - 清除）",
                             keybindings=_KB).execute().strip()
            key = "" if key == "-" else key or (cfg.get(prefix + "api_key", "") if same else "")
            model = None
            if protocol not in ("wemm", "video_url") and inq.confirm(
                message="用此地址和密钥读取 /models 供选择？也可手填任意模型 ID",
                default=True, keybindings=_KB,
            ).execute():
                options = Gateway(VideoSettings(deployment,protocol,url,"list",key)).models()
                if options:
                    current_model = cfg.get(prefix + "model") if same else None
                    model = select("选择模型（列表不代表支持图片）",
                                   [(name,name) for name in options]+[("手动输入模型 ID","")],
                                   current_model if current_model in options else options[0])
                else:
                    print("未取得模型列表，请检查密钥或手动填写模型 ID。", file=sys.stdout)
            if not model:
                model = inq.text(message="模型 ID（支持中转站别名）", default=cfg.get(prefix + "model", "") if same else "",
                                 keybindings=_KB).execute().strip()
            settings = VideoSettings(deployment, protocol, url, model, key)
            values.update({prefix + k: getattr(settings, k) for k in ("base_url", "model", "protocol", "api_key")})
        if deployment != "grid":
            sent = "字幕或转写和问题" if settings.text_only else (
                "抽取的画面、对应字幕和问题" if settings.gateway else "视频片段和问题（含可用原声）")
            if deployment in ("remote", "gemini") and not inq.confirm(
                message=f"允许将{sent}发送到此服务？含本地文件，质量模式会覆盖全片",
                default=False, keybindings=_KB,
            ).execute():
                return
            if inq.confirm(message="用合成素材测试所选协议？可能消耗 API 额度", default=False, keybindings=_KB).execute():
                from app.services.video_analysis import test_connection

                detected = test_connection(settings)
                if settings.protocol == "auto" and detected in ("text", "responses_text"):
                    if not inq.confirm(message="此通道拒绝图片，文字请求成功。保存为仅字幕模式？",
                                       default=True, keybindings=_KB).execute():
                        return
                    values[f"video_{deployment}_protocol"] = detected
                elif settings.protocol == "auto" and detected == "responses":
                    # Reuse the verified endpoint instead of first hitting an unsupported one on each task.
                    values[f"video_{deployment}_protocol"] = "responses"
                print(f"✓ 接口测试通过（{detected or settings.protocol}）", file=sys.stdout)
        current = resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 6)
        interval = inq.text(message="拼图抽帧间隔（秒）", default=str(current), keybindings=_KB).execute()
        values["video_interval"] = max(1, int(interval or current))
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"配置未保存，{exc}", file=sys.stdout)
        return
    update_app_config(values)
    print(f"✓ 已保存视频配置 {mode} / {deployment}", file=sys.stdout)


def _wizard_other(inq) -> None:
    try:
        while True:
            notes_dir = get_app_config().get("notes_dir") or os.environ.get("VIDEONOTE_NOTES_DIR") or "默认 note_results/{task_id}/"
            video_config = get_app_config()
            vu_mode = video_config.get("media_mode", "auto")
            vu_deployment = video_config.get("video_deployment", "grid")
            vu_int = resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 6)
            cm_on = bool(get_app_config().get("include_comments", False))
            cm_lim = resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
            st_style = get_app_config().get("default_style") or "detailed"
            ss_on = bool(get_app_config().get("default_screenshot", False))
            ad_on = True if get_app_config().get("agent_direct") is None else bool(get_app_config().get("agent_direct"))
            _show_header("④ 其他")
            pick = inq.select(
                message="选择要配置的项（← 返回）",
                choices=[
                    {"name": f"MLLM供应商（{_llm_status_text()}）", "value": "llm"},
                    {"name": f"默认笔记位置（{notes_dir}）", "value": "notes"},
                    {"name": f"视频理解与素材策略（{vu_mode} / {vu_deployment} / {vu_int}s）", "value": "video"},
                    {"name": f"评论/弹幕整合默认（{'开' if cm_on else '关'} / {cm_lim}条）", "value": "comments"},
                    {"name": f"笔记默认（风格 {st_style} / 截图 {'开' if ss_on else '关'} / AGENT直接写 {'开' if ad_on else '关'}）", "value": "note-default"},
                    {"name": f"导出格式默认（生成后自动导出：{_format_list_display(get_app_config().get('default_export_formats'))}）", "value": "export-default"},
                    {"name": "← 返回主菜单", "value": "back"},
                ],
                keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            if pick == "llm":
                _wizard_llm(inq)
            elif pick == "notes":
                cur = get_app_config().get("notes_dir") or "（默认）"
                _show_header("默认笔记位置")
                new_dir = inq.text(message=f"当前：{cur}。输入新目录（留空=保持默认）", keybindings=_KB).execute()
                if new_dir:
                    set_app_config("notes_dir", new_dir)
                    print(f"{_GREEN}✓ 已保存默认笔记位置：{new_dir}{_RESET}", file=sys.stdout)
            elif pick == "video":
                _wizard_video(inq)
            elif pick == "comments":
                _show_header("评论/弹幕整合默认")
                print(f"{_DIM}把弹幕+评论区观点整合进笔记（需 B 站 SESSDATA；没配则评论拿不到，任务不阻断）。{_RESET}", file=sys.stdout)
                cur_on = bool(get_app_config().get("include_comments", False))
                cur_lim = resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
                on = inq.confirm(message="默认整合弹幕+评论区观点？", default=cur_on, keybindings=_KB).execute()
                set_app_config("include_comments", bool(on))
                lim = inq.text(message=f"评论条数（当前 {cur_lim}，默认 20）", keybindings=_KB).execute()
                if lim:
                    try:
                        lim = max(1, int(lim))
                    except ValueError:
                        lim = 20
                    set_app_config("comments_limit", lim)
                else:
                    lim = cur_lim
                print(f"{_GREEN}✓ 已保存评论/弹幕整合默认：{'开' if on else '关'} / {lim}条{_RESET}", file=sys.stdout)
                print(f"{_DIM}需 SESSDATA（`videonote login bilibili`），没配则评论拿不到。{_RESET}", file=sys.stdout)
            elif pick == "note-default":
                _show_header("笔记默认")
                print(f"{_DIM}不传 style / screenshot 参数时用这里的默认值；AGENT 直接写笔记绕过配置的 LLM。{_RESET}", file=sys.stdout)
                style_map = [
                    ("minimal", "minimal 精简"),
                    ("detailed", "detailed 详细"),
                    ("academic", "academic 学术"),
                    ("tutorial", "tutorial 教程"),
                    ("xiaohongshu", "xiaohongshu 小红书"),
                    ("life_journal", "life_journal 生活向"),
                    ("task_oriented", "task_oriented 任务导向"),
                    ("business", "business 商业风格"),
                    ("meeting_minutes", "meeting_minutes 会议纪要"),
                ]
                cur_style = get_app_config().get("default_style") or "detailed"
                style = inq.select(
                    message=f"默认笔记风格（当前 {cur_style}）",
                    choices=[{"name": n, "value": v} for v, n in style_map],
                    default=cur_style,
                    keybindings=_KB,
                ).execute()
                set_app_config("default_style", style)
                ss = inq.confirm(
                    message="默认开启截图？",
                    default=bool(get_app_config().get("default_screenshot", False)),
                    keybindings=_KB,
                ).execute()
                set_app_config("default_screenshot", bool(ss))
                _ad_cur = get_app_config().get("agent_direct")
                ad = inq.confirm(
                    message="笔记由当前对话 Agent 写（推荐；仅当 Agent 无法看图才走配置 LLM）？",
                    default=True if _ad_cur is None else bool(_ad_cur),
                    keybindings=_KB,
                ).execute()
                set_app_config("agent_direct", bool(ad))
                print(f"{_GREEN}✓ 已保存笔记默认：风格 {style} / 截图 {'开' if ss else '关'} / AGENT直接写 {'开' if ad else '关'}{_RESET}", file=sys.stdout)
            elif pick == "export-default":
                _show_header("导出格式默认")
                print(f"{_DIM}笔记/素材任务成功后，自动把转写导出为这些格式（确定性渲染，不耗 LLM）。srt/vtt 是字幕文件，json 是结构化转写。{_RESET}", file=sys.stdout)
                cur = get_app_config().get("default_export_formats") or []
                choices = [
                    {"name": "srt（字幕，标准 SubRip）", "value": "srt"},
                    {"name": "vtt（字幕，WebVTT）", "value": "vtt"},
                    {"name": "json（结构化转写）", "value": "json"},
                ]
                picked = inq.checkbox(
                    message="选择导出格式（空格勾选，留空 = 不自动导出）",
                    choices=[{"name": c["name"], "value": c["value"], "checked": c["value"] in cur} for c in choices],
                    keybindings=_KB,
                ).execute()
                if picked:
                    set_app_config("default_export_formats", list(picked))
                    print(f"{_GREEN}✓ 已保存导出格式默认：{','.join(picked)}{_RESET}", file=sys.stdout)
                else:
                    remove_app_config("default_export_formats")
                    print(f"{_YELLOW}⚠ 已清除导出格式默认（任务成功不再自动导出）{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        return  # 左键/Ctrl-C → 返回主菜单


def _wizard_data(inq) -> None:
    """setup ⑤ 任务管理：查看任务列表 / 清理单任务 / 全局清理。"""
    try:
        while True:
            _show_header("⑤ 任务管理")
            pick = inq.select(
                message="选择操作（← 返回）",
                choices=[
                    {"name": "浏览任务（查看笔记、来源与素材）", "value": "list"},
                    {"name": "清理单个任务", "value": "cleanup-one"},
                    {"name": "全局清理（清空所有任务产物）", "value": "cleanup-all"},
                    {"name": "← 返回主菜单", "value": "back"},
                ],
                keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            if pick == "list":
                _wizard_data_list(inq)
            elif pick == "cleanup-one":
                _wizard_data_cleanup_one(inq)
            else:
                _wizard_data_cleanup_all(inq)
    except KeyboardInterrupt:
        return


def _wizard_data_list(inq) -> None:
    """Browse tasks and return to the same list after viewing a task."""
    from app.db.video_task_dao import list_tasks as _list
    from app.utils.task_manifest import get_note_dir
    from videonote_mcp.task_details import status_label

    try:
        while True:
            tasks = _list()
            _show_header("任务列表 · 回车查看详情")
            if not tasks:
                print(f"{_DIM}暂无任务记录（尚未生成过笔记/素材）{_RESET}", file=sys.stdout)
                _press_any_key()
                return
            choices = []
            for task in tasks:
                tid = task["task_id"]
                try:
                    state = read_task_status(get_note_dir() / validate_task_id(tid))
                except ValueError:
                    state = "UNKNOWN"
                if state == "UNKNOWN":
                    state = task.get("status") or "UNKNOWN"
                title = (task.get("title") or "（无标题）")[:50]
                created = (task.get("created_at") or "")[:16].replace("T", " ")
                choices.append({"name": f"[{status_label(state)}] {title}  · {created}  · {tid[:8]}", "value": tid})
            choices.extend([
                {"name": "↻ 刷新任务列表", "value": "refresh"},
                {"name": "← 返回任务管理", "value": "back"},
            ])
            print(f"{_DIM}共 {len(tasks)} 个任务 · ↑↓ 选择，回车查看笔记、原始来源和素材{_RESET}", file=sys.stdout)
            pick = _task_select(inq, "选择任务（← 返回）", choices)
            if pick == "back":
                return
            if pick == "refresh":
                continue
            task = next((task for task in tasks if task["task_id"] == pick), None)
            if task:
                try:
                    _wizard_task_detail(inq, task)
                except ValueError as exc:
                    print(f"{_YELLOW}{exc}{_RESET}", file=sys.stdout)
                    _press_any_key()
    except KeyboardInterrupt:
        return


def _task_select(inq, message: str, choices: list[dict]):
    """Task navigation also works in setup's plain-text fallback."""
    if inq is not None:
        return inq.select(message=message, choices=choices, keybindings=_KB).execute()
    for index, choice in enumerate(choices, 1):
        print(f"  {index}) {choice['name']}", file=sys.stdout)
    while True:
        value = _ask(f"{message}（序号，0/q 返回）", default="0")
        if value.lower() in ("0", "q"):
            return "back"
        if value.isdigit() and 1 <= int(value) <= len(choices):
            return choices[int(value) - 1]["value"]
        print("请输入列表中的序号。", file=sys.stdout)


def _task_preview(inq, title: str, content: str) -> None:
    """Page long notes/transcripts without launching an editor or shell pager."""
    import shutil
    import textwrap

    width, height = shutil.get_terminal_size((90, 30))
    lines = [wrapped for line in content.splitlines()
             for wrapped in (textwrap.wrap(line, width=max(20, width - 4), replace_whitespace=False,
                                           break_long_words=False, break_on_hyphens=False) or [""])]
    page_size = max(5, height - 12)
    pages = [lines[start:start + page_size] for start in range(0, len(lines), page_size)] or [["（内容为空）"]]
    index = 0
    try:
        while True:
            _show_header(f"{title} · {index + 1}/{len(pages)} 页")
            print("\n".join(pages[index]), file=sys.stdout)
            choices = []
            if index + 1 < len(pages):
                choices.append({"name": "下一页 →", "value": "next"})
            if index:
                choices.append({"name": "← 上一页", "value": "prev"})
            choices.append({"name": "← 返回任务详情", "value": "back"})
            pick = _task_select(inq, "阅读操作（← 返回详情）", choices)
            if pick == "back":
                return
            index += 1 if pick == "next" else -1
    except KeyboardInterrupt:
        return


def _wizard_task_detail(inq, task: dict) -> None:
    from app.db.video_task_dao import list_tasks as _list
    from app.utils.task_manifest import get_note_dir
    from videonote_mcp.task_details import (
        KIND_LABELS,
        read_task_details,
        status_label,
        transcript_text,
    )

    try:
        while True:
            detail = read_task_details(task, get_note_dir())
            _show_header("任务详情")
            print(f"{_CYAN}{detail['title']}{_RESET}", file=sys.stdout)
            print(f"  任务 ID：{detail['task_id']}", file=sys.stdout)
            print(f"  任务类型：{KIND_LABELS.get(detail['kind'], '旧任务（类型未记录）')}", file=sys.stdout)
            state = detail["status"]
            suffix = "（索引记录，磁盘状态不可用）" if detail["status_from_index"] else ""
            print(f"  状态：{status_label(state)} [{state}]{suffix}", file=sys.stdout)
            if detail["message"]:
                print(f"  处理信息：{detail['message']}", file=sys.stdout)
            print(f"  创建时间：{detail['created_at'].replace('T', ' ') or '未记录'}", file=sys.stdout)
            print(f"  来源平台：{detail['platform'] or '未记录'}", file=sys.stdout)
            print(f"  原始来源：{detail['source'] or '旧任务未记录来源；可查看原始音视频文件'}", file=sys.stdout)
            if detail["source_hint"]:
                print(f"  {detail['source_hint']}", file=sys.stdout)
            if detail["video_id"]:
                print(f"  视频 ID：{detail['video_id']}", file=sys.stdout)
            if isinstance(detail["duration"], (int, float)) and detail["duration"] >= 0:
                print(f"  原始时长：{detail['duration']:g} 秒", file=sys.stdout)
            print(f"  任务目录：{detail['task_dir']}", file=sys.stdout)
            print(f"\n{_YELLOW}生成结果{_RESET}", file=sys.stdout)
            if detail["markdown"]:
                for path in detail["note_paths"]:
                    print(f"  笔记文件：{path}", file=sys.stdout)
                if not detail["note_paths"]:
                    print("  笔记文件已缺失，仍可预览结果中保存的内容。", file=sys.stdout)
                snippet = "\n".join(line[:110] for line in detail["markdown"].splitlines()[:6])
                print(f"{_DIM}{snippet}{_RESET}", file=sys.stdout)
            elif detail["kind"] == "material":
                print("  此任务准备转写与素材，供 Agent 撰写笔记；任务本身不生成最终笔记。", file=sys.stdout)
            elif state in ("FAILED", "CANCELLED"):
                print("  未生成可用笔记；下方可查看已保留的转写与素材。", file=sys.stdout)
            elif state in ("PENDING", "PARSING", "DOWNLOADING", "TRANSCRIBING", "SUMMARIZING", "FORMATTING", "SAVING"):
                print("  暂无可用笔记，处理期间可刷新查看新产物。", file=sys.stdout)
            else:
                print("  暂无笔记文件或内容，可能已清理；可查看其余产物。", file=sys.stdout)
            transcript = detail["transcript"]
            if detail["has_transcript"]:
                print(f"  转写：{len(transcript.get('segments') or [])} 个片段"
                      f" · 语言 {transcript.get('language') or '未记录'}"
                      + (" · 内容已截断" if transcript.get("truncated") else ""), file=sys.stdout)
            else:
                print("  转写：尚未生成或已清理", file=sys.stdout)
            print(f"  素材与产物：{len(detail['files'])} 个文件（含音视频、帧图、字幕等）", file=sys.stdout)
            for warning in detail["warnings"]:
                print(f"{_YELLOW}⚠ {warning}{_RESET}", file=sys.stdout)
            choices = []
            if detail["markdown"]:
                choices.append({"name": "阅读生成的笔记", "value": "note"})
            if detail["has_transcript"]:
                choices.append({"name": "查看原始转写（时间轴）", "value": "transcript"})
            if detail["comments"]:
                choices.append({"name": "查看评论与弹幕", "value": "comments"})
            choices.extend([
                {"name": "查看原始音视频与产物文件", "value": "files"},
                {"name": "↻ 刷新任务详情", "value": "refresh"},
                {"name": "← 返回任务列表", "value": "back"},
            ])
            pick = _task_select(inq, "查看内容（← 返回列表）", choices)
            if pick == "back":
                return
            if pick == "refresh":
                task = next((item for item in _list() if item["task_id"] == task["task_id"]), task)
            elif pick in ("note", "transcript", "comments"):
                content = {"note": detail["markdown"], "transcript": transcript_text(transcript), "comments": detail["comments"]}[pick]
                _task_preview(inq, {"note": "笔记预览", "transcript": "原始转写", "comments": "评论与弹幕"}[pick], content)
            elif pick == "files":
                content = [f"原始来源：{detail['source'] or '未记录'}"]
                for label, key in (("原始音频", "audio_path"), ("原始视频", "video_path")):
                    value = detail[key]
                    if value:
                        path = coerce_local_path(value)
                        content.append(f"{label}：{path}" + ("" if path.is_file() else "（文件缺失或已清理）"))
                    else:
                        content.append(f"{label}：未下载或未记录（使用平台字幕时可能无需下载）")
                content.append("\n文件清单（raw/ 为原始媒体，gen/ 为笔记、转写、帧图及导出）：")
                content.extend(str(path) for path in detail["files"])
                if not detail["files"]:
                    content.append("暂无可用文件，可能尚未生成或已清理。")
                _task_preview(inq, "原始数据与产物文件", "\n".join(content))
    except KeyboardInterrupt:
        return


_TERMINAL_STATUSES = ("SUCCESS", "FAILED", "CANCELLED")


def _list_running_tasks() -> List[str]:
    """返回状态仍为「进行中」的任务（读 note_results/{task_id}/status.json）。

    MCP 侧 cleanup 工具（单任务/全局）用进程内 _task_futures 守卫；CLI 是独立进程
    拿不到，改以磁盘 status.json 为准（独立步骤任务也写它，比 video_tasks 表全）。
    进程被杀会残留中间状态——调用方须二次确认后才能清理（交互式 CLI 允许用户
    判断后强清，与 MCP 的硬拒绝区别于此）。
    """
    import glob

    from app.utils.task_manifest import get_note_dir

    running = []
    for sp in glob.glob(str(get_note_dir() / "*" / "status.json")):
        try:
            data = json.loads(Path(sp).read_text(encoding="utf-8"))
        except Exception:
            continue
        st = str(data.get("status") or "").upper()
        if st not in _TERMINAL_STATUSES:
            running.append(Path(sp).parent.name)
    return sorted(running)


def _wizard_data_cleanup_one(inq) -> None:
    """选一个任务 → 确认清理（默认保留最终笔记）。"""
    from app.db.video_task_dao import list_tasks as _list
    from app.utils.task_manifest import cleanup_task_files, list_task_files

    tasks = _list()
    if not tasks:
        print(f"{_DIM}暂无任务记录{_RESET}", file=sys.stdout)
        _press_any_key()
        return
    choices = []
    for t in tasks:
        title = (t.get("title") or "（无标题）")[:40]
        status = t.get("status") or ""
        choices.append(
            {"name": f"{t['task_id'][:8]}  [{status[:8]}]  {title}", "value": t["task_id"]}
        )
    choices.append({"name": "← 取消", "value": "back"})
    tid = inq.select(message="选择要清理的任务（← 取消）", choices=choices, keybindings=_KB).execute()
    if tid == "back":
        return

    files = list_task_files(tid)
    print(f"{_DIM}该任务占用：{len(files.get('existing', []))} 个文件/目录{_RESET}", file=sys.stdout)
    # 运行中任务守卫（#122 A6，与 MCP cleanup 单任务模式的拒绝行为对齐）：
    # 直接清理会删掉下载器/转写器正在写的目录。CLI 看不到 MCP 内存状态，
    # 以磁盘 status.json 为准；非终态要求用户显式确认（可能被 MCP 进程占用）。
    _task_status = ""
    try:
        from app.utils.task_manifest import get_note_dir

        _task_status = str(
            json.loads((get_note_dir() / str(tid) / "status.json").read_text(encoding="utf-8")).get("status", "")
        ).upper()
    except Exception:
        pass
    if _task_status and _task_status not in _TERMINAL_STATUSES:
        if not inq.confirm(
            message=f"任务 {tid[:8]} 状态为 {_task_status}（可能仍在运行）——确认清理？",
            default=False,
            keybindings=_KB,
        ).execute():
            print(f"{_YELLOW}已取消清理（任务仍在运行）{_RESET}", file=sys.stdout)
            _press_any_key()
            return
    include_note = inq.confirm(
        message="连最终笔记一起删？[n=保留笔记]",
        default=False,
        keybindings=_KB,
    ).execute()
    if not inq.confirm(
        message=f"确认清理任务 {tid[:8]}？{'（连笔记）' if include_note else '（保留笔记）'}",
        default=False,
        keybindings=_KB,
    ).execute():
        print(f"{_YELLOW}已取消清理{_RESET}", file=sys.stdout)
        return
    r = cleanup_task_files(tid, include_note=include_note)
    print(
        f"{_GREEN}✓ 已清理：删除 {len(r.get('deleted', []))} 项，"
        f"笔记{'保留' if r.get('note_kept') else '已删'}{_RESET}",
        file=sys.stdout,
    )
    for p in r.get("notes_kept_outside", []):
        print(
            f"{_YELLOW}⚠ 数据目录外的便携笔记未删除（沙箱红线）：{p}{_RESET}",
            file=sys.stdout,
        )
    _press_any_key()


def _wizard_data_cleanup_all(inq) -> None:
    """全局清理（恢复出厂）。"""
    from app.utils.task_manifest import cleanup_all_files

    _show_header("全局清理")
    print(
        f"{_YELLOW}⚠ 将清空 note_results/（所有任务产物）、static/screenshots/、note_cache/。"
        f"logs/ 保留（运行日志不属任务产物）。{_RESET}",
        file=sys.stdout,
    )
    # 运行中任务守卫（#122 A6，与 MCP cleanup 全局模式的拒绝行为对齐）：全局清空会把
    # 运行中任务的目录一并删掉。CLI 看不到 MCP 内存状态，以磁盘 status.json 为准。
    running = _list_running_tasks()
    if running:
        shown = ", ".join(t[:8] for t in running[:8])
        if len(running) > 8:
            shown += f" 等 {len(running)} 个"
        print(
            f"{_YELLOW}⚠ {len(running)} 个任务状态未终态（可能仍在运行）：{shown}{_RESET}",
            file=sys.stdout,
        )
        if not inq.confirm(
            message="有任务可能仍在运行——仍要全局清理？",
            default=False,
            keybindings=_KB,
        ).execute():
            print(f"{_YELLOW}已取消全局清理（任务仍在运行）{_RESET}", file=sys.stdout)
            _press_any_key()
            return
    include_config = inq.confirm(message="连 config/（LLM key / cookie）一起清？", default=False, keybindings=_KB).execute()
    include_models = inq.confirm(message="连 models/（已下载模型）一起清？", default=False, keybindings=_KB).execute()
    # 模型下载中守卫（#123 A1）：huggingface 下载中的文件带 .incomplete 后缀（cache_dir
    # 的 blobs/ 与 local_dir 两种布局都会被覆盖）。CLI 独立进程看不到 MCP 端的内存下载态，
    # 但磁盘残留能兜底「另一个进程正在下载模型」的竞态——删 models/ 会打断下载。
    incomplete = []
    if include_models:
        try:
            from app.utils.path_helper import get_model_dir

            models_root = os.path.dirname(get_model_dir("whisper"))
            if os.path.isdir(models_root):
                incomplete = [str(p) for p in Path(models_root).rglob("*.incomplete")]
        except Exception:
            incomplete = []
    if incomplete:
        print(
            f"{_YELLOW}⚠ 检测到 {len(incomplete)} 个未完成的模型下载文件（.incomplete）——"
            "可能有模型正在下载中，删除 models/ 会打断下载。{_RESET}",
            file=sys.stdout,
        )
        if not inq.confirm(
            message="仍有模型下载未完成——仍要连 models/ 一起清？",
            default=False,
            keybindings=_KB,
        ).execute():
            print(f"{_YELLOW}已取消全局清理（模型下载未完成）{_RESET}", file=sys.stdout)
            _press_any_key()
            return
    if not inq.confirm(message="确认全局清理？此操作不可撤销", default=False, keybindings=_KB).execute():
        print(f"{_YELLOW}已取消全局清理{_RESET}", file=sys.stdout)
        return
    cleanup_all_files(include_config=include_config, include_models=include_models)
    print(f"{_GREEN}✓ 全局清理完成{_RESET}", file=sys.stdout)
    _press_any_key()


def _press_any_key() -> None:
    try:
        input("（按回车返回）", )
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def _fallback_test_and_default(pid: str) -> None:
    """纯文本兜底：检测连接 + 选默认模型（镜像 _test_and_set_default）。"""
    provider = ProviderService.get_provider_by_id(pid)
    if not provider:
        print(f"   ⚠ 供应商 {pid} 不存在", file=sys.stdout)
        return
    print(f"   检测连接 {pid}…", file=sys.stdout)
    r = probe_models(provider.get("api_key"), provider.get("base_url"), name=provider.get("name", ""))
    if not r["ok"]:
        print(f"   ✗ 无法获取模型列表：{r['error']}", file=sys.stdout)
        m = _ask("   改用 chat 检测？输入模型名（空=跳过）")
        if m:
            c = probe_chat(provider.get("api_key"), provider.get("base_url"), m)
            if c["ok"]:
                print(f"   ✓ 连接成功（model={m}）", file=sys.stdout)
                _set_default_model(pid, m)
            else:
                print(f"   ✗ chat 检测失败：{c['error']}", file=sys.stdout)
        return
    print(f"   ✓ 连接成功：{len(r['models'])} 个模型", file=sys.stdout)
    models = sorted(set(r["models"]))[:10]
    for i, m in enumerate(models, 1):
        print(f"   {i}) {m}", file=sys.stdout)
    if len(r["models"]) > 10:
        print(f"   … 共 {len(r['models'])} 个，仅显示前 10", file=sys.stdout)
    # 回车=保持现状（此前 `if not sel: _set_default_model(pid, None)` 把「跳过」
    # 当「清除」——管道/EOF 场景跑一次 setup 就误删已设默认，#120）；清除要显式 clear
    sel = _ask("   选默认模型 [1-%d]，0=手动输入，clear=清除默认，回车=保持" % len(models), default="")
    if not sel:
        pass
    elif sel == "clear":
        _set_default_model(pid, None)
    elif sel == "0":
        m = _ask("   手动输入模型名")
        if m:
            _set_default_model(pid, m)
    elif sel.isdigit() and 1 <= int(sel) <= len(models):
        _set_default_model(pid, models[int(sel) - 1])
    else:
        print("   ⚠ 无效选择，未设置", file=sys.stdout)


def _fallback_cookie_setup() -> None:
    """纯文本模式的平台登录配置，和方向键向导使用同一套状态文案。"""
    from app.services.cookie_manager import CookieConfigManager

    mgr = CookieConfigManager()
    print("\n③ 平台登录：", file=sys.stdout)
    print("   状态仅表示本地已保存登录凭证；需要时可重新扫码或粘贴。", file=sys.stdout)
    for i, platform in enumerate(_COOKIE_PLATFORMS, 1):
        print(f"   {i}) {_cookie_platform_name(platform)}：{_cookie_status_text(mgr, platform)}", file=sys.stdout)
    custom_idx = len(_COOKIE_PLATFORMS) + 1
    print(f"   {custom_idx}) 其他平台（手动 Cookie）", file=sys.stdout)
    sel = _ask(f"   选择平台 [1-{custom_idx}]，0 跳过", default="0")
    if not sel.isdigit() or int(sel) == 0:
        return
    index = int(sel)
    if 1 <= index <= len(_COOKIE_PLATFORMS):
        platform = _COOKIE_PLATFORMS[index - 1]
    elif index == custom_idx:
        platform = _ask("   平台名", default="").strip()
        if not platform:
            return
    else:
        print("   ⚠ 无效选择，跳过平台登录配置", file=sys.stdout)
        return

    mgr = CookieConfigManager()
    label = _cookie_platform_name(platform)
    print(f"   当前状态：{_cookie_status_text(mgr, platform)}", file=sys.stdout)
    action = _ask("   操作：1=手动输入 Cookie，2=清除登录态，0=返回", default="0")
    if action == "1":
        cookie = _ask_secret(f"   {label} Cookie 值（留空取消）")
        if cookie:
            mgr.set(platform, cookie)
            print(f"   ✓ 已保存 {label} 的 Cookie（登录态已记录）", file=sys.stdout)
        else:
            print("   ⚠ 未保存（Cookie 为空）", file=sys.stdout)
    elif action == "2":
        if _ask(f"   确认清除 {label} 的登录态？[y/N]", default="N").lower() == "y":
            mgr.delete(platform)
            print(f"   ✓ 已清除 {label} 的登录态", file=sys.stdout)


def _fallback_llm_setup() -> None:
    """纯文本模式的 MLLM 供应商配置。"""
    provs = ProviderService.get_all_providers_safe()
    print(f"\nMLLM供应商（{_llm_status_text()}）：", file=sys.stdout)
    if provs:
        for i, p in enumerate(provs, 1):
            dm = get_app_config().get(f"default_model:{p['id']}")
            suffix = f"  默认={dm}" if dm else ""
            print(f"   {i}) {p['id']}  key={'已填' if p['api_key'] else '空'}  {sanitize_url(p['base_url'])}{suffix}", file=sys.stdout)
        sel = _ask("   选择要管理的 [1-%d]，0 跳过" % len(provs), default="0")
        if sel.isdigit() and 1 <= int(sel) <= len(provs):
            pid = provs[int(sel) - 1]["id"]
            key = _ask_secret(f"   新的 API key（{pid}，留空不变）")
            if key:
                try:
                    ProviderService.update_provider(pid, {"api_key": key})
                    print(f"   ✓ 已更新 {pid} 的 key", file=sys.stdout)
                except ValueError as e:
                    print(f"   ✗ {e}", file=sys.stdout)
            base_url = _ask(f"   新的 base_url（{pid}，留空不变）")
            if base_url:
                try:
                    ProviderService.update_provider(pid, {"base_url": base_url})
                except ValueError as e:
                    print(f"   ✗ {e}", file=sys.stdout)
            _fallback_test_and_default(pid)
    if _ask("   新增中转站/自建供应商？[y/N]", default="N").lower() == "y":
        name = _ask("   供应商名称", default="我的中转站")
        base_url = _ask("   base_url")
        key = _ask_secret("   API key")
        if name and base_url and key:
            new_id = ProviderService.add_provider(name=name, api_key=key, base_url=base_url, logo="custom", type_="custom")
            print(f"   ✓ 已新增 → id={new_id}", file=sys.stdout)


def _setup_cli_fallback() -> None:
    """无 InquirerPy 时的纯文本兜底向导（同功能，输入编号选择）。"""
    from videonote_mcp import __version__

    print(f"=== VideoNote-MCP v{__version__} 配置（纯文本模式） ===", file=sys.stdout)

    print("\n① Agent 客户端：", file=sys.stdout)
    if _ask("   管理安装 / 启用平台？[y/N]", default="N").lower() == "y":
        from videonote_mcp.client_management import wizard

        wizard(Path(os.environ["VIDEONOTE_CONFIG_DIR"]))

    print("\n② 语音转写引擎：", file=sys.stdout)
    print("   1) fast-whisper  2) groq  3) bcut  4) kuaishou  5) mlx-whisper  6) funasr", file=sys.stdout)
    t = _ask("   选择 [1-6]", default="1")
    engines = ("fast-whisper", "groq", "bcut", "kuaishou", "mlx-whisper", "funasr")
    eng = engines[int(t) - 1] if t.isdigit() and 1 <= int(t) <= 6 else "fast-whisper"
    size = None
    if eng in ("fast-whisper", "mlx-whisper"):
        size = _ask("   模型尺寸（tiny/base/small/medium/large-v3/large-v3-turbo）", default="small")
        if size not in _WHISPER_SIZES:
            size = "small"
    if eng == "funasr":
        import importlib.util

        if importlib.util.find_spec("funasr") is None:
            print("   ⚠ 未装 funasr：`uvx --from ... --with funasr --with torch` 安装", file=sys.stdout)
    TranscriberConfigManager().update_config(eng, size)
    print(f"   ✓ 已切换 {eng} / {size}", file=sys.stdout)
    if eng == "fast-whisper" and _ask(f"   下载 whisper-{size}？[y/N]", default="N").lower() == "y":
        try:
            _download_whisper(size)
        except Exception as e:
            print(f"   ⚠ 下载失败：{e}", file=sys.stdout)
    print("   音频预处理：转写前把音频归一化为 16kHz mono wav，超长自动分块（零额外依赖）", file=sys.stdout)
    cur_pre = bool(TranscriberConfigManager().get_config().get("enable_preprocess", False))
    pre = _ask(f"   启用音频预处理？[y/N]（当前 {'开' if cur_pre else '关'}）", default="Y" if cur_pre else "N").lower() == "y"
    TranscriberConfigManager().update_config(eng, enable_preprocess=bool(pre))
    print(f"   ✓ 音频预处理：{'开' if pre else '关'}", file=sys.stdout)
    print("   说话人分离：pyannote 给转写标说话人（重依赖：torch + HF_TOKEN + 模型授权）", file=sys.stdout)
    cur_dia = bool(TranscriberConfigManager().get_config().get("diarization", False))
    dia = _ask(f"   启用说话人分离？[y/N]（当前 {'开' if cur_dia else '关'}）", default="Y" if cur_dia else "N").lower() == "y"
    if dia:
        import importlib.util

        if importlib.util.find_spec("pyannote") is None:
            print("   ⚠ 未装 pyannote：`uvx --from ... --with pyannote.audio --with torch` 安装", file=sys.stdout)
    TranscriberConfigManager().update_config(eng, diarization=bool(dia))
    print(f"   ✓ 说话人分离：{'开' if dia else '关'}", file=sys.stdout)

    _fallback_cookie_setup()

    print("\n④ 其他：", file=sys.stdout)
    _fallback_llm_setup()
    print("   视频理解把画面按间隔抽帧发给多模态 LLM（需 qwen-vl / gpt-4o 等；会下载整个视频、比纯转写慢）", file=sys.stdout)
    cur_on = bool(get_app_config().get("video_understanding", False))
    cur_int = resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 6)
    on = _ask(f"   默认开启视频理解？[y/N]（当前 {'开' if cur_on else '关'}）", default="N").lower() == "y"
    set_app_config("video_understanding", bool(on))
    iv = _ask(f"   帧间隔秒数（当前 {cur_int}，默认 6）", default=str(cur_int))
    try:
        iv = max(1, int(iv))
    except ValueError:
        iv = 6
    set_app_config("video_interval", iv)
    print(f"   ✓ 视频理解默认：{'开' if on else '关'} / {iv}s", file=sys.stdout)
    print("   评论/弹幕整合默认：把弹幕+评论区观点整合进笔记（需 B 站 SESSDATA；没配则评论拿不到，任务不阻断）", file=sys.stdout)
    cur_on = bool(get_app_config().get("include_comments", False))
    cur_lim = resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
    on = _ask(f"   默认整合弹幕+评论区观点？[y/N]（当前 {'开' if cur_on else '关'}）", default="N").lower() == "y"
    set_app_config("include_comments", bool(on))
    lim = _ask(f"   评论条数（当前 {cur_lim}，默认 20）", default=str(cur_lim))
    try:
        lim = max(1, int(lim))
    except ValueError:
        lim = 20
    set_app_config("comments_limit", lim)
    print(f"   ✓ 评论/弹幕整合默认：{'开' if on else '关'} / {lim}条", file=sys.stdout)
    print("   需 SESSDATA（`videonote login bilibili`），没配则评论拿不到", file=sys.stdout)
    print("   笔记默认：不传 style/screenshot 参数时用这里的默认值；AGENT 直接写笔记绕过配置的 LLM", file=sys.stdout)
    _NOTE_STYLES = [
        "minimal 精简",
        "detailed 详细",
        "academic 学术",
        "tutorial 教程",
        "xiaohongshu 小红书",
        "life_journal 生活向",
        "task_oriented 任务导向",
        "business 商业风格",
        "meeting_minutes 会议纪要",
    ]
    cur_style = get_app_config().get("default_style") or "detailed"
    for i, s in enumerate(_NOTE_STYLES, 1):
        print(f"     {i}) {s}", file=sys.stdout)
    cur_idx = next((i for i, s in enumerate(_NOTE_STYLES, 1) if s.startswith(cur_style)), 2)
    sel = _ask(f"   默认笔记风格（当前 {cur_style}）", default=str(cur_idx))
    try:
        i = int(sel)
        style = _NOTE_STYLES[i - 1].split()[0] if 1 <= i <= len(_NOTE_STYLES) else "detailed"
    except (ValueError, IndexError):
        style = "detailed"
    set_app_config("default_style", style)
    cur_ss = bool(get_app_config().get("default_screenshot", False))
    ss = _ask(f"   默认开启截图？[y/N]（当前 {'开' if cur_ss else '关'}）", default="Y" if cur_ss else "N").lower() == "y"
    set_app_config("default_screenshot", bool(ss))
    _ad_cur = get_app_config().get("agent_direct")
    ad = _ask(
        "   笔记由当前对话 Agent 写（仅当 Agent 无法看图才走配置 LLM）？[Y/n]",
        default="Y" if _ad_cur is None or bool(_ad_cur) else "N",
    ).lower() == "y"
    set_app_config("agent_direct", bool(ad))
    print(f"   ✓ 笔记默认：风格 {style} / 截图 {'开' if ss else '关'} / AGENT直接写 {'开' if ad else '关'}", file=sys.stdout)
    print("   导出格式默认：任务成功后自动把转写导出为纯格式（确定性渲染，不耗 LLM）", file=sys.stdout)
    print("     1) srt（字幕，标准 SubRip）  2) vtt（字幕，WebVTT）  3) json（结构化转写）", file=sys.stdout)
    print("     输入逗号分隔编号，如 1,3；留空 = 不自动导出", file=sys.stdout)
    cur_ex = get_app_config().get("default_export_formats") or []
    _EXPORT_OPTS = ["srt", "vtt", "json"]
    ex_sel = _ask(f"   选择导出格式（当前 {','.join(cur_ex) if cur_ex else '无'}）", default="")
    if ex_sel.strip():
        picked = []
        for part in ex_sel.split(","):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= 3:
                picked.append(_EXPORT_OPTS[int(part) - 1])
        if picked:
            set_app_config("default_export_formats", picked)
            print(f"   ✓ 已保存导出格式默认：{','.join(picked)}", file=sys.stdout)
    elif cur_ex:
        remove_app_config("default_export_formats")
        print("   ✓ 已清除导出格式默认（任务成功不再自动导出）", file=sys.stdout)

    print("\n⑤ 任务管理：", file=sys.stdout)
    try:
        from app.db.video_task_dao import list_tasks as _list_tasks

        tasks = _list_tasks()
        if not tasks:
            print("   暂无任务记录（尚未生成过笔记/素材）", file=sys.stdout)
        else:
            _wizard_data_list(None)
            tasks = _list_tasks()
            print(f"   共 {len(tasks)} 个任务：", file=sys.stdout)
            for i, t in enumerate(tasks, 1):
                title = (t.get("title") or "（无标题）")[:40]
                status = (t.get("status") or "")[:9]
                print(f"     {i}) {t['task_id'][:8]}  [{status}]  {title}", file=sys.stdout)
            sel = _ask(f"   清理哪个任务？[1-{len(tasks)}，0=跳过]", default="0")
            if sel.isdigit() and 1 <= int(sel) <= len(tasks):
                tid = tasks[int(sel) - 1]["task_id"]
                include_note = _ask(f"   连最终笔记一起删？[y/N]（{tid[:8]}）", default="N").lower() == "y"
                if _ask(f"   确认清理 {tid[:8]}？[y/N]", default="N").lower() == "y":
                    from app.utils.task_manifest import cleanup_task_files

                    r = cleanup_task_files(tid, include_note=include_note)
                    print(f"   ✓ 已清理：删除 {len(r.get('deleted', []))} 项，笔记{'保留' if r.get('note_kept') else '已删'}", file=sys.stdout)
    except Exception as e:
        print(f"   ⚠ 读取任务列表失败：{e}", file=sys.stdout)
    if _ask("   全局清理（清空所有任务产物）？[y/N]", default="N").lower() == "y":
        from app.utils.task_manifest import cleanup_all_files

        cleanup_all_files()
        print("   ✓ 已全局清理", file=sys.stdout)

    print("\n⑥ 关于与更新：", file=sys.stdout)
    if _ask("   查看版本 / 检查更新 / 打开项目网址？[y/N]", default="N").lower() == "y":
        _wizard_about()
    print("\n=== 配置完成 ===", file=sys.stdout)


def _providers_cli(argv) -> None:
    parser = argparse.ArgumentParser(
        prog="videonote providers",
        description="在终端管理 LLM 供应商（key 不经过 agent 对话，避免泄露给 agent 的 LLM 上游）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出供应商（key 掩码）")
    p_set = sub.add_parser("set", help="给供应商填 key / base_url / name")
    p_set.add_argument("provider_id")
    p_set.add_argument("--api-key", help="API key（会出现在 shell history；建议用 add 的交互输入填 key）")
    p_set.add_argument("--base-url", help="base_url")
    p_set.add_argument("--name", help="显示名")
    p_add = sub.add_parser("add", help="新增供应商（如中转站）；key 缺省走 getpass 交互输入")
    p_add.add_argument("--name", required=True)
    p_add.add_argument("--api-key", help="API key（缺省交互输入，不落 shell history / 进程列表）")
    p_add.add_argument("--base-url", required=True)
    p_add.add_argument("--type", default="custom", help="恒为 custom（服务端强制，传其他值被忽略，#127 A4）")
    p_test = sub.add_parser("test", help="检测连接并列出可用模型（--default 设为默认模型）")
    p_test.add_argument("provider_id")
    p_test.add_argument("--default", help="把某个模型设为该供应商的默认模型")

    opts = parser.parse_args(argv)
    if opts.cmd == "list":
        rows = ProviderService.get_all_providers_safe()
        if not rows:
            print("（暂无供应商，可先启动一次 MCP 自动预置内置供应商）", file=sys.stdout)
            return
        for p in rows:
            key = f"已填 {p['api_key']}" if p["api_key"] else "空"
            dm = get_app_config().get(f"default_model:{p['id']}")
            suffix = f"  默认={dm}" if dm else ""
            print(f"{p['id']:10} {p['name']:12} key={key}  base_url={sanitize_url(p['base_url'])}{suffix}", file=sys.stdout)
    elif opts.cmd == "test":
        provider = ProviderService.get_provider_by_id(opts.provider_id)
        if not provider:
            print(f"供应商不存在: {opts.provider_id}", file=sys.stderr)
            sys.exit(1)
        r = probe_models(provider.get("api_key"), provider.get("base_url"), name=provider.get("name", ""))
        if not r["ok"]:
            print(f"✗ 连接失败：{r['error']}", file=sys.stdout)
            sys.exit(1)
        print(f"✓ 连接成功：{len(r['models'])} 个模型", file=sys.stdout)
        for m in sorted(set(r["models"]))[:30]:
            print(f"  {m}", file=sys.stdout)
        if len(r["models"]) > 30:
            print(f"  … 共 {len(r['models'])} 个，仅显示前 30", file=sys.stdout)
        if opts.default:
            _set_default_model(opts.provider_id, opts.default)
        sys.exit(0)
    elif opts.cmd == "set":
        data = {}
        if opts.api_key is not None:
            data["api_key"] = opts.api_key
        if opts.base_url is not None:
            data["base_url"] = opts.base_url
        if opts.name is not None:
            data["name"] = opts.name
        if not data:
            parser.error("至少提供 --api-key / --base-url / --name 之一")
        updated = None
        try:
            updated = ProviderService.update_provider(opts.provider_id, data)
        except ValueError as e:
            print(f"✗ {e}", file=sys.stderr)
            sys.exit(1)
        if not updated:
            print(f"更新失败：供应商 {opts.provider_id} 不存在", file=sys.stderr)
            sys.exit(1)
        print(f"已更新 {opts.provider_id} (enabled={updated.get('enabled')})", file=sys.stdout)
    elif opts.cmd == "add":
        # key 缺省走 getpass 交互：不落 shell history / 进程列表（docs/05 #45）
        key = opts.api_key
        if not key:
            key = _ask_secret(f"{opts.name} 的 API key（输入不回显）")
        try:
            new_id = ProviderService.add_provider(
                name=opts.name, api_key=key, base_url=opts.base_url, logo="custom", type_=opts.type
            )
        except ValueError as e:
            # 重名等业务错误：打印原因退出，不裸 traceback（向导有捕获、CLI 漏网，#124 A2）
            print(f"✗ {e}", file=sys.stderr)
            sys.exit(1)
        print(f"已新增 {opts.name} → id={new_id}", file=sys.stdout)


_TRANSCRIBER_ENGINES = ("fast-whisper", "groq", "bcut", "kuaishou", "mlx-whisper", "funasr")


def _transcriber_cli(argv) -> None:
    """`videonote transcriber ...`：在终端管理语音转写引擎。"""
    parser = argparse.ArgumentParser(
        prog="videonote transcriber",
        description="在终端管理语音转写引擎（fast-whisper 本地 / groq / bcut / kuaishou / mlx-whisper）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="查看当前转写引擎与就绪状态")
    p_set = sub.add_parser("set", help="切换转写引擎")
    p_set.add_argument("engine", choices=_TRANSCRIBER_ENGINES)
    p_set.add_argument("--size", help=f"whisper 模型尺寸（{'/'.join(_WHISPER_SIZES)}，或自定义模型名 / HF repo_id / 本地目录）")
    p_dl = sub.add_parser("download", help="下载本地 whisper 模型")
    p_dl.add_argument("size", choices=_WHISPER_SIZES)
    p_dl.add_argument("--engine", default="fast-whisper", choices=("fast-whisper", "mlx-whisper"), help="fast-whisper（默认）或 mlx-whisper（macOS）")
    p_pre = sub.add_parser("preprocess", help="音频预处理开关（16kHz 归一 + 超长分块）")
    p_pre.add_argument("state", choices=("on", "off"), help="on=启用 / off=关闭")
    p_dia = sub.add_parser("diarization", help="说话人分离开关（pyannote 可选）")
    p_dia.add_argument("state", choices=("on", "off"), help="on=启用 / off=关闭")

    opts = parser.parse_args(argv)
    mgr = TranscriberConfigManager()
    if opts.cmd == "list":
        cfg = mgr.get_config()
        ready = mgr.is_model_ready()
        print(f"当前引擎: {cfg['transcriber_type']} / {cfg['whisper_model_size']}", file=sys.stdout)
        print(f"就绪: {'✓ ready' if ready['ready'] else '✗ ' + ready['reason']}", file=sys.stdout)
        print(f"音频预处理: {'开' if cfg.get('enable_preprocess') else '关'}", file=sys.stdout)
        print(f"说话人分离: {'开' if cfg.get('diarization') else '关'}", file=sys.stdout)
        print(f"可选引擎: {', '.join(_TRANSCRIBER_ENGINES)}", file=sys.stdout)
        print(f"whisper 尺寸: {', '.join(_WHISPER_SIZES)}", file=sys.stdout)
    elif opts.cmd == "set":
        # 未带 --size 时保留现有 whisper_model_size（update_config(None) 不覆盖）——
        # 曾静默重置 "small"，用户配好 large-v3 → 切 groq → 切回 fast-whisper 悄悄降级（#127 A8）
        if opts.size:
            # 与 MCP set_transcriber 同口径（#108）：非法尺寸被持久化后任务跑到
            # TRANSCRIBING 才因模型加载失败；下载白名单有 choices，set 是自由串
            from app.transcriber.whisper_models import resolve_whisper_model

            try:
                resolve_whisper_model(opts.size)
            except ValueError:
                print(
                    f"✗ 未知 whisper 模型尺寸: {opts.size!r}（可选: {', '.join(_WHISPER_SIZES)}，"
                    "或自定义模型名 / HF repo_id / 本地目录）",
                    file=sys.stderr,
                )
                sys.exit(1)
        cfg = mgr.update_config(opts.engine, opts.size)
        print(f"已切换: {cfg['transcriber_type']} / {cfg['whisper_model_size']}", file=sys.stdout)
        if opts.engine == "fast-whisper":
            size = cfg["whisper_model_size"]
            if size in _WHISPER_SIZES:
                print(f"（本地模型还需下载：videonote transcriber download {size}）", file=sys.stdout)
            else:
                print(
                    f"（自定义尺寸 {size!r} 无预下载命令：首次转写时会自动从 HuggingFace 下载）",
                    file=sys.stdout,
                )
    elif opts.cmd == "download":
        try:
            if opts.engine == "mlx-whisper":
                _download_mlx_model(opts.size)
            else:
                _download_whisper(opts.size)
        except Exception as e:
            print(f"✗ 下载失败: {e}（可稍后重试或换小尺寸）", file=sys.stderr)
            sys.exit(1)
    elif opts.cmd == "preprocess":
        on = opts.state == "on"
        cfg = mgr.update_config(mgr.get_config()["transcriber_type"], enable_preprocess=on)
        print(f"音频预处理: {'开' if cfg.get('enable_preprocess') else '关'}", file=sys.stdout)
        if on:
            print("（转写前会先把音频归一化为 16kHz mono wav；超长自动分块）", file=sys.stdout)
    elif opts.cmd == "diarization":
        on = opts.state == "on"
        cfg = mgr.update_config(mgr.get_config()["transcriber_type"], diarization=on)
        print(f"说话人分离: {'开' if cfg.get('diarization') else '关'}", file=sys.stdout)
        if on:
            import importlib.util

            if importlib.util.find_spec("pyannote") is None:
                print(
                    "⚠ 当前环境未装 pyannote（可选依赖）。",
                    file=sys.stdout,
                )
                print(
                    "  `uv tool install --with pyannote.audio --with torch videonote`，或用 `uvx --with pyannote.audio --with torch videonote` 运行。",
                    file=sys.stdout,
                )
                print(
                    "  另需 HF_TOKEN 并在 huggingface.co 同意 pyannote 模型授权（diarize_media 时用）。",
                    file=sys.stdout,
                )


def _proxy_cli(argv) -> None:
    """`videonote proxy ...`：在终端管理全局代理。

    作用范围：LLM API + 转写 API（Groq 等）+ yt-dlp 视频下载（youtube/generic 下载器
    都经 _apply_proxy 透传）。优先级：配置文件 enabled=true 的 url > 环境变量
    HTTPS_PROXY/HTTP_PROXY/ALL_PROXY。fake-ip 代理（Clash/Surge）环境下不配代理，
    yt-dlp 会直连解析出的保留段地址而失败。
    """
    parser = argparse.ArgumentParser(
        prog="videonote proxy",
        description="全局代理配置（LLM/转写/yt-dlp 下载共用；优先于环境变量）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="查看当前代理状态与来源")
    p_set = sub.add_parser("set", help="启用并设置代理 URL（如 http://127.0.0.1:7897）")
    p_set.add_argument("url", help="代理 URL（http://host:port；可带 user:pass@）")
    sub.add_parser("off", help="关闭代理（回退环境变量）")

    opts = parser.parse_args(argv)
    mgr = ProxyConfigManager()
    if opts.cmd == "list":
        cfg = mgr.get_config()
        env = next(
            (os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy") if os.environ.get(k)),
            None,
        )
        if cfg["enabled"] and cfg["url"]:
            print(f"代理: {sanitize_url(cfg['url'])}（配置文件启用）", file=sys.stdout)
        elif env:
            # 环境变量代理可能带 user:pass@ —— 同样脱敏后再展示（#140 A5）
            print(f"代理: {sanitize_url(env)}（环境变量）", file=sys.stdout)
        else:
            print("代理: 未配置（yt-dlp 下载直连；fake-ip 代理环境下会失败）", file=sys.stdout)
    elif opts.cmd == "set":
        mgr.update_config(True, opts.url)
        print(f"✅ 代理已启用: {sanitize_url(opts.url)}", file=sys.stdout)
    elif opts.cmd == "off":
        mgr.update_config(False)
        print("✅ 代理已关闭（回退环境变量）", file=sys.stdout)


def _cookie_cli(argv) -> None:
    """`videonote cookie ...`：在终端管理平台 Cookie。

    YouTube 等需登录态的视频（高清/年龄限制/地区限制）需要 Cookie：
    - `from-browser`：直接读 Safari/Chrome 的登录态（yt-dlp cookiesfrombrowser），最省事
    - `set`：手动粘贴浏览器复制出来的完整 Cookie 字符串
    B 站推荐 `videonote login bilibili` 扫码登录（AI 字幕需要 SESSDATA）。
    小宇宙官方文稿需要登录态（推荐 `videonote login xiaoyuzhou` 扫码）。
    小红书视频下载推荐 `videonote login xiaohongshu` 扫码（登录墙/验证码时需要）。
    抖音下载推荐 `videonote login douyin` 扫码（登录墙/风控时需要）。
    """
    parser = argparse.ArgumentParser(
        prog="videonote cookie",
        description="平台 Cookie 配置（youtube 等需登录态内容）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="查看各平台 Cookie 状态（不显示明文）")
    p_set = sub.add_parser("set", help="手动粘贴 Cookie 字符串（name=value; ...）")
    p_set.add_argument("platform", choices=_COOKIE_PLATFORMS)
    p_set.add_argument("cookie", help="完整 Cookie 字符串")
    p_fb = sub.add_parser("from-browser", help="直接读浏览器登录态（无需手动导出）")
    p_fb.add_argument("platform", choices=_BROWSER_COOKIE_PLATFORMS)
    p_fb.add_argument("browser", choices=("safari", "chrome", "edge", "firefox"), help="从哪个浏览器读登录态")
    p_clear = sub.add_parser("clear", help="清除某平台的 Cookie 配置")
    p_clear.add_argument("platform", choices=_COOKIE_PLATFORMS)

    opts = parser.parse_args(argv)
    from app.services.cookie_manager import CookieConfigManager

    mgr = CookieConfigManager()
    if opts.cmd == "list":
        data = mgr.list_all()
        if not data:
            print("平台 Cookie: 未配置", file=sys.stdout)
            return
        for platform in sorted(data):
            cookie = data[platform]
            browser = mgr.get_browser(platform)
            if browser:
                suffix = f" + 手动 cookie（{len(cookie)} 字符）" if cookie else ""
                print(f"{platform}: 浏览器（{browser}）{suffix}", file=sys.stdout)
            elif cookie:
                print(f"{platform}: 已配置（{len(cookie)} 字符，不显示明文）", file=sys.stdout)
    elif opts.cmd == "set":
        mgr.set(opts.platform, opts.cookie)
        print(f"✅ 已保存 {opts.platform} 的 Cookie", file=sys.stdout)
    elif opts.cmd == "from-browser":
        mgr.set_browser(opts.platform, opts.browser)
        print(f"✅ {opts.platform} 将直接读取 {opts.browser} 的登录态", file=sys.stdout)
        print("  （yt-dlp cookiesfrombrowser；读取失败时自动降级匿名）", file=sys.stdout)
    elif opts.cmd == "clear":
        mgr.delete(opts.platform)
        print(f"✅ 已清除 {opts.platform} 的 Cookie 配置", file=sys.stdout)


def _verify_youtube_login(browser=None, cookie=None) -> str:
    """用 yt-dlp 实测 YouTube 登录态：能取到元数据即视为有效（返回空串=成功，否则错误信息）。

    走与下载器相同的代理/浏览器 headers 路径；网络问题（如代理未配）会误报，
    错误信息里说明可能性，由调用方提示用户区分。
    """
    import socket

    import yt_dlp

    from app.downloaders.youtube_downloader import (
        _apply_browser_headers,
        _apply_js_challenge,
        _apply_proxy,
        cookie_string_to_netscape,
    )

    opts: dict = {"quiet": True, "no_warnings": True, "skip_download": True}
    cookiefile = None
    if browser:
        opts["cookiesfrombrowser"] = (browser,)
    elif cookie:
        cookiefile = cookie_string_to_netscape(cookie)
        if cookiefile:
            opts["cookiefile"] = cookiefile
    _apply_proxy(opts)
    _apply_browser_headers(opts)
    _apply_js_challenge(opts)
    # yt-dlp 无总超时参数：限 socket 层，避免网络悬挂拖住 login 命令
    socket.setdefaulttimeout(25)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
        if not info:
            return "未能取得视频信息"
        return ""
    except Exception as e:  # noqa: BLE001 —— 上报 yt-dlp 原始错误，由调用方解读
        return f"{type(e).__name__}: {str(e)[:200]}"
    finally:
        socket.setdefaulttimeout(None)
        if cookiefile:
            try:
                import os as _os

                _os.unlink(cookiefile)
            except OSError:
                pass


def _login_youtube(args, exit_on_fail: bool = True) -> None:
    """`videonote login youtube`：配置并验证 YouTube 登录态。

    `--browser <safari|chrome|edge|firefox>`：直接读浏览器登录态（yt-dlp
    cookiesfrombrowser）并**实测验证**；不带则引导手动粘贴完整 Cookie 字符串。
    """
    parser = argparse.ArgumentParser(prog="videonote login youtube")
    parser.add_argument("--browser", choices=("safari", "chrome", "edge", "firefox"), help="从哪个浏览器读登录态（推荐）")
    opts = parser.parse_args(args)

    from app.services.cookie_manager import CookieConfigManager

    mgr = CookieConfigManager()
    if opts.browser:
        mgr.set_browser("youtube", opts.browser)
        print(f"已配置读取 {opts.browser} 的登录态，正在实测验证（需要网络）…", file=sys.stdout)
        err = _verify_youtube_login(browser=opts.browser)
        if not err:
            print(f"{_GREEN}✓ YouTube 登录态有效，已保存{_RESET}", file=sys.stdout)
            return
        print(f"{_RED}✗ 验证失败: {err}{_RESET}", file=sys.stdout)
        print("  可能原因：浏览器未登录 YouTube / 浏览器 cookie 读取受限（Safari 需解锁）", file=sys.stdout)
        print("  / 网络不通（检查 `videonote proxy list`）。也可改用 `videonote cookie set youtube '...'` 手动粘贴。", file=sys.stdout)
        if exit_on_fail:
            sys.exit(1)
        return

    # 交互引导：手动粘贴完整 Cookie 字符串
    _show_header("YouTube 登录")
    print("1. 打开 https://www.youtube.com 并确认已登录", file=sys.stdout)
    print("2. 按 F12 → Network 选项卡 → 刷新页面 → 任选一个请求 →", file=sys.stdout)
    print("   Request Headers 里复制完整 Cookie 行（以 ; 分隔的 name=value 对）", file=sys.stdout)
    print("3. 粘贴到下面：", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    cookie = inq.secret(message="YouTube Cookie 字符串（留空取消）", keybindings=_KB).execute()
    if not cookie:
        print("已取消", file=sys.stdout)
        return
    mgr.set("youtube", cookie)
    print("已保存，正在实测验证（需要网络）…", file=sys.stdout)
    err = _verify_youtube_login(cookie=cookie)
    if not err:
        print(f"{_GREEN}✓ YouTube 登录态有效{_RESET}", file=sys.stdout)
    else:
        print(f"{_YELLOW}⚠ 验证失败: {err}（配置已保存，下载时若仍失败可重试）{_RESET}", file=sys.stdout)


_XIAOYUZHOU_WEB_API = "https://web-api.xiaoyuzhoufm.com"
_XIAOYUZHOU_QR_CLIENT_ID = "xyz-web"
_XIAOYUZHOU_MIDWAY_APP_ID = "v6worU4NnWyL"
_XIAOYUZHOU_QR_POLL_SEC = 2
_XIAOYUZHOU_QR_MAX_POLLS = 90  # 约 3 分钟


def _xiaoyuzhou_web_headers() -> dict:
    return {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json;charset=UTF-8",
        "origin": "https://accounts.xiaoyuzhoufm.com",
        "referer": "https://accounts.xiaoyuzhoufm.com/login",
        "x-jike-allow-app-token-in-cookie": "true",
        "x-midway-app-id": _XIAOYUZHOU_MIDWAY_APP_ID,
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
    }


def _tokens_from_xiaoyuzhou_response(resp, session) -> tuple:
    """从扫码确认响应取 access/refresh，绝不打印值。"""
    access = resp.headers.get("x-jike-access-token") or ""
    refresh = resp.headers.get("x-jike-refresh-token") or ""
    if session is not None:
        access = access or (session.cookies.get("x-jike-access-token") or "")
        refresh = refresh or (session.cookies.get("x-jike-refresh-token") or "")
    return access, refresh


def _print_ascii_qr(data: str) -> None:
    import qrcode

    qr = qrcode.QRCode(border=1)
    qr.add_data(data)
    qr.make(fit=True)
    try:
        qr.print_ascii(out=sys.stdout, invert=True)
    except TypeError:
        qr.print_ascii(invert=True)
    print("", file=sys.stdout)


def _persist_xiaoyuzhou_tokens(access: str, refresh: str = "") -> str:
    """保存 token 并实测验证。返回空串=有效，否则是错误信息（不含明文）。"""
    from app.downloaders.xiaoyuzhou_subtitle import (
        format_xiaoyuzhou_cookie,
        verify_xiaoyuzhou_login,
    )
    from app.services.cookie_manager import CookieConfigManager

    CookieConfigManager().set("xiaoyuzhou", format_xiaoyuzhou_cookie(access, refresh))
    return verify_xiaoyuzhou_login()


def _login_xiaoyuzhou_token(exit_on_fail: bool = True) -> None:
    """粘贴 x-jike token（扫码不可用时的后备；不把 token 写进 argv）。"""
    _show_header("小宇宙登录（粘贴 token）")
    print("官方文稿接口需要登录态。请在电脑浏览器登录 https://www.xiaoyuzhoufm.com 后：", file=sys.stdout)
    print("1. 按 F12 → Network → 刷新 → 点任意 api.xiaoyuzhoufm.com 请求", file=sys.stdout)
    print("2. Request Headers 复制 x-jike-access-token（约 2 小时过期）", file=sys.stdout)
    print("3. 强烈建议同时复制 x-jike-refresh-token（长效，过期后自动续期）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    access = inq.secret(message="x-jike-access-token（留空取消）", keybindings=_KB).execute()
    if not access:
        print("已取消", file=sys.stdout)
        return
    refresh = inq.secret(message="x-jike-refresh-token（可选，推荐）", keybindings=_KB).execute() or ""
    if not refresh.strip():
        print(f"{_YELLOW}⚠ 未提供 refresh token：access token 约 2 小时后失效，需重新登录{_RESET}", file=sys.stdout)
    print("已保存，正在实测验证（需要网络）…", file=sys.stdout)
    err = _persist_xiaoyuzhou_tokens(access.strip(), refresh.strip())
    if not err:
        print(f"{_GREEN}✓ 小宇宙登录态有效{_RESET}", file=sys.stdout)
        return
    print(f"{_YELLOW}⚠ 验证失败: {err}（配置已保存，生成笔记时若仍失败可重试）{_RESET}", file=sys.stdout)


def _login_xiaoyuzhou_qr(exit_on_fail: bool = True) -> None:
    """官网统一登录扫码：create → 终端 ASCII 二维码 → 轮询 login。"""
    import time

    try:
        import qrcode  # noqa: F401
    except ImportError:
        print("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    from app.utils.url_safety import PublicOnlySession, host_matches

    session = PublicOnlySession()
    session.headers.update(_xiaoyuzhou_web_headers())
    try:
        created = session.post(
            f"{_XIAOYUZHOU_WEB_API}/v1/auth/qrcode/create",
            json={"clientId": _XIAOYUZHOU_QR_CLIENT_ID},
            timeout=10,
        )
        payload = created.json()
        qr_id = payload.get("id")
        qr_url = payload.get("url")
        if created.status_code != 200 or not qr_id or not qr_url:
            print(f"生成二维码失败: {payload.get('toast') or payload.get('message') or created.status_code}", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        if not host_matches(qr_url, "xiaoyuzhoufm.com", "xiaoyuzhou.fm"):
            print("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
    except Exception as e:
        print(f"生成二维码失败（网络？）: {e}", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _show_header("小宇宙扫码登录")
    print(f"{_YELLOW}请用小宇宙 App「扫一扫」扫描下方二维码（约 3 分钟内有效）{_RESET}", file=sys.stdout)
    print("扫不了可改用 `videonote login xiaoyuzhou --token` 粘贴 token", file=sys.stdout)
    _print_ascii_qr(qr_url)

    last_status = None
    try:
        for _ in range(_XIAOYUZHOU_QR_MAX_POLLS):
            time.sleep(_XIAOYUZHOU_QR_POLL_SEC)
            try:
                poll = session.post(
                    f"{_XIAOYUZHOU_WEB_API}/v1/auth/qrcode/login",
                    json={"id": qr_id},
                    timeout=10,
                )
            except Exception as e:
                print(f"轮询失败（网络？）: {e}", file=sys.stderr)
                continue
            try:
                data = poll.json() if poll.content else {}
            except Exception:
                data = {}
            if poll.status_code == 401 and data.get("code") == 21:
                print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaoyuzhou`{_RESET}", file=sys.stdout)
                return
            status = data.get("status")
            if status in ("CONFIRMED", "USED"):
                access, refresh = _tokens_from_xiaoyuzhou_response(poll, session)
                if not access:
                    print("登录成功但未取到 token，请改用 `videonote login xiaoyuzhou --token`", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                err = _persist_xiaoyuzhou_tokens(access, refresh)
                print(f"{_GREEN}✓ 已保存小宇宙登录态 —— 官方文稿可直接用了{_RESET}", file=sys.stdout)
                if err:
                    print(f"{_YELLOW}⚠ 验证失败: {err}（配置已保存，生成笔记时若仍失败可重试）{_RESET}", file=sys.stdout)
                try:
                    input("（按回车返回）")
                except (EOFError, KeyboardInterrupt):
                    pass
                return
            if status == "SCANNED" and last_status != "SCANNED":
                print("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = "SCANNED"
        print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaoyuzhou`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        print("（已取消）", file=sys.stdout)


def _login_xiaoyuzhou(args, exit_on_fail: bool = True) -> None:
    """`videonote login xiaoyuzhou`：默认扫码；`--token` 粘贴 x-jike token。

    走官网统一登录（accounts.xiaoyuzhoufm.com）的 create / login 接口。
    token 不进 argv（避免进 shell history）；非交互用 `cookie set`。
    """
    parser = argparse.ArgumentParser(
        prog="videonote login xiaoyuzhou",
        description="小宇宙登录（官方文稿用）。默认扫码，--token 改粘贴。",
    )
    parser.add_argument(
        "--token",
        action="store_true",
        help="粘贴 x-jike-access-token / refresh-token（不扫码）",
    )
    opts = parser.parse_args(args)
    if opts.token:
        _login_xiaoyuzhou_token(exit_on_fail)
        return
    _login_xiaoyuzhou_qr(exit_on_fail)


def _login_xiaohongshu_cookie(exit_on_fail: bool = True) -> None:
    print("请在电脑浏览器登录 https://www.xiaohongshu.com 后：", file=sys.stdout)
    print("1. 按 F12 → Network → 刷新 → 点任意 www.xiaohongshu.com 请求", file=sys.stdout)
    print("2. Request Headers 里复制完整 Cookie 行（需含 web_session）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    cookie = inq.secret(message="小红书 Cookie 字符串（留空取消）", keybindings=_KB).execute()
    if not cookie or not cookie.strip():
        print("已取消", file=sys.stdout)
        return
    from app.downloaders.xiaohongshu_auth import (
        parse_cookie_string,
        verify_xiaohongshu_login,
    )
    from app.services.cookie_manager import CookieConfigManager

    if not parse_cookie_string(cookie).get("web_session"):
        print("未发现 web_session，请复制完整 Cookie 行后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    CookieConfigManager().set("xiaohongshu", cookie.strip())
    err = verify_xiaohongshu_login()
    if not err:
        print(f"{_GREEN}✓ 小红书登录态有效{_RESET}", file=sys.stdout)
        return
    print(f"{_YELLOW}⚠ {err}（配置已保存，下载时若仍失败可重试扫码）{_RESET}", file=sys.stdout)


def _open_xiaohongshu_qr_session():
    """官网 Chrome 扫码会话。测试可 patch 此工厂。"""
    from app.downloaders.xiaohongshu_browser import XiaohongshuBrowserQr

    return XiaohongshuBrowserQr()


def _login_xiaohongshu_qr(exit_on_fail: bool = True) -> None:
    import time

    try:
        import qrcode  # noqa: F401
    except ImportError:
        print("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    from app.downloaders.xiaohongshu_auth import (
        QR_EXPIRED,
        QR_SCANNED,
        QR_SUCCESS,
        XiaohongshuAuth,
        is_xiaohongshu_qr_url,
    )
    from app.downloaders.xiaohongshu_browser import BrowserQrUnavailable

    session = _open_xiaohongshu_qr_session()
    try:
        created = session.create_qr()
    except BrowserQrUnavailable as e:
        print(f"浏览器扫码不可用: {e}", file=sys.stderr)
        print("改走直连接口（多半已被小红书拒绝）…", file=sys.stderr)
        session = XiaohongshuAuth()
        try:
            created = session.create_qr()
        except Exception as e:
            print(f"生成二维码失败: {e}", file=sys.stderr)
            print("请安装 Google Chrome 后重试，或 `videonote login xiaohongshu --cookie`", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
    except Exception as e:
        print(f"生成二维码失败: {e}", file=sys.stderr)
        print("请安装 Google Chrome 后重试，或 `videonote login xiaohongshu --cookie`", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    qr_url = created.get("url") or ""
    qr_id = created.get("qr_id") or ""
    code = created.get("code") or ""
    if not qr_url:
        print("生成二维码失败：接口未返回 url", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    if not is_xiaohongshu_qr_url(qr_url):
        print("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _show_header("小红书扫码登录")
    print(f"{_YELLOW}请用小红书 App「扫一扫」扫描下方二维码（约 3 分钟内有效）{_RESET}", file=sys.stdout)
    print("扫不了可改用 `videonote login xiaohongshu --cookie` 粘贴 Cookie", file=sys.stdout)
    _print_ascii_qr(qr_url)

    pumps = bool(getattr(session, "pumps_events", False))
    last_status = None
    try:
        for _ in range(90):
            if not pumps:
                time.sleep(2)
            try:
                poll = session.poll_qr(qr_id, code)
            except Exception as e:
                print(f"轮询失败（网络？）: {e}", file=sys.stderr)
                continue
            st = poll.get("code_status")
            if st == QR_SUCCESS:
                err = session.persist()
                if err and err.startswith("未配置"):
                    print("登录成功但未取到 web_session，请改用 `videonote login xiaohongshu --cookie`", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if err and err.startswith("请求失败"):
                    print(f"{_YELLOW}⚠ {err}（cookie 已保存）{_RESET}", file=sys.stdout)
                elif err and "无效" in err:
                    print(f"{_YELLOW}⚠ {err}{_RESET}", file=sys.stdout)
                else:
                    print(f"{_GREEN}✓ 已保存小红书登录态 —— 下载视频笔记可用了{_RESET}", file=sys.stdout)
                try:
                    input("（按回车返回）")
                except (EOFError, KeyboardInterrupt):
                    pass
                return
            if st == QR_SCANNED and last_status != QR_SCANNED:
                print("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = QR_SCANNED
            elif st == QR_EXPIRED:
                print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaohongshu`{_RESET}", file=sys.stdout)
                try:
                    input("（按回车返回）")
                except (EOFError, KeyboardInterrupt):
                    pass
                return
        print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaohongshu`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        print("（已取消）", file=sys.stdout)
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()


def _login_xiaohongshu(args, exit_on_fail: bool = True) -> None:
    """`videonote login xiaohongshu`：默认扫码；`--cookie` 粘贴浏览器 Cookie。"""
    parser = argparse.ArgumentParser(
        prog="videonote login xiaohongshu",
        description="小红书登录：默认扫码；--cookie 改粘贴浏览器 Cookie",
    )
    parser.add_argument("--cookie", action="store_true", help="粘贴 Cookie 而不是扫码")
    opts = parser.parse_args(args)
    if opts.cookie:
        _login_xiaohongshu_cookie(exit_on_fail)
        return
    _login_xiaohongshu_qr(exit_on_fail)


def _login_douyin_cookie(exit_on_fail: bool = True) -> None:
    print("请在电脑浏览器登录 https://www.douyin.com 后：", file=sys.stdout)
    print("1. 按 F12 → Network → 刷新 → 点任意 www.douyin.com 请求", file=sys.stdout)
    print("2. Request Headers 里复制完整 Cookie 行（需含 sessionid）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    cookie = inq.secret(message="抖音 Cookie 字符串（留空取消）", keybindings=_KB).execute()
    if not cookie or not cookie.strip():
        print("已取消", file=sys.stdout)
        return
    from app.downloaders.douyin_auth import (
        has_sessionid,
        parse_cookie_string,
        verify_douyin_login,
    )
    from app.services.cookie_manager import CookieConfigManager

    if not has_sessionid(parse_cookie_string(cookie)):
        print("未发现 sessionid，请复制完整 Cookie 行后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    CookieConfigManager().set("douyin", cookie.strip())
    err = verify_douyin_login()
    if not err:
        print(f"{_GREEN}✓ 抖音登录态有效{_RESET}", file=sys.stdout)
        return
    print(f"{_YELLOW}⚠ {err}（配置已保存，下载时若仍失败可重试扫码）{_RESET}", file=sys.stdout)


def _open_douyin_qr_session():
    """官网 Chrome 扫码会话。测试可 patch 此工厂。"""
    from app.downloaders.douyin_browser import DouyinBrowserQr

    return DouyinBrowserQr()


def _login_douyin_qr(exit_on_fail: bool = True) -> None:
    """官网扫码：生命周期从启动浏览器开始，截止时间不依赖轮询次数。"""
    import math
    import time

    try:
        import qrcode  # noqa: F401
    except ImportError:
        print("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    from app.downloaders.douyin_auth import (
        QR_EXPIRED,
        QR_SCANNED,
        QR_SUCCESS,
        QR_VERIFY,
        DouyinAuth,
        is_douyin_qr_url,
    )
    from app.downloaders.douyin_browser import BrowserQrClosed, BrowserQrUnavailable
    from app.utils.url_safety import sanitize_error_text

    def close_session(session):
        close = getattr(session, "close", None)
        if callable(close):
            close()

    session = None
    try:
        print("正在打开抖音登录窗口；若要求身份验证，请在浏览器内完成。", file=sys.stdout)
        session = _open_douyin_qr_session()
        try:
            try:
                created = session.create_qr()
            except BrowserQrUnavailable as e:
                print(f"浏览器扫码不可用: {sanitize_error_text(e)}", file=sys.stderr)
                print("改走直连接口（多半已被抖音风控）…", file=sys.stderr)
                close_session(session)
                session = None
                session = DouyinAuth()
                created = session.create_qr()
        except Exception as e:
            print(f"生成二维码失败: {sanitize_error_text(e)}", file=sys.stderr)
            print("请安装 Google Chrome 后重试，或 `videonote login douyin --cookie`", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        qr_url = created.get("url") or ""
        token = created.get("token") or ""
        if not qr_url or not token:
            print("生成二维码失败：接口未返回 url/token", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        if not is_douyin_qr_url(qr_url):
            print("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return

        try:
            expires_in = max(0.0, min(180.0, float(created.get("expires_in", 180))))
        except (TypeError, ValueError):
            expires_in = 180.0
        deadline = time.monotonic() + expires_in
        verification_started = False
        _show_header("抖音扫码登录")
        print(f"{_YELLOW}请用抖音 App「扫一扫」扫描下方二维码（约 {math.ceil(expires_in)} 秒内有效）{_RESET}", file=sys.stdout)
        print("扫不了可改用 `videonote login douyin --cookie` 粘贴 Cookie", file=sys.stdout)
        _print_ascii_qr(qr_url)

        pumps = bool(getattr(session, "pumps_events", False))
        last_status = None
        while time.monotonic() < deadline:
            if not pumps:
                time.sleep(min(2, max(0, deadline - time.monotonic())))
                if time.monotonic() >= deadline:
                    break
            try:
                poll = session.poll_qr(token)
            except BrowserQrClosed:
                print("登录窗口已关闭，本次扫码已取消。", file=sys.stdout)
                return
            except Exception as e:
                print(f"轮询失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
                # 浏览器已关闭等立即失败不能空转到超时。
                time.sleep(min(2, max(0, deadline - time.monotonic())))
                continue
            st = poll.get("status")
            if st == QR_SUCCESS:
                print("手机已确认，正在等待浏览器完成登录…", file=sys.stdout)
                try:
                    session.finalize(poll.get("redirect_url") or "")
                except Exception as e:
                    print(f"完成登录回调失败: {sanitize_error_text(e)}", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if getattr(session, "verification_required", False) is True:
                    # confirmed 后的票据交换也可能要求身份验证，不可立即 persist/关闭窗口。
                    st = QR_VERIFY
                else:
                    try:
                        err = session.persist()
                    except Exception as e:
                        print(f"保存登录态失败: {sanitize_error_text(e)}", file=sys.stderr)
                        if exit_on_fail:
                            sys.exit(1)
                        return
                    if err and err.startswith("登录成功但未取到"):
                        print("登录成功但未取到 sessionid，请改用 `videonote login douyin --cookie`", file=sys.stderr)
                        if exit_on_fail:
                            sys.exit(1)
                        return
                    if err:
                        # HTTP 500 等非预设错误也不能落入「登录成功」分支。
                        print(f"{_GREEN}✓ 已保存抖音登录 Cookie{_RESET}", file=sys.stdout)
                        print(f"{_YELLOW}⚠ {sanitize_error_text(err)}{_RESET}", file=sys.stdout)
                        if err.startswith("未能确认登录态"):
                            print("这不等于浏览器登录失败。可先尝试下载，无需仅因这条提示重新扫码。", file=sys.stdout)
                    else:
                        print(f"{_GREEN}✓ 已保存抖音登录态 —— 下载视频笔记可用了{_RESET}", file=sys.stdout)
                    try:
                        input("（按回车返回）")
                    except (EOFError, KeyboardInterrupt):
                        pass
                    return
            if st == QR_VERIFY:
                if getattr(session, "interactive_verification", False) is not True:
                    print("抖音要求二次验证，直连接口无法完成。请安装本机 Chrome 后重试，或用 --cookie。", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if not verification_started:
                    # 只延长一次；不能每次轮询都把截止时间向后推成无限等待。
                    verification_started = True
                    deadline = time.monotonic() + 300
                    print(f"{_YELLOW}手机已确认，但抖音要求二次验证。{_RESET}", file=sys.stdout)
                    print("请在已打开的浏览器中完成身份验证（短信或刷脸），不要关闭窗口。", file=sys.stdout)
                    print("验证码只在抖音官方页面输入；完成后会自动保存登录态，最多等待 5 分钟。", file=sys.stdout)
                last_status = QR_VERIFY
                continue
            if st == QR_SCANNED and last_status != QR_SCANNED:
                print("已扫码，请在手机上确认登录；若已确认，请查看电脑登录窗口是否要求身份验证。", file=sys.stdout)
                last_status = QR_SCANNED
            elif st == QR_EXPIRED:
                print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login douyin`{_RESET}", file=sys.stdout)
                try:
                    input("（按回车返回）")
                except (EOFError, KeyboardInterrupt):
                    pass
                return
        if verification_started:
            print(f"{_YELLOW}等待二次验证超时，未保存登录态。请重新运行 `videonote login douyin`。{_RESET}", file=sys.stdout)
            if exit_on_fail:
                sys.exit(1)
        else:
            print(f"{_YELLOW}等待扫码超时，请重新运行 `videonote login douyin`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        print("（已取消）", file=sys.stdout)
    finally:
        close_session(session)


def _login_douyin(args, exit_on_fail: bool = True) -> None:
    """`videonote login douyin`：默认扫码；`--cookie` 粘贴浏览器 Cookie。"""
    parser = argparse.ArgumentParser(
        prog="videonote login douyin",
        description="抖音登录：显示本机 Chrome 窗口扫码及二次验证；--cookie 改粘贴浏览器 Cookie",
    )
    parser.add_argument("--cookie", action="store_true", help="粘贴 Cookie 而不是扫码")
    opts = parser.parse_args(args)
    if opts.cookie:
        _login_douyin_cookie(exit_on_fail)
        return
    _login_douyin_qr(exit_on_fail)


def _bilibili_sessdata_from_login_url(login_url: str, headers: dict) -> str:
    """从扫码成功 URL 取 SESSDATA：官方 host 钉死 + PublicOnlySession 跟随（#145 A1）。

    poll 的 data.url 可能直接带 SESSDATA，也可能是 passport.biligame.com 的
    crossDomain ticket。非 ``bilibili.com`` / ``biligame.com`` 后缀一律拒绝跟随。
    """
    from urllib.parse import parse_qs, urlparse

    from app.utils.url_safety import PublicOnlySession, host_matches

    if not host_matches(login_url, "bilibili.com", "biligame.com"):
        raise ValueError(f"登录回调域名不是 B 站官方（{urlparse(login_url).netloc or '未知域名'}）")
    qs = parse_qs(urlparse(login_url).query)
    sess = (qs.get("SESSDATA") or [""])[0]
    if sess:
        return sess
    with PublicOnlySession() as session:
        session.headers.update(headers)
        session.get(login_url, timeout=10)
        sess = next((c.value for c in session.cookies if c.name == "SESSDATA"), "")
    if not sess:
        raise ValueError(f"登录成功但未取到 SESSDATA（{urlparse(login_url).netloc or '未知域名'}）")
    return sess


def _login_cli(argv, exit_on_fail: bool = True) -> None:
    """`videonote login [bilibili|youtube|xiaoyuzhou|xiaohongshu|douyin]`：平台登录配置。

    - bilibili：扫码登录，自动获取并保存 SESSDATA（AI 字幕用）
    - youtube：读浏览器登录态或手动粘贴 Cookie（--browser 时实测验证）
    - xiaoyuzhou：扫码登录（`--token` 改粘贴 x-jike token）
    - xiaohongshu：扫码登录（`--cookie` 改粘贴浏览器 Cookie）
    - douyin：扫码登录（`--cookie` 改粘贴浏览器 Cookie）

    exit_on_fail=False 时失败路径只返回不杀进程（setup 向导内调用，#120：
    登录失败不再让整个向导带 traceback/退出，已配的其它设置不丢失）。
    """
    if argv and argv[0] == "youtube":
        _login_youtube(argv[1:], exit_on_fail)
        return
    if argv and argv[0] == "xiaoyuzhou":
        _login_xiaoyuzhou(argv[1:], exit_on_fail)
        return
    if argv and argv[0] == "xiaohongshu":
        _login_xiaohongshu(argv[1:], exit_on_fail)
        return
    if argv and argv[0] == "douyin":
        _login_douyin(argv[1:], exit_on_fail)
        return
    if argv and argv[0] != "bilibili":
        print(f"未知平台: {argv[0]}（支持 bilibili / youtube / xiaoyuzhou / xiaohongshu / douyin）", file=sys.stderr)
        sys.exit(2)
    import time

    from app.utils.url_safety import PublicOnlySession, sanitize_error_text

    try:
        import qrcode
    except ImportError:
        print("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _UA = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.bilibili.com",
    }
    try:
        with PublicOnlySession() as session:
            session.headers.update(_UA)
            resp = session.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                timeout=10,
            ).json()
        if resp.get("code") != 0:
            print(f"生成二维码失败: {resp}", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        qr_url = resp["data"]["url"]
        qrcode_key = resp["data"]["qrcode_key"]
    except Exception as e:
        print(f"生成二维码失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _show_header("B 站扫码登录")
    print(f"{_YELLOW}请用 B 站 App「扫一扫」扫描下方二维码（约 1 分钟内有效）{_RESET}", file=sys.stdout)
    qr = qrcode.QRCode(border=1)
    qr.add_data(qr_url)
    qr.make(fit=True)
    try:
        qr.print_ascii(out=sys.stdout, invert=True)
    except TypeError:
        qr.print_ascii(invert=True)
    print("", file=sys.stdout)

    last_status = None
    try:
        while True:
            time.sleep(2)
            try:
                with PublicOnlySession() as session:
                    session.headers.update(_UA)
                    poll = session.get(
                        "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                        params={"qrcode_key": qrcode_key},
                        timeout=10,
                    ).json()
            except Exception as e:
                print(f"轮询失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
                continue
            data = poll.get("data") or {}
            st = data.get("code", 0)
            if st == 0 and data.get("url"):
                try:
                    sess = _bilibili_sessdata_from_login_url(data["url"], _UA)
                except Exception as e:
                    print(sanitize_error_text(e), file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                from app.services.cookie_manager import CookieConfigManager

                CookieConfigManager().set("bilibili", f"SESSDATA={sess}")
                print(f"{_GREEN}✓ 已保存 B 站 SESSDATA —— AI 字幕可直接用了{_RESET}", file=sys.stdout)
                print("（下次生成 B 站笔记会优先用 AI 字幕、跳过语音识别）", file=sys.stdout)
                try:
                    input("（按回车返回）", )
                except (EOFError, KeyboardInterrupt):
                    pass
                return
            # B 站状态码：86101=未扫码（安静等待）；86090=已扫码待确认；86038=过期
            if st == 86090 and last_status != 86090:
                print("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = 86090
            elif st == 86038:
                print(f"{_YELLOW}二维码已过期，请重新运行 `videonote login bilibili`{_RESET}", file=sys.stdout)
                try:
                    input("（按回车返回）", )
                except (EOFError, KeyboardInterrupt):
                    pass
                return
    except KeyboardInterrupt:
        print("（已取消）", file=sys.stdout)


def _format_list_display(cfg) -> str:
    """向导菜单里的导出格式显示：非列表垃圾配置（手动编辑 JSON 常见）显示「无」
    而不是被 `','.join` 拆成字符（#124 A4）。"""
    if isinstance(cfg, list) and cfg:
        return ",".join(str(f) for f in cfg)
    return "无"


def _export_cli(argv) -> None:
    """`videonote export ...`：把已完成任务的转写导出为纯格式（srt/vtt/json）。"""
    parser = argparse.ArgumentParser(
        prog="videonote export",
        description="把已完成任务的转写导出为字幕/JSON（确定性渲染，不耗 LLM）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出支持的导出格式")
    p_run = sub.add_parser("export", help="导出指定任务（<task_id> 必填）")
    p_run.add_argument("task_id", help="已完成任务的 task_id（generate_note 返回）")
    p_run.add_argument("--format", default=None, help="逗号分隔的格式（srt,vtt,json），缺省取 setup 默认")
    p_run.add_argument("--out-dir", default=None, help="输出目录（缺省该任务 note_results/{task_id}/gen/；可指定桌面等任意目录）")

    opts = parser.parse_args(argv)
    if opts.cmd == "list":
        print("支持的导出格式（确定性渲染，不耗 LLM）：")
        for f, desc in (("srt", "字幕，标准 SubRip"), ("vtt", "字幕，WebVTT"), ("json", "结构化转写")):
            print(f"  - {f}: {desc}")
        return

    # 缺省格式：命令行 > setup 配置 > env > 默认 ["srt"]（与 MCP export_transcript 同源，
    # #123 A6 统一 ["srt"]；非列表垃圾配置由 resolve_default_export_formats 守卫回退，#124 A4）
    formats = None
    if opts.format:
        formats = [f.strip() for f in opts.format.split(",") if f.strip()]
    if formats is None:
        formats = resolve_default_export_formats() or ["srt"]

    from videonote_mcp.export import FORMATS, export_transcript

    # 未知格式直接报错（与 MCP export 工具同口径；此前 exporter 只 warning 丢弃后
    # 仍打印「✓ 已导出 N 个格式」——用户以为导出齐了实际缺文件，#120）
    unknown = sorted(set(formats) - set(FORMATS))
    if unknown:
        print(
            f"✗ 未知导出格式: {', '.join(unknown)}（支持: {', '.join(FORMATS)}）",
            file=sys.stderr,
        )
        sys.exit(1)

    from app.utils.task_manifest import get_note_dir

    note_output_dir = get_note_dir()
    try:
        opts.task_id = validate_task_id(opts.task_id)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(1)
    task_dir = note_output_dir / opts.task_id
    # 保留旧任务恢复导出：状态不可读时交给共享读取器诊断，已知失败/运行中则拒绝。
    task_status = read_task_status(task_dir)
    if task_status not in ("SUCCESS", "UNKNOWN"):
        print(
            f"✗ 任务未成功（当前状态 {task_status}）：只有 SUCCESS 任务能导出转写",
            file=sys.stderr,
        )
        sys.exit(1)

    result = read_transcript(task_dir)
    if result.cache_error:
        print(f"⚠ {result.cache_error}", file=sys.stderr)
    if result.transcript is None:
        print(f"✗ {result.error}", file=sys.stderr)
        sys.exit(1)
    transcript = result.transcript
    # 显式终端操作仍允许任意输出目录；MCP 的授权检查由其入口独立负责。
    out_dir = str(coerce_local_path(opts.out_dir)) if opts.out_dir else str(task_dir / "gen")
    written = export_transcript(transcript, formats=formats, out_dir=out_dir, task_id=opts.task_id)
    # 部分失败时 exporter 把 _errors 塞进 written（#125 C2）：先剥离再判空——
    # 否则全部失败时 {"_errors": ...} 仍 truthy，`not written` 报错分支变死代码，
    # 还打印「✓ 已导出 1 个格式: _errors」。与 server.export_transcript 同口径。
    errors = written.pop("_errors", {}) if isinstance(written, dict) else {}
    if not written:
        detail = f"；失败原因: {errors}" if errors else ""
        print(f"✗ 没有成功导出任何格式（请求: {formats}）{detail}", file=sys.stderr)
        sys.exit(1)
    print(f"✓ 已导出 {len(written)} 个格式（task_id={opts.task_id}）：")
    for fmt, uri in written.items():
        print(f"  - {fmt}: {uri}")
    if errors:
        print(f"⚠ 部分格式导出失败: {errors}", file=sys.stderr)


def main() -> None:
    """入口：providers / setup / transcriber / login / export 走轻量 CLI；**无参数**时才是 MCP server（stdio）。"""
    known = ("wemm", "providers", "setup", "transcriber", "login", "export", "proxy", "cookie")
    if len(sys.argv) > 1 and sys.argv[1] in known:
        cmd = sys.argv[1]
        if cmd == "wemm":
            _wemm_cli(sys.argv[2:])
        elif cmd == "providers":
            _providers_cli(sys.argv[2:])
        elif cmd == "setup":
            _setup_cli()
        elif cmd == "login":
            _login_cli(sys.argv[2:])
        elif cmd == "export":
            _export_cli(sys.argv[2:])
        elif cmd == "proxy":
            _proxy_cli(sys.argv[2:])
        elif cmd == "cookie":
            _cookie_cli(sys.argv[2:])
        else:
            _transcriber_cli(sys.argv[2:])
        return
    if len(sys.argv) > 1:
        # 未知参数（如 uvx 选项写错位置）→ 报错而不是静默启动 MCP server
        print(f"未知子命令: {sys.argv[1]}", file=sys.stderr)
        print(f"用法: videonote {' | '.join(known)} ...", file=sys.stderr)
        print("（MCP server 模式由客户端无参数启动，不要手动传参）", file=sys.stderr)
        sys.exit(2)
    # MCP 模式（无参数，stdio 客户端启动）：懒加载完整流水线（server.py）
    from videonote_mcp.server import main as _server_main

    _server_main()


if __name__ == "__main__":
    main()
