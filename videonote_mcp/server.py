"""VideoNote-Mcp —— 把视频内容处理能力封装为 MCP 工具。

架构：内嵌流水线（`app/` 为 vendored 自上游的核心模块），**无需启动 FastAPI 后端**。
生成笔记为异步任务：`generate_note` 立即返回 task_id，后台线程执行
`NoteGenerator.generate()`，进度写入 note_results/{task_id}/status.json，
最终结果写入 note_results/{task_id}/result.json（任务文件夹布局）。

运行时环境（数据目录、DB、输出目录）在 import app.* 之前由 config.setup_environment()
初始化，详见 videonote_mcp/config.py。
"""
import atexit
import json
import logging
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, get_args

from videonote_mcp import __version__ as _SERVER_VERSION
from videonote_mcp.config import (
    env_bool,
    env_int,
    env_or,
    get_app_config,
    resolve_bool_config,
    resolve_default_export_formats,
    resolve_int_config,
    setup_environment,
)
from videonote_mcp.guidance import (
    REPOSITORY_URL,
    SERVER_INSTRUCTIONS,
    add_next_steps,
    project_info,
)
from videonote_mcp.preheat import preheat_transcriber_engine
from videonote_mcp.task_artifacts import read_task_status, read_transcript
from videonote_mcp.task_artifacts import validate_task_id as _validate_task_id

DATA_DIR = setup_environment()

# MCP stdio 传输用 stdout 承载 JSON-RPC；vendored 代码里有大量裸 print()（含模块导入时）
# 会污染协议。进程级把 print 重定向到 stderr —— 必须在 import app.* 之前生效
#（FastMCP 通过 sys.stdout.buffer 写响应，不受影响）。
import builtins as _builtins

_orig_print = _builtins.print


def _print_to_stderr(*args, **kwargs):
    kwargs.setdefault("file", sys.stderr)
    _orig_print(*args, **kwargs)


_builtins.print = _print_to_stderr

# stdio MCP：把 stderr 重定向到日志文件，避免后台任务的大量输出把 stderr 管道塞满、
# 阻塞事件循环（logging 持锁跨线程阻塞 → 「第二个工具调用挂起」）。协议只用 stdin/stdout。

def _open_stderr_log(max_mb: int = 50):
    """打开 mcp_stderr.log（超限先轮转，防止长跑后日志体积失控，docs/05 #44）。

    返回文件对象；失败返回 None 并尽量把原因打印到原始 stderr（此时 dup2 尚未发生）。
    """
    path = DATA_DIR / "logs" / "mcp_stderr.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            limit = max(1, int(os.getenv("VIDEONOTE_STDERR_LOG_MAX_MB", str(max_mb)))) * 1024 * 1024
        except (TypeError, ValueError):
            # env 非法值回退默认，不把整个日志重定向弄挂（docs 审计 H 组）
            limit = max_mb * 1024 * 1024
        if path.exists() and path.stat().st_size > limit:
            path.replace(path.with_suffix(".log.1"))
        return open(path, "a", encoding="utf-8", buffering=1)
    except Exception as exc:
        print(f"[videonote] 打开 stderr 日志失败({exc}),继续直接输出", file=sys.stderr)
        return None


try:
    _stderr_log = _open_stderr_log()
    if _stderr_log is not None:
        os.dup2(_stderr_log.fileno(), 2)   # OS 层：子进程（yt-dlp/ffmpeg）的 stderr 也进文件
        sys.stderr = _stderr_log            # Python 层：logging / vendored print 进文件
except Exception:
    pass  # 重定向失败不致命，_open_stderr_log 已把原因打到原始 stderr

# app.* 相关导入必须在 setup_environment() 之后 —— 否则 VIDEONOTE_DATA_DIR/CONFIG_DIR 未设置，
# logger/配置会用 CWD 相对路径建 config/logs（在笔记目录里出现多余文件夹）。
from pydantic import Field, StrictBool
from pydantic.json_schema import SkipJsonSchema

# vendored 核心流水线
from app.db.engine import get_engine
from app.db.init_db import init_db
from app.db.model_dao import (
    get_models_by_provider,
)
from app.db.provider_dao import seed_default_providers
from app.downloaders.share_cache import ShareCache
from app.enmus.note_enums import DownloadQuality
from app.enmus.task_status_enums import TaskStatus
from app.exceptions.task import TaskCancelledError
from app.exceptions.task import check_cancel as _check_cancel
from app.services import note_cache, pipeline
from app.services.cookie_manager import CookieConfigManager
from app.services.note import NOTE_OUTPUT_DIR, NoteGenerator
from app.services.provider import ProviderService
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.transcriber import model_download_state as dl_state
from app.utils.local_paths import LocalPathPolicy
from app.utils.local_paths import coerce_local_path as _coerce_local_path
from app.utils.logger import get_logger
from app.utils.media_source import share_url
from app.utils.model_status import check_whisper_model_exists
from app.utils.task_manifest import (
    cleanup_all_files,
    cleanup_targets_inside_data_root,
    cleanup_task_files,
    get_task_paths,
    list_task_files,
    record_task_paths,
)
from app.utils.url_safety import (
    assert_public_http_url,
    public_replay_url,
    sanitize_error_text,
    sanitize_error_url,
    sanitize_url,
)
from videonote_mcp import preferences
from videonote_mcp import tool_schema as schema
from videonote_mcp.provider_probe import probe_models
from videonote_mcp.video_config import media_mode as resolve_media_mode
from videonote_mcp.video_config import video_settings

logger = get_logger(__name__)

# 枚举白名单：schema 以 Literal 呈现（Agent 可见合法值），非法值显式报错而非静默降级
# （get_style_format / get_format_function 对未知值返回空串——静默无风格笔记）。
_STYLE_VALUES = get_args(schema.Style)
_FORMAT_VALUES = get_args(schema.NoteFormat)


def _check_style_and_format(style, formats) -> None:
    """显式传入的 style/format 必须命中白名单。

    MCP 绑定参数时校验枚举，直接调用 Python 函数时同样显式校验，避免静默降级。
    默认值路径（setup 配置）不在校验范围：配置是用户自持的，坏值走原有行为。

    formats 非列表（如字符串 "toc"）曾穿透到 `set(formats)` 被拆成字符集——
    报「收到: ['c','o','t']」把合法格式说成非法；int/str 混排还让 sorted() 裸
    TypeError。入口显式要求字符串列表（与 export_transcript 的 #104 口径一致）。
    """
    if style is not None and style not in _STYLE_VALUES:
        raise ValueError(f"style 必须是 {' / '.join(_STYLE_VALUES)} 之一，收到: {style!r}")
    if formats:
        if not isinstance(formats, (list, tuple)):
            raise ValueError(
                f"format 必须是字符串列表（支持 {' / '.join(_FORMAT_VALUES)}），收到: {formats!r}"
            )
        unknown = sorted({str(f) for f in formats if f not in _FORMAT_VALUES})
        if unknown:
            raise ValueError(f"format 只支持 {' / '.join(_FORMAT_VALUES)}，收到: {unknown}")


def _check_grid_size(grid_size) -> None:
    """grid_size 必须是两个正整数（如 [3,3]），否则入口显式报错。

    非法值（[0,0] / [1] / [1,2,3]）会在流水线深处的 VideoReader 才炸成
    「视频处理失败」泛化错误；与 style/format 同口径，入口尽早报清楚。
    None/空走默认（调用方兜底 [2,2]/[3,3]），不拦。
    """
    if not grid_size:
        return
    if not (len(grid_size) == 2 and all(isinstance(n, int) and n >= 1 for n in grid_size)):
        raise ValueError(f"grid_size 必须是两个正整数（如 [3,3]），收到: {grid_size!r}")


def _resolve_int_config(key: str, env_name: str, default: int) -> int:
    """app_config 整数配置解析（共享实现见 config.resolve_int_config，#120）。"""
    return resolve_int_config(key, env_name, default)


def _resolve_bool_config(key: str, env_name: str, default: bool) -> bool:
    """app_config 布尔配置解析（共享实现见 config.resolve_bool_config，#130 A1）。

    `bool(get_app_config().get(...))` 的 truthy-swallow：手动写入 "false"/"0"/"no"
    会被当成 True——视频理解/弹幕/截图开关静默翻转开启。bool 词表解析见 config。
    """
    return resolve_bool_config(key, env_name, default)


def _coerce_int(value, default: int, clamp_min: Optional[int] = None) -> int:
    """显式数值参数安全转换：垃圾值打 warning 回退 default（#125 C5）。

    垃圾值统一打 warning 回退默认——裸 int("abc") 报 "invalid literal for int()"
    天书错误，Agent 无法得知合法形状。
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        logger.warning(f"数值参数 {value!r} 无法解析，回退默认 {default}")
        n = default
    # default 可为 None（可空参数如 diarization_speakers=自动检测）：
    # 解析失败回退 None 时不再 clamp（#126 C5）
    if clamp_min is not None and n is not None:
        n = max(clamp_min, n)
    return n

# 确保数据库表存在（幂等，init_db 使用 create_all）；空库时预置内置供应商
# （openai/deepseek/qwen/groq/ollama…，固定 id + 正确 base_url + 空 key，用 update_provider 填 key）
init_db()
seed_default_providers()

mcp = schema.VideoNoteMCP("videonote", website_url=REPOSITORY_URL, instructions=SERVER_INSTRUCTIONS)
# SDK 1.x FastMCP 未暴露 version 参数；低层 Server 支持该字段，避免初始化回报 SDK 版本。
mcp._mcp_server.version = _SERVER_VERSION

# ---------- 后台任务 ----------

_MAX_WORKERS = max(1, env_int("VIDEONOTE_MAX_WORKERS", 3))

# ---------- 首次转写引擎的早期预热（Windows，可选）----------
# 背景：MCP 进程里**首次**导入 faster_whisper（连带 av / numpy / ctranslate2 三个
# 60MB 级未签名原生 DLL）会长时间停顿 —— 实测 5 次：48s / 248s / 297s / 344s / 455s
# （同一进程内其余约 20 次调用都是 0~1s）。停顿期间 CPU/I-O/缺页增量全为 0、线程数
# 不变，会自行恢复，每进程只发生一次。
#
# 触发条件（红队实测对照）：**由 MCP 启动的那个 server 进程** —— 同一管线放进普通
# 进程 0/10，放进 MCP 启动的 server 5/14。所以它不是"首次导入"本身的竞态，任何只
# 针对导入语句的机制解释都不完整（根因仍未定；Defender 扫描已被三条独立证据排除：
# Defender 不扫 F: 盘、全新文件标识的 20MB DLL 只需 0.35s、amsi/MpOav 在裸 import
# sqlalchemy 时同样出现）。
#
# 为什么预热可能有效（红队 A/B）：预热 numpy 后 4 连发 0/4 停顿，而对照组（预热 PIL）
# 紧接着又停 —— 差别只在预热对象。机制上把"首次重原生加载"从 worker 线程挪到主线程、
# 挪到进程尚无线程竞争的时刻（6 个上游项目同款做法：QwenPaw c018ab2 / Hermes d8168f3
# / anchor d2342214 等）。
#
# ⚠️ 风险与实测：若停顿未被消除、只是跟着跑到启动路径，MCP 的 initialize 握手会变成
# 48~455s，超过客户端超时 → 整个 server 被判死，比现状更糟。为此做了对照实测（用真
# videonote.exe 走 stdio + 真工具调用 + 真管线，同一"活跃期"内 A/B）：
#   无预热: total=401.3s  *** FROZEN >20s
#   有预热: total=  4.3s  ok=True  import 耗时 0.0s  max_cpu_freeze=2s
# 且预热本身耗时仅 0.14s；MCP server 启动耗时 1.24s(关) → 1.41s(开)，即 +167ms，
# 在所有测试中均未出现启动期停顿（8/8）。故默认**开启**。
#
# 关闭方式：MCP 配置的 env 块里设 VIDEONOTE_PREHEAT_TRANSCRIBER=0（或 false/off），
# 立即退回惰性导入的旧行为。
#
# 预热**整条链**而不是只 import numpy：链路里 av（63MB）与 ctranslate2（60MB）同样是
# worker 里的重原生加载，只预热 numpy 会把风险留给它们（实测只暖 numpy 仅覆盖约 62%）。
#
# 平台 / 开关判定与导入逻辑在 videonote_mcp/preheat.py（可测试，见 tests）。
preheat_transcriber_engine(logger=logger)

_pool = ThreadPoolExecutor(max_workers=_MAX_WORKERS)

# 任务注册表：task_id -> (Future, cancel_event)，供 task(action='cancel') 使用（thread-safe）
_tasks_lock = threading.Lock()
_task_futures: Dict[str, Future] = {}
_task_events: Dict[str, threading.Event] = {}
# 普通任务在提交锁内预占并发名额；标记挂在 Future 上，避免额外注册表与
# 旧测试/清理代码仅移除 _task_futures 时产生残留 reservation。batch 任务显式旁路，
# 只由 ThreadPoolExecutor 排队，不占普通任务的预占名额。
_CONCURRENCY_RESERVED_ATTR = "_videonote_concurrency_reserved"
_CONCURRENCY_BATCH_ATTR = "_videonote_batch_kind"
_batch_ctx = threading.local()  # batch_generate_notes 内部批量提交的旁路标志（#121 C1）
# 最近一次 _write_status 的写盘快照（写盘失败/文件损坏时状态查询回退，
# 避免把运行中/已完成任务误报成 PENDING，见 #118）
_status_memory: Dict[str, dict] = {}
# 内存快照上限（#123 A9）：持续写盘故障时快照只增不删会无界积累——超限按最旧淘汰
_STATUS_MEMORY_MAX = 512
_TERMINAL_STATUSES = {"SUCCESS", "FAILED", "CANCELLED"}
# Signed share parameters never belong in source.json or public task results.
_signed_shares = ShareCache(ttl=600, limit=32)


def _share_key(task_id: str, public_url: str) -> bytes:
    account = CookieConfigManager().get("xiaohongshu")
    return _signed_shares.key(f"{task_id}\0{public_url}", account)


def _exit_summary() -> None:
    """正常退出（sys.exit）时记录进行中任务数，便于排查孤儿 ffmpeg/whisper 子进程。

    写 sys.__stderr__（原始 fd 2，dup2 后仍指向 mcp_stderr.log）而非 logging：
    atexit 时 logging handler 可能已关闭，logger 调用会触发
    「Logging error: I/O operation on closed file」（docs 审计 P2-6）。
    已知限制（docs/05 #44）：线程池 worker 是 daemon 线程，SIGKILL 或客户端强杀时
    钩子不执行，转写/下载子进程会残留跑完；这是 Python 子进程管理的固有边界。

    额外（docs 审计 G5）：退出时 set 所有进行中/排队任务的 cancel_event——
    解释器退出前会 join 非 daemon 线程池线程，任务在阶段边界检查取消后尽快收敛，
    缩短 ffmpeg/whisper 子进程残留窗口。纯增益、零风险（任务已能处理取消）。
    """
    try:
        with _tasks_lock:
            active = len(_task_futures)
            events = list(_task_events.values())
        for ev in events:
            try:
                ev.set()
            except Exception:
                pass
        sys.__stderr__.write(f"[videonote] 退出;进行中/排队任务 {active} 个(已发送取消)\n")
    except Exception:
        pass


atexit.register(_exit_summary)


def _write_status(
    task_id: str,
    status,
    message: Optional[str] = None,
    *,
    strict: bool = False,
) -> bool:
    """写入 ``{task_dir}/status.json`` 并同步任务索引。

    文件是任务状态的发布源：只有状态文件成功落盘后才同步 SQLite，避免
    ``video_tasks.status`` 领先于磁盘状态。普通模式保留历史「尽力而为、不裸抛」
    契约；``strict=True`` 用于发布 SUCCESS 前的关键状态，任一持久化步骤失败都会
    重新抛出，由 worker 把任务收敛到 FAILED（而不是暴露一个不可信的 SUCCESS）。
    """
    task_dir = NOTE_OUTPUT_DIR / str(task_id)
    f = task_dir / "status.json"
    # 保留旧 started_at（elapsed_secs 从首次提交起算）——每次重打会让成功任务的
    # 终态 elapsed≈0（PENDING→INITIALIZING→…→SUCCESS 全由本函数写，见 #118）
    try:
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        started = old.get("started_at")
    except Exception:
        started = None
    data = {"status": status.value if isinstance(status, TaskStatus) else str(status)}
    safe_message = sanitize_error_text(message) if message else ""
    if safe_message:
        data["message"] = safe_message
    now = time.time()
    data["started_at"] = started if started is not None else now
    if data["status"] in _TERMINAL_STATUSES:
        data["finished_at"] = now
    # 写盘前更新内存快照：磁盘满/权限故障时状态查询可回退（见 #118）
    with _tasks_lock:
        _status_memory[task_id] = data
        # 上限防无界（#123 A9）：dict 保插入序，超限淘汰最旧快照
        if len(_status_memory) > _STATUS_MEMORY_MAX:
            _status_memory.pop(next(iter(_status_memory)), None)
    file_written = False
    try:
        task_dir.mkdir(parents=True, exist_ok=True)
        # tmp 唯一后缀（docs/05 第 16 轮 B9）：与 note 侧 _update_status 双写者
        # 不再共用固定 status.tmp；创建即 0600
        from app.utils.json_store import _unique_tmp, _write_bytes_with_mode

        tmp = _unique_tmp(f)
        _write_bytes_with_mode(
            tmp, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"), 0o600
        )
        tmp.replace(f)
        file_written = True
        # 终态已落盘且不再变化：弹内存快照，防长生命周期 server 无界增长
        # （写盘失败时保留——快照是读盘损坏时的唯一回退，#121 C9）
        if data["status"] in _TERMINAL_STATUSES:
            with _tasks_lock:
                _status_memory.pop(task_id, None)
    except Exception as exc:  # noqa: BLE001 —— 环境故障（磁盘满/只读）：不裸抛
        # （裸抛会进后台线程被吞，且 FAILED 重写循环同样失败），内存快照已可查
        logger.error(f"写状态文件失败 task_id={task_id}: {sanitize_error_text(exc)}")
        if strict:
            raise
        return False

    # 同步全局索引（文件成功后才执行，避免 DB 领先于文件）
    try:
        from app.db.video_task_dao import update_task_status

        update_task_status(str(task_id), data["status"], message=safe_message)
    except Exception as exc:
        logger.warning(
            "同步任务索引失败 task_id=%s status=%s: %s",
            task_id,
            data.get("status"),
            sanitize_error_text(exc),
        )
        if strict:
            raise
        return False
    return file_written


def _atomic_write_json(path: Path, payload) -> None:
    """原子写 JSON（tmp + replace + 唯一后缀 + 0600）：避免轮询读到半截文件（docs/05 #54）。

    #140 A5（#133 A2 登记项收尾）：固定 `<path>.json.tmp` 在 CLI 与 MCP server 双进程
    并发写时互相截断丢更新；与 json_store/status 同口径——_unique_tmp + 创建即 0600。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    from app.utils.json_store import _unique_tmp, _write_bytes_with_mode

    tmp = _unique_tmp(path)
    _write_bytes_with_mode(
        tmp, json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8"), 0o600
    )
    tmp.replace(path)


