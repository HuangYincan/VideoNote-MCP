"""Inspect only the requested time span, directly or from an existing task."""

import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.downloaders import bilibili_segment, partial
from app.exceptions.task import TaskCancelledError, check_cancel
from app.models.transcriber_model import TranscriptSegment
from app.services import note_cache, pipeline, segment_locator
from app.services.segment_intent import (
    UnresolvedMarkers,
    locate_exercise,
    locate_step,
    normalize_markers,
)
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.services.video_analysis import (
    CLIP_SECONDS,
    analyze_gateway,
    analyze_video,
    probe,
)
from app.video_providers import VideoSettings
from videonote_mcp.segment_assets import prepare_clip, saved_clips
from videonote_mcp.task_artifacts import read_transcript, validate_task_id


@dataclass(frozen=True)
class SegmentRequest:
    parent: str
    start: float | None
    end: float | None
    question: str
    video: Path | None
    audio: Path | None
    transcript_task_id: str = ""
    step: int | None = None
    at: float | None = None
    confirmed: bool = False
    exercise: tuple[int, int] | None = None
    locate_only: bool = False
    search_range: tuple[float, float] | None = None

    def __post_init__(self):
        if self.search_range is not None:
            a, b = self.search_range
            if (
                not all(map(math.isfinite, (a, b)))
                or not 0 <= a < b
                or (self.step is None and self.exercise is None)
            ):
                raise ValueError("搜索范围需要有效起止秒数和明确的步骤或题号、小问")
        if self.locate_only and self.step is None and self.exercise is None:
            raise ValueError("仅定位模式需要步骤序号或题号和小问")
        if len(self.question) > 2000:
            raise ValueError("片段问题太长，最多 2000 字")
        if self.exercise is not None:
            if min(self.exercise) < 1 or any(
                x is not None for x in (self.step, self.start, self.end)
            ):
                raise ValueError("请指定有效的题号和小问")
            return
        if self.step is not None:
            if self.step < 1 or self.start is not None or self.end is not None:
                raise ValueError("步骤序号须为正数，不能同时指定时间范围")
            return
        if not (
            self.start is not None
            and self.end is not None
            and math.isfinite(self.start)
            and math.isfinite(self.end)
            and 0 <= self.start < self.end
        ):
            raise ValueError("请提供有效的时间点、起止时间（秒）或步骤序号")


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
            result.get("transcript_task_id") or result.get("source_task_id") or parent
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


def _captions(request, folder, url, platform, cancel_event, *, offline=False):
    source = request.transcript_task_id or request.parent
    record = read_transcript(folder.parent / source).transcript if source else None
    if not record or not record.get("segments"):
        cfg = TranscriberConfigManager().get_config()
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            cached = Path(tmp) / "transcript.json"
            if note_cache.lookup_transcript(
                url,
                platform,
                cfg["transcriber_type"],
                cfg["whisper_model_size"],
                cached,
            ):
                record = json.loads(cached.read_text(encoding="utf-8"))
    if not record or not record.get("segments"):
        record = (
            {}
            if offline
            else (
                pipeline.fetch_subtitles(url, platform, cancel_event=cancel_event) or {}
            )
        )
    return [
        TranscriptSegment(s["start"], s["end"], s["text"])
        for s in record.get("segments", [])
        if isinstance(s, dict)
        and isinstance(s.get("text"), str)
        and all(
            isinstance(s.get(k), (float, int)) and math.isfinite(s[k])
            for k in ("start", "end")
        )
    ]


def _confirmation(result, reason, media):
    sizes = [t.size for t in (media.video, media.audio) if t] if media else []
    estimate = sum(sizes) if sizes and all(sizes) else None
    label = f"媒体流约 {estimate / 1024**2:.1f} MiB" if estimate else "文件大小未知"
    if media and media.duration:
        label += f"，全片约 {media.duration / 60:.1f} 分钟"
    purpose = (
        "在本地继续寻找时间范围（不保证定位成功）"
        if result["start"] is None
        else "只分析所选范围"
    )
    return {
        **result,
        "needs_confirmation": True,
        "estimated_bytes": estimate,
        "message": f"{reason}。尚未下载整片。{label}，下载完整视频和可用音轨可能耗时并占用较多空间。是否允许本次下载整片后{purpose}？",
    }


