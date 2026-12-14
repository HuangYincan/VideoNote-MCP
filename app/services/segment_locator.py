"""Find ordinal boundaries using chapters, thumbnails and bounded local ASR."""

import math
import tempfile
from pathlib import Path

from app.downloaders import partial, storyboard
from app.downloaders.common import run_ffmpeg_cancellable
from app.exceptions.task import TaskCancelledError, check_cancel
from app.models.transcriber_model import TranscriptSegment
from app.services.segment_intent import (
    Location,
    infer_first_part,
    locate_exercise,
    locate_step,
    normalize_markers,
    target,
)
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.services.video_analysis import probe

MAX_PROBES = 12
SPAN = 40


def _chapter_rows(media):
    rows = []
    for chapter in (media.chapters if media else [])[:1000]:
        try:
            start, end = float(chapter["start_time"]), float(chapter["end_time"])
            title = str(chapter["title"])[:200]
        except (KeyError, ValueError, TypeError):
            continue
        if (
            0 <= start < end
            and math.isfinite(end)
            and (not media.duration or end <= media.duration + 1)
        ):
            rows.append(TranscriptSegment(start, end, title))
    return rows


def _explicit(rows, step, exercise):
    try:
        return locate_step(rows, step) if step else locate_exercise(rows, *exercise)
    except ValueError:
        return None


def _preview_cuts(url, stats, cancel_event, progress, thumbnails):
    try:
        yield from storyboard.bilibili_cuts(url, stats, cancel_event, progress, thumbnails)
    except TaskCancelledError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        check_cancel(cancel_event)
        stats["preview_unavailable"] = True


def _anchors(url, platform, chapters, duration, stats, cancel_event, progress, thumbnails):
    lower, upper = stats.get("search_range", (0, duration))
    count = min(MAX_PROBES, max(1, int(duration / (SPAN * 3))))
    if stats.get("search_range"):
        count = min(count, max(1, math.ceil((upper - lower) / SPAN)))
    if platform == "bilibili":
        # A dense set of unnamed chapters must not exhaust the speech budget.
        chapters = storyboard.spread(chapters, count // 3)
        stats["preview_slots"] = count - len(chapters)
    for row in chapters:
        yield row.start, "chapter"
    if platform == "bilibili":
        for cut in _preview_cuts(url, stats, cancel_event, progress, thumbnails):
            yield cut, "preview"
    # Fallback for platforms without accessible thumbnails. Sparse samples
    # can establish explicit markers only, never implicit scene transitions.
    for i in range(count):
        if platform == "bilibili":
            yield lower + (upper - lower) * (i + 0.5) / count, "sample"
        elif stats.get("search_range") or duration < SPAN * 3:
            yield lower + (upper - lower) * (i + 0.5) / count, "sample"
        else:
            yield i * duration / count, "sample"


def _sample_rows(transcriber, path, offset, stop, cancel_event):
    tr = transcriber.transcript(file_path=str(path), cancel_event=cancel_event)
    check_cancel(cancel_event)
    return [
        TranscriptSegment(
            round(offset + s.start, 2),
            round(min(stop, offset + s.end), 2),
            s.text.strip(),
        )
        for s in tr.segments
        if s.text.strip() and 0 <= s.start < s.end and offset + s.start < stop
    ]


def _local_audio(source, dest, start, stop, cancel_event):
    run_ffmpeg_cancellable(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(start),
            "-i",
            str(source),
            "-t",
            str(stop - start),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(dest),
        ],
        cancel_event=cancel_event,
        timeout=30,
        require_nonzero=True,
        output_path=str(dest),
    )