def _status_is_terminal(task_id: str) -> bool:
    """status.json 是否已到终态（SUCCESS/FAILED/CANCELLED）。"""
    try:
        data = json.loads(
            (NOTE_OUTPUT_DIR / str(task_id) / "status.json").read_text(encoding="utf-8")
        )
        return isinstance(data, dict) and data.get("status") in _TERMINAL_STATUSES
    except Exception:
        return False


def _read_task_status(task_id: str) -> str:
    """读任务 status.json 的 status 字段；文件缺失/损坏时返回 UNKNOWN（#123 A8 抽取）。

    get_task_transcript 的两处「读真实状态」共用——此前 segment_range 非法时硬编码
    `status:"UNKNOWN"`，SUCCESS 任务被误判成未知。
    """
    return read_task_status(NOTE_OUTPUT_DIR / task_id)


def _valid_status_data(data) -> Optional[dict]:
    """只接受形如 ``{"status": "..."}`` 的状态 JSON 根对象。"""
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if not isinstance(status, str) or not status.strip():
        return None
    return data


def _memory_status_snapshot(task_id: str) -> Optional[dict]:
    """读取一个有效的内存状态快照，返回副本避免调用方意外修改全局状态。"""
    with _tasks_lock:
        snapshot = _valid_status_data(_status_memory.get(task_id))
        return dict(snapshot) if snapshot is not None else None


def _transcript_unavailable_reason(task_id: str) -> str:
    """「任务没有可读转写」的准确原因：读 status.json 区分不存在/运行中/未成功/成功无转写。

    task 转写分支 / MCP Resource / process_media export 共用——运行中的任务此前被
    笼统报「尚未成功或已清理」，Agent 可能误向用户报告「任务失败了」（#114）。
    """
    status = _read_task_status(task_id)
    if status == "UNKNOWN":
        return "任务状态不可读（可能已清理）"
    if status == "SUCCESS":
        return "任务成功但没有转写"
    if status in ("FAILED", "CANCELLED"):
        return f"任务未成功（{status}）"
    return f"任务仍在运行（{status}）：先 task(action='status') 等终态"


def _absolutize_images(markdown: Optional[str], base_dir: Optional[str] = None) -> str:
    """把 Markdown 里的相对图片路径改写为 file:// 绝对路径。

    两类来源（note.py _insert_screenshots）：
    1. 旧全局模式：`/static/screenshots/...` → DATA_DIR/static/screenshots；
    2. 便携笔记模式：`Assets/xxx.jpg`（相对 note_dir=gen/，见 G2）→ base_dir/Assets/...。
    两者都做 resolve + 目录内校验（防路径穿越），逃逸路径原样保留。
    """
    if not markdown:
        return markdown
    base = DATA_DIR / "static" / "screenshots"

    def _repl(m):
        try:
            rel = m.group(1)
            target = (base / rel).resolve()
            target.relative_to(base.resolve())  # 防路径穿越（docs 审计 H 组）
            return f"]({target.as_uri()})"
        except Exception:
            return m.group(0)

    out = re.sub(r"\]\(/?(static/screenshots/[^)]+)\)", _repl, markdown)
    if base_dir:
        root = Path(base_dir).resolve()

        def _repl_assets(m):
            try:
                target = (root / m.group(1)).resolve()
                target.relative_to(root)
                return f"]({target.as_uri()})"
            except Exception:
                return m.group(0)

        out = re.sub(r"\]\((Assets/[^)]+)\)", _repl_assets, out)
    return out


def _public_audio_meta(audio_meta) -> Optional[dict]:
    """Project downloader metadata to fields safe to return through MCP.

    ``AudioDownloadResult.raw_info`` is an internal pipeline/cache detail.  yt-dlp
    may put signed media URLs, request headers, or cookie material in it, so it
    must never cross the task-result boundary (including results written by older
    versions, which are projected again when read).
    """
    if audio_meta is None:
        return None
    if isinstance(audio_meta, dict):
        return {
            key: audio_meta[key]
            for key in ("file_path", "title", "duration", "platform", "video_id", "video_path")
            if key in audio_meta
        }
    return {
        key: getattr(audio_meta, key, None)
        for key in ("file_path", "title", "duration", "platform", "video_id", "video_path")
    }


def _run_note_task(task_id: str, cancel_event: Optional[threading.Event] = None, **params) -> None:
    """在后台线程执行 NoteGenerator.generate，并落盘最终结果。"""
    try:
        _check_cancel(cancel_event)  # 排队期间被取消 → 直接 CANCELLED，不写 INITIALIZING
        _write_status(task_id, "INITIALIZING", message="正在准备…")
        if "segment" in params:
            from videonote_mcp.segment import review

            folder = NOTE_OUTPUT_DIR / task_id
            _write_status(task_id, TaskStatus.DOWNLOADING, message="正在获取并核对片段")
            request = params.pop("segment")
            payload = review(
                request, folder, cancel_event=cancel_event,
                progress=lambda phase, text: _write_status(task_id, phase, message=text), **params,
            )
            payload["transcript_task_id"] = request.transcript_task_id
            _check_cancel(cancel_event)
            _atomic_write_json(folder / "result.json", payload)
            record_task_paths(task_id, [folder, folder / "result.json", folder / "status.json"], strict=True)
            _write_status(task_id, TaskStatus.SUCCESS, message=payload.get("message", "完成"), strict=True)
            return
        generator = NoteGenerator()
        # MCP 的 SUCCESS 必须在 result.json 和 manifest 都落盘后发布，避免
        # 轮询看到 SUCCESS 却拿不到结果；直接调用 NoteGenerator 仍保留默认行为。
        result = generator.generate(
            task_id=task_id,
            cancel_event=cancel_event,
            publish_success=False,
            **params,
        )
        if result is None:
            # generate() 内部已写 FAILED 状态
            return
        _check_cancel(cancel_event)
        material = getattr(result, "material", None)
        if material:
            # material_only 模式：不产 markdown，payload 写素材包各字段
            # （markdown 为空字符串，状态查询的 absolutize 分支自动跳过）
            payload = {
                "kind": "material",
                "title": material.get("title"),
                "transcript": material.get("transcript"),
                "frames": material.get("frames") or [],
                "comments_danmaku": material.get("comments_danmaku"),
                "video_path": material.get("video_path"),
                "audio_path": material.get("audio_path"),
            }
        else:
            payload = {
                "markdown": result.markdown,
                "transcript": asdict(result.transcript) if result.transcript else None,
                "audio_meta": _public_audio_meta(result.audio_meta),
            }
        for key in ("media_decision", "visual_analysis"):
            value = material.get(key) if material else getattr(result, key, None)
            if isinstance(value, dict):
                payload[key] = value
        # 每任务文件夹统一根；payload 补语义标题（所有任务形态暴露统一 title）
        task_dir = NOTE_OUTPUT_DIR / task_id
        if "title" not in payload:
            payload["title"] = (
                (result.audio_meta.title if getattr(result, "audio_meta", None) else None)
                or (material.get("title") if material else None)
                or ""
            )
        # note_dir 契约（docs 审计 G2）：note.md 恒在 {task_id}/gen/note.md；
        # 指定 notes_dir 时便携副本路径从 manifest 取（记录在 extra_paths）
        gen_dir = task_dir / "gen"
        payload["note_dir"] = str(gen_dir) if (gen_dir / "note.md").is_file() else str(task_dir)
        try:
            _portable = [
                p for p in get_task_paths(task_id)
                if str(p).endswith("note.md") and not str(p).startswith(str(task_dir))
            ]
            if _portable:
                payload["portable_note_dir"] = str(Path(_portable[0]).parent)
        except Exception:  # noqa: BLE001 —— manifest 读取失败不影响主结果
            pass
        # result.json 写进任务文件夹（替代扁平 {task_id}.json）—— 原子写；
        # SUCCESS 延迟到 result.json 和 manifest 都落盘后，轮询不会看到半成品任务。
        _atomic_write_json(task_dir / "result.json", payload)
        # 按「自动导出」自动导出纯格式（srt/vtt/json，确定性渲染）——尽力而为，失败不阻断。
        # 导出产物会追加 manifest，因此必须先完成导出，再做一次严格清单持久化。
        exported = _auto_export_transcript(task_id, payload.get("transcript"))
        auto_export_paths = []
        if isinstance(exported, dict):
            for fmt, uri in exported.items():
                if fmt == "_errors" or not isinstance(uri, str) or not uri.startswith("file://"):
                    continue
                path = _coerce_local_path(uri)
                if path.is_file():
                    auto_export_paths.append(path)
        record_task_paths(
            task_id,
            [
                task_dir,
                task_dir / "result.json",
                task_dir / "status.json",
                *auto_export_paths,
            ],
            strict=True,
        )
        # 最后发布 SUCCESS：此后 result.json/manifest 不再由本流程写入。
        _write_status(task_id, TaskStatus.SUCCESS, message="完成", strict=True)
        logger.info(f"笔记生成成功 task_id={task_id}")
    except TaskCancelledError:
        logger.info(f"任务已取消 task_id={task_id}")
        _write_status(task_id, TaskStatus.CANCELLED, message="任务已取消")
    except Exception as e:
        safe_error = sanitize_error_text(e)
        logger.error("任务异常 task_id=%s: %s", task_id, safe_error)
        _write_status(task_id, TaskStatus.FAILED, message=safe_error)
    finally:
        with _tasks_lock:
            future = _task_futures.pop(task_id, None)
            # 普通任务的 admission reservation 生命周期覆盖整个 worker；
            # worker 退出前释放，随后才从注册表移除。batch Future 没有 reservation，
            # discard 语义由 False 标记自然覆盖。
            if future is not None:
                try:
                    setattr(future, _CONCURRENCY_RESERVED_ATTR, False)
                except Exception:
                    pass
            _task_events.pop(task_id, None)


def _auto_export_transcript(task_id: str, transcript) -> Dict[str, Any]:
    """笔记任务成功后按 `default_export_formats` 自动导出纯格式（srt/vtt/json）。

    尽力而为：任何失败只记日志，不阻断主任务成功状态。只导出确定性机械格式，
    不涉及 LLM/网络；导出文件自动记入 manifest（供 cleanup 清理）。返回 exporter
    的映射，供 worker 在最终 strict manifest 中再次登记实际写出的文件。
    """
    try:
        from videonote_mcp.export import export_transcript

        default_formats = resolve_default_export_formats()
        if not default_formats or not transcript:
            return {}
        exported = export_transcript(
            transcript,
            formats=default_formats,
            out_dir=NOTE_OUTPUT_DIR / task_id / "gen",
            task_id=task_id,
        )
        return exported if isinstance(exported, dict) else {}
    except Exception as exc:
        logger.warning(f"自动导出失败 task_id={task_id}: {sanitize_error_text(exc)}")
        return {}


def _future_is_reserved(future: Future) -> bool:
    """返回 Future 是否持有普通任务的并发预占名额。"""
    # 用 `is True` 而不是 truthiness：unittest.mock.Mock 的任意未知属性本身
    # 也是真值，不能让测试替身被误算成 reservation。
    return getattr(future, _CONCURRENCY_RESERVED_ATTR, None) is True


def _future_is_running(future: Future) -> bool:
    """安全读取 Future.running()，避免测试替身的 Mock 属性污染计数。"""
    try:
        return future.running() is True
    except Exception:
        return False


def _future_is_batch(future: Future) -> bool:
    """返回 Future 是否明确属于 batch 提交。"""
    # 只把明确写入的 True 当成 batch；旧 Future/测试替身没有该属性时
    # 继续走 running() 兜底，避免悄悄放过旧式普通任务。
    return getattr(future, _CONCURRENCY_BATCH_ATTR, None) is True


def _active_task_count_locked() -> int:
    """在 `_tasks_lock` 已持有时计算并发容量占用。"""
    active = 0
    for future in _task_futures.values():
        # Batch Future 明确由线程池排队，不占普通任务的 admission 名额，
        # 即使它已经 running 也不能阻塞 ordinary admission。
        if _future_is_batch(future):
            continue
        # 普通任务由 reservation 覆盖排队及执行全生命周期；旧式未标记
        # Future/测试 fake 没有 reservation 时，按 running() 兼容计数。
        if _future_is_reserved(future) or _future_is_running(future):
            active += 1
    return active


def _concurrency_error(active: int) -> ValueError:
    return ValueError(
        f"已有 {active} 个任务在同时执行（上限 {_MAX_WORKERS}）：请先等其中一些完成"
        f"（或 task(action='cancel') 取消）再提交。"
    )


def _guard_concurrency() -> None:
    """并发门禁：普通提交达到 `VIDEONOTE_MAX_WORKERS` 时拒绝新任务。

    该函数保留给调用方/回归测试做只读检查；真正的提交必须使用
    `_submit_registered_task`，在同一把 `_tasks_lock` 内完成检查、reservation、
    `_pool.submit()` 与 Future/Event 登记，避免 check-then-act 竞态。普通任务
    reservation 覆盖排队和执行整个生命周期；batch_generate_notes 仍显式旁路，
    让超出 worker 数的批量条目由线程池排队。
    """
    if getattr(_batch_ctx, "bypass_guard", False):
        return
    with _tasks_lock:
        active = _active_task_count_locked()
    if active >= _MAX_WORKERS:
        raise _concurrency_error(active)


