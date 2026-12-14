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
    resolve_bool_config,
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
from videonote_mcp.terminal_ui import (
    BACK_KEYS,
    CheckResult,
    Navigate,
    PlainPrompts,
    active_dashboard,
    ansi,
    interactive_ui,
    menu_action,
    menu_item,
    prompts,
    run_check,
    run_with_status,
    ui_print,
    with_cancel,
)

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
from app.utils.url_safety import sanitize_error_text, sanitize_url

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
    from io import StringIO

    from tqdm import tqdm

    view = active_dashboard()
    activity = view.activity if view else None

    class _Bar(tqdm):
        def __init__(self, *a, **k):
            if activity:
                k["file"] = StringIO()
            k.setdefault("bar_format", "{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]")
            super().__init__(*a, **k)

        def display(self, msg=None, pos=None):
            if not activity:
                return super().display(msg, pos)
            # The Hub can run downloads in other threads. Only share numeric progress,
            # never a raw description (which can include a signed URL).
            if self.unit == "B":
                current = f"{self.n / 1e6:.1f} MB"
                total = f"{self.total / 1e6:.1f} MB" if self.total else ""
                name = "已传输" if self.desc.startswith("Downloading") else "已写入"
            else:
                current, total, name = str(self.n), str(self.total or ""), "文件"
            detail = f"{name}  {current}"
            if total:
                detail += f" / {total}  ·  {min(100, self.n / self.total * 100):.0f}%"
            activity.detail = detail
            return True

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
        ui_print(f"（{target} 为本地路径，无需下载）", file=sys.stdout)
        return
    # 固定 revision（#142 A2）：与运行时加载（whisper._build_model）指向同一快照，
    # 否则 CLI 下 main、运行时下 main 变化快照，cache 内出现两份且加载取到新内容
    revision = resolve_whisper_revision(size)
    ui_print(f"正在下载 whisper-{size}（{target}）…", file=sys.stdout)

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
        ui_print(f"✓ whisper-{size} 下载完成", file=sys.stdout)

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
    ui_print(f"正在下载 mlx-whisper-{size}（{repo_id}）…", file=sys.stdout)

    def _work() -> None:
        snapshot_download(
            repo_id=repo_id,
            # 固定 revision（#142 A2）：与 MLXWhisperTranscriber 下载同一快照，见 model_status
            revision=MLX_REPO_REVISIONS.get(size),
            local_dir=os.path.join(get_model_dir("mlx-whisper"), repo_id),
            tqdm_class=_tqdm_bar(),
        )
        ui_print(f"✓ mlx-whisper-{size} 下载完成", file=sys.stdout)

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
        ui_print(f"  位置：{model_path}", file=sys.stdout)
        if inq.confirm(message="卸载该模型？", default=False, keybindings=_KB).execute():
            import shutil

            from app.utils.path_helper import get_model_dir

            shutil.rmtree(model_path, ignore_errors=True)
            if pick == "fast-whisper":
                # 老布局 whisper-{size} 一并清
                shutil.rmtree(os.path.join(get_model_dir("whisper"), f"whisper-{size}"), ignore_errors=True)
            ui_print(f"{_YELLOW}已卸载 {label}{_RESET}", file=sys.stdout)
        else:
            ui_print(f"{_DIM}（保留）{_RESET}", file=sys.stdout)
    else:
        ui_print(f"{_DIM}（未找到模型目录）{_RESET}", file=sys.stdout)


# 交互配色（ANSI）
_CYAN = ansi("title")
_YELLOW = ansi("warning")
_GREEN = ansi("success")
_RED = ansi("error")
_DIM = ansi("muted")
_RESET = ansi("reset")
# 方向键只移动焦点或光标，Esc 和 Ctrl-C 负责返回。
_KB = BACK_KEYS


def _show_header(section: str = "") -> None:
    """清屏并重绘标题，避免历史信息堆积。"""
    from videonote_mcp import __version__
    from videonote_mcp.terminal_ui import header

    header(f"配置向导 v{__version__}", section)


def _setup_cli(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="videonote setup", description="按项目修改 VideoNote 设置")
    parser.add_argument("--plain", action="store_true", help="用数字选择菜单，适合不支持方向键的终端")
    args = parser.parse_args(argv or [])
    inherited = os.environ.pop("VIDEONOTE_SETUP_INHERIT_SCREEN", "") == "1"
    try:
        with interactive_ui(not args.plain) as view:
            if view and inherited:
                view.output.inherited = True
            numeric = args.plain or not sys.stdin.isatty() or os.getenv("TERM") == "dumb"
            _wizard(view or (None if numeric else prompts()) or PlainPrompts())
    except (EOFError, KeyboardInterrupt):
        pass
    if not inherited:
        print("已退出设置。", file=sys.stdout)


def _login_summary():
    """Count local cookie and browser settings without creating or repairing the file."""
    path = Path(os.environ["VIDEONOTE_CONFIG_DIR"]) / "downloader.json"
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "尚未配置"
    except (ValueError, OSError):
        return "配置待检查"
    if not isinstance(entries, dict):
        return "配置待检查"
    count = 0
    for platform, entry in entries.items():
        cookie = entry.get("cookie") if isinstance(entry, dict) else entry
        browser = entry.get("browser") if isinstance(entry, dict) else None
        if (isinstance(cookie, str) and cookie.strip()) or (
            platform in _BROWSER_COOKIE_PLATFORMS and browser in _BROWSERS
        ):
            count += 1
    return f"已配置 {count} 个平台" if count else "尚未配置"


def _setup_summary():
    from videonote_mcp import __version__
    from videonote_mcp.mcp_clients import clients

    try:
        available = clients(sys.platform, Path.home(), dict(os.environ))
        detected = sum(client.installed for client in available)
        configs = sum(client.detected_by == "config" for client in available)
        client_status = f"检测到 {detected} 个 Agent" if detected else (
            f"找到 {configs} 份配置" if configs else "手动添加 Agent")
    except OSError:
        client_status = "管理 Agent 接入"
    cfg = get_app_config()
    asr = TranscriberConfigManager().get_config()
    engine = asr["transcriber_type"]
    speech = dict(_SPEECH_ENGINES).get(engine, engine)
    if engine in ("fast-whisper", "mlx-whisper"):
        speech += " · " + asr["whisper_model_size"]
    style = cfg.get("default_style") or os.getenv("VIDEONOTE_DEFAULT_STYLE") or "detailed"
    writer = "总结模型" if cfg.get("agent_direct") is False else "当前 Agent"
    notes = f"{writer} · {_NOTE_STYLES.get(style, style)}"
    exports = resolve_default_export_formats()
    if exports:
        notes += " · " + _format_list_display(exports).upper()
    return {
        "agents": client_status,
        "cookies": _login_summary(),
        "transcriber": speech,
        "video": "Agent 优先 · " + _video_status(cfg).split(" / ")[0],
        "notes": notes,
        "data": "浏览记录 · 清理空间",
        "about": f"v{__version__} · 检查更新",
        "exit": "返回终端",
    }


def _wizard(inq) -> None:
    from videonote_mcp.client_management import wizard as manage_clients

    sections = {
        "agents": ("Agent 管理", lambda ui: manage_clients(Path(os.environ["VIDEONOTE_CONFIG_DIR"]), ui),
                   "选择常用的 Agent，接入或管理 VideoNote。"),
        "cookies": ("平台登录", _wizard_cookies, "遇到需要登录才能看的视频，在这里登录。"),
        "transcriber": ("语音转写", _wizard_transcriber, "视频没有字幕时，把说话声转成文字。"),
        "video": ("视频理解", _video_menu, "想看懂屏幕操作或板书？在这里设置画面分析。"),
        "notes": ("笔记与导出", _notes_menu, "选择谁来写笔记、写成什么样、保存在哪里。"),
        "data": ("任务管理", _wizard_data, "查看任务进度、找回笔记或清理临时文件。"),
        "about": ("关于与更新", _wizard_about, "查看版本、检查更新或打开使用手册。"),
        "exit": ("退出", None, "已保存的设置会保留，随时可重新打开。"),
    }
    choices = [
        (menu_action if key in ("about", "exit") else menu_item)(label, key, hint=hint)
        for key, (label, _, hint) in sections.items()
    ]
    view = active_dashboard()
    current = "agents"
    while True:
        _show_header()
        if view:
            view.nav = tuple(choices)
            view.summary = _setup_summary()
        current = inq.select(message="设置", choices=choices, default=current, keybindings=_KB).execute()
        while current != "exit":
            if view:
                view.active = list(sections).index(current)
            try:
                sections[current][1](inq)
                break
            except Navigate as jump:
                current = jump.args[0]
        else:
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
    result = "尚未检查。选择「检查更新」后才会联网。"
    current = "check"

    def check():
        try:
            update = check_update()
        except UpdateCheckError as exc:
            return CheckResult("✗ 检查失败", str(exc).removeprefix("检查失败："))
        versions = f"当前版本 v{__version__}  ·  PyPI 最新发布 v{update.latest}"
        if update.comparison > 0:
            return CheckResult(f"✓ 发现新版本 v{update.latest}", f"当前版本 v{__version__}。{upgrade}")
        if update.comparison == 0:
            return CheckResult("✓ 已是最新版本", f"当前版本 v{__version__} 与 PyPI 发布版本一致。")
        return CheckResult("✓ 当前版本高于 PyPI 最新发布版本", versions)

    upgrade = ("更新源码请在仓库中运行 git pull --ff-only，再运行 uv sync --frozen。"
               if source else "升级 / 更新注册：uvx videonote@latest install")
    try:
        while True:
            _show_header("关于与更新")
            field("当前 setup 版本", f"v{__version__}")
            field("运行方式", "源码工作区" if source else "安装包")
            if result:
                message(f"  {result}")
            message(f"  {upgrade}", "muted")
            if not source:
                message("  默认 @latest 注册在 MCP 重启 / 重连后获取新版；旧固定注册需确认更新一次。", "muted")
            pick = _task_select(inq, "选择操作", [
                menu_item("检查更新", "check", "查看可用版本", hint="只查询版本，不会自动安装。"),
                menu_action("项目主页", "repository", hint="在浏览器中打开 GitHub 项目。"),
                menu_action("发行说明", "releases", hint="查看各版本的新功能与修复。"),
                menu_item("使用手册", "manual", "安装与使用指南", hint="在浏览器中打开使用手册。"),
                menu_action("返回", "back"),
            ], default=current)
            if pick == "back":
                return
            current = pick
            if pick == "check":
                result = run_check("检查更新", "正在检查 PyPI 最新发布版本…", check,
                                   detail=f"当前版本 v{__version__}。本次检查不会自动安装更新。")
            else:
                opened = open_project_link(pick)
                result = ("已请求浏览器打开：" if opened else "无法自动打开浏览器，请手动访问：") + PROJECT_LINKS[pick]
    except (EOFError, KeyboardInterrupt):
        return


_COOKIE_PLATFORMS = ("bilibili", "youtube", "xiaohongshu", "douyin", "kuaishou", "xiaoyuzhou")
# Only the YouTube extractor consumes a saved browser preference.
_BROWSER_COOKIE_PLATFORMS = ("youtube",)
_BROWSERS = ("safari", "chrome", "edge", "firefox")


def _cookie_status_text(cookie_mgr, platform: str) -> str:
    """Show what will be used locally. No network check or account identity is implied."""
    cookie = (cookie_mgr.get(platform) or "").strip()
    browser = cookie_mgr.get_browser(platform)
    if browser in _BROWSERS and platform in _BROWSER_COOKIE_PLATFORMS:
        return f"已配置 · {browser.capitalize()}"
    if cookie:
        return "已配置"
    return "需重新配置" if browser else "未配置"


def _cookie_platform_name(platform: str) -> str:
    from videonote_mcp.task_details import PLATFORM_LABELS

    return PLATFORM_LABELS.get(platform, platform)


def _llm_status_text():
    providers = ProviderService.get_all_providers_safe()
    count = sum(bool(p.get("api_key")) for p in providers)
    return f"已配置 {count} 个密钥" if count else "未填密钥"


