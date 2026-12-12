"""Review a completed task without overwriting its source, transcript or status."""

import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.exceptions.task import TaskCancelledError, check_cancel
from app.models.transcriber_model import TranscriptSegment
from app.services import pipeline
from app.services.video_analysis import (
    CLIP_SECONDS,
    analyze_gateway,
    analyze_video,
    make_clip,
    probe,
)
from app.video_providers import VideoSettings
from videonote_mcp.task_artifacts import read_transcript, validate_task_id


@dataclass(frozen=True)
class SegmentRequest:
    parent: str
    start: float
    end: float
    question: str
    video: Path | None
    audio: Path | None
    transcript_task_id: str = ""

    def __post_init__(self):
        if not (
            math.isfinite(self.start)
            and math.isfinite(self.end)
            and 0 <= self.start < self.end
            and self.end - self.start <= CLIP_SECONDS
        ):
            raise ValueError(
                f"片段起止时间须为非负秒数，长度在 0 到 {CLIP_SECONDS} 秒之间"
            )
        if len(self.question) > 2000:
            raise ValueError("片段问题太长，最多 2000 字")


def load_source(
    root: Path, parent: str, guard
) -> tuple[str, str, Path | None, Path | None, str]:
    folder = root / parent
    guard(folder, "原任务目录")
    try:
        for name in ("source.json", "result.json"):
            guard(folder / name, "原任务文件")
        source = json.loads((folder / "source.json").read_text(encoding="utf-8"))
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        origin, platform = source["input"], source["platform"]
        if not origin or not platform or not isinstance(result, dict):
            raise ValueError
    except (KeyError, OSError, ValueError, TypeError):
        raise ValueError("任务缺少可重放来源，请重新提交原链接或本地文件") from None

    def artifact(name):
        value = result.get(name) or (result.get("audio_meta") or {}).get(name)
        if value:
            path = Path(value)
            guard(path, "原任务媒体")
            if path.is_file() and path.stat().st_size:
                return path
        return None

    video, audio = (
        artifact("video_path"),
        artifact("audio_path") or artifact("file_path"),
    )
    if platform == "local":
        guard(Path(origin), "本地视频")
        if not video:
            video = Path(origin)
    if platform == "xiaoyuzhou":
        raise ValueError("纯音频来源没有画面")
    # A review result contains no transcript. Retain one validated reference to the
    # original task instead of copying private transcripts or following an unbounded chain.
    original = parent
    if result.get("kind") == "segment":
        original = validate_task_id(
            result.get("transcript_task_id") or result.get("source_task_id")
        )
        original_source = root / original / "source.json"
        guard(original_source, "原始任务来源")
        if original_source.is_file():
            saved = json.loads(original_source.read_text(encoding="utf-8"))
            if saved.get("input") != origin or saved.get("platform") != platform:
                raise ValueError("原始转写与回看媒体来源不匹配")
        else:
            original = parent
    guard(root / original / "gen" / "transcript.json", "原任务转写")
    guard(root / original / "result.json", "原任务结果")
    return origin, platform, video, audio, original


def review(
    request: SegmentRequest,
    folder: Path,
    video_url: str,
    platform: str,
    video_settings: VideoSettings,
    cancel_event,
) -> dict:
    check_cancel(cancel_event)
    video, audio = request.video, request.audio
    raw = folder / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    segments = []
    if video_settings.gateway:
        record = (
            read_transcript(
                folder.parent / (request.transcript_task_id or request.parent)
            ).transcript
            or {}
        )
        segments = [
            TranscriptSegment(s["start"], s["end"], s["text"])
            for s in record.get("segments", [])
            if isinstance(s, dict)
            and isinstance(s.get("text"), str)
            and isinstance(s.get("start"), (float, int))
            and isinstance(s.get("end"), (float, int))
        ]
        if video_settings.text_only:
            analysis = analyze_gateway(
                video_settings,
                None,
                segments,
                interval=(request.start, request.end),
                question=request.question,
                cancel_event=cancel_event,
            )
            if not analysis["text_segments"]:
                raise ValueError(
                    analysis.get("warning")
                    or "该片段没有可用的字幕，纯文本模型无法回看画面"
                )
            return {
                "kind": "segment",
                "source_task_id": request.parent,
                "start": request.start,
                "end": request.end,
                "video_path": str(video) if video else None,
                "audio_path": str(audio) if audio else None,
                "visual_analysis": analysis,
                "frames": [],
                "warnings": [analysis["warning"]],
            }
    downloader = pipeline.get_downloader(platform)
    if not video:
        video = Path(
            downloader.download_video(
                video_url, output_dir=str(raw), cancel_event=cancel_event
            )
        )
    info = probe(video)
    if not info.video or request.start >= info.duration:
        raise ValueError("无画面或起始时间超出视频时长")
    end = min(info.duration, request.end)
    warnings = []
    analysis, frames = {}, []
    if video_settings.gateway:
        analysis = analyze_gateway(
            video_settings,
            video,
            segments,
            interval=(request.start, end),
            question=request.question,
            cancel_event=cancel_event,
        )
        if analysis.get("warning"):
            warnings.append(analysis["warning"])
    elif video_settings.deployment != "grid":
        if not info.audio and not audio and platform != "local":
            try:
                audio = Path(
                    downloader.download(
                        video_url, output_dir=str(raw), cancel_event=cancel_event
                    ).file_path
                )
            except TaskCancelledError:
                raise
            except Exception:
                warnings.append("音轨不可用，仅核对画面")
        analysis = analyze_video(
            video_settings,
            video,
            str(audio) if audio else None,
            interval=(request.start, end),
            question=request.question,
            cancel_event=cancel_event,
        )
        if analysis.get("warning"):
            warnings.append(analysis["warning"])
    if not analysis.get("segments"):
        with tempfile.TemporaryDirectory(dir=raw) as tmp:
            clip = Path(tmp) / "review.mp4"
            make_clip(video, None, request.start, end, clip, cancel_event)
            frames = pipeline.extract_frames(
                clip,
                video_interval=2,
                save_dir=folder / "gen" / "frames",
                cancel_event=cancel_event,
            )
            if not frames:
                raise RuntimeError("片段未得到可用帧")
    check_cancel(cancel_event)
    return {
        "kind": "segment",
        "source_task_id": request.parent,
        "start": request.start,
        "end": end,
        "title": f"片段回看 {request.start:g}–{end:g} 秒",
        "video_path": str(video),
        "audio_path": str(audio) if audio else None,
        "frames": frames,
        "visual_analysis": analysis,
        "warnings": warnings,
    }
