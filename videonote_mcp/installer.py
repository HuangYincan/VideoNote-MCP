"""Cross-platform installer with explicit targets and a read-only preview."""
import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from videonote_mcp import __version__
from videonote_mcp.hardware import inspect_hardware
from videonote_mcp.installer_profiles import (
    ASR_FIELDS,
    asr_values,
    device_label,
    pick_profile,
    profile_digest,
    safe_env,
)
from videonote_mcp.mcp_clients import (
    CLIENT_NAMES,
    ConfigError,
    clients,
    inspect,
    register,
)
from videonote_mcp.setup_i18n import tr
from videonote_mcp.terminal_ui import (
    active_dashboard,
    checkbox,
    field,
    header,
    interactive_ui,
    menu_action,
    menu_item,
    message,
    run_with_status,
    select,
    with_cancel,
)

SIZES = ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo")
ENGINES = ("fast-whisper", "mlx-whisper", "funasr", "groq", "bcut", "kuaishou")
RESULT_PREFIX = "VIDEONOTE_INSTALL_RESULT="


@dataclass(frozen=True)
class Runtime:
    command: str
    args: list[str]
    env: dict[str, str]

    @property
    def entry(self) -> dict:
        return {"type": "stdio", "command": self.command, "args": self.args, "env": self.env}


def find_runner(name: str) -> str:
    found = shutil.which(name)
    if found:
        return os.path.abspath(found)  # Keep stable Homebrew symlinks.
    executable = name + ".exe" if sys.platform == "win32" else name
    for directory in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin",
                      Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        candidate = directory / executable
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise ConfigError(tr("未找到 {0}；请先安装 uv 并重新打开终端", name))


def source_root() -> Path | None:
    root = Path(__file__).resolve().parent.parent
    return root if (root / "pyproject.toml").is_file() else None


def directories(root: Path | None) -> tuple[Path, Path]:
    if os.environ.get("VIDEONOTE_DATA_DIR"):
        data = Path(os.environ["VIDEONOTE_DATA_DIR"])
    elif root:
        data = root / "data"
    elif sys.platform == "win32":
        data = Path(os.environ.get("APPDATA") or Path.home()) / "videonote-mcp"
    else:
        data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "videonote-mcp"
    data = data.expanduser().absolute()
    config = Path(os.environ.get("VIDEONOTE_CONFIG_DIR") or data / "config").expanduser().absolute()
    return data, config


