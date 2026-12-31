"""运行时环境初始化。

必须在 import app.*（vendored 核心流水线）之前调用 setup_environment()：
`app/db/engine.py` 与 `app/services/note.py` 在模块 import 时读取
DATABASE_URL / NOTE_OUTPUT_DIR 等环境变量。

数据根目录的解析逻辑：
  - 源码 checkout（`videonote_mcp/` 同级有 pyproject.toml）→ 仓库根 `data/`；
  - 已安装包（uvx / uv tool / pip，代码在 site-packages 或 uv 缓存里）→ 用户数据目录
    （macOS/Linux：`~/.local/share/videonote-mcp`；Windows：`%APPDATA%/videonote-mcp`），
    绝不写进 site-packages。
可用环境变量 VIDEONOTE_DATA_DIR 可显式覆盖。
"""
import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from videonote_mcp.crypto import decrypt_value, encrypt_value

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_IS_SOURCE_CHECKOUT = (_REPO_ROOT / "pyproject.toml").exists()

# Claude Code 插件 userConfig → MCP env 映射的全集。Claude Code 对用户跳过未填的
# userConfig 项会透传字面 `${user_config.x}`，这些值绝不能当真实配置，由
# _purge_placeholder_env() 统一剔除，让下游走默认值。
_USER_CONFIG_MAPPED_ENV = (
    "TRANSCRIBER_TYPE",
    "WHISPER_MODEL_SIZE",
    "VIDEONOTE_ENABLE_PREPROCESS",
    "VIDEONOTE_DIARIZATION",
    "VIDEONOTE_NOTES_DIR",
    "VIDEONOTE_DEFAULT_STYLE",
    "VIDEONOTE_DEFAULT_SCREENSHOT",
    "VIDEONOTE_VIDEO_UNDERSTANDING",
    "VIDEONOTE_VIDEO_INTERVAL",
    "VIDEONOTE_INCLUDE_COMMENTS",
    "VIDEONOTE_COMMENTS_LIMIT",
    "VIDEONOTE_DEFAULT_EXPORT_FORMATS",
    "VIDEONOTE_MAX_WORKERS",
    "VIDEONOTE_STDERR_LOG_MAX_MB",
    "VIDEONOTE_CACHE_TTL_DAYS",
    "VIDEONOTE_CACHE_MAX_MB",
    # 安全边界开关（#142 A1）：数据目录外路径 / 破坏性清理，默认关，插件设置显式放行
    "VIDEONOTE_ALLOW_EXTERNAL_PATHS",
    "VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP",
)


def _purge_placeholder_env() -> None:
    """剔除 Claude Code 插件 userConfig 注入 env 的「无效值」。

    两种都会被剔除，让下游走默认值：
      1. 字面 `${...}`（Claude Code 对用户跳过未填项的原样透传）；
      2. 空字符串（部分版本对未填项传空串而非占位符）。
    必须在 setup_environment() 里 setdefault 默认值**之前**调用：pop 掉后
    setdefault 会重新填上正常默认值（如 TRANSCRIBER_TYPE=fast-whisper），
    否则坏值会一路当真实配置用（转写引擎直接挂）。
    """
    for name in _USER_CONFIG_MAPPED_ENV:
        v = os.environ.get(name)
        if not v or (v.startswith("${") and v.endswith("}")):
            os.environ.pop(name, None)


def _default_data_dir() -> Path:
    if _IS_SOURCE_CHECKOUT:
        return _REPO_ROOT / "data"
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "videonote-mcp"


def env_or(name: str) -> "str | None":
    """读取 env 字符串；未设置或空串 → None。

    供「配置文件优先、env 兜底」的读取点用（Claude Code 插件 userConfig 注入）。
    """
    v = os.environ.get(name)
    if v is None or not v.strip():
        return None
    return v


_BOOL_TRUE = ("1", "true", "yes", "on")
_BOOL_FALSE = ("0", "false", "no", "off")