def _submit_registered_task(task_id: str, cancel_event: threading.Event, **params) -> Future:
    """原子完成任务 admission、线程池提交和注册表登记。

    普通任务在锁内预占名额，防止两个调用线程同时通过门禁；batch 任务由
    thread-local 旁路标志控制，不预占并发名额，以保留「提交全部、由线程池排队」
    的批量语义。
    """
    bypass_guard = bool(getattr(_batch_ctx, "bypass_guard", False))
    original_url = str(params.get("video_url") or "")
    source_input = original_url
    replay_key = None
    if original_url.lower().startswith(("http://", "https://")):
        source_input = public_replay_url(original_url)
        if params.get("platform") == "xiaohongshu" and source_input != original_url:
            replay_key = _share_key(task_id, source_input)
    with _tasks_lock:
        if not bypass_guard:
            active = _active_task_count_locked()
            if active >= _MAX_WORKERS:
                raise _concurrency_error(active)

        # Persist the source before the worker starts, so queued/failed tasks remain understandable.
        _atomic_write_json(NOTE_OUTPUT_DIR / task_id / "source.json", {
            "kind": "segment" if "segment" in params else "material" if params.get("material_only") else "note",
            "platform": params.get("platform") or "generic",
            "input": source_input,
        })
        _task_events[task_id] = cancel_event
        try:
            future = _pool.submit(_run_note_task, task_id, cancel_event, **params)
        except Exception:
            _task_events.pop(task_id, None)
            raise

        try:
            setattr(future, _CONCURRENCY_BATCH_ATTR, bypass_guard)
            setattr(future, _CONCURRENCY_RESERVED_ATTR, not bypass_guard)
            # 自定义/测试 executor 可能同步返回已完成 Future；此时没有 worker
            # finally 可负责释放 reservation，直接视为已释放。真实线程池 Future
            # 在 callable 的 finally 完成前不会 done。
            if future.done() is True:
                setattr(future, _CONCURRENCY_RESERVED_ATTR, False)
        except Exception:
            # Future 是 concurrent.futures.Future（带 __dict__）；若第三方替身
            # 禁止属性写入，仍不阻断任务提交，running() 兼容计数会兜底。
            pass
        _task_futures[task_id] = future
        if replay_key:
            _signed_shares.put(replay_key, original_url)
        return future


def _rollback_unsubmitted_task(task_id: str, original_error: Optional[BaseException] = None) -> Dict[str, Any]:
    """撤销已创建但尚未可靠提交到线程池的任务。

    ``generate_note`` / ``prepare_note_material`` 会先创建任务目录、状态文件和
    全局索引，再提交后台 Future。若 admission、参数准备或线程池提交失败，不能
    把这些半成品留给 ``list_tasks`` / ``task``，否则会形成永远排队的幽灵任务。
    清理本身必须是尽力而为，绝不能覆盖触发回滚的原始异常；返回并记录结构化
    清理诊断，必要时附加到原始异常的 notes。
    """
    with _tasks_lock:
        future = _task_futures.pop(task_id, None)
        event = _task_events.pop(task_id, None)
        _status_memory.pop(task_id, None)

    if event is not None:
        try:
            event.set()
        except Exception:
            pass
    if future is not None:
        try:
            future.cancel()
        except Exception:
            pass

    try:
        diagnostics = cleanup_task_files(task_id, include_note=True)
        if not isinstance(diagnostics, dict):
            diagnostics = {
                "cleanup_error": f"清理返回了非字典诊断: {type(diagnostics).__name__}"
            }
    except Exception as exc:  # noqa: BLE001 —— 回滚不能覆盖原始异常
        diagnostics = {"cleanup_error": str(exc)}

    failures = bool(diagnostics.get("errors")) or any(
        diagnostics.get(key) for key in ("manifest_error", "index_error", "cleanup_error")
    )
    if failures:
        detail = json.dumps(diagnostics, ensure_ascii=False, default=str)
        logger.error("回滚未提交任务的清理不完整 task_id=%s: %s", task_id, detail)
        if original_error is not None:
            try:
                original_error.add_note(f"任务回滚清理诊断: {detail}")
            except Exception:
                pass
    return diagnostics


def _index_step_task(task_id: str, kind: str, title: str = "") -> None:
    """任务写入全局索引（generate_note / prepare_note_material / 步骤任务共用），让 list_tasks 能看见。

    名字保留「step」历史（曾是步骤任务专用）：#127 A1 后 note/material 提交时也先入索引。
    """
    try:
        from app.db.video_task_dao import insert_video_task

        insert_video_task(
            video_id=task_id,
            platform=kind,
            task_id=task_id,
            title=title or kind,
            status="PENDING",
            note_dir=str(NOTE_OUTPUT_DIR / task_id),
        )
    except Exception as exc:  # noqa: BLE001 —— 必需的生命周期索引失败时交给提交回滚处理
        logger.warning(f"任务入索引失败 task_id={task_id}: {sanitize_error_text(exc)}")
        raise


def _local_video_exists(video_url: str) -> bool:
    """本地路径 / file:// 是否是存在的文件（generate_note / prepare_note_material 共用）。

    只认文件不认目录：空串会 coerce 成当前目录（Path("") == Path(".")），
    目录路径也应报「不是视频文件」而非「存在」（docs 审计 H 组）。
    """
    return _coerce_local_path(video_url).is_file()


def _external_paths_allowed() -> bool:
    """数据目录外路径开关（VIDEONOTE_ALLOW_EXTERNAL_PATHS，默认关，#142 A1）。

    MCP 工具面可被 Agent 以任意输入驱动：本地文件输入会经转写把内容原样返回给
    Agent（不可信内容/prompt 注入场景 = 本地文件外泄通道），输出目录可写到任意
    位置。默认只允许数据目录内路径，越界调用报错并指明放行开关；开关打开后回到
    「只提示不拦截」（docs/05 #45/#99 口径——放行即用户显式意图）。
    """
    return env_bool("VIDEONOTE_ALLOW_EXTERNAL_PATHS", False)


def _destructive_cleanup_allowed() -> bool:
    """全局清理 include_config/include_models 门禁（VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP，默认关，#142 A1）。

    清理 config/（LLM key / cookie / 转写设置）与 models/（已下载模型）不可逆——
    被注入的 Agent 可直接清空用户凭据与模型。默认拒绝执行（dry_run 如实标注将
    拒绝），env 显式放行后仍受运行中任务 / 下载中模型 / 越界目录三层守卫约束。
    """
    return env_bool("VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP", False)


def _local_path_policy() -> LocalPathPolicy:
    return LocalPathPolicy(DATA_DIR, allow_external=_external_paths_allowed())


def _inside_data_dir(p: Path) -> bool:
    return _local_path_policy().contains(p)


def _guard_data_boundary(p: Path, what: str) -> None:
    _local_path_policy().guard(p, what)


def _guard_remote_url(url: str, platform: str) -> None:
    """非本地平台入口统一 SSRF 校验（#133 A1）。

    #132 A1 只在 generic/youtube 下载器内部校验——显式传 platform=bilibili/
    kuaishou/douyin 时，下载器/短链解析直接对 URL 发出站请求（yt-dlp
    extract_info / requests.head），恶意/被注入的 agent 可打内网/云元数据
    （169.254.169.254）。本地路径已在上游分流（local 分支），不在此校验。
    """
    if platform != "local":
        assert_public_http_url(url)


def _resolve_default_provider_id() -> Optional[str]:
    return preferences.default_provider(get_app_config())


def _default_model(provider_id: Optional[str]) -> Optional[str]:
    return preferences.default_model(get_app_config(), provider_id, get_models_by_provider)


def _default_style() -> str:
    return get_app_config().get("default_style") or env_or("VIDEONOTE_DEFAULT_STYLE") or "detailed"


_SENSITIVE_VIA_MCP = (
    "API key / Cookie / HF token 不能经 MCP 工具传入（会进对话上游）。"
    "请在本会话终端执行：`! videonote providers set <id> --api-key '...'` "
    "或 `! videonote login bilibili` / `! videonote login douyin` / `! videonote setup`。"
)


def _detect_platform(url: str) -> str:
    """从 URL / 本地路径识别平台（与 pipeline.detect_platform 一致）。

    未知 URL 返回 `"generic"`（走 yt-dlp 通用提取）；空 url 仍 raise ValueError。
    yt-dlp 也失败时，任务层用 handoff 提示让 Agent 接手。
    """
    return pipeline.detect_platform(url)


_TRANSCRIPT_DEFAULT_SEGMENTS = 50

# ---------- MCP 工具 ----------


def _task_video_settings(config, use_video_model, *, agent_can_view_video=True):
    # A saved model is only a fallback. Do not load or validate it for agent handoff.
    from app.video_providers import VideoSettings

    if agent_can_view_video and not use_video_model:
        return VideoSettings()
    settings = video_settings(config)
    if settings.deployment == "grid":
        raise ValueError("尚未配置辅助视频模型。请运行 videonote setup → 视频理解 → 辅助模型，选择 WeMM、Gemini 或支持视频输入的服务。")
    if not agent_can_view_video and settings.gateway:
        raise ValueError("当前辅助协议只接收图文或字幕。请在 videonote setup → 视频理解 → 辅助模型选择 WeMM、Gemini 或支持 MP4 的视频协议。")
    return settings


def _media_options(mode, visual, screenshot=False, *, use_video_model=False, agent_can_view_video=True):
    config = get_app_config()
    mode = resolve_media_mode(config, mode)
    if mode == "speed" and (visual or screenshot):
        raise ValueError("speed 仅使用文字，不能同时要求截图或视频理解")
    if mode == "quality" and visual is False and not screenshot:
        raise ValueError("quality 与 video_understanding=False 冲突")
    if mode == "auto" and visual is None:
        if _resolve_bool_config("video_understanding", "VIDEONOTE_VIDEO_UNDERSTANDING", False):
            visual = True
    options = {"media_mode": mode, "video_understanding": visual, "video_settings": None}
    if mode == "speed" or (visual is False and not screenshot):
        return options
    if not agent_can_view_video:
        # Auto may finish from captions alone. Resolve the captured profile
        # only once the planner needs video, before downloading it.
        def resolve_fallback():
            return _task_video_settings(config, use_video_model, agent_can_view_video=False)

        options["video_fallback"] = resolve_fallback
    else:
        options["video_settings"] = _task_video_settings(config, use_video_model)
    return options


@mcp.tool(title="后备模型生成单篇笔记", annotations=schema.SUBMIT)
def generate_note(
    video_url: schema.Source,
    platform: schema.Platform = None,
    quality: schema.Quality = "medium",
    provider_id: schema.Provider = None,
    model_name: schema.Model = None,
    format: schema.Formats = None,
    style: schema.NoteStyle = None,
    screenshot: schema.Screenshot = None,
    link: schema.Links = False,
    video_understanding: schema.Visual = None,
    video_interval: schema.Interval = None,
    grid_size: schema.Grid = None,
    notes_dir: schema.NotesDir = None,
    extras: schema.Extras = None,
    include_comments: schema.Comments = None,
    comments_limit: schema.CommentsLimit = None,
    media_mode: schema.MediaMode = None,
    intent: schema.Intent = "",
    use_video_model: schema.VideoModel = False,
) -> str:
    """用已配置的后备 LLM 为单个视频生成 Markdown，可能上传素材并产生费用。
    默认由当前 Agent 写笔记时用 prepare_note_material。播放列表批量生成用 batch_generate_notes。
    返回 task_id 和 PENDING。用 task 查询，成功后读取 result.markdown 和 note_dir，勿重复提交。
    """
    video_url = share_url(video_url)
    # 先做平台检测/handoff/本地校验——handoff 和「本地文件不存在」不需要 provider
    # （docs 审计 H 组：此前 provider 解析在前，unsupported 链接也会先撞 provider 报错）
    if platform is None:
        platform = _detect_platform(video_url)
    if platform == "unsupported":
        # 仅显式传 platform="unsupported" 时触发 handoff（detect_platform 现在返回 "generic"）
        return json.dumps(pipeline.handoff_result(video_url), ensure_ascii=False)
    if platform == "local":
        if not _local_video_exists(video_url):
            raise ValueError(f"本地文件不存在: {video_url}")
        video_url = str(_coerce_local_path(video_url))
        # 本地文件入口边界（#142 A1）：默认只允许数据目录内文件，防本地文件外泄
        _guard_data_boundary(Path(video_url), "本地视频路径")
    # SSRF 入口校验（#133 A1）：显式 platform=bilibili/kuaishou/douyin 曾绕过
    # 下载器内部的 #132 A1 检查（url_parser 短链解析另已内置守卫）
    _guard_remote_url(video_url, platform)
    _check_style_and_format(style, format or [])
    _check_grid_size(grid_size)
    try:
        q = DownloadQuality(quality)
    except ValueError:
        raise ValueError(f"quality 必须为 fast / medium / slow，收到: {quality}")
    # 默认解析分支（#52）只返回已填 key 的供应商，无须重复校验；
    # 显式 provider_id 则校验 key 已填（#133 B1）——否则空 key 的内置行
    # （openai/groq seed）显式传入会在下载+转写全跑完后才在 SUMMARIZING 报
    # 「API Key 未配置」，浪费整轮流水线。与 _preflight_provider 的 key 口径
    # 一致（provider 存在 + key 非空 + 不含 `*`）；模型检查不在这里做——
    # model_name 可显式传入（health_check 工具无此参数，才连带检查模型）。
    _explicit_provider = bool(provider_id)
    if not provider_id:
        provider_id = _resolve_default_provider_id()
    if not provider_id:
        raise ValueError(
            "需要 provider_id。用 get_config 查看已配置的供应商。可用 update_config 保存 default_provider_id。"
            "缺少凭证时由用户在本机运行 videonote setup。"
        )
    if _explicit_provider:
        try:
            _prow = ProviderService.get_provider_by_id(provider_id)
        except Exception as exc:
            raise ValueError(f"读取供应商失败: {sanitize_error_text(exc)}") from exc
        if not _prow:
            raise ValueError(f"供应商不存在: {provider_id}")
        if not _prow.get("enabled", True):
            raise ValueError(f"供应商 {provider_id} 已停用，请选择已启用的供应商")
        _pkey = (_prow.get("api_key") or "").strip()
        if not _pkey or "*" in _pkey:
            raise ValueError(
                f"供应商 {provider_id} 的 key 为空：请用 `! videonote providers set {provider_id} --api-key '...'`"
                "（不要经 MCP 传 key）"
            )

    if not model_name:
        model_name = _default_model(provider_id)
    if not model_name:
        raise ValueError(
            f"供应商 {provider_id} 还没有可用模型。用 get_config(provider_id=...) 探测，"
            "本次传 model_name，持久保存用 update_config 设置 default_provider_id 和 default_model。"
        )

    # 视频理解默认：参数没传（None）时用 setup「视频理解」 配置的默认（默认关 / 0→6s）；
    # 显式传 False/0/具体秒数仍是显式值，覆盖默认
    if video_interval is None:
        video_interval = _resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 0)
    video_interval = _coerce_int(video_interval or 0, 0, clamp_min=0)  # 下限钳制，避免 0/负值进流水线

    # 弹幕/评论默认：参数没传（None）时用 setup 配置的默认（默认关 / 20 条）
    if include_comments is None:
        include_comments = _resolve_bool_config("include_comments", "VIDEONOTE_INCLUDE_COMMENTS", False)
    if comments_limit is None:
        comments_limit = _resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
    # 显式 comments_limit=0（配 include_comments=True 想限 0 条）不能被 `or 20` 吞掉（#130 A2）
    comments_limit = _coerce_int(comments_limit if comments_limit is not None else 20, 20, clamp_min=1)  # 下限钳制

    # 风格/截图默认：参数没传（None）时用 setup「笔记与导出」 配置的默认（默认 detailed / 关）
    if style is None:
        style = _default_style()
    if screenshot is None:
        screenshot = (resolve_media_mode(get_app_config(), media_mode) != "speed"
                      and _resolve_bool_config("default_screenshot", "VIDEONOTE_DEFAULT_SCREENSHOT", False))
    media = _media_options(media_mode, video_understanding, screenshot or "screenshot" in (format or []),
                           use_video_model=use_video_model)

    # 并发检查、预占和提交在 _submit_registered_task 的同一把锁内完成。

    task_id = uuid.uuid4().hex
    try:
        # 提交时先入全局索引（#127 A1）：note 任务运行期/失败后 list_tasks 可见，
        # 不再每次 _write_status 刷「不在全局索引」warning；SUCCESS 时 _save_metadata 再更新 title
        _index_step_task(task_id, platform or "generic")
        _write_status(task_id, TaskStatus.PENDING, message="任务排队中")
        notes_dir_out = notes_dir or get_app_config().get("notes_dir") or os.environ.get("VIDEONOTE_NOTES_DIR") or None
        # 输出目录与输入文件同口径：file:// URI 先规整，否则 Path("file:///…") 会在 CWD 下建字面 `file:` 目录
        if notes_dir_out is not None:
            notes_dir_out = str(_coerce_local_path(notes_dir_out))
            # 输出目录边界（#142 A1）：数据目录外默认拒绝（原 #99 只告警，扫描判定不够）
            _guard_data_boundary(Path(notes_dir_out), "便携笔记输出目录（notes_dir）")
        # 开关放行后：便携笔记可写数据目录外（用户显式意图），只提示不拦截（docs/05 #45）
        if notes_dir_out and not Path(notes_dir_out).resolve().is_relative_to(DATA_DIR.resolve()):
            logger.warning("generate_note 便携笔记输出到数据目录外: %s", notes_dir_out)
        # 布尔开关并入 format 列表：screenshot/link=True 时自动追加对应 format 项
        # （否则 prompt 不注入标记指令 → LLM 不输出标记 → 视频白下载但笔记无图，#120）
        _format = list(format or [])
        if screenshot and "screenshot" not in _format:
            _format.append("screenshot")
        if link and "link" not in _format:
            _format.append("link")
        params = dict(
            video_url=video_url,
            platform=platform,
            quality=q,
            model_name=model_name,
            provider_id=provider_id,
            link=link,
            screenshot=screenshot,
            _format=_format,
            style=style,
            extras=extras,
            include_comments=include_comments,
            comments_limit=comments_limit,
            intent=intent,
            **media,
            video_interval=video_interval,
            grid_size=grid_size or [],
            notes_dir=notes_dir_out,
        )
        cancel_event = threading.Event()
        _submit_registered_task(task_id, cancel_event, **params)
    except Exception as exc:
        _rollback_unsubmitted_task(task_id, original_error=exc)
        raise
    logger.info(f"已提交任务 task_id={task_id} platform={platform} model={model_name}")
    return json.dumps(
        {"task_id": task_id, "status": "PENDING", "platform": platform, "model_name": model_name},
        ensure_ascii=False,
    )


