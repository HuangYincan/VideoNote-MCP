"""Non-secret preferences shared by the MCP tools and the non-interactive CLI."""
from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.db.engine import engine
from app.services.provider import ProviderService
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.utils.json_store import write_json_atomic
from app.utils.local_paths import LocalPathPolicy, coerce_local_path
from videonote_mcp.config import (
    env_or,
    resolve_bool_config,
    resolve_default_export_formats,
    resolve_int_config,
    settings_lock,
)
from videonote_mcp.json_config import strict_loads
from videonote_mcp.video_config import media_mode

Style = Literal[
    "minimal", "detailed", "academic", "tutorial", "xiaohongshu",
    "life_journal", "task_oriented", "business", "meeting_minutes",
]
Engine = Literal["fast-whisper", "groq", "bcut", "kuaishou", "mlx-whisper", "funasr"]
WhisperSize = Literal["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"]
_ASR_FIELDS = {"transcriber_type", "whisper_model_size", "enable_preprocess", "diarization", "diarization_speakers"}


class PreferencePatch(BaseModel):
    """Allowlist. Omitted or null fields are left alone. Reset is explicit."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    default_style: Style | None = Field(None, description="笔记风格，如 tutorial 或 meeting_minutes。")
    agent_direct: bool | None = Field(None, description="优先由当前助手写笔记。false 偏好已配置的总结模型，可能收费。")
    default_screenshot: bool | None = Field(None, description="生成笔记时插入截图，speed 模式跳过。")
    default_export_formats: list[Literal["srt", "vtt", "json"]] | None = Field(
        None, description="自动导出的字幕格式。空列表关闭自动导出。", max_length=3)
    notes_dir: str | None = Field(None, description="便携笔记目录，遵守现有路径授权。相对路径以数据目录为准。")
    include_comments: bool | None = Field(None, description="附带 B 站评论与弹幕，可能需要登录。")
    comments_limit: int | None = Field(None, ge=1, description="读取的热门评论数上限。")
    media_mode: Literal["auto", "speed", "quality"] | None = Field(
        None, description="自动选择、仅使用现有文字或获取完整音视频。")
    video_interval: int | None = Field(None, ge=0, description="抽帧间隔秒数。0 使用默认间隔。")
    video_understanding: bool | None = Field(None, description="在 auto 模式下主动请求画面。")
    default_provider_id: str | None = Field(
        None, min_length=1, description="get_config 中已启用且已配密钥的总结模型供应商 ID。")
    default_model: str | None = Field(
        None, min_length=1, max_length=256, description="该供应商的模型名，可先用 get_config(provider_id=...) 查找。")
    transcriber_type: Engine | None = Field(
        None, description="语音转写引擎。groq、bcut、kuaishou 会向第三方发送音频，须获授权。")
    whisper_model_size: WhisperSize | None = Field(None, description="本地 Whisper 规格。保存设置不会下载模型。")
    enable_preprocess: bool | None = Field(None, description="启用音频预处理。")
    diarization: bool | None = Field(None, description="启用说话人分离，需要本机已配置相关依赖与授权。")
    diarization_speakers: int | None = Field(None, ge=1, description="说话人数，重置后自动判断。")

    @field_validator("default_model", "default_provider_id", "notes_dir")
    @classmethod
    def check_text(cls, value):
        if value is None:
            return None
        if not value.strip() or not value.isprintable() or value.strip().lower().startswith(("sk-", "bearer ", "hf_")):
            raise ValueError("只接受非空的普通文本，不能填写凭证")
        return value.strip()

    @field_validator("default_export_formats")
    @classmethod
    def unique_formats(cls, formats):
        if formats and len(set(formats)) != len(formats):
            raise ValueError("导出格式不能重复")
        return formats


def validate_patch(changes) -> PreferencePatch:
    """Do not echo raw Pydantic error input (including unexpected secret fields)."""
    try:
        return PreferencePatch.model_validate({} if changes is None else changes)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False)
        fields = sorted({e["loc"][0] for e in errors if e["loc"] and e["loc"][0] in PreferencePatch.model_fields})
        if not fields or any(e["type"] == "extra_forbidden" for e in errors):
            raise ValueError("只接受 update_config 声明的设置。密钥、Cookie、地址与权限开关不可传入。") from None
        raise ValueError("请核对以下设置的类型和允许值：" + "、".join(fields)) from None


def default_provider(config: dict) -> str | None:
    """Never silently reroute a pinned provider's work after it becomes unavailable."""
    # sqlite creates a file even for a SELECT. A fresh CLI preview has no providers yet.
    db = engine.url.database
    if engine.url.get_backend_name() == "sqlite" and db and db != ":memory:" and not Path(db).exists():
        return None
    try:
        rows = ProviderService.get_all_providers() or []
    except Exception:
        return None
    keyed = []
    for row in rows:
        key = (row.get("api_key") or "").strip()
        if row.get("id") and row.get("enabled", True) and key and "*" not in key:
            keyed.append(row["id"])
    pinned = config.get("default_provider_id")
    if pinned:
        return pinned if pinned in keyed else None
    for pid in keyed:
        if config.get(f"default_model:{pid}"):
            return pid
    return keyed[0] if len(keyed) == 1 else None