def env_bool(name: str, default: bool = False) -> bool:
    """解析 env 布尔（'1'/'true'/'yes'/'on'，大小写不敏感）；未设置回 default。

    垃圾值（非已知布尔词）也回退 default——与 env_int 的「解析失败回退」同语义；
    旧实现把垃圾值一律当 False，default=True 的调用点会被手滑值静默翻反（#124 A5）。
    """
    v = env_or(name)
    if v is None:
        return default
    v = v.strip().lower()
    if v in _BOOL_TRUE:
        return True
    if v in _BOOL_FALSE:
        return False
    return default


def env_int(name: str, default: int) -> int:
    """解析 env 整数；未设置或解析失败回 default。"""
    v = env_or(name)
    if v is None:
        return default
    try:
        return int(v)
    except ValueError:
        return default


def resolve_int_config(key: str, env_name: str, default: int, *, config: dict | None = None) -> int:
    """解析 app_config 整数配置：垃圾值 warning 后回退 env/默认（#116）。

    MCP 与 CLI 向导共用入口（#120 前 CLI 各自裸 int()，垃圾值每次进循环就崩）。
    缺省链是 参数 → app_config → env → 默认（#107 口径）。`get(...) or env_int(...)`
    的 truthy 短路有两处缺陷：垃圾值（手动编辑 app_config.json 写入 "abc"）让
    int() 裸 ValueError 遮蔽回退链；0（显式关闭，如 video_interval=0 关视频理解）
    被当 falsy 吞掉、app_config 优先级倒挂给 env。is not None 判断 + int() 防御
    两处一起修（与 #107 default_export_formats 同族）。
    """
    raw = (get_app_config() if config is None else config).get(key)
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            logger.warning("app_config.%s 非整数（%r），回退 env/默认", key, raw)
    return env_int(env_name, default)


def resolve_bool_config(key: str, env_name: str, default: bool, *, config: dict | None = None) -> bool:
    """解析 app_config 布尔配置：垃圾值 warning 后回退 env/默认（#130 A1）。

    与 resolve_int_config 同族：`bool(get_app_config().get(key, env_bool(...)))` 的
    truthy-swallow 让手动写入的字符串 "false"/"0"/"no" 被 bool("false")==True 静默
    翻转开启——视频理解/弹幕评论/截图开关一旦手滑全开。bool 语义用与 env_bool
    相同的词表（true/false/1/0/yes/no/on/off，大小写不敏感）；真 bool 直通。
    """
    raw = (get_app_config() if config is None else config).get(key)
    if raw is not None:
        if isinstance(raw, bool):
            return raw
        v = str(raw).strip().lower()
        if v in _BOOL_TRUE:
            return True
        if v in _BOOL_FALSE:
            return False
        logger.warning("app_config.%s 非布尔（%r），回退 env/默认", key, raw)
    return env_bool(env_name, default)


def env_json_list(name: str, default):
    """解析 env JSON 数组（如 '["srt","vtt"]'）；未设置/非法回 default。"""
    v = env_or(name)
    if v is None:
        return default
    try:
        import json

        parsed = json.loads(v)
        return parsed if isinstance(parsed, list) else default
    except Exception:
        return default


def resolve_default_export_formats(*, config: dict | None = None) -> list:
    """导出格式缺省链：app_config（须为列表）→ env（JSON 列表）→ []。

    非列表垃圾配置会遮蔽 env 回退（truthy 值令 `or` 短路）→ 打 warning 后回退
    （#107 口径；#124 A4：守卫从 server 抽到此处，CLI export / MCP export_transcript /
    自动导出三处同源，不再各自实现）。"""
    cfg = (get_app_config() if config is None else config).get("default_export_formats")
    if cfg is not None and not isinstance(cfg, list):
        logger.warning("app_config.default_export_formats 不是列表（%r），忽略改用环境/默认", cfg)
        cfg = None
    return cfg if cfg is not None else env_json_list("VIDEONOTE_DEFAULT_EXPORT_FORMATS", [])