@mcp.tool(title="准备转写和笔记素材", annotations=schema.SUBMIT)
def prepare_note_material(
    video_url: schema.Source,
    platform: schema.Platform = None,
    video_understanding: schema.Visual = None,
    video_interval: schema.Interval = None,
    grid_size: schema.Grid = None,
    include_comments: schema.Comments = None,
    comments_limit: schema.CommentsLimit = None,
    media_mode: schema.MediaMode = None,
    intent: schema.Intent = "",
    use_video_model: schema.VideoModel = False,
    agent_can_view_video: schema.CanViewVideo = True,
) -> str:
    """整片转写或由当前 Agent 写笔记的首选。优先使用字幕，无需总结模型。仅问某一步或时刻时用 inspect_video_segment。
    只能看图或文字时传 agent_can_view_video=false。需要画面时可能调用辅助模型，远程上传和费用须获授权。
    返回 task_id，轮询 task 后读取 result.transcript、video_path 和 visual_analysis。写完笔记后必须调用
    task(task_id, action="rename", title="笔记标题") 保存名称。
    """
    from app.services.segment_intent import target

    video_url = share_url(video_url)
    if (intent and video_understanding is not False and resolve_media_mode(get_app_config(), media_mode) == "auto"
            and target(intent)):
        return inspect_video_segment(video_url=video_url, question=intent, use_video_model=use_video_model,
                                     agent_can_view_video=agent_can_view_video)
    if platform is None:
        platform = _detect_platform(video_url)
    if platform == "unsupported":
        # 仅显式传 platform="unsupported" 时触发 handoff（detect_platform 现在返回 "generic"）
        return json.dumps(pipeline.handoff_result(video_url), ensure_ascii=False)
    if platform == "local":
        if not _local_video_exists(video_url):
            raise ValueError(f"本地文件不存在: {video_url}")
        video_url = str(_coerce_local_path(video_url))
        # 本地文件入口边界（#142 A1）：默认只允许数据目录内文件，防本地文件外泄
        _guard_data_boundary(Path(video_url), "本地视频路径")
    # SSRF 入口校验（#133 A1，与 generate_note 同口径）
    _guard_remote_url(video_url, platform)

    # 视频理解（抽帧）默认：参数没传（None）时用 setup「视频理解」 配置的默认（默认关 / 0→6s）；
    # 显式传 False/0/具体秒数仍是显式值，覆盖默认
    if video_interval is None:
        video_interval = _resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 0)
    video_interval = _coerce_int(video_interval or 0, 0, clamp_min=0)  # 下限钳制，避免 0/负值进流水线

    # 弹幕/评论默认：参数没传（None）时用 setup 配置的默认（默认关 / 20 条）
    if include_comments is None:
        include_comments = _resolve_bool_config("include_comments", "VIDEONOTE_INCLUDE_COMMENTS", False)
    if comments_limit is None:
        comments_limit = _resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20)
    # 显式 comments_limit=0 不能被 `or 20` 吞掉（#130 A2）
    comments_limit = _coerce_int(comments_limit if comments_limit is not None else 20, 20, clamp_min=1)  # 下限钳制

    media = _media_options(media_mode, video_understanding, use_video_model=use_video_model,
                           agent_can_view_video=agent_can_view_video)
    # 并发检查、预占和提交在 _submit_registered_task 的同一把锁内完成。
    _check_grid_size(grid_size)

    task_id = uuid.uuid4().hex
    try:
        # 提交时先入全局索引（#127 A1）：material 任务运行期/失败后 list_tasks 可见
        _index_step_task(task_id, platform or "generic")
        _write_status(task_id, TaskStatus.PENDING, message="任务排队中")
        params = dict(
            video_url=video_url,
            platform=platform,
            material_only=True,
            include_comments=include_comments,
            comments_limit=comments_limit,
            intent=intent,
            **media,
            video_interval=video_interval,
            grid_size=grid_size or [],
        )
        cancel_event = threading.Event()
        _submit_registered_task(task_id, cancel_event, **params)
    except Exception as exc:
        _rollback_unsubmitted_task(task_id, original_error=exc)
        raise
    logger.info(f"已提交素材任务 task_id={task_id} platform={platform}")
    return json.dumps(
        {"task_id": task_id, "status": "PENDING", "kind": "material", "platform": platform},
        ensure_ascii=False,
    )


@mcp.tool(title="定位或回看视频片段", annotations=schema.SUBMIT)
def inspect_video_segment(
    task_id: Annotated[str, Field(description="复用成功任务的完整 ID。与 video_url 二选一，确认整片下载时传待确认的片段任务 ID。")] = "",
    start: Annotated[float | None, Field(description="片段起点，原片秒数。与 end 同传，不与 at 或 step 混用。", ge=0)] = None,
    end: Annotated[float | None, Field(description="片段终点，原片秒数，须大于 start。", gt=0)] = None,
    question: Annotated[str, Field(description="用户的原问题。可据此推断时间或步骤序号，续查时保留，勿包含凭证。", max_length=2000)] = "",
    video_url: Annotated[str, Field(description="首次定位时提供视频链接、单条分享文案或本地文件。已有 task_id 时省略。")] = "",
    at: Annotated[float | None, Field(description="原片中的时间点，单位秒。取前后各 5 秒，不与范围或步骤混用。", ge=0)] = None,
    step: Annotated[int | None, Field(description="从 1 开始的步骤序号。已知具体时间时改用 at 或 start/end。", ge=1)] = None,
    allow_full_download: Annotated[StrictBool, Field(description="仅在 needs_confirmation=true 且用户明确同意后启用，沿用原问题和任务 ID，省略所有范围。")] = False,
    locate_only: Annotated[bool, Field(description="仅定位步骤或小问的时间边界，核对 evidence 后再决定是否取片段。")] = False,
    search_start: Annotated[float | None, Field(description="限定步骤定位的起始秒数，须与 search_end 成对传入。", ge=0)] = None,
    search_end: Annotated[float | None, Field(description="限定步骤定位的结束秒数，须大于 search_start。", gt=0)] = None,
    use_video_model: schema.VideoModel = False,
    agent_can_view_video: schema.CanViewVideo = True,
) -> str:
    """回答局部画面问题。以 video_url 或 task_id 指定来源，再选 at、start/end、step 或可定位的问题。
    只能看图或文字时传 agent_can_view_video=false。返回新 task_id，用 task 轮询后看 result.clips。
    needs_time_range 时核对 locator.candidates。needs_confirmation 时先征得用户同意，禁止擅自整片下载。
    """
    from app.services.segment_intent import target
    from videonote_mcp.segment import SegmentRequest, load_source

    if len(question) > 2000:
        raise ValueError("片段问题太长，最多 2000 字")
    if bool(task_id) == bool(video_url):
        raise ValueError("请提供 video_url 或 task_id，二选一")
    parent = original = ""
    video = audio = None
    if task_id:
        parent = _validate_task_id(task_id)
        if _read_task_status(parent) != "SUCCESS":
            raise ValueError("仅能回看已成功的任务")
        origin, platform, video, audio, original = load_source(NOTE_OUTPUT_DIR, parent, _guard_data_boundary)
        if platform == "xiaohongshu":
            origin = _signed_shares.get(_share_key(parent, origin)) or origin
    else:
        origin = share_url(video_url)
        platform = _detect_platform(origin)
        if platform == "local":
            video = _coerce_local_path(origin)
            _guard_data_boundary(video, "本地视频路径")
            if not video.is_file():
                raise ValueError("本地文件不存在")
            origin = str(video)
        if platform == "xiaoyuzhou":
            raise ValueError("纯音频来源没有画面")
    _guard_remote_url(origin, platform)
    exercise = None
    search_range = None
    if search_start is not None or search_end is not None:
        if search_start is None or search_end is None or allow_full_download:
            raise ValueError("定位时须同时指定 search_start 和 search_end，确认下载时沿用原范围")
        search_range = (search_start, search_end)
    if allow_full_download:
        if not parent or any(x is not None for x in (start,end,at,step)):
            raise ValueError("整片下载只能确认已有待确认任务，不可另指定来源或范围")
        prior = json.loads((NOTE_OUTPUT_DIR / parent / "result.json").read_text(encoding="utf-8"))
        if prior.get("kind") != "segment" or prior.get("needs_confirmation") is not True:
            raise ValueError("该任务没有等待确认的整片下载")
        start, end = prior["start"], prior["end"]
        if prior.get("at") is not None:
            at = prior["at"]
            start = end = None
        elif start is None and end is None:
            ordinal = prior["ordinal"]
            step = ordinal.get("step")
            exercise = tuple(ordinal["exercise"]) if ordinal.get("exercise") else None
            locate_only = prior.get("locate_only", False)
            if ordinal.get("search_range"):
                search_range = tuple(ordinal["search_range"])
    elif all(x is None for x in (start,end,at,step)):
        # A question may mention a moment within a deliberately wider saved clip.
        if parent and (use_video_model or not agent_can_view_video) and not locate_only and search_range is None:
            prior = json.loads((NOTE_OUTPUT_DIR / parent / "result.json").read_text(encoding="utf-8"))
            if prior.get("kind") == "segment" and prior.get("clips") and not prior.get("needs_confirmation"):
                start, end = prior["start"], prior["end"]
        if start is None:
            inferred = target(question)
            start, end, at, step = (inferred.get(k) for k in ("start","end","at","step"))
            exercise = inferred.get("exercise")
    if at is not None:
        if any(x is not None for x in (start,end,step)) or not math.isfinite(at) or at < 0:
            raise ValueError("at 须为非负秒数，与时间范围、步骤互斥")
        start, end = max(0, at-5), at+5
    request = SegmentRequest(parent, start, end, question, video, audio, original,
                             step=step, at=at, confirmed=allow_full_download, exercise=exercise,
                             locate_only=locate_only, search_range=search_range)
    settings = _task_video_settings(get_app_config(), use_video_model and not locate_only,
                                    agent_can_view_video=locate_only or agent_can_view_video)
    if exercise:
        title = f"第 {exercise[0]} 题第 {exercise[1]} 问"
    else:
        title = f"定位第 {step} 步" if step else f"片段回看 {start:g}–{end:g} 秒"
    child = uuid.uuid4().hex
    try:
        _index_step_task(child, platform, title)
        _write_status(child, TaskStatus.PENDING, message="任务排队中")
        _submit_registered_task(child, threading.Event(), video_url=origin, platform=platform,
                                segment=request, video_settings=settings)
    except Exception as exc:
        _rollback_unsubmitted_task(child, original_error=exc)
        raise
    return json.dumps({"task_id": child, "source_task_id": parent, "kind": "segment", "status": "PENDING"})


def _stage_label(status: str) -> str:
    """状态枚举 → 人类可读阶段（Agent 轮询汇报用，如「转写中，已 3 分钟」）。

    未知状态原样返回（不抛错）；配合 task 状态分支的 stage 字段使用。
    """
    return {
        "PENDING": "排队中",
        "INITIALIZING": "准备中",
        "PARSING": "解析中",
        "DOWNLOADING": "下载中",
        "ANALYZING": "片段分析中",
        "TRANSCRIBING": "转写中",
        "SUMMARIZING": "总结中",
        "FORMATTING": "格式化中",
        "SAVING": "保存中",
        "SUCCESS": "已完成",
        "FAILED": "失败",
        "CANCELLED": "已取消",
        "NOT_FOUND": "不存在",
        "UNKNOWN": "状态未知",
    }.get(status, status)


def _elapsed_seconds(data: dict, status_file: Path) -> Optional[float]:
    """运行中按当前时间计时，终态按完成时间计时，旧任务用状态文件时间近似。"""
    try:
        started = float(data.get("started_at"))
        if data["status"] in _TERMINAL_STATUSES:
            finished = float(data["finished_at"]) if "finished_at" in data else status_file.stat().st_mtime
        else:
            finished = time.time()
        elapsed = finished - started
        if math.isfinite(elapsed):
            return round(max(0.0, elapsed), 1)
    except (OSError, TypeError, ValueError, OverflowError):
        pass
    return None