def runtime_for(root: Path | None, engine: str, device: str | None, python: str,
                *, data_config=None, settings_env=None, pin_version: bool = True) -> Runtime:
    data, config = data_config or directories(root)
    extra = {"mlx-whisper": "mlx", "funasr": "funasr"}.get(engine)
    if root:
        command = find_runner("uv")
        args = ["--directory", str(root), "run", "--frozen", "--python", python]
        if extra:
            args += ["--extra", extra]
        args += ["videonote"]
    else:
        command = find_runner("uvx")
        package = f"videonote[{extra}]" if extra else "videonote"
        requirement = f"{package}=={__version__}" if pin_version else f"{package}@latest"
        args = ["--python", python, requirement]
    env = {"VIDEONOTE_DATA_DIR": str(data), "VIDEONOTE_CONFIG_DIR": str(config), "PYTHONUTF8": "1"}
    env.update(safe_env(settings_env or {}))
    # GUI clients do not necessarily inherit terminal paths. Carry the paths
    # used for FFmpeg and CUDA probes into their eventual MCP subprocess.
    for key in ("PATH", "CUDA_PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    if device:
        env["VIDEONOTE_TRANSCRIBER_DEVICE"] = device
    if os.environ.get("VIDEONOTE_MODEL_DIR"):
        env["VIDEONOTE_MODEL_DIR"] = str(Path(os.environ["VIDEONOTE_MODEL_DIR"]).expanduser().absolute())
    return Runtime(command, args, env)


def runtime_action(runtime: Runtime, action: str, extra: list[str] | None = None) -> dict:
    command = [runtime.command, *runtime.args, "_install-runtime", action, *(extra or [])]
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE if active_dashboard() else None,
                                stdin=subprocess.DEVNULL if active_dashboard() else None,
                                text=True, encoding="utf-8",
                                errors="replace", env={**os.environ, **runtime.env},
                                timeout=90 if action == "probe" else 3600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(tr("运行环境准备失败（{0}）", type(exc).__name__)) from exc
    if result.returncode:
        if active_dashboard():
            # Never replay uv/stderr: it can contain credentials and signed URLs.
            reason = tr("请检查 uv、网络和 Python 环境") if action == "probe" else tr("请检查模型、磁盘空间和转写设备")
            diagnostic = result.stderr or ""
            if "Transcription profile changed" in diagnostic or "转写配置在选择后发生变化" in diagnostic:
                reason = tr("转写配置发生变化，已保留原文件。请重新运行安装向导")
            raise ConfigError(tr("运行环境 {0} 失败（退出码 {1}）。{2}。", action, result.returncode, reason))
        raise ConfigError(tr("运行环境 {0} 失败（退出码 {1}）；请查看上方诊断", action, result.returncode))
    for line in reversed(result.stdout.splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                data = json.loads(line[len(RESULT_PREFIX):])
            except ValueError as exc:
                raise ConfigError(tr("运行环境返回了无效结果")) from exc
            if isinstance(data, dict):
                return data
    raise ConfigError(tr("运行环境未返回检查结果"))


async def verify_mcp(runtime: Runtime) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(command=runtime.command, args=runtime.args, env=runtime.env)
    with open(os.devnull, "w") if active_dashboard() else nullcontext(sys.stderr) as errlog:
        async with asyncio.timeout(90), stdio_client(parameters, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                result = await session.initialize()
                tools = await session.list_tools()
                if result.serverInfo.version != __version__ or "health_check" not in {t.name for t in tools.tools}:
                    raise ConfigError(tr("MCP 握手返回了不匹配的服务版本或工具列表"))


def confirm(message: str, default: bool = False) -> bool:
    from videonote_mcp.terminal_ui import confirm as prompt_confirm

    try:
        return prompt_confirm(message, default)
    except EOFError:
        return False


def choose_clients(available: list, *, inq=None, title="安装向导") -> list:
    header(title, "1/3  选择 Agent" if title == "安装向导" else tr("Agent 管理"))
    detected = sorted((client for client in available if client.detected), key=lambda client: not client.installed)
    choices = [{"name": client.name + (tr("  仅配置") if not client.installed else ""),
                "value": client.key, "enabled": False} for client in detected]
    undetected = [client for client in available if not client.detected]
    if not choices:
        if not undetected:
            return []
        message(tr("未检测到 Agent，请手动选择已安装的应用。"), "muted")
        keys = ["__manual__"]
    else:
        if undetected:
            manual = menu_action(tr("手动选择"), "__manual__", hint=tr("保留已勾选的 Agent，继续添加未检测到的程序。"))
            choices.append({**manual, "enabled": False})
        message(tr("勾选你平时使用的 Agent，可以多选。"), "muted")
        keys = checkbox(tr("选择 Agent"), choices, inq=inq)
    if "__manual__" in keys:
        keys += checkbox(tr("手动添加 Agent"), [
            {"name": client.name, "value": client.key, "enabled": False} for client in undetected], inq=inq)
    return [client for client in available if client.key in keys]


def _show_asr_profile(existing, installation, env, hardware, config_path=None):
    values = asr_values(existing, installation, env)
    engine, engine_source = values["engine"]
    size, size_source = values["size"]
    message("当前转写配置：", "section")
    field("引擎", engine, f"（{engine_source}）")
    if engine == "groq":
        field("当前模型", env.get('GROQ_TRANSCRIBER_MODEL') or 'whisper-large-v3', "（Groq 云端）")
    elif engine == "funasr":
        field("当前模型", "paraformer-zh / fsmn-vad / ct-punc", "（FunASR）")
    if engine not in ("fast-whisper", "mlx-whisper"):
        field("Whisper 备用尺寸", size, f"（{size_source}；当前引擎不使用）")
    else:
        field("模型尺寸", size, f"（{size_source}）")
    if engine == "mlx-whisper":
        device_text = device_label(engine, values["device"])
    elif engine in ("groq", "bcut", "kuaishou"):
        device_text = device_label(engine, values["device"])
    elif values["device"]:
        device_text = device_label(engine, values["device"]) + "（已有设置，实际可用性后续检查）"
    else:
        device_text = "未明确设置；本次安装按检测使用 " + ("CUDA" if hardware.cuda_available else "CPU")
    field("设备设置", device_text)
    for key, label in (("enable_preprocess", "音频预处理"), ("diarization", "说话人分离")):
        enabled, source = values[key]
        field(label, '开' if enabled else '关', f"（{source}）", role="success" if enabled else "muted")
    speakers = existing.get("diarization_speakers")
    try:
        count = int(speakers) if speakers else None
        speaker_label = str(count) if count and count > 0 else "自动检测"
    except (TypeError, ValueError):
        speaker_label = "无效（请在 setup 中核对）"
    field("说话人数", speaker_label, "（分离关闭时不使用）" if not values["diarization"][0] else "")
    if config_path:
        path = config_path / "transcriber.json"
        field("配置文件", path, "" if path.is_file() else "（尚未保存，使用上方其它来源）")
    if env.get("VIDEONOTE_MODEL_DIR"):
        field("模型目录", env['VIDEONOTE_MODEL_DIR'])
    message("")


def choose_asr(options, hardware, existing: dict, installation: dict, interactive: bool,
               *, profile=None) -> tuple[str, str, str | None, bool]:
    env = profile.environment if profile else safe_env(dict(os.environ))
    values = asr_values(existing, installation, env)
    current = existing.get("transcriber_type") or env.get("TRANSCRIBER_TYPE") or installation.get("engine")
    has_existing = bool(current or any(key in existing for key in ASR_FIELDS)
                        or any(key in env for key in ("WHISPER_MODEL_SIZE", "VIDEONOTE_TRANSCRIBER_DEVICE",
                                                      "VIDEONOTE_ENABLE_PREPROCESS", "VIDEONOTE_DIARIZATION")))
    choice = options.asr
    if choice is None:
        choice = "keep" if has_existing else "auto"
        if interactive:
            labels = {"cpu": "CPU", "cuda": "NVIDIA GPU", "mlx": "Apple GPU"}
            choices = []
            if has_existing:
                choices.append(menu_item("保留现有", "keep"))
            choices.append(menu_item("自动推荐", "auto", labels[hardware.recommended],
                                     hint="按这台电脑的硬件选择转写引擎。"))
            for key, supported in (("cpu", True), ("cuda", hardware.nvidia_present), ("mlx", hardware.mlx_supported)):
                if supported and key != hardware.recommended:
                    choices.append(menu_item(labels[key], key))
            choices.append(menu_action("稍后设置", "skip", hint="先用现成字幕，需要听写时再设置。"))
            if has_existing:
                choices.append(menu_action("查看详情", "details", hint="查看当前引擎、模型、设备和配置来源。"))
            while True:
                header("安装向导", "2/3  语音转写")
                if has_existing:
                    summary = values["engine"][0]
                    if summary in ("fast-whisper", "mlx-whisper"):
                        summary += " · " + values["size"][0]
                    field("当前", summary)
                else:
                    message("没有字幕时，转写会把语音变成文字。初次使用可选「自动推荐」。", "muted")
                if hardware.nvidia_present and not hardware.cuda_available:
                    message("  CUDA 暂不可用，建议先使用 CPU。", "warning")
                if options.model:
                    field("指定模型", options.model)
                answer = select("选择转写方案", with_cancel(choices, "取消"), choice)
                if answer != "details":
                    choice = answer
                    break
                header("安装向导", "当前配置")
                _show_asr_profile(existing, installation, env, hardware, profile.config if profile else None)
                field("硬件", hardware.detail)
                try:
                    select("查看完成", [menu_action("返回", "back")], "back")
                except KeyboardInterrupt:
                    continue
    elif choice == "keep" and getattr(options, "dry_run", False):
        _show_asr_profile(existing, installation, env, hardware, profile.config if profile else None)
    if choice not in ("auto", "cpu", "cuda", "mlx", "keep", "skip"):
        raise ConfigError(tr("转写方案必须是 auto / cpu / cuda / mlx / keep / skip"))
    if choice == "auto":
        choice = hardware.recommended
    old_device = installation.get("env", {}).get("VIDEONOTE_TRANSCRIBER_DEVICE")
    if choice in ("keep", "skip"):
        engine = current or "fast-whisper"
        device = (env.get("VIDEONOTE_TRANSCRIBER_DEVICE") or old_device
                  or ("cuda" if hardware.cuda_available else "cpu"))
    else:
        engine = "mlx-whisper" if choice == "mlx" else "fast-whisper"
        device = "cpu" if choice == "mlx" else choice
    if engine not in ENGINES:
        raise ConfigError(tr("现有转写引擎无法识别；请先在 setup 中核对设置"))
    if engine == "mlx-whisper" and not hardware.mlx_supported:
        raise ConfigError(tr("mlx-whisper 需要 macOS 14+、Apple Silicon 和原生 ARM Python"))
    size = options.model or values["size"][0]
    if not isinstance(size, str) or not size:
        raise ConfigError(tr("现有模型尺寸无效；请用 --model 指定"))
    if interactive and engine in ("fast-whisper", "mlx-whisper") and not options.model and choice not in ("keep", "skip"):
        header("安装向导", "2/3  转写模型")
        field("引擎", engine)
        message("  small 适合起步。更大的模型需要更多内存和下载空间。", "muted")
        choices = [menu_item(value, value) for value in SIZES]
        if size not in SIZES:
            choices.insert(0, menu_item("现有模型", size, size))
        size = select("选择模型", with_cancel(choices, "取消"), size)
    if device not in (None, "cpu", "cuda"):
        raise ConfigError(tr("现有计算设备无效；请通过 --asr 重新选择"))
    return engine, size, device, choice == "skip"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="videonote install", description="检测本机 Agent 并推荐本地转写方案")
    targets = result.add_mutually_exclusive_group()
    targets.add_argument("--client", choices=tuple(CLIENT_NAMES), action="append", help="指定 Agent，可重复")
    targets.add_argument("--all", action="store_true", help="安装到所有检测到的 Agent，包含仅发现配置的候选项")
    result.add_argument("--yes", action="store_true", help="非交互安装；必须显式指定 --client 或 --all")
    result.add_argument("--dry-run", action="store_true", help="只预览，不写配置、不下载依赖或模型")
    result.add_argument("--replace", action="store_true", help="更新已识别的 VideoNote 注册；保留其他设置")
    result.add_argument("--pin-version", action="store_true",
                        help="将发布包的 MCP 注册固定到当前安装器版本；默认重启 MCP 时获取最新版")
    result.add_argument("--asr", choices=("auto", "cpu", "cuda", "mlx", "keep", "skip"), help="硬件推荐或手动选择，已有配置默认保留")
    result.add_argument("--model", choices=SIZES, help="模型尺寸，默认保留现有值或 small")
    downloads = result.add_mutually_exclusive_group()
    downloads.add_argument("--download", dest="download", action="store_true", help="下载选中的本地模型")
    downloads.add_argument("--no-download", dest="download", action="store_false", help="稍后下载模型")
    result.set_defaults(download=None)
    result.add_argument("--no-verify", action="store_true", help="跳过 ASR 推理与 MCP 握手验证")
    result.add_argument("--python", choices=("3.11", "3.12", "3.13"), default="3.12", help="运行环境 Python 版本，默认 3.12")
    return result


def run(options) -> int:
    interactive = sys.stdin.isatty() and not options.yes and not options.dry_run
    if not interactive and not options.dry_run and not options.yes:
        raise ConfigError("非交互安装需要 --yes，并显式指定 --client 或 --all")
    if options.yes and not options.client and not options.all:
        raise ConfigError("--yes 必须配合 --client 或 --all；不会默认修改全部客户端")
    available = clients(sys.platform, Path.home(), dict(os.environ))
    if options.client:
        selected = [client for client in available if client.key in options.client]
    elif options.all or options.dry_run:
        selected = [client for client in available if client.detected]
    else:
        selected = choose_clients(available)
    view = active_dashboard()
    if not selected:
        message(tr("未选择 Agent，未做更改。"), "muted")
        if view and interactive:
            select("安装向导", [menu_action(tr("退出"), "exit")], "exit")
        return 0 if options.dry_run or interactive else 1
    root = source_root()
    data_dir, config_dir = directories(root)
    profile = pick_profile(root, data_dir, config_dir, selected, dict(os.environ), Path.home(), interactive)
    data_dir, config_dir = profile.data, profile.config
    existing, installation = profile.settings, profile.installation
    if view and interactive:
        header("安装向导", "2/3  语音转写")
    hardware = run_with_status(tr("正在检测计算设备…"), inspect_hardware) if view else inspect_hardware()
    engine, size, device, skip_asr = choose_asr(options, hardware, existing, installation, interactive, profile=profile)
    runtime = runtime_for(root, engine, device, options.python,
                          data_config=(data_dir, config_dir), settings_env=profile.environment)
    registration = runtime_for(root, engine, device, options.python,
                               data_config=(data_dir, config_dir), settings_env=profile.environment,
                               pin_version=options.pin_version)
    update_policy = "source" if root else "pinned" if options.pin_version else "latest"
    if interactive:
        header("安装向导", "3/3  安装计划")
    elif view:
        header(tr("配置向导"), tr("Agent 管理 · 安装与更新"))
    else:
        header(tr("安装预览") if options.dry_run else tr("安装"), f"v{__version__}", clear=False)
        field(tr("硬件"), hardware.detail)
    policy_label = {"source": tr("源码工作区"), "pinned": tr("固定版本 {0}", __version__), "latest": tr("自动更新")}[update_policy]
    asr_summary = engine
    if engine in ("fast-whisper", "mlx-whisper"):
        asr_summary += f" / {size} / {device_label(engine, device)}"
    field(tr("转写"), tr("稍后设置") if skip_asr else asr_summary)
    field(tr("版本"), f"v{__version__} · {policy_label}")
    if not interactive and not view:
        field(tr("MCP 启动命令"), json.dumps([registration.command, *registration.args], ensure_ascii=False))
    field(tr("数据目录"), data_dir)
    if config_dir != data_dir / "config":
        field(tr("配置目录"), config_dir)
    message("")
    pending, skipped = [], []
    for client in selected:
        try:
            state = inspect(client, registration.entry)
            status = {"new": tr("新增注册"), "same": tr("配置相同，跳过"), "update": tr("已有 VideoNote，需更新启动环境"),
                      "conflict": tr("同名其他服务，跳过"), "plugin": tr("已有 VideoNote 插件，跳过")}[state.status]
            field(client.name, status, f" — {client.path}" if not interactive and not view else "",
                  role="error" if state.status in ("plugin", "conflict") else "info")
            if state.status in ("plugin", "conflict"):
                skipped.append(f"{client.name} · {status}")
                continue
            if client.key == "claude-code" and not client.cli:
                raise ConfigError(tr("未找到 claude CLI，请先安装 Claude Code"))
            if state.status == "update" and not options.replace:
                if options.dry_run:
                    message(tr("  更新需要 --replace，或在交互安装中选择更新。"), "warning")
                elif not interactive or not confirm(f"更新 {client.name} 的 VideoNote 启动环境？"):
                    skipped.append(f"{client.name} · 未确认更新，已保留原配置")
                    continue
            pending.append((client, state))
        except ConfigError as exc:
            message(str(exc), "error", file=sys.stderr)
            skipped.append(f"{client.name} · {exc}")
    failed = bool(skipped)
    if options.dry_run:
        message("预览完成：未写配置、未下载依赖或模型。", "success")
        return 0
    if not pending:
        if view and interactive:
            select("没有可接入的 Agent", [menu_action("退出", "exit")], "exit")
        return 1 if failed else 0
    download = options.download
    ask_download = not skip_asr and download is None and interactive and engine in ("fast-whisper", "mlx-whisper")
    if view and interactive:
        if ask_download:
            message(f"如果缺少 {size} 模型，可从 Hugging Face 下载。")
            actions = [menu_action("安装并下载", "download", hint="需要在本机把语音转成文字，选这项。"),
                       menu_action("仅安装", "install", hint="跳过模型下载，以后可在「语音转写」补上。")]
        else:
            actions = [menu_action("开始安装", "install")]
            if download and not skip_asr:
                message("将下载缺少的模型权重。")
        action = select("确认安装计划", [*actions, menu_action("取消", "cancel")], actions[0]["value"])
        if action == "cancel":
            return 0
        if ask_download:
            download = action == "download"
    elif ask_download:
        download = confirm(f"缺少 {size} 权重时从 Hugging Face 下载？", True)
    if interactive:
        header("安装向导", "正在安装")
    environment = run_with_status(tr("准备运行环境…"), lambda: runtime_action(runtime, "probe"))
    if environment.get("version") != __version__:
        raise ConfigError(tr("运行环境版本与安装器不一致；请重新安装同一版本"))
    if engine == "fast-whisper" and device == "cuda" and not environment.get("cuda"):
        raise ConfigError(tr("最终环境无法使用 CUDA；请补齐匹配的运行库，或重新运行 --asr cpu"))
    if engine == "mlx-whisper" and not environment.get("mlx"):
        raise ConfigError(tr("最终环境不满足 MLX 要求；请重新运行 --asr cpu"))
    model_state = {"model_ready": None, "asr_verified": False}
    if not skip_asr:

        arguments = ["--engine", engine, "--size", size, "--device", device or "cpu",
                     "--expected-profile-hash", profile_digest(existing)]
        if download:
            arguments += ["--download"]
        if options.no_verify:
            arguments += ["--no-verify"]
        label = tr("准备转写配置并下载缺少的 {0} 模型…", size) if download else tr("准备转写配置和模型…")
        model_state = run_with_status(label, lambda: runtime_action(runtime, "prepare", arguments))
    if not options.no_verify:
        try:
            run_with_status(tr("验证 MCP 启动与握手…"), lambda: asyncio.run(verify_mcp(runtime)))
        except Exception as exc:
            raise ConfigError(tr("MCP 启动验证失败（{0}）；尚未注册客户端。日志：{1}", type(exc).__name__, data_dir / 'logs')) from exc
    if view:
        if interactive:
            header("安装向导", "3/3  安装结果")
        else:
            header(tr("配置向导"), tr("Agent 管理 · 安装结果"))
        for reason in skipped:
            message(f"⚠ {reason}", "warning")
    completed = 0
    for client, state in pending:
        try:
            if view:
                saved = run_with_status(tr("正在注册 {0}…", client.name), lambda: register(client, state, registration.entry))
            else:
                saved = register(client, state, registration.entry)
            if saved:
                field(tr("原配置备份"), saved, role="muted")
            from videonote_mcp.mcp_clients import read_config

            _, final_document = read_config(client)
            final_entry = client.servers(final_document)[state.name]
            completed += 1
            message(f"✓ {client.name}  " + (tr("配置已核对") if state.status == "same" else tr("已注册")), "success")
            if not client.is_enabled(final_entry, final_document):
                message(tr("  保留了禁用状态；请在 Agent 中启用此服务后使用。"), "warning")
        except (ConfigError, OSError) as exc:
            message(tr("{0}：{1}", client.name, exc), "error", file=sys.stderr)
            failed = True
    message("")
    result_label = tr("安装完成") if not failed else tr("部分 Agent 未完成") if completed else tr("安装未完成")
    message(f"{result_label}  ·  {completed}/{len(selected)}", "warning" if failed else "success")
    if completed:
        message(tr("重启对应的 Agent，在新会话中调用 health_check。"), "muted")
    if model_state["model_ready"] is False:
        message(tr("本地模型未就绪，可在「设置 → 语音转写」下载。"), "warning")
    elif skip_asr:
        message(tr("已跳过转写，可稍后运行 videonote setup。"), "muted")
    elif model_state["asr_verified"]:
        message(tr("语音转写测试通过。"), "success")
    if not shutil.which("ffmpeg"):
        message(tr("未找到 FFmpeg：视频下载/处理仍需安装它。"), "warning")
    if options.no_verify:
        message(tr("本次跳过了 ASR 与 MCP 运行验证。"), "muted")
    if not failed:
        from app.utils.json_store import write_json_atomic

        profile = {**installation, "version": __version__, "command": registration.command, "args": registration.args,
                   "env": registration.env, "engine": engine, "size": size, "update_policy": update_policy}
        if installation != profile:
            write_json_atomic(config_dir / "installation.json", profile)
    if interactive and view:
        actions = [menu_action("完成", "done")]
        if completed:
            actions.append(menu_action("打开设置", "setup"))
        try:
            open_settings = select(result_label, actions, "done") == "setup"
        except (KeyboardInterrupt, EOFError):
            open_settings = False
    else:
        open_settings = interactive and not failed and confirm("打开设置？")
    if open_settings:
        # Use the verified Python environment (including optional ASR dependencies).
        env = {**os.environ, **runtime.env}
        if view:
            env["VIDEONOTE_SETUP_INHERIT_SCREEN"] = "1"
        result = subprocess.run([runtime.command, *runtime.args, "setup"], env=env,
                                stderr=subprocess.PIPE if view else None, check=False)
        if view and result.returncode:
            message("⚠ 设置启动失败。安装结果已保留，可重新运行 videonote setup。", "warning")
            select("安装结果", [menu_action("完成", "done")], "done")
    return 1 if failed else 0


def main(argv=None) -> int:
    options = parser().parse_args(argv)
    interactive = not options.yes and not options.dry_run
    with interactive_ui(interactive) as view:
        try:
            return run(options)
        except (ConfigError, OSError) as exc:
            message(("✗ " if view else "") + str(exc), "error", file=sys.stderr)
            if view and interactive:
                try:
                    select("安装未完成", [menu_action("退出", "exit")], "exit")
                except (EOFError, KeyboardInterrupt):
                    pass
            return 1
        except (EOFError, KeyboardInterrupt):
            message("安装已取消。", "muted", file=sys.stderr)
            return 130