def _inspect_window(
    settings,
    video,
    audio,
    start,
    end,
    offset,
    audio_offset,
    segments,
    question,
    cancel_event,
):
    analysis = {}
    if settings.gateway:
        analysis = analyze_gateway(
            settings,
            video,
            segments,
            interval=(start, end),
            question=question,
            source_offset=offset,
            cancel_event=cancel_event,
        )
    elif settings.deployment != "grid":
        analysis = analyze_video(
            settings,
            video,
            str(audio) if audio else None,
            interval=(start, end),
            question=question,
            source_offset=offset,
            audio_offset=audio_offset,
            cancel_event=cancel_event,
        )
    return analysis


def review(
    request: SegmentRequest,
    folder: Path,
    video_url: str,
    platform: str,
    video_settings: VideoSettings,
    cancel_event,
    progress=lambda phase, message: None,
) -> dict:
    check_cancel(cancel_event)
    page = None
    if platform == "bilibili":
        progress("PARSING", "正在核对 B 站视频和分 P")
        video_url, page = bilibili_segment.resolve_page(video_url, cancel_event)
    result = _review(
        request,
        folder,
        video_url,
        platform,
        video_settings,
        cancel_event,
        progress,
        page,
    )
    result["platform"] = platform
    if platform == "youtube":
        from app.utils.url_parser import extract_video_id

        vid = extract_video_id(video_url, platform)
        if vid:
            base = f"https://www.youtube.com/watch?v={vid}&t="
            if result.get("start") is not None:
                result["play_url"] = base + str(int(result["start"]))
            for row in [
                *result["evidence"],
                *result.get("locator", {}).get("candidates", []),
            ]:
                row["play_url"] = base + str(int(row["time"]))
    bilibili_segment.add_time_links(result, page)
    return result