def _search(
    url,
    platform,
    step,
    exercise,
    media,
    local,
    folder,
    stats,
    cancel_event,
    progress,
    thumbnails,
):
    chapters = [
        TranscriptSegment(c.start, c.end, normalize_markers(c.text))
        for c in _chapter_rows(media)
    ]
    if stats.get("search_range"):
        lower, upper = stats["search_range"]
        chapters = [c for c in chapters if lower <= c.start and c.end <= upper]
    wanted = {"step": step} if step else {"exercise": exercise}
    matches = [row for row in chapters if target(row.text) == wanted]
    if len(matches) == 1:
        row = matches[0]
        stats["method"] = "chapters"
        return Location(
            row.start, row.end, [{"time": row.start, "end": row.end, "text": row.text}]
        )
    if len(matches) > 1:
        stats["candidates"] = [
            {"time": r.start, "text": r.text} for r in matches[:MAX_PROBES]
        ]
        stats["reason"] = "有多个同名章节"
        return None
    location = _explicit(chapters, step, exercise)
    if location:
        stats["method"] = "chapters"
        return location

    duration = probe(local).duration if local else media.duration
    lower, upper = stats.get("search_range", (0, duration))
    if duration and stats.get("search_range"):
        if lower >= duration:
            raise ValueError("搜索起点超出视频时长")
        upper = min(duration, upper)
        stats["search_range"] = (lower, upper)
    cfg = TranscriberConfigManager().is_model_ready()
    if not cfg["ready"] or cfg["transcriber_type"] not in (
        "mlx-whisper",
        "fast-whisper",
    ):
        stats["reason"] = "自动语音定位需要已就绪的本地 Whisper 模型，未发送音频到远程服务"
        if platform == "bilibili" and duration and math.isfinite(duration):
            for at in _preview_cuts(url, stats, cancel_event, progress, thumbnails):
                if lower <= at < upper:
                    stats["candidates"].append({"time": at, "source": "preview"})
        return None
    samples, cuts, windows = [], [], []
    budget = partial.Budget(
        cancel_event, lambda msg: progress("DOWNLOADING", "定位采样，" + msg)
    )
    from app.transcriber.transcriber_provider import get_transcriber

    transcriber = None
    with (
        partial.PublicOnlySession() as session,
        tempfile.TemporaryDirectory(dir=folder) as tmp,
    ):
        if not local and media.proxy:
            session.proxies.update(http=media.proxy, https=media.proxy)
        reader = None
        if not duration and not local:
            progress("PARSING", "正在读取媒体索引以核对时长")
            try:
                reader = partial.RangeFile(
                    session, media.audio or media.video, budget, probing=True
                )
                duration = media.duration = partial.probe_duration(reader)
            finally:
                stats["audio_bytes"] = budget.used
        if not duration or not math.isfinite(duration):
            stats["reason"] = "时长未知，无法安全地稀疏采样"
            return None
        if lower >= duration:
            raise ValueError("搜索起点超出视频时长")
        upper = min(duration, upper or duration)
        if stats.get("search_range"):
            stats["search_range"] = (lower, upper)
        limit = min(
            MAX_PROBES, max(1, int(duration / (SPAN * 3))), math.ceil((upper - lower) / SPAN)
        )
        # For short posts limit the probe to a fraction of the original. With
        # local media no download is necessary, so the entire short clip is safe.
        span = min(
            SPAN,
            upper - lower,
            duration if local else duration / 5 if duration < SPAN * 3 else SPAN,
        )
        if span < 3:
            stats["reason"] = "安全采样窗口过短，请直接给出时间点"
            return None
        anchors = _anchors(
            url, platform, chapters, duration, stats, cancel_event, progress, thumbnails
        )
        for at, kind in anchors:
            check_cancel(cancel_event)
            if not lower <= at < upper:
                continue
            start = max(lower, min(upper - span, at - min(18, span / 2)))
            stop = min(upper, start + span)
            if stop - start < 3 or any(start < b and stop > a for a, b in windows):
                continue
            windows.append((start, stop))
            label = f"定位采样 {len(windows)}/{limit}，原片 {start:g}–{stop:g} 秒"
            if local:
                dest = Path(tmp) / "sample.wav"
                _local_audio(local, dest, start, stop, cancel_event)
                offset = start
            else:
                progress("DOWNLOADING", label + "，正在按范围读取音轨")
                dest = Path(tmp) / "sample.m4a"
                try:
                    if reader is None:
                        reader = partial.RangeFile(
                            session, media.audio or media.video, budget, probing=True
                        )
                    offset, stop, _ = partial.read_audio_sample(reader, dest, start, stop)
                finally:
                    stats["audio_bytes"] = budget.used
            progress(
                "TRANSCRIBING",
                f"{label}，正在本地识别，已读取媒体 {budget.used / 1024**2:.2f} MiB",
            )
            if transcriber is None:
                transcriber = get_transcriber(
                    transcriber_type=cfg["transcriber_type"], model_size=cfg["model_size"]
                )
            rows = [
                TranscriptSegment(
                    max(lower, s.start), min(upper, s.end), normalize_markers(s.text)
                )
                for s in _sample_rows(transcriber, dest, offset, stop, cancel_event)
                if s.end > lower and s.start < upper
            ]
            stats["candidates"].append(
                {
                    "time": at,
                    "source": kind,
                    "text": "".join(s.text for s in rows if abs(s.start - at) <= 12)[:180],
                }
            )
            samples.extend(rows)
            if kind == "preview":
                cuts.append((at, rows))
            location = _explicit(samples, step, exercise)
            if location:
                stats["method"] = "local_asr"
                return location
            if exercise and exercise[1] == 1:
                location = infer_first_part(sorted(cuts, key=lambda cut: cut[0]), exercise[0])
                if location:
                    stats["method"] = "preview_asr_inferred"
                    return location
            if len(windows) >= limit:
                break
    stats["reason"] = "有限的语音采样中没有足够的起止证据"
    return None


def search(
    url, platform, step, exercise, media, local, folder, stats, cancel_event, progress
):
    stats.update(preview_bytes=0, audio_bytes=0, candidates=[])
    thumbnails = {}
    try:
        location = _search(
            url,
            platform,
            step,
            exercise,
            media,
            local,
            folder,
            stats,
            cancel_event,
            progress,
            thumbnails,
        )
    except partial.ProbeLimit as exc:
        stats["reason"] = str(exc)
        location = None
    except OSError:
        check_cancel(cancel_event)
        stats["reason"] = "局部采样读取失败，请检查网络或指定时间"
        location = None
    if location:
        # Avoid a large speculative download if sparse probes missed a boundary.
        duration = media.duration if media else None
        if not local and (
            location.end - location.start > 900
            or (duration and location.end - location.start > duration / 2)
        ):
            stats["reason"] = "候选范围过长，请先核对时间"
            stats["candidates"] = location.evidence
            location = None
        else:
            stats["probe_count"] = len(stats.pop("candidates"))
    if not location and thumbnails:
        check_cancel(cancel_event)
        stats["preview_sheet"] = storyboard.save_candidates(
            thumbnails, folder.parent / "gen" / "bilibili-candidates.jpg"
        )
    return location