def default_model(config: dict, provider_id: str | None, list_models) -> str | None:
    if not provider_id:
        return None
    configured = config.get(f"default_model:{provider_id}")
    if configured:
        return configured
    models = list_models(provider_id)
    return models[0]["model_name"] if models else None


def effective(config: dict, transcriber: dict, provider_id: str | None, model: str | None) -> dict:
    """Expose only known preferences, including environment fallbacks."""
    try:
        mode = media_mode(config)
    except ValueError:
        mode = None
    return {
        "agent_direct": config.get("agent_direct") is not False,
        "default_style": config.get("default_style") or env_or("VIDEONOTE_DEFAULT_STYLE") or "detailed",
        "default_export_formats": resolve_default_export_formats(config=config),
        "notes_dir": config.get("notes_dir") or env_or("VIDEONOTE_NOTES_DIR"),
        "default_provider_id": provider_id,
        "default_model": model,
        "media_mode": mode,
        **{key: resolve_bool_config(key, "VIDEONOTE_" + key.upper(), False, config=config)
           for key in ("include_comments", "default_screenshot", "video_understanding")},
        "comments_limit": max(1, resolve_int_config("comments_limit", "VIDEONOTE_COMMENTS_LIMIT", 20, config=config)),
        "video_interval": max(0, resolve_int_config("video_interval", "VIDEONOTE_VIDEO_INTERVAL", 0, config=config)),
        **{key: transcriber.get(key) for key in sorted(_ASR_FIELDS)},
    }


def _raw(path: Path) -> dict:
    # Preserve unrelated fields and encrypted bytes even when a key is unavailable.
    if path.is_symlink():
        raise ValueError(f"请先在本机核对 {path.name} 的符号链接")
    try:
        data = strict_loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except FileNotFoundError:
        return {}
    except ValueError:
        raise ValueError(f"{path.name} 格式异常，已停止写入。请先在本机修复原文件。") from None
    return data


def _commit(pending: list[tuple[Path, dict, dict]]) -> None:
    """Each file is replaced atomically. Restore earlier writes if a later write fails."""
    written = []
    try:
        for path, old, new in pending:
            existed = path.exists()
            write_json_atomic(path, new)
            written.append((path, old, existed))
    except OSError:
        try:
            for path, old, existed in reversed(written):
                if existed:
                    write_json_atomic(path, old)
                else:
                    path.unlink(missing_ok=True)
        except OSError:
            raise ValueError("设置写入和恢复均失败，请立即用 get_config 核对实际配置。") from None
        raise ValueError("设置未保存，请检查配置目录的权限与可用空间。") from None