def setup_environment() -> Path:
    """解析数据目录并设置环境变量（仅在没有显式设置时填充默认值）。返回数据根目录 Path。"""
    _purge_placeholder_env()
    data_dir = Path(os.environ.get("VIDEONOTE_DATA_DIR") or _default_data_dir()).expanduser().resolve()
    # 数据目录 0700（#140 复扫 A3）：目录内含 key/cookie/转写配置与笔记，
    # 默认 umask 022 下 mkdir 0755 同机可列——创建即收紧
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    note_results = data_dir / "note_results"
    screenshots = data_dir / "static" / "screenshots"
    config_dir = data_dir / "config"
    models_dir = data_dir / "models"
    logs_dir = data_dir / "logs"
    for d in (note_results, screenshots, config_dir, models_dir, logs_dir):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)

    # 数据根目录本身（logger / path_helper / downloaders 会读）
    os.environ.setdefault("VIDEONOTE_DATA_DIR", str(data_dir))
    # SQLite 数据库（engine.py 在 import 时读）
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{data_dir / 'video_note.db'}")
    # 笔记/截图输出目录（note.py 在 import 时读）
    os.environ.setdefault("NOTE_OUTPUT_DIR", str(note_results))
    os.environ.setdefault("IMAGE_OUTPUT_DIR", str(screenshots))
    # Markdown 里截图 URL 前缀 —— 用 file:// 绝对路径，agent 可直接读取
    os.environ.setdefault("IMAGE_BASE_URL", screenshots.as_uri())
    # 转写引擎默认值（transcriber_config_manager 无配置文件时 fallback）
    os.environ.setdefault("TRANSCRIBER_TYPE", "fast-whisper")
    os.environ.setdefault("WHISPER_MODEL_SIZE", "small")
    # whisper/mlx 模型下载的请求超时：网络不可达时让每次下载快速失败，
    # 避免 huggingface_hub 重试 + WhisperTranscriber 自愈重下长时间阻塞任务
    # （真正需要音频转写的任务会以 FAILED + 明确错误结束，而非卡在 INITIALIZING）。
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
    os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "10")
    # 给 numpy 自带的 OpenBLAS 收口线程数。两条独立理由：
    #
    # 1) 它在本项目里纯属浪费：numpy 只被 faster_whisper 用来做音频数组处理
    #    （np.frombuffer / astype / np.pad / np.fft），**全程不走 BLAS 矩阵运算**。
    #    实测 GPU 转写速度不受影响（3.19s vs 3.18s，噪声级）。
    # 2) 它默认按核数建 worker 并提交内存：实测 20 核起 19 个线程、提交 685 MB；
    #    设为 1 后线程 0 个、提交 45 MB（15 倍）。核数越多的机器越夸张。
    #
    # **只设 OPENBLAS_NUM_THREADS、绝不设 OMP_NUM_THREADS**：ctranslate2 自带
    # libiomp5md.dll 走 OpenMP 做推理并行，限 OMP 线程数会把 **CPU 回退路径**
    # 拖慢 2.7 倍（实测 5.58s → 15.30s），那是负优化。
    #
    # ⚠️ 注意：OpenBLAS 用的是裸 Win32 线程 + SetProcessAffinityMask，**不链接任何
    # OpenMP 运行时**，所以 OMP_*/KMP_*/MKL_* 一类调参对它无效；本变量只压线程数，
    # **不关掉加载期的亲和性改写**。
    #
    # ⚠️ 另外：本变量**不是**「MCP 首次导入 numpy 时约 5 分钟停顿」的修复。那条停顿
    # 自愈、每进程一次、外部 0/2020 次复现，根因仍未定（详见项目记忆
    # openblas-import-hang）。此处的收口是独立成立的优化，不要误当成那个 bug 的解。
    # 必须在任何 numpy 导入之前生效 —— setup_environment() 正是这个位置（server.py
    # 在 import app.* 之前调用它）。
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    # 配置目录（transcriber_config / cookie 落到这里，避免依赖 CWD）
    os.environ.setdefault("VIDEONOTE_CONFIG_DIR", str(config_dir))
    # 模型目录：已安装包时一定要指到用户数据目录（否则会写进 site-packages）。
    # 源码 checkout 保持原默认 <仓库>/models（已有下载的模型不迁移）。
    if not _IS_SOURCE_CHECKOUT:
        os.environ.setdefault("VIDEONOTE_MODEL_DIR", str(models_dir))

    return data_dir