def _task_status(task_id: str) -> str:
    """查询任务进度。笔记不附转写，素材任务最多附转写的第一页。"""
    task_id = _validate_task_id(task_id)
    task_dir = NOTE_OUTPUT_DIR / str(task_id)
    status_file = task_dir / "status.json"
    data = None
    status_file_exists = status_file.exists()
    if status_file_exists:
        try:
            data = _valid_status_data(json.loads(status_file.read_text(encoding="utf-8")))
        except Exception:
            data = None
        if data is None:
            # 终态快照在成功落盘后会主动弹出（#123 C9），此时无法安全推断任务是否
            # PENDING；优先回退有效内存快照，否则明确返回 UNKNOWN，而不是让 list/string
            # 等合法 JSON 根类型在下方调用 .get() 抛异常（#148）。
            data = _memory_status_snapshot(task_id)
            if data is None:
                data = {"status": "UNKNOWN", "message": "状态文件无效，无法确认任务终态"}
    else:
        # 缺失文件也先查快照（#127 A5）：_write_status 先写内存快照再写盘，若提交时
        # 首写就失败（磁盘满/只读）任务在跑但 status.json 不存在——直接报 NOT_FOUND
        # 会与 list_tasks 显示的 PENDING 矛盾。快照命中 → 任务在跑，返回快照内容。
        data = _memory_status_snapshot(task_id)
        if data is None:
            return json.dumps(
                {
                    "status": "NOT_FOUND",
                    "stage": "不存在",
                    "elapsed_secs": None,
                    "message": "任务不存在（id 拼错或已被 cleanup）。用 list_tasks 查看。",
                    "task_id": task_id,
                    "result": None,
                },
                ensure_ascii=False,
            )

    status = data["status"]
    elapsed = _elapsed_seconds(data, status_file)
    result = None
    result_error = None
    result_pending = False
    next_range = None
    result_file = task_dir / "result.json"
    if status == "SUCCESS" and result_file.exists():
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
            if not isinstance(result, dict):
                raise ValueError("result.json 必须是 JSON 对象")
            if isinstance(result.get("audio_meta"), dict):
                # 兼容旧任务：历史 result.json 可能含完整 yt-dlp raw_info。
                # 读取时投影而不改写磁盘，避免旧签名 URL 再经 MCP 返回。
                result["audio_meta"] = _public_audio_meta(result["audio_meta"])
            if result:
                # 轻量结果：默认剥掉完整转写/评论，避免一次工具调用灌入数十万 token
                # （prepare_note_material 的转写就是主产物，剥掉后状态查询对它只剩空壳；
                #  要全文走 task(action="transcript")，#138）
                kind = result.get("kind")
                if kind not in ("transcript", "material"):
                    result.pop("transcript", None)
                    result.pop("comments_danmaku", None)
            # raw（whisper 原始 API 响应）恒剥——不管转写保不保留，raw 都可能是数 MB
            tr = result.get("transcript")
            if isinstance(tr, dict):
                tr.pop("raw", None)
                if len(tr.get("segments") or []) > _TRANSCRIPT_DEFAULT_SEGMENTS:
                    tr.update(_transcript_page(tr, 0, _TRANSCRIPT_DEFAULT_SEGMENTS))
                    next_range = tr["meta"]["next_segment_range"]
            if result and result.get("markdown"):
                # 便携笔记模式 markdown 里是 Assets/ 相对引用（相对 note_dir=gen/，见 G2）；
                # base_dir=note_dir 让 Agent 拿到的 markdown 图片可被直接 Read
                result["markdown"] = _absolutize_images(result["markdown"], base_dir=result.get("note_dir"))
            if result and "title" not in result:
                # 补语义标题（旧任务 result 可能无 title；从 audio_meta 兜底）
                am = result.get("audio_meta") or {}
                result["title"] = am.get("title") or ""
        except Exception as e:
            # result.json 损坏（写盘中断/磁盘故障）：status 是 SUCCESS 但内容不可读。
            # 与 status.json 的 #118 快照回退不同，result 无法重建——显式标 result_error，
            # 让 Agent 能区分「成功但内容不可读」与「任务不存在」（#124 A10）
            result = None
            logger.error(f"读取结果文件失败 task_id={task_id}: {sanitize_error_text(e)}")
            result_error = f"结果文件读取失败（可能写盘中断）: {sanitize_error_text(e)}"
    elif status == "SUCCESS":
        # SUCCESS 但 result.json 不存在（结果尚未落盘/被手动删/旧版本任务）：
        # 不静默 result:null——Agent 无法区分「无结果」与「任务失败」（#125 C3）
        result_pending = True

    payload = {
        "status": status,
        "stage": _stage_label(status),
        "elapsed_secs": elapsed,
        "message": sanitize_error_text(data.get("message", "")),
        "task_id": task_id,
        "result": result,
    }
    if status == "FAILED":
        payload["next_steps"] = [
            "停止轮询，检查 message 和 health_check 的失败项。修复后用原始输入重新提交失败条目，"
            "不要重提已成功的条目。重试可能产生新的下载或模型费用，须符合用户授权。"
        ]
    if status == "SUCCESS" and isinstance(result, dict):
        # The index owns the display name; renaming never rewrites raw results or source metadata.
        from app.db.video_task_dao import get_task_title

        try:
            title = get_task_title(task_id)
            if title:
                result["title"] = title
        except Exception as exc:
            logger.warning("读取任务名称失败 task_id=%s: %s", task_id, sanitize_error_text(exc))
        if result.get("kind") == "segment" and result.get("clips"):
            payload["next_steps"] = [
                "能直接分析连续视频时用视频工具打开 clips[].path。片内时间加 start 即原片秒数。"
                "区分自己看到的内容和 visual_analysis 中的辅助模型结果。不要用拼图或单帧推断过程。"
            ]
            if result.get("analysis_by") == "agent" and not result.get("video_model_requested"):
                payload["next_steps"].append(
                    "只能看图片、读文字或无法打开视频时，直接复用片段调用辅助模型 "
                    f"inspect_video_segment(task_id='{task_id}', agent_can_view_video=False, question=原问题)。"
                    "远程服务可能上传视频并收费，须符合用户授权。"
                )
            elif result.get("video_model_requested"):
                payload["next_steps"].append("辅助分析未覆盖的片段请标明未核实。若无法直接看视频，请检查辅助模型配置。")
        if result.get("kind") == "material":
            payload["next_steps"] = [
                "读取素材并撰写笔记；写完后根据内容拟定简短具体的语义任务名（优先采用笔记标题），"
                f"调用 task(task_id='{task_id}', action='rename', title='语义任务名') 回写名称，再向用户交付。"
            ]
            if result.get("video_path"):
                payload["next_steps"].append("优先使用 visual_analysis 中已核实的内容。只有能直接查看视频时才自行分析 video_path，勿根据拼图推断过程。")
        if next_range:
            payload.setdefault("next_steps", []).insert(0, (
                f"当前转写只含首页。用 task(task_id='{task_id}', action='transcript', "
                f"segment_range='{next_range}') 继续，按 meta.next_segment_range 读到末页再总结全片。"
            ))
    if status == "ANALYZING" and "正在准备片段" in payload["message"]:
        payload["stage"] = "准备片段中"
    if status == "DOWNLOADING" and "授权" in payload["message"]:
        try:
            written = sum(p.stat().st_size for p in (task_dir / "raw").iterdir() if p.is_file() and not p.is_symlink())
            payload["message"] += f"，当前已写入 {written / 1024**2:.2f} MiB"
        except OSError:
            pass
    if isinstance(result, dict) and result.get("needs_time_range"):
        payload["stage"] = "等待核对时间范围"
        payload["needs_time_range"] = True
        payload["next_steps"] = [
            "查看 locator.candidates 的时间和语音线索，必要时请用户补充时间。"
            f"确认范围后调用 inspect_video_segment(task_id='{task_id}', start=起点秒数, end=终点秒数, question=原问题)。"
            "只能看图或文字时同时传 agent_can_view_video=False。"
        ]
        if result.get("locator", {}).get("preview_sheet"):
            payload["next_steps"].insert(0, "查看 locator.preview_sheet 的时间标记，可用候选的 play_url 回到对应分 P 核对。")
    if isinstance(result, dict) and result.get("needs_confirmation"):
        payload["stage"] = "等待确认整片下载"
        payload["needs_confirmation"] = True
        payload["next_steps"] = [
            "向用户说明耗时、流量和空间风险并询问是否允许下载整片。只有明确同意后，"
            f"调用 inspect_video_segment(task_id='{task_id}', allow_full_download=True, question=原问题)。"
            "只能看图或文字时同时传 agent_can_view_video=False。"
        ]
    if result_error:
        payload["result_error"] = result_error
    if result_pending:
        payload["result_pending"] = True
    return json.dumps(payload, ensure_ascii=False)



def _parse_segment_range(spec: str, total: int) -> tuple:
    """解析 segment_range 字符串为 [lo, hi)（0 基，hi 开区间），越界自动钳制。

    支持 "a-b"（a 起 b 止，含 a 不含 b）、"a-"（a 起到末尾）、"-b"（开头到 b）、
    "a"（单段）、"all"（全文）。空 → 前 _TRANSCRIPT_DEFAULT_SEGMENTS 段。
    """
    spec = (spec or "").strip()
    if spec.lower() == "all":
        return (0, total)
    if not spec:
        return (0, min(_TRANSCRIPT_DEFAULT_SEGMENTS, total))
    m = re.fullmatch(r"(\d*)\s*-\s*(\d*)|(\d+)", spec)
    if not m:
        raise ValueError(
            f"segment_range 非法: {spec!r}（支持 'a-b' / 'a-' / '-b' / 'a' / 'all' / 空=前 {_TRANSCRIPT_DEFAULT_SEGMENTS} 段）"
        )
    if m.group(3) is not None:  # 单段
        a = int(m.group(3))
        a = max(0, min(a, total))
        return (a, min(a + 1, total))
    a_str, b_str = m.group(1), m.group(2)
    a = int(a_str) if a_str else 0
    b = int(b_str) if b_str else total
    a = max(0, min(a, total))
    b = max(a, min(b, total))
    return (a, b)


def _load_task_transcript(task_id: str) -> Optional[dict]:
    """读任务的转写 dict（{language, full_text, segments}）；无转写/未成功返回 None。

    规范来源：gen/transcript.json（note.py 每次成功都会写）；缺失则退 result.json。
    供 task(action='transcript') 工具与 videonote://task/{id}/transcript Resource 共用（docs/05 #16）。
    只对 SUCCESS 任务返回（#122 A3）：运行中任务转写缓存可能已写（转写完成、
    LLM 总结前），FAILED 任务转写也常留档——docstring 承诺「未成功返回 None」，
    否则 Agent 把失败任务读到的转写当成功产出去向用户汇报。
    """
    task_id = _validate_task_id(task_id)
    if _read_task_status(task_id) != "SUCCESS":
        return None
    result = read_transcript(NOTE_OUTPUT_DIR / task_id)
    if result.cache_error:
        logger.warning("%s", sanitize_error_text(result.cache_error))
    return result.transcript


@mcp.resource("videonote://templates", title="内置导出模板", mime_type="application/json")
def templates_resource() -> str:
    """列出独立 LaTeX/Typst 模板；无需 Skills。"""
    from videonote_mcp.export.templates import template_catalog

    return json.dumps(template_catalog(), ensure_ascii=False)


@mcp.resource("videonote://templates/{template_id}", title="模板配套文件", mime_type="application/json")
def template_resource(template_id: str) -> str:
    """按白名单 ID 列文件；用 process_media(action='template', template_file=...) 读取源码。"""
    from videonote_mcp.export.templates import access_template

    return json.dumps(access_template(template_id), ensure_ascii=False)


@mcp.resource("videonote://help/export", title="离线多格式导出指南", mime_type="text/markdown")
def export_guide_resource() -> str:
    """从底稿到字幕/LaTeX/Typst 的随包指引；不依赖读取 GitHub。"""
    from videonote_mcp.export.templates import export_guide

    return export_guide()


@mcp.resource(
    "videonote://task/{task_id}/transcript",
    title="任务转写文本",
    description="读取任务转写（带时间轴的纯文本，agent 可直接读）。任务未成功/无转写时返回错误说明。",
    mime_type="text/plain",
)
def transcript_resource(task_id: str) -> str:
    """MCP Resource：按任务读转写全文（带时间轴文本，非 JSON）。

    工具面收敛（docs/05 #16）：Agent 读转写走 Resource（文本直读），
    task 的 transcript 分支保留用于分段切片/结构化场景。
    """
    try:
        task_id = _validate_task_id(task_id)
    except Exception as e:
        return f"task_id 无效: {e}"
    transcript = _load_task_transcript(task_id)
    if not transcript:
        return f"该任务没有可读转写（{_transcript_unavailable_reason(task_id)}）"
    segments = transcript.get("segments") or []
    if not segments:
        return transcript.get("full_text") or ""
    lines = []
    for seg in segments:
        start = seg.get("start") or 0
        mm, ss = int(start // 60), int(start % 60)
        hh, mm = divmod(mm, 60)
        stamp = f"{hh:02d}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"
        speaker = seg.get("speaker")
        prefix = f"[{speaker}] " if speaker else ""
        lines.append(f"{stamp} - {prefix}{seg.get('text', '').strip()}")
    return "\n".join(lines)


def _transcript_page(transcript: dict, lo: int, hi: int) -> dict:
    """状态预览与按段读取保持相同的切片和续读语义。"""
    segments = transcript.get("segments") or []
    full_text = transcript.get("full_text") or ""
    total = len(segments)
    selected = segments[lo:hi]
    partial = (lo, hi) != (0, total)
    text = " ".join(seg.get("text", "") for seg in selected) if partial else full_text
    return {
        "segments": selected,
        "full_text": text,
        "meta": {
            "total_segments": total,
            "returned_segments": len(selected),
            "total_chars": len(full_text),
            "returned_chars": len(text),
            "truncated": partial,
            "next_segment_range": f"{hi}-{min(hi + _TRANSCRIPT_DEFAULT_SEGMENTS, total)}" if hi < total else None,
        },
    }


def _task_transcript(task_id: str, segment_range: str = "") -> str:
    """读取已完成任务的转写文本（不耗 LLM，从磁盘按需取，避免撑爆 context）。

    - `segment_range` 空（默认）：只返回前 50 段（meta.truncated=true 时用 `"50-"` / `"all"` 续取）；
    - `"all"`：全文；`"0-50"` / `"50-"` / `"150-200"` 按段切片。
    返回 `{task_id, ok, language, segments, full_text, meta:{total_segments,
    returned_segments, total_chars, returned_chars, truncated}}`。任务未成功/无转写时
    `ok:false`。"""
    task_id = _validate_task_id(task_id)

    # 规范来源：gen/transcript.json（note.py 每次成功都会写）；缺失则退 result.json
    transcript = _load_task_transcript(task_id)
    if not transcript:
        status = _read_task_status(task_id)
        return json.dumps(
            {
                "task_id": task_id,
                "ok": False,
                "status": status,
                "message": f"该任务没有可读转写（{_transcript_unavailable_reason(task_id)}）",
            },
            ensure_ascii=False,
        )

    try:
        lo, hi = _parse_segment_range(segment_range, len(transcript.get("segments") or []))
    except ValueError as e:
        return json.dumps(
            {"task_id": task_id, "ok": False, "status": _read_task_status(task_id), "message": sanitize_error_text(e)},
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "task_id": task_id,
            "ok": True,
            "language": transcript.get("language"),
            **_transcript_page(transcript, lo, hi),
        },
        ensure_ascii=False,
    )


def _task_cancel(task_id: str) -> str:
    """取消一个进行中/排队的笔记生成任务（协作式：在下一阶段边界生效，LLM 总结时每 chunk 检查）。

    返回 {ok, task_id, status, message?}。
    """
    task_id = _validate_task_id(task_id)
    with _tasks_lock:
        future = _task_futures.get(task_id)
        event = _task_events.get(task_id)
    if event is None:
        return json.dumps(
            {"ok": False, "task_id": task_id, "status": "NOT_FOUND", "message": "任务不存在或已结束"},
            ensure_ascii=False,
        )
    # 排队中：future.cancel() 可释放 worker 槽；运行中：靠 event 协作式停止（下一阶段边界）
    cancelled = False
    if future is not None and not future.done():
        cancelled = future.cancel()
    event.set()
    if _status_is_terminal(task_id):
        # 任务恰好在取消时到达终态：终态已写，覆盖会变成「已取消且无结果」。
        # 措辞按终态区分（#122 A8）：FAILED 报「任务已失败」——此前一律
        # 「任务已完成」，Agent 收到误以为成功产出了笔记
        try:
            st = json.loads(
                (NOTE_OUTPUT_DIR / str(task_id) / "status.json").read_text(encoding="utf-8")
            ).get("status", "")
        except Exception:
            st = ""
        if st == "FAILED":
            return json.dumps(
                {"ok": True, "task_id": task_id, "status": "DONE",
                 "message": "任务已失败，无需取消"},
                ensure_ascii=False,
            )
        if st == "CANCELLED":
            return json.dumps(
                {"ok": True, "task_id": task_id, "status": "DONE",
                 "message": "任务已取消"},
                ensure_ascii=False,
            )
        logger.info(f"任务已进入终态，取消不生效 task_id={task_id}")
        return json.dumps(
            {"ok": True, "task_id": task_id, "status": "DONE",
             "message": "任务已完成，取消不生效"},
            ensure_ascii=False,
        )
    if cancelled:
        # 排队中（未启动）任务：worker 不会执行，状态由本函数收尾写（无并发写方）
        _write_status(task_id, TaskStatus.CANCELLED, message="任务已取消")
        with _tasks_lock:
            _task_futures.pop(task_id, None)
            _task_events.pop(task_id, None)
        logger.info(f"已取消排队任务 task_id={task_id}")
        return json.dumps({"ok": True, "task_id": task_id, "status": "CANCELLED"}, ensure_ascii=False)
    # 运行中任务：只发协作式取消信号，终态由 worker 在阶段边界收尾写（TaskCancelledError
    # → CANCELLED）。此前 cancel 直接写盘 CANCELLED——检查与写入之间 worker 完成时
    # 把刚写的 SUCCESS 覆盖成「已取消」，而 result.json 已有完整笔记（#121 C5）
    logger.info(f"已发送取消信号 task_id={task_id}")
    return json.dumps(
        {"ok": True, "task_id": task_id, "status": "CANCELLING",
         "message": "取消请求已发送，任务将在下一阶段边界停止"},
        ensure_ascii=False,
    )