def _wizard_cookies(inq) -> None:
    """平台登录配置入口，独立于其它 setup 默认项并显示当前登录态。"""
    from app.services.cookie_manager import CookieConfigManager

    current = None
    try:
        while True:
            mgr = CookieConfigManager()
            _show_header("平台登录")
            ui_print(f"{_DIM}公开内容可先直接尝试。这里仅显示本地设置，未联网验证。{_RESET}", file=sys.stdout)
            choices = [menu_item(_cookie_platform_name(platform), platform, _cookie_status_text(mgr, platform))
                       for platform in _COOKIE_PLATFORMS]
            choices += [menu_action("自定义平台", "custom", hint="为其他平台手动填写名称和 Cookie。"),
                        menu_action("返回", "back")]
            pick = inq.select(message="选择平台", choices=choices, default=current, keybindings=_KB).execute()

            if pick == "back":
                return
            current = pick
            if pick == "custom":
                _show_header("平台登录 · 自定义平台")
                try:
                    if active_dashboard():
                        platform, cookie = _edit_fields(inq, "登录信息", [
                            ("平台名称", "", False), ("Cookie", "", True),
                        ])
                        if platform and cookie:
                            mgr.set(platform, cookie)
                            ui_print("✓ 已保存平台登录信息", file=sys.stdout)
                        else:
                            ui_print("未保存，请填写平台名称和 Cookie。", file=sys.stdout)
                    else:
                        platform = inq.text(message="平台名称", keybindings=_KB).execute().strip()
                        if platform:
                            _save_cookie_manually(inq, platform)
                except KeyboardInterrupt:
                    pass
                continue
            _wizard_cookie_platform(inq, pick)
    except KeyboardInterrupt:
        return


def _save_cookie_manually(inq, platform: str) -> None:
    from app.services.cookie_manager import CookieConfigManager

    cookie = inq.secret(message=f"{_cookie_platform_name(platform)} Cookie", keybindings=_KB).execute()
    if not cookie or not cookie.strip():
        ui_print(f"{_YELLOW}⚠ 未保存（Cookie 为空）{_RESET}", file=sys.stdout)
        return
    if platform == "youtube":
        _test_youtube_source(cookie=cookie.strip(), exit_on_fail=False)
        return
    CookieConfigManager().set(platform, cookie.strip(), replace_browser=True)
    ui_print(f"{_GREEN}✓ 已保存 {_cookie_platform_name(platform)} 的 Cookie{_RESET}", file=sys.stdout)


