"""Task-owned, time-aligned video evidence for the calling agent."""

import json
import math
from io import BytesIO

from app.exceptions.task import check_cancel
from app.services.video_analysis import CLIP_SECONDS, make_clip, probe
from videonote_mcp.task_artifacts import validate_task_id


def saved_clips(folder, parent, start, end):
    """Use only complete, matching ranges and server-generated paths, never a path from JSON."""
    if not parent or start is None or end is None:
        return []
    root = folder.parent / validate_task_id(parent)
    try:
        prior = json.loads((root / "result.json").read_text(encoding="utf-8"))
        if (
            prior.get("kind") != "segment"
            or prior.get("needs_confirmation")
            or prior.get("start") != start
            or prior.get("end") != end
        ):
            return []
        clips = prior.get("clips") or []
        if len(clips) != math.ceil((end - start) / CLIP_SECONDS):
            return []
        paths = []
        for i, clip in enumerate(clips):
            path = root / "gen" / "clips" / f"clip_{i + 1}.mp4"
            left = start + i * CLIP_SECONDS
            if (
                clip["start"] != left
                or clip["end"] != min(left + CLIP_SECONDS, end)
                or path.resolve()
                != root.parent.resolve() / parent / "gen" / "clips" / path.name
                or not path.is_file()
                or not path.stat().st_size
            ):
                return []
            paths.append(path)
        return paths
    except (KeyError, ValueError, TypeError, OSError):
        return []


def _sheet(clip, start, end):
    """Decode once, fit portrait or landscape frames, label them on the original timeline."""
    import av
    from PIL import Image, ImageDraw, ImageFont

    count = min(9, max(1, math.ceil((end - start) / 2)))
    cols = min(3, count)
    with av.open(
        str(clip), format="mov", options={"protocol_whitelist": "file,pipe"}
    ) as src:
        stream = src.streams.video[0]
        w, h = (360, 540) if stream.height > stream.width else (640, 360)
        sheet = Image.new(
            "RGB", (w * cols, (h + 30) * math.ceil(count / cols)), "#111827"
        )
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=19)
        times = []
        for frame in src.decode(stream):
            if frame.time is None or frame.time < len(times) * (end - start) / count:
                continue
            if frame.time >= end - start:
                break
            thumb = frame.to_image()
            thumb.thumbnail((w, h))
            x, y = len(times) % cols * w, len(times) // cols * (h + 30)
            sheet.paste(
                thumb, (x + (w - thumb.width) // 2, y + (h - thumb.height) // 2)
            )
            at = round(start + frame.time, 3)
            times.append(at)
            minutes, seconds = divmod(at, 60)
            draw.text(
                (x + 9, y + h + 3),
                f"{int(minutes):02}:{seconds:06.3f}   |   {at:g}s",
                font=font,
                fill="white",
            )
            if len(times) == count:
                break
        if not times:
            raise RuntimeError("片段没有可读画面")
        data = BytesIO()
        sheet.save(data, format="JPEG", quality=88)
        return data.getvalue(), times


def prepare_clip(
    folder, index, video, audio, start, end, offset, audio_offset, cancel_event
):
    directory = folder / "gen" / "clips"
    directory.mkdir(parents=True, exist_ok=True)
    clip = directory / f"clip_{index + 1}.mp4"
    if audio and (not audio.is_file() or not probe(audio).audio or probe(video).audio):
        audio = None
    info = make_clip(
        video,
        audio,
        max(0, start - offset),
        end - offset,
        clip,
        cancel_event,
        audio_start=max(0, start - audio_offset),
    )
    check_cancel(cancel_event)
    return {
        "path": str(clip.resolve()),
        "start": start,
        "end": end,
        "duration": info.duration,
        "has_audio": info.audio,
    }


def media_content(folder, index, kind, at, guard):
    """Return one requested attachment, keeping binary data out of status polling."""
    import base64
    import subprocess

    from mcp.types import AudioContent, CallToolResult, ImageContent, TextContent

    root = folder.parent.resolve() / folder.name

    def checked(relative):
        path = folder / relative
        guard(path, "片段素材")
        if path.resolve() != root / relative or not path.is_file():
            raise ValueError("片段素材缺失或路径无效，请重新提交片段任务")
        return path

    result = json.loads(checked("result.json").read_text(encoding="utf-8"))
    clips = result.get("clips") or []
    if result.get("kind") != "segment" or not 1 <= index <= len(clips):
        raise ValueError("没有对应的片段，请查看 result.clips，序号从 1 开始")
    clip = clips[index - 1]
    start, end = clip["start"], clip["end"]
    meta = dict(clip_index=index, start=start, end=end, media_type=kind)
    if at is not None and kind != "frame":
        raise ValueError("at 只用于读取指定画面，请选择 media_type='frame'")
    path = checked(f"gen/clips/clip_{index}.mp4")
    if kind == "sheet":
        try:
            data, meta["frame_times"] = _sheet(path, start, end)
        except (IndexError, OSError, ValueError, RuntimeError):
            raise ValueError("无法读取片段画面，请检查视频文件") from None
        if len(data) > 2 * 1024**2:
            raise ValueError("拼图较大，请按时间点读取单帧")
    else:
        args = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "mov",
        ]
        if kind == "frame":
            if at is None or not start <= at < end:
                raise ValueError(
                    f"at 应为原片秒数，范围为 {start:g} 到 {end:g} 秒，不含终点"
                )
            meta.update(at=at, clip_time=at - start)
            args += [
                "-ss",
                str(at - start),
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(1280,iw)':-2",
                "-c:v",
                "mjpeg",
                "-q:v",
                "2",
                "-f",
                "image2pipe",
            ]
        elif kind == "audio":
            if not clip.get("has_audio"):
                raise ValueError("该片段没有可用音轨")
            args += [
                "-i",
                str(path),
                "-vn",
                "-t",
                str(CLIP_SECONDS),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "wav",
            ]
        else:
            raise ValueError("请选择 sheet、frame 或 audio")
        try:
            data = subprocess.check_output(
                [*args, "pipe:1"], stderr=subprocess.DEVNULL, timeout=20
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError("读取片段失败，请检查 FFmpeg 和片段文件") from None
        if not data or len(data) > 2 * 1024**2:
            raise ValueError("没有可返回的媒体，请调整时间或直接读取片段文件")
    encoded = base64.b64encode(data).decode("ascii")
    block = (
        AudioContent(type="audio", mimeType="audio/wav", data=encoded)
        if kind == "audio"
        else ImageContent(type="image", mimeType="image/jpeg", data=encoded)
    )
    text = json.dumps(meta, ensure_ascii=False)
    # Keep the existing task tool's structured JSON envelope for all clients.
    return CallToolResult(
        content=[TextContent(type="text", text=text), block],
        structuredContent={"result": text},
    )