_APP_CONFIG_LOCK = threading.Lock()


@contextmanager
def settings_lock():
    """串行化本机设置向导、config 命令及 MCP 更新的读改写。"""
    from filelock import FileLock

    root = Path(os.environ.get("VIDEONOTE_CONFIG_DIR", "config"))
    root.mkdir(parents=True, exist_ok=True)
    with _APP_CONFIG_LOCK, FileLock(root / ".preferences.lock", timeout=5):
        yield

# app_config 里需要落盘加密的敏感字段（docs/05 #29）
_SENSITIVE_CONFIG_KEYS = ("hf_token", "video_local_api_key", "video_remote_api_key", "video_gemini_api_key")


def get_app_config() -> dict:
    """读取持久化应用配置（如默认笔记位置），存于 VIDEONOTE_CONFIG_DIR/app_config.json。

    敏感字段（hf_token）返回解密后的明文；解密失败按缺失处理。
    损坏的 JSON 打 warning + 备份 `.corrupt` 后按空配置处理——否则 `set_app_config`
    读到 `{}` 再写回会把其余配置（default_model/notes_dir 等）全部抹掉（#125 C1，
    与 app/utils/json_store.read_json 同口径；config 层先于 app.* import，不跨层依赖）。
    """
    import json

    path = Path(os.environ.get("VIDEONOTE_CONFIG_DIR", "config")) / "app_config.json"
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            backup = Path(f"{path}.corrupt")
            try:
                if not backup.exists():
                    path.replace(backup)
            except OSError:
                pass
            logger.warning("app_config.json 损坏（已备份到 %s，按空配置处理，避免后续写入抹掉其余配置）: %s", backup, exc)
            return {}
        for k in _SENSITIVE_CONFIG_KEYS:
            if k not in cfg:
                continue
            # per-key 容错（#126 C6）：手改 JSON 把敏感字段写成非字符串（如 123）时
            # 只 drop 该 key，不再整包返回 {}——否则下一次 set_app_config 读 {} 写回
            # 会把 default_model/notes_dir 等全部抹掉（#125 C1 只兜了 JSON 损坏）
            try:
                cfg[k] = decrypt_value(cfg[k])
            except Exception:
                logger.warning("app_config.%s 解密失败（值类型异常），按缺失处理", k)
                cfg.pop(k, None)
        return cfg
    return {}


def _write_app_config(cfg: dict) -> None:
    """原子写 app_config.json（tmp + replace），带 0600 权限；敏感字段加密落盘。"""
    payload = dict(cfg)
    for k in _SENSITIVE_CONFIG_KEYS:
        if payload.get(k):
            payload[k] = encrypt_value(payload[k])
    # 复用 json_store 原子写（docs/05 第 16 轮 B8）：tmp 唯一后缀 + 创建即 0600，
    # 消除固定 <path>.tmp 的跨进程互相截断与「先写后 chmod」的权限窗口。
    # 惰性 import：config 模块先于 app.* 初始化（顶层禁 app import）
    from app.utils.json_store import write_json_atomic

    path = Path(os.environ.get("VIDEONOTE_CONFIG_DIR", "config")) / "app_config.json"
    write_json_atomic(path, payload, mode=0o600)


def set_app_config(key: str, value) -> None:
    """加锁更新应用配置，保留其它设置。"""
    update_app_config({key: value})


def update_app_config(values: dict) -> None:
    """Commit related endpoint and credential changes together."""
    with settings_lock():
        cfg = get_app_config()
        cfg.update(values)
        _write_app_config(cfg)


def remove_app_config(key: str) -> None:
    """删除一条持久化应用配置（不存在则无操作）。

    用于「清除默认模型」等场景：必须删 key，而不是写成 null。
    """
    with settings_lock():
        cfg = get_app_config()
        if key not in cfg:
            return
        cfg.pop(key)
        _write_app_config(cfg)