def _review(
    request, folder, video_url, platform, video_settings, cancel_event, progress, page
):
    video, audio = request.video, request.audio
    raw = folder / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    segments = []
    start, end = request.start, request.end
    evidence = []
    cached = (
        saved_clips(folder, request.parent, start, end)
        if not video_settings.text_only
        else []
    )
    ordinal = request.step or request.exercise
    if ordinal or video_settings.text_only:
        progress("PARSING", "正在检查已有转写和平台字幕，尚未下载音视频")
        segments = _captions(request, folder, video_url, platform, cancel_event)
    elif request.parent or platform in ("youtube", "bilibili"):
        # Direct time requests should not wait for remote subtitle extraction.
        segments = _captions(
            request, folder, video_url, platform, cancel_event, offline=True
        )
    if request.search_range:
        lower, upper = request.search_range
        segments = [s for s in segments if lower <= s.start and s.end <= upper]
    check_cancel(cancel_event)
    result = {
        "kind": "segment",
        "source_task_id": request.parent or None,
        "start": start,
        "end": end,
        "evidence": evidence,
        "video_path": str(video) if video else None,
        "audio_path": str(audio) if audio else None,
        "frames": [],
        "clips": [],
        "warnings": [],
        "visual_analysis": {},
        "downloaded_bytes": 0,
    }
    if request.at is not None:
        result["at"] = request.at
    media = None
    method = "text" if video_settings.text_only else "local"
    if request.confirmed and not video and not video_settings.text_only:
        method = "full"
        downloader = pipeline.get_downloader(platform)
        progress("DOWNLOADING", "已获本次授权，正在下载完整视频，完成后仅核对指定范围")
        video = Path(
            downloader.download_video(
                video_url, output_dir=str(raw), cancel_event=cancel_event
            )
        )
        result["video_path"] = str(video)
        # Bilibili may return separate DASH tracks. On muxed platforms the
        # generic audio downloader can download the same full video again.
        if (
            (
                ordinal
                or (
                    not video_settings.gateway
                    and (platform == "bilibili" or video_settings.deployment != "grid")
                )
            )
            and not audio
            and not probe(video).audio
        ):
            try:
                progress("DOWNLOADING", "已获本次授权，视频下载完毕，正在获取配套音轨")
                audio = Path(
                    downloader.download(
                        video_url, output_dir=str(raw), cancel_event=cancel_event
                    ).file_path
                )
                result["audio_path"] = str(audio)
            except TaskCancelledError:
                raise
            except Exception:
                result["warnings"].append("音轨不可用，仅核对画面")
        result["downloaded_bytes"] = sum(
            p.stat().st_size for p in raw.iterdir() if p.is_file()
        )
    if ordinal:
        progress("PARSING", f"正在从 {len(segments)} 条字幕核对步骤或题号")
        markers = [
            TranscriptSegment(s.start, s.end, normalize_markers(s.text))
            for s in segments
        ]
        try:
            location = (
                locate_step(markers, request.step)
                if request.step
                else locate_exercise(markers, *request.exercise)
            )
            result["locator"] = {"method": "captions"}
        except UnresolvedMarkers as exc:
            return {
                **result,
                "needs_time_range": True,
                "locator": {"method": "captions", "candidates": exc.candidates},
                "message": str(exc),
            }
        except ValueError:
            if video_settings.text_only or (
                platform == "generic"
                and not request.search_range
                and not video
                and not audio
            ):
                raise
            progress("PARSING", "字幕未能定位，正在检查章节和局部语音采样条件")
            stats = result["locator"] = {}
            if request.search_range:
                stats["search_range"] = request.search_range
            if page and page.get("cid"):
                stats["cid"] = page["cid"]
            try:
                if not video and not audio:
                    media = partial.resolve_media(
                        video_url,
                        platform,
                        pipeline.get_downloader(platform),
                        cancel_event,
                    )
                location = segment_locator.search(
                    video_url,
                    platform,
                    request.step,
                    request.exercise,
                    media,
                    audio or video,
                    raw,
                    stats,
                    cancel_event,
                    progress,
                )
            except partial.PartialUnavailable as unavailable:
                result["downloaded_bytes"] += stats.get("audio_bytes", 0)
                result["ordinal"] = {"step": request.step, "exercise": request.exercise}
                if request.search_range:
                    result["ordinal"]["search_range"] = request.search_range
                result["locate_only"] = request.locate_only
                return _confirmation(result, str(unavailable), media)
            check_cancel(cancel_event)
            result["downloaded_bytes"] += stats["audio_bytes"]
            if not location:
                return {
                    **result,
                    "needs_time_range": True,
                    "message": stats["reason"]
                    + "。请核对候选时间或指定起止秒数，未继续下载。",
                }
            if stats["method"] == "preview_asr_inferred":
                result["warnings"].append(
                    "根据预览图切换与局部讲解推断题号和边界，时间为近似值，请核对 evidence。"
                )
        start, end, evidence = location.start, location.end, location.evidence
        result.update(start=start, end=end, evidence=evidence)
        if request.search_range:
            result["locator"].setdefault("search_range", request.search_range)
    if request.locate_only:
        return {
            **result,
            "acquisition": "locate_only",
            "message": f"已定位原片约 {start:g}–{end:g} 秒，未执行画面分析。",
        }
    if segments:
        result["captions"] = [
            {"start": s.start, "end": s.end, "text": s.text}
            for s in segments
            if s.end > start and s.start < end
        ]
    if video_settings.text_only and not result.get("captions"):
        raise ValueError("该片段没有可用的字幕，纯文本模型无法回看画面")
    if cached:
        method = "cached_clip"
    elif not video and not video_settings.text_only:
        method = "range"
        message = {
            "douyin": "正在获取抖音作品信息，必要时会用临时浏览器读取公开页面",
            "xiaohongshu": "正在核对小红书笔记和视频地址",
        }.get(platform, "正在检查片段读取能力")
        progress("PARSING", f"已定位 {start:g}–{end:g} 秒，{message}")
        try:
            if not media:
                media = partial.resolve_media(
                    video_url, platform, pipeline.get_downloader(platform), cancel_event
                )
        except partial.PartialUnavailable as exc:
            return _confirmation(result, str(exc), media)
    duration = (
        probe(video).duration
        if video and not cached and not video_settings.text_only
        else media.duration
        if media
        else None
    )
    if duration:
        if (request.at if request.at is not None else start) >= duration:
            raise ValueError("起始时间或目标时间超出视频时长")
        end = min(end, duration)
    result["acquisition"] = method
    total = math.ceil((end - start) / CLIP_SECONDS)
    for index in range(total):
        check_cancel(cancel_event)
        left = start + index * CLIP_SECONDS
        if left >= end:
            break
        right = min(left + CLIP_SECONDS, end)
        label = f"{index + 1}/{total} · 原片 {left:g}–{right:g} 秒"
        with tempfile.TemporaryDirectory(dir=raw) as tmp:
            source, track = video, audio
            offset = audio_offset = 0
            if cached:
                source, track, offset = cached[index], None, left
            elif media:
                progress("DOWNLOADING", f"{label}，正在按范围读取音视频")
                budget = partial.Budget(
                    cancel_event, lambda msg: progress("DOWNLOADING", f"{label}，{msg}")
                )
                try:
                    source, extra, offset, extra_offset, right = partial.read_window(
                        media,
                        Path(tmp),
                        left,
                        right,
                        budget,
                        with_audio=not video_settings.gateway and not audio,
                    )
                except partial.PartialUnavailable as exc:
                    result["downloaded_bytes"] += budget.used
                    return _confirmation(result, str(exc), media)
                result["downloaded_bytes"] += budget.used
                if media.duration:
                    end = min(end, media.duration)
                if extra:
                    track, audio_offset = extra, extra_offset
                elif media.audio and not video_settings.gateway and not audio:
                    result["warnings"].append(f"{label}，独立音轨不可用，已保留画面")
                if request.at is not None and request.at >= right:
                    raise ValueError("目标时间超出视频时长")
            action = (
                "正在准备片段，供视频工具直接查看"
                if video_settings.deployment == "grid"
                else "正在调用辅助模型"
            )
            progress(
                "ANALYZING",
                f"{label}，{action}，已读取远程媒体 {result['downloaded_bytes'] / 1024**2:.2f} MiB",
            )
            question = request.question
            if question:
                question = f"视频片段对应原片 {left:g}–{right:g} 秒，回答时按原片时间标注。{question}"
            analysis = _inspect_window(
                video_settings,
                source,
                track,
                left,
                right,
                offset,
                audio_offset,
                segments,
                question,
                cancel_event,
            )
            if analysis.get("warning"):
                result["warnings"].append(analysis["warning"])
            if video_settings.text_only and not analysis.get("text_segments"):
                raise ValueError(analysis.get("warning") or "无法读取对应字幕")
            if analysis:
                combined = result["visual_analysis"]
                if not combined:
                    combined.update(analysis)
                    if media:
                        combined["duration"] = media.duration
                else:
                    for key in ("segments", "text_segments"):
                        combined.setdefault(key, []).extend(analysis.get(key, []))
            if not analysis.get("segments") and not video_settings.text_only:
                asset = prepare_clip(
                    folder,
                    len(result["clips"]),
                    source,
                    track,
                    left,
                    right,
                    offset,
                    audio_offset,
                    cancel_event,
                )
                result["clips"].append(asset)
            if right < min(left + CLIP_SECONDS, end):
                end = right
                break
    check_cancel(cancel_event)
    result["end"] = end
    visual = result["visual_analysis"]
    result["video_model_requested"] = video_settings.deployment != "grid"
    result["analysis_by"] = (
        "video_model"
        if visual.get("segments")
        else "text_model"
        if visual.get("text_segments")
        else "agent"
    )
    if len(result["clips"]) == 1:
        result["clip_path"] = result["clips"][0]["path"]
    if result["analysis_by"] == "agent" and result["video_model_requested"]:
        result["analysis_by"] = None
        result["analysis_status"] = "model_failed"
        result["message"] = "辅助模型未完成视频分析。已保留片段，请检查辅助模型配置，画面经过尚未核实。"
    elif result["analysis_by"] == "agent":
        result["analysis_status"] = "ready_for_agent"
        result["message"] = "片段已就绪，请用视频工具查看。只能看图片或文字时，请直接调用辅助视频模型。"
    elif result["clips"]:
        result["analysis_status"] = "partial"
        result["message"] = "辅助模型仅完成部分分析，请查看 clips 中未核对的片段。"
    else:
        result["analysis_status"] = "model_result"
        result["message"] = (
            "辅助模型已完成字幕分析，未核对画面。"
            if result["analysis_by"] == "text_model"
            else "辅助模型已完成分析，请查看 visual_analysis 中的观察结果。"
        )
    result["title"] = f"片段回看 {start:g}–{end:g} 秒"
    return result