def _task_rename(task_id: str, title: str) -> str:
    """Update the index only after the worker has published SUCCESS."""
    from app.db.video_task_dao import update_task_title

    if not isinstance(title, str):
        raise ValueError("任务名须为文本")
    title = title.strip()
    if not title or len(title) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in title):
        raise ValueError("任务名须为 1–120 个字符的单行文本，不能包含控制字符")
    status = _read_task_status(task_id)
    if status != "SUCCESS":
        return json.dumps({
            "ok": False, "task_id": task_id, "status": status,
            "message": "仅支持为成功完成的任务命名；请等待任务成功后再回写名称。",
        }, ensure_ascii=False)
    try:
        updated = update_task_title(task_id, title)
    except Exception as exc:
        raise ValueError(f"保存任务名失败: {sanitize_error_text(exc)}") from exc
    if not updated:
        return json.dumps({
            "ok": False, "task_id": task_id, "status": "NOT_FOUND",
            "message": "任务索引不存在或已清理，名称未保存。",
        }, ensure_ascii=False)
    return json.dumps({"ok": True, "task_id": task_id, "title": title}, ensure_ascii=False)


@mcp.tool(title="查询或管理单个任务", annotations=schema.MODIFY_LOCAL)
def task(
    task_id: Annotated[str, Field(description="提交时返回的完整 ID。遗忘时用 list_tasks 查找。")],
    action: Annotated[Literal["status", "transcript", "cancel", "rename", "media"], Field(description="默认查询状态。其余操作分别读转写、请求取消、改名或取附件。")] = "status",
    segment_range: Annotated[str, Field(description="transcript 专用。默认前 50 段，50-100 为第 51 至 100 段，50- 为其余，all 为全文。")] = "",
    title: Annotated[str, Field(description="rename 必填。成功任务的新名称，单行 1–120 个字符。")] = "",
    clip_index: Annotated[int, Field(description="media 专用。成功片段任务中的片段序号，从 1 开始。", ge=1)] = 1,
    media_type: Annotated[Literal["sheet", "frame", "audio"], Field(description="media 专用。sheet 为时间拼图，frame 为指定帧，audio 为片段音频。")] = "sheet",
    at: Annotated[float | None, Field(description="media_type=frame 时必填，使用原片秒数。", ge=0)] = None,
) -> str:
    """查询进度或读取结果。status 返回阶段、耗时和消息，SUCCESS 时含 result。FAILED 或 CANCELLED 时停止轮询，失败看 next_steps。
    素材状态最多附前 50 段。用 transcript 和 meta.next_segment_range 续读到 null，写文件用 process_media 的 export。
    media 会将附件交给宿主，仅在允许分享时使用。
    rename 只改显示名称。cancel 请求协作式取消，需继续查询直至终态。删除文件用 cleanup。
    """
    task_id = _validate_task_id(task_id)
    if action == "status":
        return _task_status(task_id)
    if action == "media":
        from videonote_mcp.segment_assets import media_content

        if _read_task_status(task_id) != "SUCCESS":
            raise ValueError("仅可读取已成功的片段任务")
        return media_content(NOTE_OUTPUT_DIR / task_id, clip_index, media_type, at, _guard_data_boundary)
    if action == "transcript":
        return _task_transcript(task_id, segment_range=segment_range)
    if action == "cancel":
        return _task_cancel(task_id)
    if action == "rename":
        return _task_rename(task_id, title)
    # schema Literal 已约束 action；直接调用/老客户端仍可能传非法值（#138 入口显式报错）
    raise ValueError(f"action 必须是 status / transcript / cancel / rename / media，收到: {action!r}")


@mcp.tool(title="查找历史任务", annotations=schema.READ_LOCAL)
def list_tasks(
    limit: Annotated[int | None, Field(description="最多返回的任务数。省略返回全部，0 返回空列表。")] = None,
    offset: Annotated[int, Field(description="跳过前几条记录，负数按 0 处理。")] = 0,
) -> str:
    """按创建时间倒序查找本地任务，返回含 task_id、标题、平台、状态和创建时间的数组。
    未知 ID 时先用 limit=20 分页。PENDING 为排队，SUCCESS、FAILED、CANCELLED 为终态。
    同名时按平台和时间区分，已知完整 ID 时直接用 task 查看进度或结果。
    """
    from app.db.video_task_dao import list_tasks as _list

    offset = _coerce_int(offset or 0, 0, clamp_min=0)
    # limit==0 显式「取 0 条」→ 空列表（不再被钳成 1、误导「没有任务」的判断，#127 A6）
    if limit == 0:
        return json.dumps([], ensure_ascii=False)
    limit = _coerce_int(limit, 1, clamp_min=1) if limit is not None else None
    try:
        tasks = _list(limit=limit, offset=offset)
    except Exception as exc:
        raise ValueError(f"读取任务索引失败: {sanitize_error_text(exc)}") from exc
    return json.dumps(tasks, ensure_ascii=False)


def _cleanup_response(result: dict) -> str:
    """保留逐项明细，避免将部分删除或索引更新失败报告为成功。"""
    cleaned = result.get("cleaned") or {}
    result["ok"] = not (
        result.get("errors") or result.get("index_error") or result.get("manifest_error")
        or any(item.get("errors") for item in cleaned.values())
    )
    return json.dumps(result, ensure_ascii=False)


@mcp.tool(title="预览或清理任务文件", annotations=schema.MODIFY_LOCAL)
def cleanup(
    task_id: Annotated[str | None, Field(description="清理单个任务时传完整 ID。省略时预览全局范围，不能与 all_tasks=true 同传。")] = None,
    dry_run: Annotated[StrictBool, Field(description="默认仅预览。核对清单并获用户确认后，显式传 false 才执行删除。")] = True,
    include_note: Annotated[StrictBool, Field(description="仅单任务。连同最终笔记、目录内副本和索引一起删除。")] = False,
    include_config: Annotated[StrictBool, Field(description="仅全局。额外删除数据目录内的配置和凭证，需开启破坏性清理权限。")] = False,
    include_models: Annotated[StrictBool, Field(description="仅全局。额外删除已下载模型，需开启破坏性清理权限且无下载进行。")] = False,
    all_tasks: Annotated[StrictBool, Field(description="全局删除必须为 true，会清空全部任务笔记、素材、缓存和索引。")] = False,
) -> str:
    """先预览再删除。单任务默认保留笔记、截图和索引。全局删除须同时传 all_tasks=true 和 dry_run=false。
    有运行或排队任务时拒绝清理对应范围。配置和模型另需 VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP=1。
    检查 ok 和错误明细。日志和数据目录外的副本会保留。
    """
    # 直接调用 Python 函数会绕过 MCP 的 StrictBool，不允许字符串 "false" 被当作授权。
    if not all(isinstance(flag, bool) for flag in (dry_run, include_note, include_config, include_models, all_tasks)):
        raise ValueError("清理开关必须使用布尔值 true 或 false")
    if task_id is not None:
        if all_tasks:
            raise ValueError("task_id 与 all_tasks=true 不能同时指定")
        if include_config or include_models:
            raise ValueError("include_config/include_models 仅全局清理生效（不传 task_id 时）")
        tid = _validate_task_id(task_id)
        if dry_run:
            data = list_task_files(tid)
            data.setdefault("ok", True)
            with _tasks_lock:
                future = _task_futures.get(tid)
                running = future is not None and not future.done()
            data.update(dry_run=True, include_note=include_note, running=running)
            data["note"] = (
                "预览未删除文件。确认后将删除任务目录、数据目录内已登记的笔记副本与索引。"
                if include_note else
                "预览未删除文件。清理素材时会保留最终笔记、笔记截图与任务索引。"
            )
            if running:
                data["note"] += "任务仍在运行或排队中，暂不能清理。"
            return json.dumps(data, ensure_ascii=False)
        with _tasks_lock:
            future = _task_futures.get(tid)
            if future is not None and not future.done():
                return json.dumps(
                    {
                        "ok": False,
                        "task_id": tid,
                        "error": "任务仍在运行（或排队中）：先 task(action='cancel') 取消，或等待终态后再清理",
                    },
                    ensure_ascii=False,
                )
        return _cleanup_response(cleanup_task_files(tid, include_note=include_note))
    # ---- 全局清理 ----
    if include_note:
        raise ValueError("include_note 仅单任务清理生效（传 task_id 时）")
    if not dry_run and not all_tasks:
        raise ValueError("请指定完整 task_id。全局删除须先预览，确认后传 all_tasks=true 和 dry_run=false")
    # 破坏性清理门禁（#142 A1）：删 key/cookie/转写配置与模型不可逆，默认拒绝执行
    # （dry_run 走预览分支，只标注「将拒绝清理」，与数据根外标注同口径）
    destructive = _destructive_cleanup_allowed()
    if (include_config or include_models) and not destructive and not dry_run:
        return json.dumps(
            {
                "ok": False,
                "error": "删除配置/模型（include_config / include_models）不可逆，需显式授权："
                "设置 VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP=1"
                "（或插件设置 allow_destructive_cleanup）后重试",
            },
            ensure_ascii=False,
        )
    with _tasks_lock:
        running = [tid for tid, f in _task_futures.items() if not f.done()]
    if dry_run:
        # 全部清理目标（含 base 五类）经 cleanup_targets_inside_data_root 判定——
        # 落在数据根外时 dry_run 如实标注「将拒绝清理」（#140 复扫 A1）
        inside = cleanup_targets_inside_data_root()
        would_clean: List = []
        would_keep = ["logs/（运行日志，刻意不清）"]
        for key, label in (
            ("note_results", "note_results/"),
            ("static/screenshots", "static/screenshots/"),
            ("static/cover", "static/cover/"),
            ("covers", "covers/"),
            ("note_cache", "note_cache/"),
        ):
            if inside[key]:
                would_clean.append(label)
            else:
                would_keep.append(f"{label}（数据根外，将拒绝清理）")
        would_clean.append("video_tasks 全局索引")
        if include_config:
            if inside["config"] and destructive:
                would_clean.append("config/（LLM key / cookie / 转写设置）")
            elif inside["config"]:
                would_keep.append("config/（需 VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP=1，将拒绝清理）")
            else:
                would_keep.append("config/（数据根外，将拒绝清理）")
        if include_models:
            if inside["models"] and destructive:
                would_clean.append("models/（已下载模型）")
            elif inside["models"]:
                would_keep.append("models/（需 VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP=1，将拒绝清理）")
            else:
                would_keep.append("models/（数据根外，将拒绝清理）")
        if not include_config:
            would_keep.append("config/")
        if not include_models:
            would_keep.append("models/")
        return json.dumps(
            {
                "ok": True,
                "dry_run": True,
                "running": len(running),
                "running_task_ids": running,
                "would_clean": would_clean,
                "would_keep": would_keep,
                "note": "预览未删除任何文件。全局删除须经用户确认后传 all_tasks=true 和 dry_run=false",
            },
            ensure_ascii=False,
        )
    if running:
        return json.dumps(
            {
                "ok": False,
                "running": len(running),
                "running_task_ids": running,
                "error": f"有 {len(running)} 个进行中/排队任务：先 task(action='cancel') 取消或等终态，再进行全局清理",
            },
            ensure_ascii=False,
        )
    if include_models:
        dl_keys = dl_state.downloading_keys()
        if dl_keys:
            return json.dumps(
                {
                    "ok": False,
                    "downloading_models": dl_keys,
                    "error": f"仍有 {len(dl_keys)} 个模型正在后台下载（{', '.join(dl_keys)}）："
                    "先等下载完成再清 models/，或等下载失败/结束后重试",
                },
                ensure_ascii=False,
            )
    return _cleanup_response(cleanup_all_files(include_config=include_config, include_models=include_models))


