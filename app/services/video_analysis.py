"""Decode only the requested windows. Send bounded, metadata-free MP4 clips."""

import json
import math
import re
import secrets
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.downloaders.common import run_ffmpeg_cancellable
from app.exceptions.task import TaskCancelledError, check_cancel
from app.video_providers import VideoSettings, create_provider

CLIP_SECONDS = 60
MAX_CLIP_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True)
class Streams:
    duration: float
    video: bool
    audio: bool


def probe(path: Path) -> Streams:
    try:
        data = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-show_entries",
                    "format=duration:stream=codec_type:stream_disposition=attached_pic",
                    "-of",
                    "json",
                    str(path.resolve()),
                ],
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
        )
        types = {
            s["codec_type"]
            for s in data["streams"]
            if not s.get("disposition", {}).get("attached_pic")
        }
        duration = float(data["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError
        return Streams(duration, "video" in types, "audio" in types)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        raise RuntimeError("无法读取媒体时长或音视频流") from None


def windows(duration: float, cues: tuple[float, ...] = (), *, limit: int | None = None):
    """Use cue windows for sparse evidence, otherwise cover/survey the timeline."""
    if limit and cues:
        last_end = 0.0
        count = 0
        for t in cues:
            if last_end <= t < duration:
                last_end = min(t + 20, duration)
                yield max(0, t - 10), last_end
                count += 1
                if count >= limit:
                    return
        if count:
            return
    count = math.ceil(duration / CLIP_SECONDS)
    if limit and count > limit:
        for i in range(limit):
            start = i * (duration - CLIP_SECONDS) / (limit - 1) if limit > 1 else 0
            yield start, start + CLIP_SECONDS
    else:
        for i in range(count):
            yield i * CLIP_SECONDS, min((i + 1) * CLIP_SECONDS, duration)


def make_clip(
    video: Path,
    audio: Path | None,
    start: float,
    end: float,
    dest: Path,
    cancel_event=None,
    *,
    compact=False,
    audio_start=None,
) -> Streams:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for src, seek in ((video, start), (audio, audio_start if audio_start is not None else start)):
        if src:
            cmd += [
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                str(seek),
                "-i",
                str(src.resolve()),
            ]
    cmd += [
        "-t",
        str(end - start),
        "-map",
        "0:V:0",
        "-map",
        "1:a:0" if audio else "0:a:0?",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        "scale='min(1280,iw)':-2:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-maxrate",
        "1400k" if compact else "2300k",
        "-bufsize",
        "2800k" if compact else "4600k",
        "-c:a",
        "aac",
        "-ac",
        "1",
        "-b:a",
        "96k",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    run_ffmpeg_cancellable(
        cmd,
        output_path=str(dest),
        require_nonzero=True,
        timeout=180,
        cancel_event=cancel_event,
    )
    info = probe(dest)
    if not info.video or dest.stat().st_size > MAX_CLIP_BYTES:
        raise RuntimeError("片段无画面或超出大小限制")
    return info


def analyze_video(
    settings: VideoSettings,
    video: Path,
    audio_path: str | None,
    *,
    cues=(),
    sample=False,
    interval=None,
    question="",
    cancel_event=None,
    source_offset=0.0,
    audio_offset=0.0,
) -> dict:
    """Keep completed observations on partial failure. Never label an uninspected range as seen."""
    info = probe(video)
    if not info.video:
        raise ValueError("来源不含视频流")
    audio = None
    if (
        not info.audio
        and audio_path
        and Path(audio_path).is_file()
        and probe(Path(audio_path)).audio
    ):
        audio = Path(audio_path)
    if interval:
        start, end = interval
        if start >= source_offset + info.duration:
            raise ValueError("请求时间超出视频时长")
        ranges = [(start, min(end, source_offset + info.duration))]
    else:
        ranges = windows(info.duration, cues, limit=6 if sample else None)
    provider = create_provider(settings)
    result = {
        "deployment": settings.deployment,
        "model": settings.model,
        "duration": info.duration,
        "segments": [],
        "scope": "segment" if interval else ("sample" if sample else "full"),
    }
    with tempfile.TemporaryDirectory(prefix="videonote_clip_") as tmp:
        path = Path(tmp) / "clip.mp4"
        for start, end in ranges:
            check_cancel(cancel_event)
            try:
                clip = make_clip(
                    video,
                    audio,
                    max(0, start - source_offset),
                    end - source_offset,
                    path,
                    cancel_event,
                    compact=settings.deployment == "gemini",
                    audio_start=max(0, start - audio_offset),
                )
                check_cancel(cancel_event)
                answer = provider.analyze(
                    path.read_bytes(),
                    has_audio=clip.audio,
                    question=question,
                    cancel_event=cancel_event,
                )
                check_cancel(cancel_event)
            except TaskCancelledError:
                raise
            except (RuntimeError, OSError, ValueError):
                result["warning"] = "视频切片或服务请求失败，未完成的区间未经核对"
                break
            result["segments"].append(
                {"start": start, "end": end, "has_audio": clip.audio, "text": answer}
            )
    return result


def _check_test_code(answer: str, code: str) -> None:
    if re.findall(r"\d+", answer) != [code]:
        raise RuntimeError("服务已响应，但未正确返回测试口令。请检查文字模型设置。")


def test_connection(settings: VideoSettings, *, cancel_event=None) -> str | None:
    """Check the actual video payload without sending user content."""
    check_cancel(cancel_event)
    colors = {"red": "红", "green": "绿", "blue": "蓝", "yellow": "黄"}
    if settings.gateway:
        import io

        from PIL import Image

        from app.video_providers.gateway import Gateway

        gateway = Gateway(settings)
        code = str(1000 + secrets.randbelow(9000))
        transcript = f"测试口令是 {code}。"
        if settings.text_only:
            answer, _ = gateway.ask([], transcript, "只回复数字口令。", cancel_event=cancel_event)
            check_cancel(cancel_event)
            _check_test_code(answer, code)
            return settings.protocol
        # A 200 alone does not establish that the upstream actually read images.
        expected = [secrets.choice(list(colors)) for _ in range(4)]
        picture = Image.new("RGB", (480, 120))
        for i, color in enumerate(expected):
            picture.paste(color, (i * 120, 0, (i + 1) * 120, 120))
        buf = io.BytesIO()
        picture.save(buf, format="JPEG")
        answer, kind = gateway.ask(
            [buf.getvalue()],
            transcript if gateway.auto else "",
            "从左到右依次写出四个等宽色块的颜色，只输出四个汉字，可重复。没有收到图片时只回复转写中的数字口令。",
            cancel_event=cancel_event,
        )
        check_cancel(cancel_event)
        if kind == "text":
            _check_test_code(answer, code)
            return "responses_text" if gateway.responses else "text"
        if "".join(c for c in answer if c in colors.values()) != "".join(
            colors[c] for c in expected
        ):
            raise RuntimeError("未通过识图测试，建议检查多模态支持或选择仅字幕协议")
        return "responses" if gateway.responses else "frames"
    with tempfile.TemporaryDirectory(prefix="videonote_test_") as tmp:
        dest = Path(tmp) / "test.mp4"
        first, last = secrets.SystemRandom().sample(list(colors), 2)
        run_ffmpeg_cancellable(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color={first}:s=320x240:d=2[a];color={last}:s=320x240:d=2[b];[a][b]concat=n=2:v=1:a=0",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=4",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(dest),
            ],
            output_path=str(dest),
            require_nonzero=True,
            timeout=20,
            cancel_event=cancel_event,
        )
        check_cancel(cancel_event)
        provider = create_provider(settings)
        answer = provider.analyze(
            dest.read_bytes(), has_audio=True,
            question="视频先后出现两种纯色。请按时间顺序回答开头和结尾各是什么颜色，只输出两个表示颜色的汉字。",
            cancel_event=cancel_event,
        )
        check_cancel(cancel_event)
        names = re.findall(r"[红绿蓝黄]|\b(?:red|green|blue|yellow)\b", answer.lower())
        if [colors.get(name, name) for name in names] != [colors[first], colors[last]]:
            raise RuntimeError("服务已响应，但未正确识别视频中的颜色变化。请检查模型和视频协议。")
        if settings.deployment == "native":
            return provider.last_device


def _gateway_frames(
    video: Path, start: float, end: float, folder: Path, cancel_event
) -> list[bytes]:
    # Sample directly from the requested range, without transcoding or uploading audio.
    count = min(8, max(1, math.ceil((end - start) / 3)))
    rate = count / (end - start)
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
            "-t",
            str(end - start),
            "-i",
            str(video.resolve()),
            "-map",
            "0:V:0",
            "-vf",
            f"fps={rate}:round=up,scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease",
            "-frames:v",
            str(count),
            "-q:v",
            "3",
            "-map_metadata",
            "-1",
            str(folder / "frame-%02d.jpg"),
        ],
        cancel_event=cancel_event,
        timeout=90,
    )
    return [f.read_bytes() for f in sorted(folder.glob("frame-*.jpg"))]