def _model_slot(old: dict, patch: dict, reset: list[str]) -> str:
    """Resolve the model slot before applying resets, so clearing a pin cannot affect another provider."""
    if "default_model" in patch and "default_provider_id" in reset:
        raise ValueError("设置模型时请指定供应商，不能在同一次调用中重置 default_provider_id。")
    selected = patch.get("default_provider_id") or old.get("default_provider_id")
    if "default_provider_id" in patch or "default_model" in patch:
        selected = default_provider({**old, **patch})
        if not selected:
            raise ValueError("请选择已启用且已配置密钥的供应商。用 get_config 查看可用 ID。")
    if "default_model" in reset and not selected:
        if "default_provider_id" in reset:
            # Repeating a joint reset must not clear a different provider's defaults.
            return ""
        raise ValueError("重置模型时请指定 default_provider_id，或先选择默认供应商。")
    return f"default_model:{selected}" if selected else ""


def update(changes=None, reset=None, *, dry_run: bool = False, paths: LocalPathPolicy) -> dict:
    patch = validate_patch(changes).model_dump(exclude_none=True)
    if reset is None:
        reset = []
    if not isinstance(dry_run, bool) or not isinstance(reset, list) or not all(
        isinstance(key, str) and key in PreferencePatch.model_fields for key in reset
    ):
        raise ValueError("dry_run 须为布尔值，reset 只能包含允许修改的字段名。")
    if not patch and not reset:
        raise ValueError("请传入 changes 或 reset。只读查询用 get_config。")
    if len(set(reset)) != len(reset) or set(patch).intersection(reset):
        raise ValueError("同一字段不能重复重置或同时写入与重置。")
    if "notes_dir" in patch:
        location = patch["notes_dir"]
        if "://" in location and (not location.startswith("file://") or urlsplit(location).netloc not in ("", "localhost")):
            raise ValueError("notes_dir 需要本地目录或本机 file:// URI。")
        folder = coerce_local_path(patch["notes_dir"])
        if not folder.is_absolute():
            folder = paths.data_dir / folder
        paths.guard(folder, "笔记目录")
        if folder.exists() and not folder.is_dir():
            raise ValueError("笔记目录不能指向普通文件。")
        patch["notes_dir"] = str(folder.resolve())
    root = Path(os.environ.get("VIDEONOTE_CONFIG_DIR", "config"))
    fields = set(patch).union(reset)
    changed, pending, warnings = [], [], []
    # Share the existing in-process transcriber lock. Writers also take the CLI/MCP file lock.
    with (nullcontext() if dry_run else settings_lock()), TranscriberConfigManager._lock:
        for filename, keys in (("app_config.json", fields - _ASR_FIELDS), ("transcriber.json", fields & _ASR_FIELDS)):
            if not keys:
                continue
            path = root / filename
            old = _raw(path)
            new = dict(old)
            model_key = ""
            if ("default_provider_id" in patch and "default_provider_id" in keys) or "default_model" in keys:
                model_key = _model_slot(old, patch, reset)
            before = len(changed)
            for name in sorted(keys):
                key = model_key if name == "default_model" else name
                if not key:
                    continue
                if name in patch:
                    new[key] = patch[name]
                else:
                    new.pop(key, None)
                if ((key in new) != (key in old) or new.get(key) != old.get(key)
                        or type(new.get(key)) is not type(old.get(key))):
                    changed.append(name)
            if len(changed) != before:
                pending.append((path, old, new))
        if not dry_run:
            _commit(pending)
    if "media_mode" in fields and env_or("VIDEONOTE_MEDIA_MODE"):
        warnings.append("VIDEONOTE_MEDIA_MODE 优先于已保存的 media_mode，重启前请核对环境变量。")
    if patch.get("transcriber_type") in ("groq", "bcut", "kuaishou"):
        warnings.append("该引擎会上传音频，转写前请确认用户授权。")
    if patch.get("agent_direct") is False:
        warnings.append("调用后备总结模型可能上传素材并产生费用。")
    return {"ok": True, "dry_run": dry_run, "applied": bool(changed) and not dry_run,
            "changed": sorted(changed), "changes": patch, "reset": reset, "warnings": warnings}