def _installed_plugin_version() -> Optional[str]:
    """读本机已装 videonote 插件的 version（marketplace 按 git commit 缓存目录）。

    多个缓存版本时取最近安装的（mtime 最大）；读不到返回 None（非插件方式安装）。
    """
    import glob

    pattern = os.path.expanduser(
        "~/.claude/plugins/cache/videonote/videonote/*/.claude-plugin/plugin.json"
    )
    try:
        hits = sorted(
            glob.glob(pattern),
            key=lambda f: Path(f).stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for p in hits:
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            if data.get("version"):
                return str(data["version"])
        except Exception:
            continue
    return None


def _transcriber_snapshot() -> tuple[dict, dict]:
    """模型目录不可用时仍允许查看配置和其余诊断项。"""
    manager = TranscriberConfigManager()
    cfg = manager.get_config()
    try:
        ready = manager.is_model_ready()
    except OSError as exc:
        ready = {
            "ready": False,
            "transcriber_type": cfg.get("transcriber_type"),
            "model_size": cfg.get("whisper_model_size"),
            "downloading": False,
            "reason": f"无法访问模型目录，请检查 VIDEONOTE_MODEL_DIR 路径及权限。{sanitize_error_text(exc)}",
        }
    return cfg, ready


@mcp.tool(title="检查运行环境和任务容量", annotations=schema.READ_NETWORK)
def health_check(
    need_provider: Annotated[bool, Field(description="后备 LLM 生成笔记前设为 true，检查本地供应商和模型配置。Agent 自写笔记无需开启。")] = False,
    provider_id: Annotated[str | None, Field(description="need_provider=true 时要检查的供应商 ID。省略使用默认供应商。")] = None,
    url: Annotated[str, Field(description="可选视频链接或本地文件。提供时额外解析元数据和时长，可能联网。")] = "",
    platform: schema.Platform = None,
) -> str:
    """首次使用或排障时检查 FFmpeg、ffprobe、数据库、磁盘、转写器和队列。返回 ok、版本、普通任务余量 available_slots 及 checks。
    失败时按 next_steps 处理，不会自动安装依赖。
    仅需解析链接用 inspect_video。读取设置或探测供应商连接用 get_config。
    """
    checks: List[Dict[str, Any]] = []

    for binary, impact in (("ffmpeg", "下载和合并"), ("ffprobe", "时长检测和片段回看")):
        path = shutil.which(binary)
        checks.append({
            "name": binary,
            "ok": path is not None,
            "detail": path or f"未找到 {binary}（{impact}可能失败）",
        })

    db_ok, db_err = True, ""
    try:
        with get_engine().connect():
            pass
    except Exception as e:
        db_ok, db_err = False, sanitize_error_text(e)
    checks.append(
        {"name": "db", "ok": db_ok, "detail": "" if db_ok else f"error: {db_err}"}
    )

    # 加密状态（#140 复扫 A4）：Fernet 不可用时拒绝敏感值写入——如实暴露，便于排障
    from videonote_mcp.crypto import encrypt_status as _crypto_status

    _crypto = _crypto_status()
    checks.append(
        {
            "name": "encryption",
            "ok": _crypto == "fernet",
            "detail": (
                "Fernet 加密正常"
                if _crypto == "fernet"
                else "Fernet key 创建/加密失败，已拒绝敏感值写入——检查 config/ 目录可写性后重试"
            ),
        }
    )

    try:
        usage = shutil.disk_usage(str(DATA_DIR))
        free_gb = usage.free / (1024**3)
        checks.append(
            {
                "name": "disk",
                "ok": free_gb >= _PREFLIGHT_MIN_DISK_GB,
                "detail": f"{free_gb:.1f} GB 可用（最低要求 {_PREFLIGHT_MIN_DISK_GB} GB）",
            }
        )
    except OSError as e:
        checks.append({"name": "disk", "ok": False, "detail": f"无法读取磁盘信息: {sanitize_error_text(e)}"})

    cfg, ready = _transcriber_snapshot()
    checks.append(
        {
            "name": "transcriber",
            "ok": bool(ready["ready"]),
            "detail": (
                f"{ready['transcriber_type']}/{ready['model_size']} 就绪"
                if ready["ready"]
                else f"{ready['transcriber_type']}: {ready['reason']}"
            ),
        }
    )

    if need_provider:
        p_ok, p_detail = _preflight_provider(provider_id)
        checks.append({"name": "provider", "ok": p_ok, "detail": p_detail})

    with _tasks_lock:
        queue_len = len(_task_futures)
        running = sum(_future_is_running(f) for f in _task_futures.values())
        # 普通任务排队时已预占名额。批量任务只占执行线程，不占普通提交名额。
        available = max(0, _MAX_WORKERS - _active_task_count_locked())
    queued = queue_len - running
    queue_ok = available > 0
    queue_detail = f"{running}/{_MAX_WORKERS} 运行中"
    if queued:
        queue_detail += f"（另 {queued} 排队）"
    queue_detail += f"，普通任务可提交 {available} 个"
    checks.append({
        "name": "queue",
        "ok": queue_ok,
        "detail": queue_detail
        + ("" if queue_ok else "（已满，请等任务完成或 task(action='cancel') 取消后再提交）"),
    })

    duration_secs: Optional[float] = None
    if url:
        try:
            from app.services.inspect import inspect_video as _inspect

            info = _inspect(url, platform=platform, local_paths=_local_path_policy())
            if info.get("ok"):
                entries = info.get("entries") or []
                if entries:
                    duration_secs = entries[0].get("duration")
                if info.get("kind") == "multi":
                    checks.append(
                        {
                            "name": "duration",
                            "ok": True,
                            "detail": f"多集共 {info.get('total', len(entries))} 条（默认每集 prepare_note_material 由当前 Agent 写；后备 LLM 才用 batch_generate_notes；只要一集用对应 entries[].url）",
                        }
                    )
                else:
                    checks.append(
                        {"name": "duration", "ok": True, "detail": _fmt_duration(duration_secs)}
                    )
            else:
                checks.append(
                    {
                        "name": "duration",
                        "ok": True,
                        "detail": f"无法预解析时长（{info.get('error', '未知原因')}）；提交后任务内会重试",
                    }
                )
        except Exception as e:
            checks.append(
                {
                    "name": "duration",
                    "ok": True,
                    "detail": f"无法预解析时长（{sanitize_error_text(e)}）；提交后任务内会重试",
                }
            )

    # ---- 元信息（原 health_check 保留字段；扁平 ffmpeg/db/transcriber 已并入 checks[]，#138）----
    # 模型列表与 list_transcriber_models 同源（#128 A6）：遍历 registry 的可见模型
    # 而非硬编码 6 档——否则自定义注册模型在 list 显示已下载、health 永远缺席，
    # 两工具给 Agent 互相矛盾的就绪信号
    from app.transcriber.whisper_models import get_registry

    # 每个模型行区分 downloaded / downloading / failed(+error) / missing：
    # 首次下载大模型被超时/断网打断时，failed 原因不再被吞（docs/05 #34）。
    # 保持历史字段名 size/downloaded，新增 downloading/failed/error（向后兼容）。
    models_error = None
    try:
        models = [
            {
                **dl_state.status_row(s, check_whisper_model_exists(s, "whisper"), key=s),
                "size": s,
            }
            for s in get_registry().visible_model_names()
        ]
    except OSError as exc:
        # 云端引擎也可以使用此诊断，不能把「无法扫描」误报为「模型未下载」。
        models = []
        models_error = f"无法列出本地模型，请检查 VIDEONOTE_MODEL_DIR 路径及权限。{sanitize_error_text(exc)}"
    # 引擎建议：fast-whisper 配 tiny/base 对中文/长视频质量不足（docs/05 #34/#39）。
    # 不做语言自动切换（见 docs/05 #39 评估结论），改为显式提示。
    engine_advice = ""
    if cfg.get("transcriber_type") == "fast-whisper" and cfg.get(
        "whisper_model_size"
    ) in ("tiny", "base"):
        engine_advice = (
            "当前 fast-whisper 模型为 tiny/base，中文内容质量一般。"
            "建议 `! videonote transcriber set --size small`，"
            "或中文优先场景 `! videonote transcriber set --engine funasr`（需安装 funasr 依赖）。"
        )
    # 音频增强可选依赖就绪状态
    import importlib.util

    noisereduce_ok = importlib.util.find_spec("noisereduce") is not None
    pyannote_ok = importlib.util.find_spec("pyannote") is not None
    funasr_ok = importlib.util.find_spec("funasr") is not None
    mlx_ok = importlib.util.find_spec("mlx_whisper") is not None
    keyed_providers = 0
    try:
        for row in ProviderService.get_all_providers() or []:
            key = (row.get("api_key") or "").strip()
            if row.get("enabled", True) and key and "*" not in key:
                keyed_providers += 1
    except Exception:
        keyed_providers = 0
    add_next_steps(checks)
    failed = [c for c in checks if not c["ok"]]
    payload = {
        "ok": not failed,
        "server_version": _SERVER_VERSION,
        "project": project_info(_SERVER_VERSION),
        "plugin_version": _installed_plugin_version(),
        "whisper_models": models,
        "engine_advice": engine_advice,
        "audio_enhance": {
            "enable_preprocess": bool(cfg.get("enable_preprocess")),
            "diarization": bool(cfg.get("diarization")),
            "noisereduce_installed": noisereduce_ok,
            "pyannote_installed": pyannote_ok,
            "funasr_installed": funasr_ok,
            "mlx_whisper_installed": mlx_ok,
        },
        "keyed_providers": keyed_providers,
        "queue_length": queue_len,
        "available_slots": available,
        "max_workers": _MAX_WORKERS,
        "data_dir": str(DATA_DIR),
        "skill_refresh": "",  # 兼容旧客户端字段；MCP 已独立运行，不再提示安装/刷新 Skills。
        "checks": checks,
    }
    if url:
        payload["duration_secs"] = duration_secs
    if models_error:
        payload["whisper_models_error"] = models_error
    return json.dumps(payload, ensure_ascii=False)


_PREFLIGHT_MIN_DISK_GB = 1.0


def _fmt_duration(secs: Optional[float]) -> str:
    """秒数 → 可读时长；None/0 → '未知'。"""
    if not secs or secs <= 0:
        return "未知"
    total = int(secs)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _preflight_provider(provider_id: Optional[str]) -> "tuple[bool, str]":
    """预检供应商：key 已填、模型可解析（与 generate_note 的解析逻辑一致）。"""
    pid = provider_id or _resolve_default_provider_id()
    if not pid:
        return False, (
            "无法确定默认供应商。本次可指定 provider_id，保存默认值用 update_config 的 default_provider_id。"
            "尚未配置时在终端用 `videonote setup` 或 `videonote providers set` 设置，凭证不要发给 Agent。"
        )
    try:
        row = ProviderService.get_provider_by_id(pid)
    except Exception as exc:
        return False, f"读取供应商失败: {sanitize_error_text(exc)}"
    if not row:
        return False, f"供应商不存在: {pid}"
    if not row.get("enabled", True):
        return False, f"供应商 {pid} 已停用，请选择已启用的供应商"
    key = (row.get("api_key") or "").strip()
    if not key or "*" in key:
        return False, f"供应商 {pid} 的 key 为空：`! videonote providers set {pid} --api-key '...'`（不要经 MCP 传 key）"
    model = _default_model(pid)
    if not model:
        return False, (
            f"供应商 {pid} 没有可用模型。用 get_config(provider_id=...) 或 videonote providers test 探测。"
            "用 update_config 保存 default_provider_id 和 default_model。"
        )
    return True, f"{pid}（key 已填，默认模型 {model}）"


@mcp.tool(title="检查来源并列出视频条目", annotations=schema.READ_NETWORK)
def inspect_video(
    url: schema.Source,
    platform: schema.Platform = None,
) -> str:
    """提交前解析平台、分 P 或播放列表。可能联网或打开本机浏览器，不提交转写任务。返回 ok、kind、total、entries 和截断标志，失败看 error。
    默认逐集把 entries[].url 交给 prepare_note_material。use_original_url 为真时沿用用户原链接并保密签名。后备 LLM 批处理用 batch_generate_notes。
    """
    from app.services.inspect import inspect_video as _inspect

    return json.dumps(_inspect(url, platform=platform, local_paths=_local_path_policy()), ensure_ascii=False)


@mcp.tool(title="读取配置与有效默认值", annotations=schema.READ_NETWORK)
def get_config(
    provider_id: Annotated[str, Field(description="留空只读本地配置。指定已配置的供应商 ID 时使用保存的凭证请求模型列表，超时 15 秒。")] = "",
) -> str:
    """查看 note_defaults、脱敏供应商、转写引擎和已登录平台。指定 provider_id 时另返回 probe 的连通性和模型列表。
    preferences 给出当前偏好。本次生成可覆盖 style、provider_id 和 model_name。持久修改用 update_config，凭证只在用户终端填写。
    """
    raw = get_app_config()
    _blocked = ("token", "cookie", "api_key", "secret", "password")
    safe = {k: v for k, v in raw.items() if not any(s in k.lower() for s in _blocked)}
    for field in ("video_local_base_url", "video_remote_base_url", "video_native_dir"):
        safe.pop(field, None)
    safe.update(video_analysis_default="agent", video_fallback_configured=False,
                video_fallback_accepts_video=False, image_only_agent_requires_video_model=True)
    try:
        video = video_settings(raw)
        safe.update(video_fallback_configured=video.deployment != "grid",
                    video_fallback_accepts_video=video.deployment != "grid" and not video.gateway,
                    media_mode=resolve_media_mode(raw), video_deployment=video.deployment,
                    video_model=video.model, video_protocol=video.protocol if video.model else None)
        if video.deployment == "native":
            from app.video_providers import wemm_models

            safe.update(video_runner_found=bool(wemm_models.runner()),
                        video_weights_found=wemm_models.installed(video.model, video.weights_dir))
    except (OSError, ValueError):
        safe["video_config_error"] = "请使用 videonote setup 检查视频配置"
    default_provider = preferences.default_provider(raw)
    model = preferences.default_model(raw, default_provider, get_models_by_provider)
    if default_provider:
        safe["default_provider_id"] = default_provider
    cfg, ready = _transcriber_snapshot()
    cookie_platforms = sorted(CookieConfigManager().list_all().keys())
    # providers：api_key 已掩码（get_all_providers_safe）；base_url 可能带 user:pass@
    # （中转站鉴权常见形式）——剥离凭据后再进 MCP 输出（#140 A5）
    providers = [
        {**p, "base_url": sanitize_url(p.get("base_url"))}
        for p in ProviderService.get_all_providers_safe()
    ]
    result = {
        "project": project_info(_SERVER_VERSION),
        "app_config": safe,
        "preferences": preferences.effective(raw, cfg, default_provider, model),
        "note_defaults": {
            "style": _default_style(),
            "provider_id": default_provider,
            "model_name": model,
        },
        "providers": providers,
        "transcriber": {
            **cfg,
            "ready": ready["ready"],
            "downloading": ready["downloading"],
            "reason": ready["reason"],
        },
        "cookie_configured": cookie_platforms,
        # 转写素材来源优先级：平台官方字幕（YouTube/B 站人工+自动字幕）总是优先，
        # 无字幕/获取失败才下载音轨走转写引擎（#C3 让 Agent 知道有官方字幕可用）。
        "transcript_source": "platform_subtitles_first",
        "note_cache": {
            "ttl_days": note_cache.cache_ttl_days(),
            "max_mb": note_cache.cache_max_mb(),
            "policy": "sliding-lru",
        },
    }
    if provider_id:
        provider = ProviderService.get_provider_by_id(provider_id)
        if not provider:
            raise ValueError(
                f"供应商不存在: {provider_id}（用 CLI `! videonote providers list` 查看）"
            )
        if not provider.get("enabled", True):
            raise ValueError(f"供应商 {provider_id} 已停用，请选择已启用的供应商")
        r = probe_models(
            provider.get("api_key"),
            provider.get("base_url"),
            name=provider.get("name", ""),
        )
        result["probe"] = {"ok": r["ok"], "provider_id": provider_id}
        if r["ok"]:
            result["probe"]["models"] = sorted(set(r["models"]))[:50]
        else:
            result["probe"]["error"] = sanitize_error_text(r.get("error", "连接失败"))
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool(title="修改或重置默认设置", annotations=schema.MODIFY_LOCAL)
def update_config(
    changes: Annotated[preferences.PreferencePatch | None, Field(description="要保存的偏好，如 {\"default_style\":\"tutorial\"}。省略或 null 的字段保持原值。")] = None,
    reset: Annotated[list[str] | None, Field(description="清除指定字段的本地覆盖，恢复环境或内置默认值。仅支持 changes 中的字段名。")] = None,
    dry_run: Annotated[StrictBool, Field(description="true 仅校验和预览。默认保存，返回 changed、applied 和 warnings。")] = False,
) -> str:
    """仅在用户要求改变后续任务的默认设置时使用。临时需求直接传任务参数。设置前后用 get_config 核对 preferences。
    支持笔记、导出、素材、转写和已配置的供应商。保存时不下载或联网。远程转写和总结可能上传素材并收费，须获授权。
    密钥、Cookie、服务地址和访问权限不接受修改。登录与凭证由用户在本机处理。
    """
    result = preferences.update(changes, reset, dry_run=dry_run, paths=_local_path_policy())
    return json.dumps(result, ensure_ascii=False)


@mcp.tool(title="后备模型批量生成笔记", annotations=schema.SUBMIT)
def batch_generate_notes(
    video_url: schema.Source,
    max_entries: Annotated[int, Field(description="本次最多提交的条目数，限制在 0–50。0 仅解析，submitted=0、ok=false。")] = 10,
    platform: schema.Platform = None,
    quality: schema.Quality = "medium",
    provider_id: schema.Provider = None,
    model_name: schema.Model = None,
    format: schema.Formats = None,
    style: schema.NoteStyle = None,
    screenshot: schema.Screenshot = None,
    extras: schema.Extras = None,
    link: schema.Links = False,
    video_understanding: schema.Visual = None,
    video_interval: schema.Interval = None,
    grid_size: schema.Grid = None,
    include_comments: schema.Comments = None,
    comments_limit: schema.CommentsLimit = None,
    notes_dir: schema.NotesDir = None,
    media_mode: schema.MediaMode = None,
    intent: schema.Intent = "",
    use_video_model: schema.VideoModel = False,
) -> str:
    """用已配置的后备 LLM 为一个播放列表或多集链接排队生成笔记，可能逐集上传素材并收费。
    默认由 Agent 写作时逐集调用 prepare_note_material。仅生成一集时用 generate_note。
    返回 submitted、tasks、errors 和 remaining。部分成功时仍需检查错误，逐个用 task 查询，勿重提交整批。
    """
    from app.services.inspect import inspect_video as _inspect

    # 上界钳制：防止一条 MCP 调用内做上千次串行解析/排队（docs 审计 F7）。
    # #133 B8：max_entries=0 曾被 `or 10` 吞成提交 10 条——显式 0 与 list_tasks
    # 同口径（提交 0 条，仅展开）；负数钳到 0。
    max_entries = _coerce_int(max_entries if max_entries is not None else 10, 10, clamp_min=0)
    max_entries = min(max_entries, 50)  # 上界钳制
    video_url = share_url(video_url)
    parsed = _inspect(video_url, platform=platform, local_paths=_local_path_policy())
    if not parsed.get("ok"):
        # inspect 失败归一为批量形状（#121 C6）：此前直接透传 inspect 的
        # {ok:false, platform, kind, error}——Agent 拿不到 total/submitted/tasks
        # 无法统一判读；工具文档只声明一种形状
        return json.dumps(
            {
                "ok": False,
                "total": 0,
                "submitted": 0,
                "errors": [{"p": None, "title": None, "url": sanitize_error_url(video_url), "error": sanitize_error_text(parsed.get("error") or "解析视频失败")}],
                "tasks": [],
                "platform": parsed.get("platform"),
                "kind": parsed.get("kind"),
            },
            ensure_ascii=False,
        )
    entries = list(parsed.get("entries") or [])
    plat = platform or parsed.get("platform")

    def _submit(entry: dict) -> dict:
        raw = generate_note(
            entry["url"],
            platform=plat,
            quality=quality,
            provider_id=provider_id,
            model_name=model_name,
            format=format,
            style=style,
            screenshot=screenshot,
            extras=extras,
            link=link,
            video_understanding=video_understanding,
            media_mode=media_mode,
            use_video_model=use_video_model,
            intent=intent,
            video_interval=video_interval,
            grid_size=grid_size,
            include_comments=include_comments,
            comments_limit=comments_limit,
            notes_dir=notes_dir,
        )
        r = json.loads(raw)
        # 请求保留原始访问参数，响应只提供不含签名、凭证的页面定位链接。
        url = entry["url"] if plat == "local" else public_replay_url(entry["url"])
        return {**entry, "url": url,
                "task_id": r.get("task_id"), "status": r.get("status")}

    if parsed.get("kind") == "single" or not entries:
        # 显式 max_entries=0 与多集路径同口径：只完成解析，不提交任务。
        # 单集退化也不能绕过「最多 0 条」契约（#146 B4）。
        if max_entries == 0:
            total = int(parsed.get("total") or 1)
            return json.dumps(
                {
                    "ok": False,
                    "total": total,
                    "submitted": 0,
                    "truncated": total > 0,
                    "remaining": total,
                    "platform": parsed.get("platform"),
                    "kind": parsed.get("kind"),
                    "errors": [],
                    "tasks": [],
                },
                ensure_ascii=False,
            )
        # 单集链接：退化为单任务，不引入条目语义；失败与多条目同形状（#109：
        # 此前 raise 裸传，Agent 拿不到结构化 errors）
        try:
            _batch_ctx.bypass_guard = True  # 批量语义：排队由线程池承担（#121 C1）
            try:
                task = _submit({"p": 1, "title": parsed.get("title"), "url": video_url, "duration": None})
            finally:
                _batch_ctx.bypass_guard = False
        except Exception as exc:  # noqa: BLE001 —— 与多条目收集口径一致
            return json.dumps(
                {
                    "ok": False,
                    "total": 1,
                    "submitted": 0,
                    # 形状与多条目分支完全一致（truncated/remaining/platform/kind 齐），
                    # Agent 按一种形状解析，不再因单集分支缺键 KeyError（#124 A11）
                    "truncated": False,
                    "remaining": 0,
                    "platform": parsed.get("platform"),
                    "kind": parsed.get("kind"),
                    "errors": [{"p": 1, "title": parsed.get("title"), "url": sanitize_error_url(video_url), "error": sanitize_error_text(exc)}],
                    "tasks": [],
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {"ok": True, "total": 1, "submitted": 1, "truncated": False, "remaining": 0,
             "platform": parsed.get("platform"), "kind": parsed.get("kind"),
             "errors": [], "tasks": [task]},
            ensure_ascii=False,
        )

    total = int(parsed.get("total") or len(entries))
    entries = entries[:max_entries]
    truncated = bool(parsed.get("truncated")) or total > len(entries)
    submitted, errors, tasks = 0, [], []
    _batch_ctx.bypass_guard = True  # 批量语义：超出 worker 数排队等待而非拒绝（#121 C1）
    try:
        for e in entries:
            try:
                tasks.append(_submit(e))
                submitted += 1
            except Exception as exc:  # noqa: BLE001 —— 单条失败收集继续
                errors.append(
                    {
                        "p": e.get("p"),
                        "title": e.get("title"),
                        "url": sanitize_error_url(e.get("url")),
                        "error": sanitize_error_text(exc),
                    }
                )
    finally:
        _batch_ctx.bypass_guard = False
    return json.dumps(
        {
            "ok": submitted > 0,
            "total": total,          # 解析出的真实总集数（截断前），配合 truncated/remaining 判断是否续跑
            "submitted": submitted,
            "truncated": truncated,
            "remaining": max(0, total - len(entries)),
            "errors": errors,
            "tasks": tasks,
        },
        ensure_ascii=False,
    )


def _export_transcript(
    task_id: str,
    formats: Optional[List[str]] = None,
    out_dir: Optional[str] = None,
) -> str:
    """把已完成任务的转写导出为纯格式文件（SRT/VTT/JSON），返回文件路径。

    - task_id: 必填，已完成任务的 task_id（generate_note / prepare_note_material 返回）；
    - formats: 可选，要导出的格式列表（srt/vtt/json），缺省取 setup 配置的「自动导出」；
    - out_dir: 可选，输出目录（缺省为 note_results/{task_id}/gen/；支持 file:// URI）。

    只做确定性机械渲染（时间轴换算），不调用 LLM。返回
    {task_id, formats: {fmt: "file://绝对路径"}, errors: {}}，供 Agent 直接 Read。
    """
    from videonote_mcp.export import FORMATS
    from videonote_mcp.export import export_transcript as _export

    task_id = _validate_task_id(task_id)

    if formats is None:
        formats = resolve_default_export_formats()
        if not formats:
            formats = ["srt"]
    if formats == []:
        # 显式空列表：零导出还报 ok:true 与 #122 A1「任何格式没导出必须 ok:false」矛盾
        # （CLI 版对 not written 显式退出报错）——入口显式报错，省略参数才走默认（#124 A8）
        raise ValueError("formats 为空列表，未导出任何格式（省略该参数以用默认格式）")
    if not isinstance(formats, list):
        raise ValueError(f"formats 必须是字符串列表（支持 {' / '.join(FORMATS)}），收到: {formats!r}")
    unknown = sorted({str(f) for f in formats if str(f) not in FORMATS})
    if unknown:
        # 未知格式曾只写 stderr 警告后静默丢弃——Agent 以为导出成功实际缺文件
        raise ValueError(f"formats 只支持 {' / '.join(FORMATS)}，收到未知格式: {unknown!r}")

    task_dir = NOTE_OUTPUT_DIR / str(task_id)
    if out_dir is not None:
        # 输出目录同输入文件：file:// URI 先规整，否则 Path("file:///…") 建字面 `file:` 目录（#107）
        out_dir = str(_coerce_local_path(out_dir))
    out = out_dir or str(task_dir / "gen")
    # 输出目录边界（#142 A1）：数据目录外默认拒绝；开关放行后回到「只提示不拦截」
    if out_dir:
        _guard_data_boundary(Path(out), "导出输出目录（out_dir）")
    if out_dir and not Path(out).resolve().is_relative_to(DATA_DIR.resolve()):
        logger.warning("process_media export 输出到数据目录外: %s", out)

    # SUCCESS 门禁（#126 C1）：转写在 SUMMARIZING 前已落盘缓存，运行中/FAILED 任务
    # 也能读出转写——不设门禁会与转写读取（task action="transcript"，#122 A3）同任务给
    # Agent 相反结论（export ok:true vs transcript ok:false）。与 #122 A3 同口径，
    # 非 SUCCESS 一律拒绝。
    # 位置：参数校验之后（可修复的参数错误优先报，见 #124 A8 契约）；读转写之前。
    # UNKNOWN（任务不存在/状态不可读）不在此拦截——转写读不到时由下方
    # 「找不到转写」路径带准确原因（"任务状态不可读"）报错，而不是误报「任务未成功」。
    status = _read_task_status(task_id)
    if status not in ("SUCCESS", "UNKNOWN"):
        return json.dumps(
            {
                "ok": False,
                "task_id": task_id,
                "error": f"任务未成功（当前状态 {status}）：只有 SUCCESS 任务能导出转写"
                f"（{_transcript_unavailable_reason(task_id)}）",
            },
            ensure_ascii=False,
        )
    result = read_transcript(task_dir)
    if result.cache_error:
        logger.warning("%s", sanitize_error_text(result.cache_error))
    transcript = result.transcript
    if transcript is None:
        return json.dumps(
            {
                "ok": False,  # 与成功路径形状对齐（此前缺 ok，Agent 判读 KeyError，#121 C4）
                "task_id": task_id,
                "error": f"找不到任务 {task_id} 的转写结果（{_transcript_unavailable_reason(task_id)}）",
            },
            ensure_ascii=False,
        )
    written = _export(transcript, formats=formats, out_dir=out, task_id=task_id)
    errors = written.pop("_errors", {}) if isinstance(written, dict) else {}
    # 任一格式落盘失败 → ok:False（此前全部失败仍 ok:True + formats:{}，
    # Agent 以为导出成功实际零文件，与 CLI 版对 not written 显式退出的行为不一致，#122 A1）
    ok = not errors
    if errors:
        logger.warning(f"导出部分失败: {errors}")
    return json.dumps(
        {"ok": ok, "task_id": task_id, "formats": written, "errors": errors},
        ensure_ascii=False,
    )


def _merge_audio(files: List[str], out_dir: Optional[str] = None) -> str:
    """把多个音频/视频文件合并为一个 16kHz mono wav（FFmpeg concat）。

    - files: 必填，至少 2 个本地文件路径（mp3/wav/m4a/mp4 等，编码可不同——自动统一转 16kHz mono）；
    - out_dir: 可选，输出目录（缺省数据目录 note_results/merged/；支持 file:// URI），输出为 merged.wav。

    用途：多段录音/会议分段/多个本地视频拼成一段再转写。返回
    {ok, path: "file://绝对路径"} 或 {ok: false, error}。
    """
    from app.services.merge import merge_audio as _merge

    try:
        if out_dir is not None:
            # 输出目录同输入文件：file:// URI 先规整，否则 Path("file:///…") 建字面 `file:` 目录（#107）
            out_dir = str(_coerce_local_path(out_dir))
        out = out_dir or str(NOTE_OUTPUT_DIR / "merged")
        # 与 process_media 的本地路径处理同口径：file:// URI 先规整（app 层只认普通路径，
        # 直接传 file:// 会误报「文件不存在」）
        paths = [_coerce_local_path(f) for f in files]
        # 目录输入穿透（merge.py 用 os.path.exists 对目录为 True）会到 ffmpeg 深处才炸
        # 「转换失败」泛化错误——与 diarize 分支同口径入口 is_file（#109）
        not_files = [str(p) for p in paths if not p.is_file()]
        if not_files:
            return json.dumps(
                {"ok": False, "error": f"文件不存在或不是文件: {', '.join(not_files)}"},
                ensure_ascii=False,
            )
        # 输入/输出目录边界（#142 A1）：数据目录外默认拒绝（先报「不是文件/不存在」再报边界）
        for p in paths:
            _guard_data_boundary(p, "合并输入文件")
        if out_dir:
            _guard_data_boundary(Path(out), "合并输出目录（out_dir）")
        # 开关放行后：数据目录外输出只提示不拦截（用户显式意图，docs/05 #45）
        if out_dir and not Path(out_dir).resolve().is_relative_to(DATA_DIR.resolve()):
            logger.warning("merge_audio 输出到数据目录外: %s", out_dir)
        merged = _merge([str(p) for p in paths], out_dir=out)
        return json.dumps({"ok": True, "path": Path(merged).as_uri()}, ensure_ascii=False)
    except Exception as exc:
        logger.warning(f"merge_audio 失败: {sanitize_error_text(exc)}")
        return json.dumps({"ok": False, "error": sanitize_error_text(exc)}, ensure_ascii=False)


def _diarize_media(audio_file: str, num_speakers: Optional[int] = None) -> str:
    """对音频做说话人分离（pyannote，可选依赖），返回说话人时间段。

    - audio_file: 必填，本地音频/视频文件（自动归一化为 16kHz mono wav 再分离）；
    - num_speakers: 可选，说话人数提示（缺省自动检测）。

    **不要传 hf_token**（会进对话上游）。token 只从环境变量
    `HUGGINGFACE_HUB_TOKEN` 或 `! videonote setup` 写入的 app_config.hf_token 读取。
    传入非空 hf_token 会被 process_media 入口直接拒绝。
    """
    try:
        from app.services.diarization import diarize_audio
        from app.transcriber.audio_preprocess import (
            cleanup_preprocess_files,
            normalize_to_wav,
        )

        p = _coerce_local_path(audio_file)
        if not p.is_file():
            raise FileNotFoundError(f"本地文件不存在: {audio_file}")
        # 输入文件边界（#142 A1）：默认只允许数据目录内文件
        _guard_data_boundary(p, "说话人分离输入文件")
        wav = None
        try:
            # normalize 也进 try/finally：ffmpeg 失败会留下半成品 <原名>_16k.wav（#133 B4）
            wav = normalize_to_wav(str(p))
            turns = diarize_audio(wav, hf_token=None, num_speakers=num_speakers)
        finally:
            # 归一化产物写在源文件旁（audio_preprocess 缺省路径），用完即清——
            # 否则每次调用在用户目录永久残留 <原名>_16k.wav（小时级视频数百 MB，#121 C2）
            cleanup_preprocess_files(str(wav or p))
        return json.dumps(
            {"ok": True, "turns": turns, "num_speakers": len({t["speaker"] for t in turns})},
            ensure_ascii=False,
        )
    except Exception as exc:
        logger.warning(f"diarize 分支失败: {sanitize_error_text(exc)}")
        return json.dumps({"ok": False, "error": sanitize_error_text(exc)}, ensure_ascii=False)


@mcp.tool(title="导出字幕、读取模板或加工音频", annotations=schema.MODIFY_NETWORK)
def process_media(
    action: Annotated[Literal["export", "merge", "diarize", "template"], Field(description="export 导出字幕，template 读或复制模板，merge 合并文件，diarize 分离说话人。")] = "export",
    task_id: Annotated[str, Field(description="export 必填，提供已有转写的完整任务 ID。")] = "",
    formats: Annotated[list[Literal["srt", "vtt", "json"]] | None, Field(description="export 的非空格式列表。省略取自动导出配置，未配置时用 srt。", min_length=1)] = None,
    out_dir: Annotated[str | None, Field(description="数据目录内的输出目录。导出默认写任务 gen，合并默认写 merged，复制模板需新目录。")] = None,
    files: Annotated[list[str] | None, Field(description="merge 必填，按合并顺序列出至少两个本地音视频文件。", min_length=2)] = None,
    audio_file: Annotated[str, Field(description="diarize 必填，本地音频或视频文件路径。")] = "",
    num_speakers: Annotated[int | None, Field(description="diarize 的已知说话人数，省略时自动检测。", ge=1)] = None,
    hf_token: SkipJsonSchema[str | None] = None,
    template_id: Annotated[str, Field(description="template 模板 ID。留空列出内置 LaTeX 和 Typst 模板，指定后列出配套文件。")] = "",
    template_file: Annotated[str, Field(description="template 清单内的文本文件名。无模板 ID 时可读 GUIDE.md，与 out_dir 互斥。")] = "",
) -> str:
    """加工已有素材，不重新转写或生成笔记。export 返回文件 URI 和 errors，merge 输出 16 kHz 单声道 WAV，可能覆盖同名文件。
    template 可离线读取或复制模板，不编译 PDF。diarize 需可选依赖 pyannote，可能下载模型，返回说话人时间段。
    本地路径默认限数据目录内，凭证只在用户终端配置。
    """
    if hf_token:
        raise ValueError(_SENSITIVE_VIA_MCP)
    if action == "template":
        from videonote_mcp.export.templates import access_template

        dest = _coerce_local_path(out_dir).resolve() if out_dir else None
        if dest is not None:
            _guard_data_boundary(dest, "模板输出目录")
        return json.dumps(access_template(template_id, template_file, dest), ensure_ascii=False)
    if action == "export":
        if not task_id:
            raise ValueError("action=export 需要 task_id（已完成任务的 id）")
        return _export_transcript(task_id, formats=formats, out_dir=out_dir)
    if action == "merge":
        if not files:
            raise ValueError("action=merge 需要 files（至少 2 个本地文件路径）")
        return _merge_audio(files, out_dir=out_dir)
    if action == "diarize":
        if not audio_file:
            raise ValueError("action=diarize 需要 audio_file（本地音频/视频文件路径）")
        return _diarize_media(audio_file, num_speakers=num_speakers)
    # schema Literal 已约束 action；直接调用/老客户端仍可能传非法值（#138 入口显式报错）
    raise ValueError(f"action 必须是 export / merge / diarize / template，收到: {action!r}")


# ---------- 入口 ----------


def main() -> None:
    """MCP server 入口。CLI（providers）由 videonote_mcp.cli:main 分发，本函数只跑 MCP stdio。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    init_db()
    logger.info(f"VideoNote-Mcp 启动 | 数据目录: {DATA_DIR}")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