def _wizard_cookie_platform(inq, platform: str) -> None:
    """管理一个平台的扫码、浏览器登录态、手动 Cookie 与清除。"""
    from app.services.cookie_manager import CookieConfigManager

    qr_platforms = {"bilibili", "xiaoyuzhou", "xiaohongshu", "douyin"}
    current = None
    try:
        while True:
            mgr = CookieConfigManager()
            label = _cookie_platform_name(platform)
            status = _cookie_status_text(mgr, platform)
            _show_header(f"平台登录 · {label}")
            if status == "需重新配置":
                ui_print("旧浏览器设置无法用于此平台，请选择下方登录方式。", file=sys.stdout)
            else:
                ui_print(f"当前状态：{status}", file=sys.stdout)
            choices = []
            if platform in qr_platforms:
                choices.append({"name": "扫码登录", "value": "login"})
            if platform in _BROWSER_COOKIE_PLATFORMS:
                choices.append({"name": "浏览器登录", "value": "browser"})
            choices.append({"name": "手动输入 Cookie", "value": "manual"})
            if mgr.get(platform) or mgr.get_browser(platform):
                choices.append(menu_action("清除登录", "clear", warning=True,
                                           hint="仅清除此平台在 VideoNote 中保存的登录信息。"))
            choices.append(menu_action("返回", "back"))
            pick = inq.select(message=f"管理 {label}", choices=choices, default=current, keybindings=_KB).execute()
            if pick == "back":
                return
            current = pick
            if pick == "login":
                _scan_login(platform)
            elif pick == "manual":
                try:
                    if platform == "xiaoyuzhou":
                        _login_cli([platform, "--token"], exit_on_fail=False)
                    elif platform in {"xiaohongshu", "douyin"}:
                        _login_cli([platform, "--cookie"], exit_on_fail=False)
                    else:
                        _save_cookie_manually(inq, platform)
                except KeyboardInterrupt:
                    continue
            elif pick == "browser":
                try:
                    browser = inq.select(
                        message="选择浏览器",
                        choices=with_cancel([{"name": name.capitalize(), "value": name} for name in _BROWSERS
                                             if name != "safari" or sys.platform == "darwin"]),
                        keybindings=_KB,
                    ).execute()
                except KeyboardInterrupt:
                    continue
                _login_cli([platform, "--browser", browser], exit_on_fail=False)
            elif pick == "clear":
                try:
                    confirmed = inq.confirm(message=f"确认清除 {label} 的登录态？", default=False, keybindings=_KB).execute()
                except KeyboardInterrupt:
                    continue
                if confirmed:
                    mgr.delete(platform)
                    ui_print(f"{_GREEN}✓ 已清除 {label} 的登录态{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        return


def _wizard_llm(inq) -> None:
    current = None
    try:
        while True:
            _show_header("笔记与导出 · 总结模型")
            provs = ProviderService.get_all_providers_safe()
            cfg = get_app_config()
            choices = []
            for p in provs:
                model = cfg.get(f"default_model:{p['id']}")
                status = "已填密钥" if p["api_key"] else "未填密钥"
                choices.append(menu_item(p["name"], ("open", p["id"]), f"{status} · {model}" if model else status))
            choices += [
                menu_action("添加供应商", ("add", None), hint="填写服务名称、API 地址和密钥。"),
                menu_action("返回", ("back", None)),
            ]
            pick = inq.select(message="选择供应商", choices=choices, default=current, keybindings=_KB).execute()
            current = pick
            if pick[0] == "back":
                return
            if pick[0] == "add":
                _show_header("新增供应商")
                try:
                    name, base_url, key = _edit_fields(inq, "服务信息", [
                        ("供应商名称", "", False), ("API 地址", "", False), ("API Key", "", True),
                    ])
                except KeyboardInterrupt:
                    continue
                if name and base_url and key:
                    try:
                        new_id = ProviderService.add_provider(name=name, api_key=key, base_url=base_url, logo="custom", type_="custom")
                        ui_print(f"{_GREEN}✓ 已新增 {name} → id={new_id}{_RESET}", file=sys.stdout)
                    except ValueError as exc:
                        # 重名等校验错误就地消化，向导不崩（已填的 key/base_url 不浪费，#120）
                        ui_print(f"{_YELLOW}⚠ {exc}（未新增）{_RESET}", file=sys.stdout)
                else:
                    ui_print(f"{_YELLOW}⚠ 信息不完整，未新增{_RESET}", file=sys.stdout)
                continue
            _wizard_llm_provider(inq, pick[1])
    except KeyboardInterrupt:
        return


def _wizard_llm_provider(inq, pid) -> None:
    """单个供应商的子菜单：编辑 key/base_url / 检测连接→列模型→设默认 / 返回。"""
    current = "edit"
    try:
        while True:
            _show_header(f"总结模型 · {pid}")
            provider = ProviderService.get_provider_by_id(pid)
            if provider:
                ui_print(f"  {sanitize_url(provider['base_url'])}", file=sys.stdout)
            cur = get_app_config().get(f"default_model:{pid}")
            pick = inq.select(
                message=f"默认模型 · {cur or '未设置'}",
                choices=[
                    {"name": "编辑连接", "value": "edit"},
                    {"name": "测试与选模", "value": "test"},
                    menu_action("返回", "back"),
                ],
                default=current, keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            current = pick
            try:
                if pick == "edit":
                    _edit_provider(inq, pid)
                else:
                    _test_and_set_default(inq, pid)
            except KeyboardInterrupt:
                continue
    except KeyboardInterrupt:
        return


def _edit_provider(inq, pid) -> None:
    """编辑供应商的 API key / base_url（key 为空=保持不变）。"""
    _show_header(f"编辑供应商 {pid}")
    ui_print("留空保留原设置，更换地址需重填密钥。", file=sys.stdout)
    key, base_url = _edit_fields(inq, "连接设置", [("API Key", "", True), ("API 地址", "", False)])
    changes = {k: v for k,v in (("api_key", key), ("base_url", base_url)) if v}
    if not changes:
        return
    try:
        updated = ProviderService.update_provider(pid, changes)
    except ValueError as exc:
        ui_print(f"{_YELLOW}⚠ {exc}{_RESET}", file=sys.stdout)
        return
    if updated:
        ui_print(f"{_GREEN}✓ 已更新 {pid} 的连接设置{_RESET}", file=sys.stdout)
    else:
        ui_print(f"{_YELLOW}⚠ 更新 {pid} 失败，找不到供应商。{_RESET}", file=sys.stdout)


def _test_and_set_default(inq, pid) -> None:
    """检测连接 → 列出可用模型 → 选择默认模型。"""
    _show_header(f"检测连接 {pid}")
    provider = ProviderService.get_provider_by_id(pid)
    if not provider:
        ui_print(f"{_YELLOW}⚠ 供应商 {pid} 不存在{_RESET}", file=sys.stdout)
        return
    if not provider.get("api_key"):
        ui_print(f"{_DIM}（该供应商未填 key；Ollama 可无 key 直测）{_RESET}", file=sys.stdout)
    r = run_with_status("正在读取模型列表…", lambda: probe_models(
        provider.get("api_key"), provider.get("base_url"), name=provider.get("name", ""),
    ))
    if r["ok"]:
        ui_print(f"{_GREEN}✓ 连接成功：{len(r['models'])} 个模型{_RESET}", file=sys.stdout)


        _pick_default_model(inq, pid, r["models"])
        return
    # /v1/models 失败 → 提示 + 可选降级 chat 探测
    ui_print(f"{_YELLOW}✗ 无法从 /v1/models 获取模型列表：{r['error']}{_RESET}", file=sys.stdout)
    ui_print(f"{_DIM}部分中转站 / 自建网关不实现 /v1/models，可改用「最小对话请求」检测。{_RESET}", file=sys.stdout)
    try:
        if inq.confirm(message="改用「最小对话请求」检测？需要输入一个模型名", default=True, keybindings=_KB).execute():
            model = inq.text(message="模型 ID", keybindings=_KB).execute()
            if model:
                c = run_with_status("正在测试总结模型…", lambda: probe_chat(
                    provider.get("api_key"), provider.get("base_url"), model,
                ))
                if c["ok"]:
                    ui_print(f"{_GREEN}✓ 连接成功（model={model}）{_RESET}", file=sys.stdout)
                    _set_default_model(pid, model)
                else:
                    ui_print(f"{_YELLOW}✗ chat 检测失败：{c['error']}{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        return


def _pick_default_model(inq, pid, models) -> None:
    """让用户从探测到的模型里选一个默认（或手动输入 / 清除 / 取消）。"""
    cur = get_app_config().get(f"default_model:{pid}")
    unique = sorted(set(models))[:30]
    choices = []
    if cur and cur not in unique:
        choices.append(menu_item(cur, cur, "当前"))
    choices += [menu_item(m, m) for m in unique]
    choices += [
        menu_action("手动输入", "__manual__", hint="列表里找不到时，可直接填写模型 ID。"),
        menu_action("清除默认", "__clear__", hint="清除这个供应商的默认模型，保留连接设置。", warning=True),
        menu_action("取消", "__cancel__"),
    ]
    pick = inq.select(message=f"选择 {pid} 的默认模型", choices=choices, keybindings=_KB).execute()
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
        ui_print(f"{_GREEN}✓ 已设置 {pid} 的默认模型：{model_name}{_RESET}", file=sys.stdout)
    else:
        remove_app_config(f"default_model:{pid}")
        ui_print(f"{_YELLOW}✓ 已清除 {pid} 的默认模型{_RESET}", file=sys.stdout)


def _manage_asr_models(inq):
    from app.utils.model_status import (
        check_mlx_whisper_model_exists,
        check_whisper_model_exists,
    )

    while True:
        _show_header("语音转写 · 本地模型")
        choices = []
        for engine, name, exists in (("fast-whisper", "Faster Whisper", check_whisper_model_exists),
                                     ("mlx-whisper", "MLX Whisper", check_mlx_whisper_model_exists)):
            for size in _WHISPER_SIZES:
                if exists(size):
                    choices.append(menu_item(name, (engine, size), size))
        if not choices:
            ui_print("暂无已下载的模型。选择转写引擎后可下载。", file=sys.stdout)
            _press_any_key()
            return
        choices.append(menu_action("返回", "back"))
        try:
            item = inq.select(message="查看或卸载模型", choices=choices, keybindings=_KB).execute()
            if item == "back":
                return
            engine, size = item
            _show_uninstall_option(inq, engine, size, f"{engine} · {size}")
            _press_any_key()
        except KeyboardInterrupt:
            return


_SPEECH_ENGINES = (
    ("fast-whisper", "Faster Whisper"),
    ("mlx-whisper", "MLX Whisper"),
    ("funasr", "FunASR"),
    ("groq", "Groq"),
    ("bcut", "必剪"),
    ("kuaishou", "快手"),
)

_SPEECH_HINTS = {
    "fast-whisper": "在电脑上转写。初次使用可选 small 模型。",
    "mlx-whisper": "适合使用苹果芯片的 Mac，利用 GPU 加速。",
    "funasr": "适合中文录音，需另装 FunASR。",
    "groq": "把音频发到 Groq 转写，需要 API 密钥。",
    "bcut": "把音频上传到必剪转写。",
    "kuaishou": "把音频上传到快手转写。",
}


def _wizard_transcriber(inq) -> None:
    current = None
    while True:
        cfg = TranscriberConfigManager().get_config()
        _show_header("语音转写")
        cur_engine = cfg["transcriber_type"]
        choices = []
        for val, name in _SPEECH_ENGINES:
            status = ""
            if val == cur_engine:
                status = "当前"
                if val in ("fast-whisper", "mlx-whisper"):
                    status += f" · {cfg['whisper_model_size']}"
            choices.append(menu_item(name, val, status, hint=_SPEECH_HINTS[val]))
        choices += [
            menu_action("音频预处理", "preprocess", "开" if cfg.get("enable_preprocess") else "关",
                        hint="转写前统一音频格式，长录音会分段处理。"),
            menu_action("说话人分离", "diarization", "开" if cfg.get("diarization") else "关",
                        hint="区分不同人的发言，适合会议和访谈。"),
            menu_action("本地模型", "models", hint="查看或移除已下载的语音模型。"),
            menu_action("返回", "back"),
        ]
        try:
            pick = inq.select(
                message="转写设置",
                choices=choices,
                # 与 _TRANSCRIBER_ENGINES 同源：漏 funasr 会让当前引擎为 funasr 的用户
                # 回车确认时被光标默认位切回 fast-whisper（#124 A1）
                default=current or (cur_engine if cur_engine in _TRANSCRIBER_ENGINES else "fast-whisper"),
                keybindings=_KB,
            ).execute()
            if pick == "back":
                return
        except KeyboardInterrupt:
            return
        current = pick
        try:
            if pick == "models":
                _manage_asr_models(inq)
                continue
            if pick == "preprocess":
                _show_header("音频预处理")
                ui_print(
                    f"{_DIM}统一音频格式，自动切分长录音。平时转写正常可保持关闭。{_RESET}",
                    file=sys.stdout,
                )
                cur_on = bool(cfg.get("enable_preprocess", False))
                on = inq.confirm(message="启用音频预处理？", default=cur_on, keybindings=_KB).execute()
                TranscriberConfigManager().update_config(cfg["transcriber_type"], enable_preprocess=bool(on))
                ui_print(f"{_GREEN}✓ 音频预处理：{'开' if on else '关'}{_RESET}", file=sys.stdout)
                continue
            if pick == "diarization":
                _show_header("说话人分离")
                ui_print(
                    f"{_DIM}在文字稿里标出不同的说话人。单人授课通常不用开。\n"
                    f"需要 pyannote、torch 和 Hugging Face 令牌，并同意模型授权。{_RESET}",
                    file=sys.stdout,
                )
                cur_on = bool(cfg.get("diarization", False))
                on = inq.confirm(message="启用说话人分离？", default=cur_on, keybindings=_KB).execute()
                if on:
                    import importlib.util

                    if importlib.util.find_spec("pyannote") is None:
                        ui_print(
                            f"{_YELLOW}⚠ 当前环境未装 pyannote（可选依赖）。{_RESET}",
                            file=sys.stdout,
                        )
                        ui_print(
                            f"{_DIM}`uv tool install --with pyannote.audio --with torch videonote`，或用 `uvx --with pyannote.audio --with torch videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
                    hf = inq.secret(message="Hugging Face Token · 可留空", keybindings=_KB).execute()
                    if hf:
                        set_app_config("hf_token", hf)
                TranscriberConfigManager().update_config(cfg["transcriber_type"], diarization=bool(on))
                ui_print(f"{_GREEN}✓ 说话人分离：{'开' if on else '关'}{_RESET}", file=sys.stdout)
                continue
            if pick in ("fast-whisper", "mlx-whisper"):
                _show_header(f"选择 {pick} 模型尺寸")
                ui_print("第一次可选 small。更大的模型需要更多内存和下载空间。", file=sys.stdout)
                sizes = [{"name": s, "value": s} for s in _WHISPER_SIZES]
                sizes.append(menu_action("取消", "back"))
                size = inq.select(message="模型尺寸", choices=sizes, default=cfg["whisper_model_size"], keybindings=_KB).execute()
                if size == "back":
                    continue
                TranscriberConfigManager().update_config(pick, size)
                ui_print(f"{_GREEN}✓ 已切换 {pick} / {size}{_RESET}", file=sys.stdout)
                ui_print(f"{_DIM}检查本地模型…{_RESET}", file=sys.stdout)
                # 本地引擎：检查模型是否已下载，未下载则询问是否现在下载
                from app.utils.model_status import (
                    check_mlx_whisper_model_exists,
                    check_whisper_model_exists,
                )

                if pick == "fast-whisper":
                    downloaded = check_whisper_model_exists(size, "whisper")
                    dl_fn = lambda: _download_whisper(size)
                    label = f"whisper-{size}"
                else:  # mlx-whisper
                    # mlx-whisper 是可选依赖；用 find_spec 轻量判断（避免 import mlx_whisper 卡顿）
                    import importlib.util

                    if importlib.util.find_spec("mlx_whisper") is None:
                        ui_print(
                            f"{_YELLOW}⚠ 当前环境未装 mlx-whisper（可选依赖）。{_RESET}"
                            f"{_DIM}想用 mlx：`uv tool install --with mlx-whisper videonote`，"
                            f"或用 `uvx --with mlx-whisper videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
                        if inq.confirm(message="改用 Faster Whisper？", default=True, keybindings=_KB).execute():
                            TranscriberConfigManager().update_config("fast-whisper", size)
                            current = pick = "fast-whisper"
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
                    ui_print(f"{_GREEN}✓ 模型已就绪{_RESET}", file=sys.stdout)
                    _press_any_key()
                elif inq.confirm(message=f"下载 {label}？需要几十 MB 至数 GB 空间。", default=False, keybindings=_KB).execute():
                    # 专门的下载界面：进度条 + 完成后停留 + 位置/卸载，避免立刻跳回
                    _show_header(f"下载 {label}")
                    try:
                        run_with_status(f"正在下载 {label}…", dl_fn)
                        ui_print(f"{_GREEN}✓ {label} 下载完成{_RESET}", file=sys.stdout)
                    except Exception as e:
                        ui_print(f"{_YELLOW}⚠ 下载失败：{sanitize_error_text(e)}（可稍后重试）{_RESET}", file=sys.stdout)
                    _press_any_key()
            else:
                TranscriberConfigManager().update_config(pick)
                ui_print(f"{_GREEN}✓ 已切换 {pick}{_RESET}", file=sys.stdout)
                if pick == "funasr":
                    import importlib.util

                    if importlib.util.find_spec("funasr") is None:
                        ui_print(
                            f"{_YELLOW}⚠ 当前环境未装 funasr（可选重依赖）。{_RESET}",
                            file=sys.stdout,
                        )
                        ui_print(
                            f"{_DIM}`uv tool install --with funasr --with torch videonote`，或用 `uvx --with funasr --with torch videonote` 运行。{_RESET}",
                            file=sys.stdout,
                        )
        except KeyboardInterrupt:
            continue


def _wemm_choices():
    from app.video_providers import wemm_models as models

    return [(f"{size}    {models.total_size(size)/1e9:.2f} GB    "
             f"{'已下载' if models.installed(size) else '未就绪'}", size)
            for size in models.BUNDLES]


def _wemm_acceleration(runner):
    from app.video_providers import wemm_device

    probe = run_with_status("正在验证 WeMM 的 GPU 计算能力…", lambda: wemm_device.probe(runner))
    if probe.gpu:
        ui_print(f"{_GREEN}✓ GPU 计算测试通过：{probe.gpu}{_RESET}", file=sys.stdout)
    else:
        ui_print(f"{_YELLOW}{probe.reason}，自动模式将使用 CPU。{_RESET}", file=sys.stdout)
        ui_print(wemm_device.platform_hint(), file=sys.stdout)
    try:
        override = wemm_device.override_layers()
    except ValueError as exc:
        ui_print(f"{_YELLOW}{exc}。仍可下载和校验权重。{_RESET}", file=sys.stdout)
    else:
        if override is not None:
            target = "CPU" if override == 0 else f"GPU（请求层数 {override}）"
            ui_print(f"VIDEONOTE_WEMM_GPU_LAYERS 已指定 {target}，优先于设备选择。", file=sys.stdout)
    return probe.gpu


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
        if action == "use":
            cmd.add_argument("--device", choices=("auto", "gpu", "cpu"), help="默认自动验证 GPU，失败回退 CPU")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            runner = models.runner()
            print(f"wemm-native  {'已找到' if runner else '未找到，可下载和校验权重，暂不能本地推理'}", file=sys.stdout)
            if runner:
                _wemm_acceleration(runner)
            cfg = get_app_config()
            for label, size in _wemm_choices():
                print(label, file=sys.stdout)
            if cfg.get("video_deployment") == "native":
                print(f"已选 {cfg.get('video_native_model')} · {cfg.get('video_native_device', 'auto')} · {cfg.get('video_native_dir') or '内置下载目录'}", file=sys.stdout)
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
                device = args.device or get_app_config().get("video_native_device", "auto")
                update_app_config({"video_deployment":"native", "video_native_model":args.size,
                                   "video_native_dir":directory, "video_native_device":device})
                print(f"已设置辅助模型 WeMM-Video-{args.size} · {device}", file=sys.stdout)
            else:
                print("三份权重 SHA-256 校验通过", file=sys.stdout)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


def _wizard_native(inq, cfg, select):
    from app.video_providers import VideoSettings, wemm_device
    from app.video_providers import wemm_models as models

    _show_header("视频理解 · WeMM")
    runner = models.runner()
    if runner:
        ui_print(f"{_GREEN}✓ 已找到 wemm-native{_RESET}（{runner}）", file=sys.stdout)
        _wemm_acceleration(runner)
    else:
        ui_print(f"{_YELLOW}未找到 wemm-native。可下载和校验权重，暂不能在本机运行 WeMM。{_RESET}", file=sys.stdout)
        ui_print(wemm_device.platform_hint(), file=sys.stdout)
    size = select("模型权重", _wemm_choices(), cfg.get("video_native_model", "2B"))
    previous = cfg.get("video_native_dir", "") if cfg.get("video_native_model") == size else ""
    if active_dashboard():
        _show_header(f"本地 WeMM · {size}")
    ui_print("留空使用内置目录。", file=sys.stdout)
    folder = inq.text(message="权重目录",
                      default=previous, keybindings=_KB).execute().strip()
    if folder:
        folder = str(models.model_dir(size, folder))
    if not run_with_status("正在核对权重版本及 SHA-256…", lambda: models.installed(size, folder, verify=True)):
        if folder:
            raise ValueError("指定目录中的权重不完整或与固定版本不匹配，原文件未改动")
        if not inq.confirm(message=f"从腾讯 Hugging Face 仓库下载或修复 {size}（全量约 {models.total_size(size)/1e9:.2f} GB）？",
                           default=False, keybindings=_KB).execute():
            ui_print("已取消下载。", file=sys.stdout)
            return None
        run_with_status(f"正在下载并校验 WeMM-Video-{size}…",
                        lambda: models.download(size, tqdm_class=_tqdm_bar()) if active_dashboard()
                        else models.download(size))
        ui_print(f"{_GREEN}✓ 下载完成{_RESET}", file=sys.stdout)
    ui_print(f"{_GREEN}✓ WeMM-Video-{size} 三份权重 SHA-256 校验通过{_RESET}", file=sys.stdout)
    ui_print(f"权重位置：{models.model_dir(size, folder)}", file=sys.stdout)
    current_runner = models.runner()
    if not current_runner:
        ui_print(f"{_YELLOW}暂不能启用本地推理。将 wemm-native 加入 PATH 或设置 VIDEONOTE_WEMM_RUNNER 后，"
              f"再来这里选择已有权重。{_RESET}", file=sys.stdout)
        return None
    if not inq.confirm(message=f"将 WeMM-Video-{size} 设为辅助模型？选否仅保留权重",
                       default=True, keybindings=_KB).execute():
        return None
    if current_runner != runner:
        _wemm_acceleration(current_runner)
    override = wemm_device.override_layers()
    label = "计算设备" if override is None else "默认设备"
    device = select(label, [("自动", "auto"), ("GPU", "gpu"), ("CPU", "cpu")],
                    cfg.get("video_native_device", "auto"))
    return VideoSettings("native", "gguf", model=size, weights_dir=folder, device=device)


def _video_status(cfg):
    """Show effective CLI settings without exposing service addresses or credentials."""
    from videonote_mcp.video_config import media_mode, video_settings

    try:
        mode = media_mode(cfg)
        settings = video_settings(cfg)
    except ValueError as exc:
        return f"配置无效，{exc}"
    strategy = {"auto": "自动判断", "speed": "速度优先", "quality": "质量优先"}[mode]
    engine = {"grid": "仅用当前助手", "native": "WeMM-Video", "local": "本机 HTTP",
              "remote": "通用 API", "gemini": "Gemini"}[settings.deployment]
    if settings.deployment == "native":
        from app.video_providers import wemm_models

        engine += f"-{settings.model} · {settings.device.upper()}"
        if not wemm_models.runner():
            engine += "（缺少 wemm-native）"
    elif settings.model:
        engine += f" · {settings.model}"
    return f"{strategy} / {engine}"


def _wizard_video(inq) -> None:
    try:
        saved = _edit_video_config(inq)
    except KeyboardInterrupt:
        if active_dashboard():
            raise
        ui_print("已取消，视频配置未更改。", file=sys.stdout)
    except (ValueError, RuntimeError, OSError) as exc:
        ui_print(f"{_RED}✗ 视频配置未保存，{sanitize_error_text(exc)}{_RESET}", file=sys.stdout)
    else:
        if not saved:
            ui_print("视频配置未更改，保留原有素材策略和引擎。", file=sys.stdout)
    cfg = get_app_config()
    ui_print(f"当前视频配置：{_video_status(cfg)}", file=sys.stdout)
    if os.getenv("VIDEONOTE_MEDIA_MODE") or os.getenv("VIDEONOTE_VIDEO_DEPLOYMENT"):
        ui_print("当前终端已指定环境变量，素材策略或引擎以环境变量为准。", file=sys.stdout)
    if (os.getenv("VIDEONOTE_MEDIA_MODE") or cfg.get("media_mode")) == "speed":
        ui_print("速度优先只读取文字，不会调用辅助模型。", file=sys.stdout)


def _edit_fields(inq, title, fields):
    view = active_dashboard()
    if view:
        return [value.strip() for value in view.form(title, fields)]
    return [(inq.secret(message=label, keybindings=_KB) if secret else
             inq.text(message=label, default=default, keybindings=_KB)).execute().strip()
            for label, default, secret in fields]


def _test_video_connection(settings, label, *, standalone=False):
    from threading import Event

    from app.exceptions.task import TaskCancelledError, check_cancel
    from app.services.video_analysis import test_connection

    cancel = Event()

    def test():
        result = test_connection(settings, cancel_event=cancel)
        check_cancel(cancel)
        return result

    def check():
        try:
            channel = test() or settings.protocol
        except TaskCancelledError:
            return CheckResult("已取消测试", "辅助模型设置未更改。")
        except (ValueError, RuntimeError, OSError) as exc:
            reason = sanitize_error_text(exc)
            if settings.api_key:
                reason = reason.replace(settings.api_key, "<redacted>")
            return CheckResult("✗ 测试失败", reason)
        if channel in ("text", "responses_text"):
            return CheckResult("⚠ 文字测试通过", f"{settings.model}  ·  可处理字幕或转写。需要分析视频时请选择视频协议。")
        if channel in ("frames", "responses"):
            return CheckResult("✓ 图文测试通过", f"{settings.model}  ·  可识别图片。自动接手连续视频需要支持 MP4 的协议。")
        name = {"video_url": "Chat 视频", "wemm": "WeMM", "generateContent": "Gemini"}.get(channel, channel)
        return CheckResult("✓ 测试通过", f"{settings.model}  ·  {name}")

    sample = "合成文字" if settings.text_only else "合成图片" if settings.gateway else "带声音的合成视频"
    detail = f"{settings.model}  ·  使用{sample}测试"
    if standalone:
        return run_check("测试辅助模型", label, check, detail=detail, cancel_event=cancel)
    try:
        return run_with_status(label, test, detail=detail, cancel_event=cancel)
    except TaskCancelledError:
        raise KeyboardInterrupt from None


def _edit_video_config(inq) -> bool:
    """Keep local and remote credentials separate, and switch the profile atomically."""
    from app.video_providers import VideoSettings

    cfg = get_app_config()

    def select(label, choices, default, *, actions=()):
        items = [{"name": n, "value": v} for n, v in choices]
        return inq.select(message=label, choices=with_cancel([*items, *actions]),
                          default=default, keybindings=_KB).execute()

    deployment = inq.select(message="选择辅助模型", choices=with_cancel([
        menu_item("仅用当前助手", "grid", "直接交付视频", hint="适合能直接分析视频的助手。只能看图时，请配置视频模型。"),
        menu_item("本地 WeMM", "native", "在电脑上分析", hint="需要下载模型并安装 wemm-native 运行程序。"),
        menu_item("通用 API", "remote", "兼容中转站", hint="已有服务商提供的地址和密钥？选这项。"),
        menu_item("Gemini", "gemini", "Google 视频接口", hint="用 Google 的密钥发送视频片段，可能收费。"),
        menu_item("本机服务", "local", "连接本地 HTTP 服务", hint="适合已在这台电脑上启动模型服务的用户。"),
    ]), default=cfg.get("video_deployment", "grid"), keybindings=_KB).execute()
    values = {"video_deployment": deployment}

    if deployment == "native":
        settings = _wizard_native(inq, cfg, select)
        if settings is None:
            return False
        values.update(video_native_model=settings.model, video_native_dir=settings.weights_dir,
                      video_native_device=settings.device)
    elif deployment == "gemini":
        from videonote_mcp.video_config import GEMINI_DEFAULT

        _show_header("视频理解 · Gemini")
        ui_print("密钥留空可保留原设置。", file=sys.stdout)
        model, key = _edit_fields(inq, "连接设置", [
            ("模型 ID", cfg.get("video_gemini_model", GEMINI_DEFAULT), False),
            ("Gemini API Key", "", True),
        ])
        key = key or cfg.get("video_gemini_api_key", "")
        settings = VideoSettings("gemini", "generateContent", model=model, api_key=key)
        values.update(video_gemini_model=model, video_gemini_api_key=key)
    elif deployment != "grid":
        prefix = f"video_{deployment}_"
        from app.video_providers.gateway import Gateway, normalize_url

        _show_header("视频理解 · " + ("通用 API" if deployment == "remote" else "本机服务"))
        ui_print("辅助分析连续视频请选「Chat · 视频」或「WeMM」。「自动」仅发送图文或字幕。", file=sys.stdout)
        protocol = select("协议", [
            ("自动", "auto"),
            ("Chat · 图文", "frames"),
            ("Responses · 图文", "responses"),
            ("Chat · 文字", "text"),
            ("Responses · 文字", "responses_text"),
            ("Chat · 视频", "video_url"),
            ("WeMM", "wemm")],
            cfg.get(prefix + "protocol", "auto"))
        default = "http://127.0.0.1:8000/v1" if deployment == "local" else ""
        can_list = protocol not in ("wemm", "video_url")
        fields = [("API 地址", cfg.get(prefix + "base_url", default), False), ("API Key", "", True)]
        view = active_dashboard()
        if view:
            _show_header("视频理解 · " + ("通用 API" if deployment == "remote" else "本机服务"))
            fields.append(("模型 ID", cfg.get(prefix + "model", ""), False))
            if deployment == "remote":
                ui_print("从服务商后台复制 API 地址和密钥。", file=sys.stdout)
            if can_list:
                ui_print("不知道模型 ID？留空提交，再从列表里选。", file=sys.stdout)
        ui_print("同一地址留空可沿用密钥，换地址需重填。输入 - 清除。", file=sys.stdout)
        address, key, *entered = _edit_fields(inq, "连接设置", fields)
        if view:
            _show_header("视频理解 · " + ("通用 API" if deployment == "remote" else "本机服务"))
        url = normalize_url(address)
        same = url == cfg.get(prefix + "base_url")
        key = "" if key == "-" else key or (cfg.get(prefix + "api_key", "") if same else "")
        model = entered[0] if entered else ""
        if not model and can_list and (view or inq.confirm(
            message="读取模型列表？选否可手填",
            default=True, keybindings=_KB,
        ).execute()):
            gateway = Gateway(VideoSettings(deployment, protocol, url, "list", key))
            options = run_with_status("正在读取模型列表…", gateway.models)
            if options:
                current_model = cfg.get(prefix + "model") if same else None
                model = select("选择模型", [(name, name) for name in options],
                               current_model if current_model in options else options[0],
                               actions=[menu_action("手动输入", "")])
            else:
                ui_print("未取得模型列表，请检查密钥或手动填写模型 ID。", file=sys.stdout)
        if not model:
            model = inq.text(message="模型 ID", default=cfg.get(prefix + "model", "") if same else "",
                             keybindings=_KB).execute().strip()
        settings = VideoSettings(deployment, protocol, url, model, key)
        values.update({prefix + k: getattr(settings, k) for k in ("base_url", "model", "protocol", "api_key")})
    if deployment != "grid":
        sent = "字幕或转写和问题" if settings.text_only else (
            "抽取的画面、对应字幕和问题" if settings.gateway else "视频片段和问题（含可用原声）")
        if active_dashboard() and deployment in ("remote", "gemini"):
            _show_header("视频理解 · 远程授权")
            ui_print("服务  " + (sanitize_url(settings.base_url) if deployment == "remote" else "Google Gemini"), file=sys.stdout)
            ui_print(f"模型  {settings.model}", file=sys.stdout)
        if deployment in ("remote", "gemini") and not inq.confirm(
            message=f"允许发送{sent}？含本地文件，质量模式会覆盖全片。",
            default=False, keybindings=_KB,
        ).execute():
            return False
        test_prompt = ("用合成视频测试本地推理？" if deployment == "native"
                       else "用合成素材测试所选协议？可能消耗 API 额度")
        if active_dashboard():
            _show_header("视频理解 · 测试引擎")
        if inq.confirm(message=test_prompt, default=False, keybindings=_KB).execute():
            detected = _test_video_connection(settings, "正在用合成素材测试…")
            if settings.protocol == "auto" and detected in ("text", "responses_text"):
                if not inq.confirm(message="此通道拒绝图片，文字请求成功。保存为仅字幕模式？",
                                   default=True, keybindings=_KB).execute():
                    return False
                values[f"video_{deployment}_protocol"] = detected
            elif settings.protocol == "auto" and detected == "responses":
                # Reuse the verified endpoint instead of first hitting an unsupported one on each task.
                values[f"video_{deployment}_protocol"] = "responses"
            ui_print(f"✓ 推理测试通过（{detected or settings.protocol}）", file=sys.stdout)
        else:
            ui_print("推理状态：未测试。", file=sys.stdout)
    update_app_config(values)
    ui_print(f"{_GREEN}✓ 已保存视频配置。{_RESET}", file=sys.stdout)
    return True


def _positive_int(inq, label, current):
    value = inq.text(message=label, default=str(current), keybindings=_KB).execute().strip()
    if not value.isdecimal() or int(value) < 1:
        raise ValueError("请输入大于 0 的整数")
    return int(value)


def _choose_setting(inq, label, items, current):
    return inq.select(message=label, choices=with_cancel([{"name": name, "value": key} for key, name in items.items()]),
                      default=current if current in items else None, keybindings=_KB).execute()


def _video_menu(inq):
    from videonote_mcp.video_config import video_settings

    notice = ""
    current = "engine"
    devices = {"auto": "自动选择", "gpu": "仅 GPU", "cpu": "仅 CPU"}
    while True:
        _show_header("视频理解")
        cfg = get_app_config()
        interval = resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 6)
        device = cfg.get("video_native_device", "auto")
        status = _video_status(cfg)
        strategy, _, engine = status.partition(" / ")
        if not engine:
            ui_print(f"  {status}", file=sys.stdout)
            strategy, engine = "待检查", "待检查"
        if os.getenv("VIDEONOTE_MEDIA_MODE") or os.getenv("VIDEONOTE_VIDEO_DEPLOYMENT"):
            ui_print("  当前策略或引擎受环境变量控制。", file=sys.stdout)
        if os.getenv("VIDEONOTE_WEMM_GPU_LAYERS") is not None:
            ui_print("  VIDEONOTE_WEMM_GPU_LAYERS 优先于设备设置。", file=sys.stdout)
        if (os.getenv("VIDEONOTE_MEDIA_MODE") or cfg.get("media_mode")) == "speed":
            ui_print("  速度优先只读文字，不调用辅助模型。", file=sys.stdout)
        ui_print("助手能看视频时直接分析。只能看图或文字时，由辅助模型看视频。", file=sys.stdout)
        if notice:
            ui_print(notice, file=sys.stdout)
        choices = [
            menu_item("辅助模型", "engine", engine,
                      hint="可选 WeMM、Gemini 或支持视频的 API。远程调用可能收费。"),
            menu_item("素材策略", "mode", strategy, hint="决定何时只读文字，何时还需要看画面。"),
            menu_item("计算设备", "device", "WeMM · " + devices.get(str(device), "自动"),
                      hint="仅影响本地 WeMM。不确定时选「自动选择」。"),
            menu_item("抽帧间隔", "interval", f"{interval} 秒", hint="每隔几秒截一张图。间隔越短，截图越多。"),
        ]
        if (os.getenv("VIDEONOTE_VIDEO_DEPLOYMENT") or cfg.get("video_deployment", "grid")) != "grid":
            choices.append(menu_action("测试辅助模型", "test", hint="用合成素材检查模型，远程服务可能收费。"))
        choices.append(menu_action("返回", "back"))
        try:
            pick = inq.select(message="选择设置", choices=choices, default=current, keybindings=_KB).execute()
        except KeyboardInterrupt:
            return
        if pick == "back":
            return
        current, notice = pick, ""
        try:
            if pick == "engine":
                _show_header("视频理解 · 辅助模型")
                _wizard_video(inq)
                _press_any_key()
                continue
            if pick == "mode":
                _show_header("视频理解 · 素材策略")
                mode = inq.select(message="选择策略", choices=with_cancel([
                    menu_item("自动判断", "auto", "按问题选取素材", hint="日常使用选这项，需要时再看画面。"),
                    menu_item("速度优先", "speed", "只读取文字", hint="适合听讲座、整理访谈，会跳过画面。"),
                    menu_item("质量优先", "quality", "获取音视频", hint="适合看板书或操作演示，可能下载完整视频。"),
                ]), default=cfg.get("media_mode", "auto"), keybindings=_KB).execute()
                update_app_config({"media_mode": mode, "video_understanding": False})
            elif pick == "device":
                _show_header("视频理解 · 计算设备")
                ui_print("  仅用于本地 WeMM。自动模式在 GPU 不可用时改用 CPU。", file=sys.stdout)
                selected = _choose_setting(inq,"选择设备", {
                    "auto": "自动选择",
                    "gpu": "仅 GPU",
                    "cpu": "仅 CPU",
                }, device)
                set_app_config("video_native_device", selected)
                notice = "✓ 已保存设备偏好，使用本地 WeMM 时生效。"
            elif pick == "interval":
                set_app_config("video_interval", _positive_int(inq, "抽帧间隔 · 秒", interval))
            elif pick == "test":
                try:
                    settings = video_settings(cfg)
                except ValueError as exc:
                    failure = CheckResult("✗ 配置待检查", sanitize_error_text(exc))
                    notice = run_check("测试辅助模型", "正在检查模型设置…", lambda: failure)
                    continue
                if settings.deployment in ("remote","gemini") and not inq.confirm(
                    message="发送合成素材测试？可能消耗 API 额度", default=False, keybindings=_KB,
                ).execute():
                    continue
                notice = _test_video_connection(settings, "正在测试辅助模型…", standalone=True)
                continue
            notice = notice or "✓ 已保存"
        except KeyboardInterrupt:
            notice = "已取消，设置未更改。"
        except (ValueError, RuntimeError, OSError) as exc:
            notice = f"操作失败 · {sanitize_error_text(exc)}"


_NOTE_STYLES = {
    "minimal": "精简", "detailed": "详细", "academic": "学术", "tutorial": "教程",
    "xiaohongshu": "小红书", "life_journal": "生活记录", "task_oriented": "任务导向",
    "business": "商务", "meeting_minutes": "会议纪要",
}


def _notes_menu(inq):
    current, notice = "writer", ""
    while True:
        cfg = get_app_config()
        style = cfg.get("default_style") or os.getenv("VIDEONOTE_DEFAULT_STYLE") or "detailed"
        screenshot = resolve_bool_config("default_screenshot", "VIDEONOTE_DEFAULT_SCREENSHOT", False)
        direct = cfg.get("agent_direct") is not False
        comments = resolve_bool_config("include_comments", "VIDEONOTE_INCLUDE_COMMENTS", False)
        limit = resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
        path = cfg.get("notes_dir") or os.getenv("VIDEONOTE_NOTES_DIR") or "任务目录"
        exports = resolve_default_export_formats()
        _show_header("笔记与导出")
        if notice:
            ui_print(notice, file=sys.stdout)
        choices = [
            menu_item("写作方式", "writer", "当前 Agent" if direct else "总结模型",
                      hint="让当前对话助手写笔记，无需另配总结模型。"),
            menu_item("总结模型", "llm", _llm_status_text(), hint="想用单独的模型写笔记时，再来这里配置。"),
            menu_item("笔记风格", "style", _NOTE_STYLES.get(style, style)),
            menu_item("插入截图", "screenshot", "开" if screenshot else "关"),
            menu_item("评论与弹幕", "comments", f"开 · {limit} 条评论" if comments else "关"),
            menu_item("保存位置", "directory", path),
            menu_action("自动导出", "export", _format_list_display(exports).upper(),
                        hint="需要字幕文件时，可选 SRT 或 WebVTT。"),
            menu_action("返回", "back"),
        ]
        try:
            pick = inq.select(message="选择设置", choices=choices, default=current, keybindings=_KB).execute()
        except KeyboardInterrupt:
            return
        if pick == "back":
            return
        current, notice = pick, ""
        try:
            if pick == "llm":
                _wizard_llm(inq)
                continue
            if pick == "writer":
                writer = inq.select(message="谁来写笔记", choices=with_cancel([
                    menu_item("当前 Agent", "agent", "用正在对话的助手"),
                    menu_item("总结模型", "model", "使用另配的模型"),
                ]), default="agent" if direct else "model", keybindings=_KB).execute()
                set_app_config("agent_direct", writer=="agent")
            elif pick == "style":
                set_app_config("default_style", _choose_setting(inq, "笔记风格", _NOTE_STYLES, style))
            elif pick == "screenshot":
                on = inq.confirm(message="默认插入截图？速度优先时跳过", default=screenshot, keybindings=_KB).execute()
                set_app_config("default_screenshot", bool(on))
            elif pick == "comments":
                on = inq.confirm(message="加入 B 站评论与弹幕？需要登录", default=comments, keybindings=_KB).execute()
                values = {"include_comments": bool(on)}
                if on:
                    values["comments_limit"] = _positive_int(inq,"最多读取的评论条数",limit)
                update_app_config(values)
            elif pick == "directory":
                _show_header("笔记与导出 · 保存位置")
                ui_print(f"当前保存位置  {path}", file=sys.stdout)
                ui_print("留空保留原位置，输入 - 恢复默认。", file=sys.stdout)
                folder = inq.text(message="新目录", keybindings=_KB).execute().strip()
                if not folder:
                    continue
                if folder == "-":
                    remove_app_config("notes_dir")
                else:
                    set_app_config("notes_dir", folder)
            elif pick == "export":
                formats = {"srt": "SRT 字幕", "vtt": "WebVTT 字幕", "json": "JSON 结构化转写"}
                picked = inq.checkbox(
                    message="自动导出 · 全部取消即可关闭",
                    choices=[{"name": name, "value": key, "enabled": key in exports} for key,name in formats.items()],
                    keybindings=_KB,
                ).execute()
                if picked:
                    set_app_config("default_export_formats", list(picked))
                else:
                    remove_app_config("default_export_formats")
                    if resolve_default_export_formats():
                        notice = "已清除本地偏好，当前使用环境变量指定的导出格式。"
            notice = notice or "✓ 已保存"
        except KeyboardInterrupt:
            notice = "已取消，设置未更改。"
        except (ValueError, RuntimeError, OSError) as exc:
            notice = f"未保存 · {exc}"


def _wizard_data(inq) -> None:
    """setup 任务管理：查看任务列表 / 清理单任务 / 全局清理。"""
    current = "list"
    try:
        while True:
            _show_header("任务管理")
            pick = inq.select(
                message="选择操作",
                choices=[
                    menu_item("浏览任务", "list", "查看进度和笔记", hint="选择一条任务查看原片、转写和导出文件。"),
                    menu_item("清理任务", "cleanup-one", "选择单个任务", hint="可以只清理临时素材，保留最终笔记。"),
                    menu_action("全部清理", "cleanup-all", warning=True, hint="影响所有任务，确认前请核对清理范围。"),
                    menu_action("返回", "back"),
                ],
                default=current, keybindings=_KB,
            ).execute()
            if pick == "back":
                return
            current = pick
            try:
                if pick == "list":
                    _wizard_data_list(inq)
                elif pick == "cleanup-one":
                    _wizard_data_cleanup_one(inq)
                else:
                    _wizard_data_cleanup_all(inq)
            except KeyboardInterrupt:
                continue
    except KeyboardInterrupt:
        return


def _task_references(task_ids):
    """The first eight characters suffice unless two records share a prefix."""
    from collections import Counter

    ids = [tid for tid in task_ids if isinstance(tid, str)]
    prefixes = Counter(tid[:8] for tid in ids)
    return {tid: tid[:8] if prefixes[tid[:8]] == 1 else tid for tid in ids}


def _task_choices(tasks):
    """Use the same title and status for browsing and cleanup. The value is always the full ID."""
    from app.utils.task_manifest import get_note_dir
    from videonote_mcp.task_details import (
        PLATFORM_LABELS,
        status_label,
        task_display_title,
    )

    root = get_note_dir()
    references = _task_references(t.get("task_id") for t in tasks)
    choices, labels = [], {}
    for task in tasks:
        tid = task.get("task_id")
        try:
            title = task_display_title(task, root)
        except ValueError:
            continue
        status = status_label(_task_state(task, root))
        created = (task.get("created_at") or "")[:16].replace("T", " ")
        short_id = references[tid]
        platform = PLATFORM_LABELS.get(task.get("platform"), "")
        reference = " · ".join(filter(None, (platform, created, f"ID {short_id}")))
        labels[tid] = (title, reference)
        if active_dashboard():
            detail = " · ".join(filter(None, (status, created)))
            hint = f"{platform} · ID {short_id}" if platform and len(short_id) <= 8 else f"ID {short_id}"
            choices.append({"name": title, "detail": detail, "hint": hint, "value": tid, "min_width": 32})
        else:
            choices.append({"name": f"{title}  [{status}]  {reference}", "value": tid})
    if len(choices) != len(tasks):
        ui_print("⚠ 已略过标识无效的任务记录。", file=sys.stdout)
    return choices, labels


def _task_state(task, root):
    state = read_task_status(root / task["task_id"]).strip().upper()
    if state == "UNKNOWN":
        state = str(task.get("status") or "").strip().upper()
    return state or "UNKNOWN"


def _wizard_data_list(inq) -> None:
    """Browse tasks and return to the same list after viewing a task."""
    from app.db.video_task_dao import list_tasks as _list

    current = None
    try:
        while True:
            tasks = _list()
            _show_header("任务列表")
            if not tasks:
                ui_print(f"{_DIM}暂无任务记录（尚未生成过笔记/素材）{_RESET}", file=sys.stdout)
                _press_any_key()
                return
            choices, labels = _task_choices(tasks)
            choices.extend([
                menu_action("刷新", "refresh", hint="重新读取任务列表和处理进度。"),
                menu_action("返回", "back"),
            ])
            ui_print(f"{_DIM}共 {len(labels)} 个任务 · 回车查看笔记、原始来源和素材{_RESET}", file=sys.stdout)
            pick = _task_select(inq, "选择任务", choices, default=current)
            current = pick
            if pick == "back":
                return
            if pick == "refresh":
                continue
            task = next((task for task in tasks if task.get("task_id") == pick), None)
            if task:
                try:
                    _wizard_task_detail(inq, task)
                except ValueError as exc:
                    ui_print(f"{_YELLOW}{exc}{_RESET}", file=sys.stdout)
                    _press_any_key()
    except KeyboardInterrupt:
        return


def _task_select(inq, message: str, choices: list[dict], default=None):
    """Task navigation also works in setup's plain-text fallback."""
    if inq is not None:
        return inq.select(message=message, choices=choices, default=default, keybindings=_KB).execute()
    for index, choice in enumerate(choices, 1):
        ui_print(f"  {index}) {choice['name']}", file=sys.stdout)
    while True:
        value = _ask(f"{message}（序号，0/q 返回）", default="0")
        if value.lower() in ("0", "q"):
            return "back"
        if value.isdigit() and 1 <= int(value) <= len(choices):
            return choices[int(value) - 1]["value"]
        ui_print("请输入列表中的序号。", file=sys.stdout)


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
            ui_print("\n".join(pages[index]), file=sys.stdout)
            choices = []
            if index + 1 < len(pages):
                choices.append(menu_action("下一页", "next"))
            if index:
                choices.append(menu_action("上一页", "prev"))
            choices.append(menu_action("返回", "back"))
            pick = _task_select(inq, "翻页", choices)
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

    current = None
    try:
        while True:
            detail = read_task_details(task, get_note_dir())
            _show_header("任务详情")
            ui_print(f"{_CYAN}{detail['title']}{_RESET}", file=sys.stdout)
            ui_print(f"  任务 ID：{detail['task_id']}", file=sys.stdout)
            ui_print(f"  任务类型：{KIND_LABELS.get(detail['kind'], '旧任务（类型未记录）')}", file=sys.stdout)
            state = detail["status"]
            suffix = "（索引记录，磁盘状态不可用）" if detail["status_from_index"] else ""
            ui_print(f"  状态：{status_label(state)} [{state}]{suffix}", file=sys.stdout)
            if detail["message"]:
                ui_print(f"  处理信息：{detail['message']}", file=sys.stdout)
            ui_print(f"  创建时间：{detail['created_at'].replace('T', ' ') or '未记录'}", file=sys.stdout)
            ui_print(f"  来源平台：{detail['platform'] or '未记录'}", file=sys.stdout)
            ui_print(f"  原始来源：{detail['source'] or '旧任务未记录来源；可查看原始音视频文件'}", file=sys.stdout)
            if detail["source_hint"]:
                ui_print(f"  {detail['source_hint']}", file=sys.stdout)
            if detail["video_id"]:
                ui_print(f"  视频 ID：{detail['video_id']}", file=sys.stdout)
            if isinstance(detail["duration"], (int, float)) and detail["duration"] >= 0:
                ui_print(f"  原始时长：{detail['duration']:g} 秒", file=sys.stdout)
            ui_print(f"  任务目录：{detail['task_dir']}", file=sys.stdout)
            ui_print(f"\n{_YELLOW}生成结果{_RESET}", file=sys.stdout)
            if detail["markdown"]:
                for path in detail["note_paths"]:
                    ui_print(f"  笔记文件：{path}", file=sys.stdout)
                if not detail["note_paths"]:
                    ui_print("  笔记文件已缺失，仍可预览结果中保存的内容。", file=sys.stdout)
                snippet = "\n".join(line[:110] for line in detail["markdown"].splitlines()[:6])
                ui_print(f"{_DIM}{snippet}{_RESET}", file=sys.stdout)
            elif detail["kind"] == "material":
                ui_print("  此任务准备转写与素材，供 Agent 撰写笔记；任务本身不生成最终笔记。", file=sys.stdout)
            elif state in ("FAILED", "CANCELLED"):
                ui_print("  未生成可用笔记；下方可查看已保留的转写与素材。", file=sys.stdout)
            elif state in ("PENDING", "PARSING", "DOWNLOADING", "TRANSCRIBING", "SUMMARIZING", "FORMATTING", "SAVING"):
                ui_print("  暂无可用笔记，处理期间可刷新查看新产物。", file=sys.stdout)
            else:
                ui_print("  暂无笔记文件或内容，可能已清理；可查看其余产物。", file=sys.stdout)
            transcript = detail["transcript"]
            if detail["has_transcript"]:
                ui_print(f"  转写：{len(transcript.get('segments') or [])} 个片段"
                      f" · 语言 {transcript.get('language') or '未记录'}"
                      + (" · 内容已截断" if transcript.get("truncated") else ""), file=sys.stdout)
            else:
                ui_print("  转写：尚未生成或已清理", file=sys.stdout)
            ui_print(f"  素材与产物：{len(detail['files'])} 个文件（含音视频、帧图、字幕等）", file=sys.stdout)
            for warning in detail["warnings"]:
                ui_print(f"{_YELLOW}⚠ {warning}{_RESET}", file=sys.stdout)
            choices = []
            if detail["markdown"]:
                choices.append({"name": "阅读笔记", "value": "note"})
            if detail["has_transcript"]:
                choices.append({"name": "转写时间轴", "value": "transcript"})
            if detail["comments"]:
                choices.append({"name": "评论与弹幕", "value": "comments"})
            choices.extend([
                {"name": "文件清单", "value": "files"},
                menu_action("刷新", "refresh", hint="重新读取当前任务的进度和文件。"),
                menu_action("返回", "back"),
            ])
            pick = _task_select(inq, "查看内容", choices, default=current)
            current = pick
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
    from app.utils.task_manifest import get_note_dir

    return sorted(
        path.parent.name for path in get_note_dir().glob("*/status.json")
        if read_task_status(path.parent).strip().upper() not in _TERMINAL_STATUSES
    )


def _wizard_data_cleanup_one(inq) -> None:
    """选一个任务 → 确认清理（默认保留最终笔记）。"""
    from app.db.video_task_dao import list_tasks as _list
    from app.utils.task_manifest import (
        cleanup_task_files,
        get_note_dir,
        list_task_files,
    )
    from videonote_mcp.task_details import status_label

    tasks = _list()
    _show_header("清理任务")
    if not tasks:
        ui_print(f"{_DIM}暂无任务记录{_RESET}", file=sys.stdout)
        _press_any_key()
        return
    choices, labels = _task_choices(tasks)
    choices.append(menu_action("取消", "back"))
    tid = inq.select(message="选择要清理的任务", choices=choices, keybindings=_KB).execute()
    if tid == "back" or tid not in labels:
        return

    title, reference = labels[tid]
    _show_header("清理任务")
    ui_print(reference, file=sys.stdout)
    files = list_task_files(tid)
    ui_print(f"{_DIM}文件和目录共 {len(files.get('existing', []))} 项{_RESET}", file=sys.stdout)

    def confirm(message, yes, no="取消"):
        # Keep the same safe default in the dashboard and the yes/no text prompt.
        if active_dashboard():
            buttons = [menu_action(yes, True, warning=True), menu_action(no, False)]
            return inq.confirm(message=message, default=False, choices=buttons).execute()
        if no != "取消":
            message += f"选「否」{no}。"
        return inq.confirm(message=message, default=False, keybindings=_KB).execute()

    # 运行中任务守卫（#122 A6，与 MCP cleanup 单任务模式的拒绝行为对齐）：
    # 直接清理会删掉下载器/转写器正在写的目录。CLI 看不到 MCP 内存状态，
    # 以磁盘 status.json 为准；非终态要求用户显式确认（可能被 MCP 进程占用）。
    selected = next(task for task in tasks if task.get("task_id") == tid)
    state = _task_state(selected, get_note_dir())
    if state not in _TERMINAL_STATUSES:
        if not confirm(f"「{title}」{status_label(state)}，可能仍在运行。继续清理？", "继续清理"):
            ui_print(f"{_YELLOW}已取消清理，任务可能仍在运行。{_RESET}", file=sys.stdout)
            _press_any_key()
            return
    include_note = confirm(f"同时删除「{title}」的笔记和任务记录？", "删除整条任务", "仅清理素材")
    scope = "删除任务目录、笔记和记录" if include_note else "仅清理临时素材，保留笔记和记录"
    if not confirm(f"确认清理「{title}」？{scope}。", "确认删除" if include_note else "确认清理"):
        ui_print(f"{_YELLOW}已取消清理{_RESET}", file=sys.stdout)
        return
    r = cleanup_task_files(tid, include_note=include_note)
    if r.get("errors") or r.get("manifest_error") or r.get("index_error"):
        ui_print(f"{_YELLOW}⚠「{title}」未完全清理，请检查任务文件和记录。{_RESET}", file=sys.stdout)
    else:
        kept = "已保留笔记和记录" if r.get("note_kept") else "已保留任务记录"
        if include_note:
            kept = "已删除任务记录"
        ui_print(f"{_GREEN}✓ 已清理「{title}」 · 删除 {len(r.get('deleted', []))} 项，{kept}。{_RESET}", file=sys.stdout)
    for p in r.get("notes_kept_outside", []):
        ui_print(
            f"{_YELLOW}⚠ 数据目录外的便携笔记未删除（沙箱红线）：{p}{_RESET}",
            file=sys.stdout,
        )
    _press_any_key()


def _wizard_data_cleanup_all(inq) -> None:
    """全局清理（恢复出厂）。"""
    from app.utils.task_manifest import cleanup_all_files

    _show_header("全局清理")
    ui_print(
        f"{_YELLOW}⚠ 将清空 note_results/（所有任务产物）、static/screenshots/、note_cache/。"
        f"logs/ 保留（运行日志不属任务产物）。{_RESET}",
        file=sys.stdout,
    )
    # 运行中任务守卫（#122 A6，与 MCP cleanup 全局模式的拒绝行为对齐）：全局清空会把
    # 运行中任务的目录一并删掉。CLI 看不到 MCP 内存状态，以磁盘 status.json 为准。
    running = _list_running_tasks()
    if running:
        from app.db.video_task_dao import list_tasks as _list
        from app.utils.task_manifest import get_note_dir
        from videonote_mcp.task_details import task_display_title

        indexed = {task.get("task_id"): task for task in _list()}
        references = _task_references(running)
        root = get_note_dir()
        names = []
        for tid in running[:8]:
            try:
                name = task_display_title(indexed.get(tid, {"task_id": tid}), root)
            except ValueError:
                name = "未命名任务"
            names.append(f"{name}（{references[tid]}）")
        shown = "、".join(names)
        if len(running) > 8:
            shown += f" 等 {len(running)} 个"
        ui_print(
            f"{_YELLOW}⚠ {len(running)} 个任务状态未终态（可能仍在运行）：{shown}{_RESET}",
            file=sys.stdout,
        )
        if not inq.confirm(
            message="有任务可能仍在运行——仍要全局清理？",
            default=False,
            keybindings=_KB,
        ).execute():
            ui_print(f"{_YELLOW}已取消全局清理（任务仍在运行）{_RESET}", file=sys.stdout)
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
        ui_print(
            f"{_YELLOW}⚠ 检测到 {len(incomplete)} 个未完成的模型下载文件（.incomplete）——"
            "可能有模型正在下载中，删除 models/ 会打断下载。{_RESET}",
            file=sys.stdout,
        )
        if not inq.confirm(
            message="仍有模型下载未完成——仍要连 models/ 一起清？",
            default=False,
            keybindings=_KB,
        ).execute():
            ui_print(f"{_YELLOW}已取消全局清理（模型下载未完成）{_RESET}", file=sys.stdout)
            _press_any_key()
            return
    if not inq.confirm(message="确认全局清理？此操作不可撤销", default=False, keybindings=_KB).execute():
        ui_print(f"{_YELLOW}已取消全局清理{_RESET}", file=sys.stdout)
        return
    cleanup_all_files(include_config=include_config, include_models=include_models)
    ui_print(f"{_GREEN}✓ 全局清理完成{_RESET}", file=sys.stdout)
    _press_any_key()


def _press_any_key() -> None:
    try:
        view = active_dashboard()
        if view:
            view.select(message="操作结果", choices=[menu_action("返回", "back")]).execute()
            return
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
    p_fb.add_argument("browser", choices=_BROWSERS, help="从哪个浏览器读登录态")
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
            if browser in _BROWSERS and platform in _BROWSER_COOKIE_PLATFORMS:
                suffix = f" + 手动 cookie（{len(cookie)} 字符）" if cookie else ""
                print(f"{platform}: 浏览器（{browser}）{suffix}", file=sys.stdout)
            elif cookie:
                print(f"{platform}: 已配置（{len(cookie)} 字符，不显示明文）", file=sys.stdout)
            elif browser:
                print(f"{platform}: 旧浏览器设置未生效，请在「平台登录」中重新配置", file=sys.stdout)
    elif opts.cmd == "set":
        mgr.set(opts.platform, opts.cookie)
        print(f"✅ 已保存 {opts.platform} 的 Cookie", file=sys.stdout)
    elif opts.cmd == "from-browser":
        mgr.set_browser(opts.platform, opts.browser)
        print(f"✅ {opts.platform} 将直接读取 {opts.browser} 的登录态", file=sys.stdout)
        print(f"  可用 videonote login youtube --browser {opts.browser} 测试访问。", file=sys.stdout)
    elif opts.cmd == "clear":
        mgr.delete(opts.platform)
        print(f"✅ 已清除 {opts.platform} 的 Cookie 配置", file=sys.stdout)


def _verify_youtube_login(browser=None, cookie=None) -> str:
    """用 yt-dlp 实测 YouTube 公开视频访问，不推断用户身份或私人视频权限。

    走与下载器相同的代理/浏览器 headers 路径；网络问题（如代理未配）会误报，
    错误信息里说明可能性，由调用方提示用户区分。
    """
    import logging

    import yt_dlp

    from app.downloaders.youtube_downloader import (
        _apply_browser_headers,
        _apply_js_challenge,
        _apply_proxy,
        cookie_string_to_netscape,
    )

    opts: dict = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 25}
    # yt-dlp can still print unfiltered errors in quiet mode.
    opts["logger"] = logging.Logger("videonote.youtube.login")
    opts["logger"].addHandler(logging.NullHandler())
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
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
        if not info:
            return "未能取得视频信息"
        return ""
    except Exception as e:  # noqa: BLE001
        reason = str(e)
        if cookie:
            for pair in cookie.split(";"):
                if value := pair.partition("=")[2].strip():
                    reason = reason.replace(value, "<redacted>")
        return f"{type(e).__name__}: {sanitize_error_text(reason)[:200]}"
    finally:
        if cookiefile:
            try:
                import os as _os

                _os.unlink(cookiefile)
            except OSError:
                pass


def _test_youtube_source(*, browser=None, cookie=None, exit_on_fail=True):
    """Test public metadata access before switching the source. Keep failures on screen."""
    from app.services.cookie_manager import CookieConfigManager

    verified = False
    source = browser.capitalize() if browser else "手动 Cookie"

    def check():
        nonlocal verified
        if not browser and (not cookie or not any(
            part.partition("=")[0].strip() and part.partition("=")[2].strip()
            for part in cookie.split(";")
        )):
            return CheckResult("✗ 验证失败", "请输入完整的 Cookie。原设置已保留。")
        err = _verify_youtube_login(browser=browser, cookie=cookie)
        if err:
            reason = sanitize_error_text(err)
            if cookie:
                reason = reason.replace(cookie, "<redacted>")
            return CheckResult("✗ 验证失败", f"原设置已保留。{reason}")
        mgr = CookieConfigManager()
        if browser:
            mgr.set_browser("youtube", browser)
        else:
            mgr.set("youtube", cookie, replace_browser=True)
        verified = True
        return CheckResult("✓ 访问测试通过", f"已保存 {source} 设置，可读取公开视频信息。")

    result = run_check(
        "访问测试", "正在读取 YouTube 公开视频信息…", check,
        detail=f"使用 {source}，通过后再保存。"
    )
    if result:
        ui_print(result, file=sys.stdout)
    if not verified and exit_on_fail:
        sys.exit(1)


def _login_youtube(args, exit_on_fail: bool = True) -> None:
    """`videonote login youtube`：配置并验证 YouTube 登录态。

    `--browser <safari|chrome|edge|firefox>`：直接读浏览器登录态（yt-dlp
    cookiesfrombrowser）并**实测验证**；不带则引导手动粘贴完整 Cookie 字符串。
    """
    parser = argparse.ArgumentParser(prog="videonote login youtube")
    parser.add_argument("--browser", choices=_BROWSERS, help="从哪个浏览器读登录态（推荐）")
    opts = parser.parse_args(args)

    if opts.browser:
        _test_youtube_source(browser=opts.browser, exit_on_fail=exit_on_fail)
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
    if not cookie or not cookie.strip():
        print("已取消", file=sys.stdout)
        return
    _test_youtube_source(cookie=cookie.strip(), exit_on_fail=exit_on_fail)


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


def _scan_login(platform):
    """Keep QR creation, polling and browser cleanup on one worker thread."""
    from threading import Event

    view = active_dashboard()
    if not view:
        return _login_cli([platform], exit_on_fail=False)
    cancel = Event()
    try:
        run_with_status(f"正在获取{_cookie_platform_name(platform)}登录二维码…",
                        lambda: _login_cli([platform], exit_on_fail=False), cancel_event=cancel)
    except KeyboardInterrupt:
        view.add("已取消扫码登录。")
    except Exception as exc:
        view.add(f"⚠ 扫码登录失败，{sanitize_error_text(exc)}")
    if cancel.is_set():
        view.add("已取消扫码登录。")
    elif not view.feedback:
        view.add("⚠ 本次登录未完成，请重新扫码或手动输入登录信息。")


def _login_message(text, *, file):
    """Keep login results on the platform page without echoing private response data."""
    view = active_dashboard()
    if not view:
        print(text, file=file)
        return
    text = sanitize_error_text(text)
    if "二维码已过期" in text:
        text = "⚠ 二维码已过期，请重新扫码。"
    elif file is sys.stderr or "超时" in text or "已关闭" in text:
        text = "⚠ " + text
    elif text.startswith("扫不了"):
        return
    view.add(text)


def _qr_wait(seconds=0):
    """Interrupt polling on Esc and check again before using a successful response."""
    import time

    view = active_dashboard()
    if view and view.activity and view.activity.cancel_event is not None:
        if view.activity.cancel_event.wait(seconds):
            raise KeyboardInterrupt
    elif seconds:
        time.sleep(seconds)


def _begin_login_save():
    view = active_dashboard()
    if view and view.activity:
        cancel = view.activity.cancel_event
        view.activity.cancel_event = None
        if cancel and cancel.is_set():
            raise KeyboardInterrupt
        view.activity.qr = ()
        view.activity.detail = "正在保存并验证登录态…"


def _login_pause():
    if not active_dashboard():
        _press_any_key()


def _print_ascii_qr(data: str) -> None:
    import qrcode

    view = active_dashboard()
    qr = (qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
          if view else qrcode.QRCode(border=1))
    qr.add_data(data)
    qr.make(fit=True)
    if view and view.activity:
        view.activity.show_qr(qr.get_matrix())
        return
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
    _show_header("平台登录 · 小宇宙")
    ui_print("官方文稿接口需要登录态。请在电脑浏览器登录 https://www.xiaoyuzhoufm.com 后：", file=sys.stdout)
    ui_print("1. 按 F12 → Network → 刷新 → 点任意 api.xiaoyuzhoufm.com 请求", file=sys.stdout)
    ui_print("2. Request Headers 复制 x-jike-access-token（约 2 小时过期）", file=sys.stdout)
    ui_print("3. 强烈建议同时复制 x-jike-refresh-token（长效，过期后自动续期）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        ui_print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    view = active_dashboard()
    if view:
        access, refresh = view.form("登录凭证", [
            ("Access Token", "", True), ("Refresh Token", "", True),
        ])
    else:
        access = inq.secret(message="x-jike-access-token（留空取消）", keybindings=_KB).execute()
    if not access:
        ui_print("已取消", file=sys.stdout)
        return
    if not view:
        refresh = inq.secret(message="x-jike-refresh-token（可选，推荐）", keybindings=_KB).execute() or ""
    if not refresh.strip():
        ui_print(f"{_YELLOW}⚠ 未提供 refresh token：access token 约 2 小时后失效，需重新登录{_RESET}", file=sys.stdout)
    err = run_with_status("正在保存并验证小宇宙登录态…",
                          lambda: _persist_xiaoyuzhou_tokens(access.strip(), refresh.strip()))
    if not err:
        ui_print(f"{_GREEN}✓ 小宇宙登录态有效{_RESET}", file=sys.stdout)
        return
    ui_print(f"{_YELLOW}⚠ 验证失败: {err}（配置已保存，生成笔记时若仍失败可重试）{_RESET}", file=sys.stdout)


def _close_login_session(session):
    close = getattr(session, "close", None)
    if callable(close):
        close()


def _login_xiaoyuzhou_qr(exit_on_fail: bool = True) -> None:
    """官网统一登录扫码：create → 终端 ASCII 二维码 → 轮询 login。"""

    try:
        import qrcode  # noqa: F401
    except ImportError:
        _login_message("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    from app.utils.url_safety import PublicOnlySession

    session = PublicOnlySession()
    try:
        _scan_xiaoyuzhou(session, exit_on_fail)
    finally:
        _close_login_session(session)


def _scan_xiaoyuzhou(session, exit_on_fail):
    from app.utils.url_safety import host_matches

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
            _login_message(f"生成二维码失败: {payload.get('toast') or payload.get('message') or created.status_code}", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        if not host_matches(qr_url, "xiaoyuzhoufm.com", "xiaoyuzhou.fm"):
            _login_message("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
    except Exception as e:
        _login_message(f"生成二维码失败（网络？）: {e}", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _show_header("小宇宙扫码登录")
    _login_message(f"{_YELLOW}请用小宇宙 App「扫一扫」扫描下方二维码（约 3 分钟内有效）{_RESET}", file=sys.stdout)
    _login_message("扫不了可改用 `videonote login xiaoyuzhou --token` 粘贴 token", file=sys.stdout)
    _print_ascii_qr(qr_url)

    last_status = None
    try:
        for _ in range(_XIAOYUZHOU_QR_MAX_POLLS):
            _qr_wait(_XIAOYUZHOU_QR_POLL_SEC)
            try:
                poll = session.post(
                    f"{_XIAOYUZHOU_WEB_API}/v1/auth/qrcode/login",
                    json={"id": qr_id},
                    timeout=10,
                )
            except Exception as e:
                _login_message(f"轮询失败（网络？）: {e}", file=sys.stderr)
                continue
            try:
                data = poll.json() if poll.content else {}
            except Exception:
                data = {}
            if poll.status_code == 401 and data.get("code") == 21:
                _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaoyuzhou`{_RESET}", file=sys.stdout)
                return
            status = data.get("status")
            if status in ("CONFIRMED", "USED"):
                access, refresh = _tokens_from_xiaoyuzhou_response(poll, session)
                if not access:
                    _login_message("登录成功但未取到 token，请改用 `videonote login xiaoyuzhou --token`", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                _begin_login_save()
                err = _persist_xiaoyuzhou_tokens(access, refresh)
                _login_message(f"{_GREEN}✓ 已保存小宇宙登录态 —— 官方文稿可直接用了{_RESET}", file=sys.stdout)
                if err:
                    _login_message(f"{_YELLOW}⚠ 验证失败: {err}（配置已保存，生成笔记时若仍失败可重试）{_RESET}", file=sys.stdout)
                _login_pause()
                return
            if status == "SCANNED" and last_status != "SCANNED":
                _login_message("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = "SCANNED"
        _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaoyuzhou`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        _login_message("已取消扫码登录。", file=sys.stdout)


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
    ui_print("请在电脑浏览器登录 https://www.xiaohongshu.com 后：", file=sys.stdout)
    ui_print("1. 按 F12 → Network → 刷新 → 点任意 www.xiaohongshu.com 请求", file=sys.stdout)
    ui_print("2. Request Headers 里复制完整 Cookie 行（需含 web_session）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        ui_print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    inq = active_dashboard() or inq
    cookie = inq.secret(message="小红书 Cookie", keybindings=_KB).execute()
    if not cookie or not cookie.strip():
        ui_print("已取消", file=sys.stdout)
        return
    from app.downloaders.xiaohongshu_auth import (
        parse_cookie_string,
        verify_xiaohongshu_login,
    )
    from app.services.cookie_manager import CookieConfigManager

    if not parse_cookie_string(cookie).get("web_session"):
        ui_print("⚠ 未发现 web_session，请复制完整 Cookie 行后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    CookieConfigManager().set("xiaohongshu", cookie.strip())
    err = run_with_status("正在验证小红书登录态…", verify_xiaohongshu_login)
    if not err:
        ui_print(f"{_GREEN}✓ 小红书登录态有效{_RESET}", file=sys.stdout)
        return
    ui_print(f"{_YELLOW}⚠ {err}（配置已保存，下载时若仍失败可重试扫码）{_RESET}", file=sys.stdout)


def _open_xiaohongshu_qr_session():
    """官网 Chrome 扫码会话。测试可 patch 此工厂。"""
    from app.downloaders.xiaohongshu_browser import XiaohongshuBrowserQr

    return XiaohongshuBrowserQr()


def _login_xiaohongshu_qr(exit_on_fail: bool = True) -> None:

    try:
        import qrcode  # noqa: F401
    except ImportError:
        _login_message("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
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
        try:
            created = session.create_qr()
        except BrowserQrUnavailable as e:
            _login_message(f"浏览器扫码不可用: {e}", file=sys.stderr)
            _login_message("改走直连接口（多半已被小红书拒绝）…", file=sys.stderr)
            _close_login_session(session)
            session = XiaohongshuAuth()
            try:
                created = session.create_qr()
            except Exception as e:
                _login_message(f"生成二维码失败: {e}", file=sys.stderr)
                _login_message("请安装 Google Chrome 后重试，或 `videonote login xiaohongshu --cookie`", file=sys.stderr)
                if exit_on_fail:
                    sys.exit(1)
                return
        except Exception as e:
            _login_message(f"生成二维码失败: {e}", file=sys.stderr)
            _login_message("请安装 Google Chrome 后重试，或 `videonote login xiaohongshu --cookie`", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        qr_url = created.get("url") or ""
        qr_id = created.get("qr_id") or ""
        code = created.get("code") or ""
        if not qr_url:
            _login_message("生成二维码失败：接口未返回 url", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        if not is_xiaohongshu_qr_url(qr_url):
            _login_message("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return

        _show_header("小红书扫码登录")
        _login_message(f"{_YELLOW}请用小红书 App「扫一扫」扫描下方二维码（约 3 分钟内有效）{_RESET}", file=sys.stdout)
        _login_message("扫不了可改用 `videonote login xiaohongshu --cookie` 粘贴 Cookie", file=sys.stdout)
        _print_ascii_qr(qr_url)

        pumps = bool(getattr(session, "pumps_events", False))
        last_status = None
        for _ in range(90):
            _qr_wait(0 if pumps else 2)
            try:
                poll = session.poll_qr(qr_id, code)
            except Exception as e:
                _login_message(f"轮询失败（网络？）: {e}", file=sys.stderr)
                continue
            st = poll.get("code_status")
            if st == QR_SUCCESS:
                _begin_login_save()
                err = session.persist()
                if err and err.startswith(("未配置", "登录成功但未取到")):
                    _login_message("登录成功但未取到 web_session，请改用 `videonote login xiaohongshu --cookie`", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if err and err.startswith("请求失败"):
                    _login_message(f"{_YELLOW}⚠ {err}（cookie 已保存）{_RESET}", file=sys.stdout)
                elif err and "无效" in err:
                    _login_message(f"{_YELLOW}⚠ {err}{_RESET}", file=sys.stdout)
                else:
                    _login_message(f"{_GREEN}✓ 已保存小红书登录态 —— 下载视频笔记可用了{_RESET}", file=sys.stdout)
                _login_pause()
                return
            if st == QR_SCANNED and last_status != QR_SCANNED:
                _login_message("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = QR_SCANNED
            elif st == QR_EXPIRED:
                _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaohongshu`{_RESET}", file=sys.stdout)
                _login_pause()
                return
        _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login xiaohongshu`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        _login_message("已取消扫码登录。", file=sys.stdout)
    finally:
        _close_login_session(session)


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
    ui_print("请在电脑浏览器登录 https://www.douyin.com 后：", file=sys.stdout)
    ui_print("1. 按 F12 → Network → 刷新 → 点任意 www.douyin.com 请求", file=sys.stdout)
    ui_print("2. Request Headers 里复制完整 Cookie 行（需含 sessionid）", file=sys.stdout)
    try:
        from InquirerPy import inquirer as inq
    except ImportError:
        ui_print("需要 InquirerPy：`uv sync` 后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    inq = active_dashboard() or inq
    cookie = inq.secret(message="抖音 Cookie", keybindings=_KB).execute()
    if not cookie or not cookie.strip():
        ui_print("已取消", file=sys.stdout)
        return
    from app.downloaders.douyin_auth import (
        has_sessionid,
        parse_cookie_string,
        verify_douyin_login,
    )
    from app.services.cookie_manager import CookieConfigManager

    if not has_sessionid(parse_cookie_string(cookie)):
        ui_print("⚠ 未发现 sessionid，请复制完整 Cookie 行后重试", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return
    CookieConfigManager().set("douyin", cookie.strip())
    err = run_with_status("正在验证抖音登录态…", verify_douyin_login)
    if not err:
        ui_print(f"{_GREEN}✓ 抖音登录态有效{_RESET}", file=sys.stdout)
        return
    ui_print(f"{_YELLOW}⚠ {err}（配置已保存，下载时若仍失败可重试扫码）{_RESET}", file=sys.stdout)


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
        _login_message("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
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

    session = None
    try:
        _login_message("正在打开抖音登录窗口；若要求身份验证，请在浏览器内完成。", file=sys.stdout)
        session = _open_douyin_qr_session()
        try:
            try:
                created = session.create_qr()
            except BrowserQrUnavailable as e:
                _login_message(f"浏览器扫码不可用: {sanitize_error_text(e)}", file=sys.stderr)
                _login_message("改走直连接口（多半已被抖音风控）…", file=sys.stderr)
                _close_login_session(session)
                session = None
                session = DouyinAuth()
                created = session.create_qr()
        except Exception as e:
            _login_message(f"生成二维码失败: {sanitize_error_text(e)}", file=sys.stderr)
            _login_message("请安装 Google Chrome 后重试，或 `videonote login douyin --cookie`", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        qr_url = created.get("url") or ""
        token = created.get("token") or ""
        if not qr_url or not token:
            _login_message("生成二维码失败：接口未返回 url/token", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        if not is_douyin_qr_url(qr_url):
            _login_message("生成二维码失败：返回的二维码地址不是官方域名", file=sys.stderr)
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
        _login_message(f"{_YELLOW}请用抖音 App「扫一扫」扫描下方二维码（约 {math.ceil(expires_in)} 秒内有效）{_RESET}", file=sys.stdout)
        _login_message("扫不了可改用 `videonote login douyin --cookie` 粘贴 Cookie", file=sys.stdout)
        _print_ascii_qr(qr_url)

        pumps = bool(getattr(session, "pumps_events", False))
        last_status = None
        while time.monotonic() < deadline:
            _qr_wait()
            if not pumps:
                _qr_wait(min(2, max(0, deadline - time.monotonic())))
                if time.monotonic() >= deadline:
                    break
            try:
                poll = session.poll_qr(token)
            except BrowserQrClosed:
                _login_message("登录窗口已关闭，本次扫码已取消。", file=sys.stdout)
                return
            except Exception as e:
                _login_message(f"轮询失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
                # 浏览器已关闭等立即失败不能空转到超时。
                _qr_wait(min(2, max(0, deadline - time.monotonic())))
                continue
            _qr_wait()
            st = poll.get("status")
            if st == QR_SUCCESS:
                _login_message("手机已确认，正在等待浏览器完成登录…", file=sys.stdout)
                try:
                    session.finalize(poll.get("redirect_url") or "")
                except Exception as e:
                    _login_message(f"完成登录回调失败: {sanitize_error_text(e)}", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if getattr(session, "verification_required", False) is True:
                    # confirmed 后的票据交换也可能要求身份验证，不可立即 persist/关闭窗口。
                    st = QR_VERIFY
                else:
                    try:
                        _begin_login_save()
                        err = session.persist()
                    except Exception as e:
                        _login_message(f"保存登录态失败: {sanitize_error_text(e)}", file=sys.stderr)
                        if exit_on_fail:
                            sys.exit(1)
                        return
                    if err and err.startswith("登录成功但未取到"):
                        _login_message("登录成功但未取到 sessionid，请改用 `videonote login douyin --cookie`", file=sys.stderr)
                        if exit_on_fail:
                            sys.exit(1)
                        return
                    if err:
                        # HTTP 500 等非预设错误也不能落入「登录成功」分支。
                        _login_message(f"{_GREEN}✓ 已保存抖音登录 Cookie{_RESET}", file=sys.stdout)
                        _login_message(f"{_YELLOW}⚠ {sanitize_error_text(err)}{_RESET}", file=sys.stdout)
                        if err.startswith("未能确认登录态"):
                            _login_message("这不等于浏览器登录失败。可先尝试下载，无需仅因这条提示重新扫码。", file=sys.stdout)
                    else:
                        _login_message(f"{_GREEN}✓ 已保存抖音登录态 —— 下载视频笔记可用了{_RESET}", file=sys.stdout)
                    _login_pause()
                    return
            if st == QR_VERIFY:
                if getattr(session, "interactive_verification", False) is not True:
                    _login_message("抖音要求二次验证，直连接口无法完成。请安装本机 Chrome 后重试，或用 --cookie。", file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                if not verification_started:
                    # 只延长一次；不能每次轮询都把截止时间向后推成无限等待。
                    verification_started = True
                    if active_dashboard() and active_dashboard().activity:
                        active_dashboard().activity.qr = ()
                    deadline = time.monotonic() + 300
                    _login_message(f"{_YELLOW}手机已确认，但抖音要求二次验证。{_RESET}", file=sys.stdout)
                    _login_message("请在已打开的浏览器中完成身份验证（短信或刷脸），不要关闭窗口。", file=sys.stdout)
                    _login_message("验证码只在抖音官方页面输入；完成后会自动保存登录态，最多等待 5 分钟。", file=sys.stdout)
                last_status = QR_VERIFY
                continue
            if st == QR_SCANNED and last_status != QR_SCANNED:
                _login_message("已扫码，请在手机上确认登录；若已确认，请查看电脑登录窗口是否要求身份验证。", file=sys.stdout)
                last_status = QR_SCANNED
            elif st == QR_EXPIRED:
                _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login douyin`{_RESET}", file=sys.stdout)
                _login_pause()
                return
        if verification_started:
            _login_message(f"{_YELLOW}等待二次验证超时，未保存登录态。请重新运行 `videonote login douyin`。{_RESET}", file=sys.stdout)
            if exit_on_fail:
                sys.exit(1)
        else:
            _login_message(f"{_YELLOW}等待扫码超时，请重新运行 `videonote login douyin`{_RESET}", file=sys.stdout)
    except KeyboardInterrupt:
        _login_message("已取消扫码登录。", file=sys.stdout)
    finally:
        _close_login_session(session)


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
        _login_message(f"未知平台: {argv[0]}（支持 bilibili / youtube / xiaoyuzhou / xiaohongshu / douyin）", file=sys.stderr)
        sys.exit(2)

    from app.utils.url_safety import PublicOnlySession, sanitize_error_text

    try:
        import qrcode  # noqa: F401
    except ImportError:
        _login_message("需要 qrcode 库：`uv sync` 后重试", file=sys.stderr)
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
            _login_message(f"生成二维码失败，状态码 {resp.get('code')}", file=sys.stderr)
            if exit_on_fail:
                sys.exit(1)
            return
        qr_url = resp["data"]["url"]
        qrcode_key = resp["data"]["qrcode_key"]
    except Exception as e:
        _login_message(f"生成二维码失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
        if exit_on_fail:
            sys.exit(1)
        return

    _show_header("B 站扫码登录")
    _login_message(f"{_YELLOW}请用 B 站 App「扫一扫」扫描下方二维码（约 1 分钟内有效）{_RESET}", file=sys.stdout)
    _print_ascii_qr(qr_url)

    last_status = None
    try:
        while True:
            _qr_wait(2)
            try:
                with PublicOnlySession() as session:
                    session.headers.update(_UA)
                    poll = session.get(
                        "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                        params={"qrcode_key": qrcode_key},
                        timeout=10,
                    ).json()
            except Exception as e:
                _login_message(f"轮询失败（网络？）: {sanitize_error_text(e)}", file=sys.stderr)
                continue
            data = poll.get("data") or {}
            st = data.get("code", 0)
            if st == 0 and data.get("url"):
                try:
                    sess = _bilibili_sessdata_from_login_url(data["url"], _UA)
                except Exception as e:
                    _login_message(sanitize_error_text(e), file=sys.stderr)
                    if exit_on_fail:
                        sys.exit(1)
                    return
                from app.services.cookie_manager import CookieConfigManager

                _begin_login_save()
                CookieConfigManager().set("bilibili", f"SESSDATA={sess}")
                _login_message(f"{_GREEN}✓ 已保存 B 站 SESSDATA —— AI 字幕可直接用了{_RESET}", file=sys.stdout)
                _login_message("（下次生成 B 站笔记会优先用 AI 字幕、跳过语音识别）", file=sys.stdout)
                _login_pause()
                return
            # B 站状态码：86101=未扫码（安静等待）；86090=已扫码待确认；86038=过期
            if st == 86090 and last_status != 86090:
                _login_message("已扫码，请在手机上确认登录…", file=sys.stdout)
                last_status = 86090
            elif st == 86038:
                _login_message(f"{_YELLOW}二维码已过期，请重新运行 `videonote login bilibili`{_RESET}", file=sys.stdout)
                _login_pause()
                return
    except KeyboardInterrupt:
        _login_message("已取消扫码登录。", file=sys.stdout)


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
            _setup_cli(sys.argv[2:])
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