def analyze_gateway(
    settings,
    video,
    segments,
    *,
    interval=None,
    question="",
    sample=False,
    cues=(),
    cancel_event=None,
    source_offset=0.0,
):
    """Keep transcript-only answers out of the visual evidence array."""
    from app.video_providers.gateway import Gateway, RequestRejected

    gateway = Gateway(settings)
    if video and not settings.text_only:
        try:
            duration = probe(video).duration
        except RuntimeError:
            return {"segments": [], "warning": "无法探测视频，未调用中转服务"}
    else:
        duration = max(
            (
                s.end
                for s in segments
                if isinstance(s.end, (int, float)) and math.isfinite(s.end)
            ),
            default=0,
        )
    if interval:
        ranges = [interval]
    else:
        ranges = windows(duration, cues, limit=6 if sample else None)
    result = {
        "deployment": settings.deployment,
        "model": settings.model,
        "duration": duration,
        "scope": "segment" if interval else "sample" if sample else "full",
        "segments": [],
        "text_segments": [],
    }
    for start, end in ranges:
        check_cancel(cancel_event)
        text = "\n".join(
            f"[{s.start:g}s] {s.text}"
            for s in segments
            if isinstance(s.start, (float, int))
            and isinstance(s.end, (float, int))
            and s.end > start
            and s.start < end
        )
        try:
            images = []
            if not gateway.text_only:
                with tempfile.TemporaryDirectory(prefix="videonote_frames_") as folder:
                    images = _gateway_frames(
                        video, max(0, start-source_offset), end-source_offset, Path(folder), cancel_event
                    )
            if gateway.text_only and not text.strip():
                continue
            answer, kind = gateway.ask(images, text, question, cancel_event)
            check_cancel(cancel_event)
            item = {
                "start": start,
                "end": end,
                "text": answer,
                "input": kind,
                "has_audio": False,
            }
            if kind == "frames":
                item["frame_count"] = len(images)
                result["segments"].append(item)
            else:
                result["text_segments"].append(item)
        except RequestRejected as exc:
            result["warning"] = f"{exc}，未完成的区间未经核对"
            break
        except (RuntimeError, ValueError, OSError):
            result["warning"] = "中转 API 请求或抽帧失败，未完成的区间未经核对"
            break
    if result["text_segments"]:
        result["warning"] = (
            result.get("warning", "") + " 部分或全部回答仅依据字幕，未核对画面。"
        ).strip()
    result["protocol"] = "responses" if gateway.responses else "chat"
    return result
