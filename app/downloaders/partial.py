"""Seekable MP4 reads. Never give FFmpeg a network URL or accept an HTTP 200 body."""

import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from app.downloaders.bilibili_segment import PartMismatch, check_media_id
from app.downloaders.common import platform_access_message
from app.exceptions.task import TaskCancelledError, check_cancel
from app.utils.url_safety import PublicOnlySession, assert_public_http_url

BLOCK = 256 * 1024
MAX_BYTES = 32 * 1024**2


class PartialUnavailable(RuntimeError):
    """Partial access is unavailable. Callers must ask before downloading the full source."""


class OutOfRange(ValueError):
    """An invalid timestamp must not trigger a full-download suggestion."""


class ProbeLimit(Exception):
    """Stop searching without suggesting a full download."""


@dataclass
class Track:
    url: str = field(repr=False)
    headers: dict = field(default_factory=dict, repr=False)
    size: int | None = None
    alternates: tuple[str, ...] = field(default=(), repr=False)


@dataclass
class Media:
    video: Track
    audio: Track | None = None
    duration: float | None = None
    proxy: str | None = field(default=None, repr=False)
    chapters: list = field(default_factory=list)


def _seconds(value, scale=1):
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value) / scale
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _file_size(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    return value if type(value) is int and value > 0 else None


# Only explicit, increasing time menus provide reliable boundaries. Never
# interpret arbitrary numbers in a post or infer the last chapter's end.
_HEADING = re.compile(
    r"^\s*(?:[-•▶📍⏱️]\s*)?[\[【(（]?(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)"
    r"(?:[\]】)）\s:：｜|、.\-–—]+)(\S.*)$"
)


def description_chapters(text, duration):
    if not isinstance(text, str):
        return []
    points = []
    for line in text[:32000].splitlines():
        match = _HEADING.match(line.replace("：", ":"))
        if not match:
            continue
        hour, minute, second, title = match.groups()
        at = int(hour or 0) * 3600 + int(minute) * 60 + int(second)
        if (hour and int(minute) >= 60) or (duration and at > duration):
            return []
        if points and at <= points[-1][0]:
            return []
        points.append((at, title[:200]))
    return [
        {"start_time": start, "end_time": end, "title": title}
        for (start, title), (end, _) in zip(points, points[1:])
    ]


def _urls(values):
    if not isinstance(values, list):
        return ()
    return tuple(
        dict.fromkeys(
            value
            for value in values
            if isinstance(value, str) and value.startswith(("http://", "https://"))
        )
    )


def _short_media(platform, url, downloader, cancel_event, proxy):
    if platform == "xiaohongshu":
        from app.downloaders.xiaohongshu_downloader import _PAGE_HEADERS

        note = downloader._fetch(url)
        track = Track(note.video_url, _PAGE_HEADERS)
        # Only use backup URLs belonging to the selected rendition.
        video = note.raw.get("video") or {}
        streams = (video.get("media") or {}).get("stream") or {}
        for items in streams.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("masterUrl") == note.video_url:
                    track.alternates = _urls(item.get("backupUrls"))[:2]
                    track.size = _file_size(item.get("size"))
        duration, text = _seconds(note.duration), note.desc
    elif platform == "douyin":
        info = downloader.fetch_video_info(url, cancel_event=cancel_event)
        detail = info.get("aweme_detail") or {}
        video = detail.get("video") or {}
        urls = _urls((video.get("play_addr") or {}).get("url_list"))
        urls += _urls((video.get("download_addr") or {}).get("url_list"))
        if not urls:
            raise ValueError("抖音没有返回视频地址，请检查分享链接和平台登录状态")
        urls = tuple(dict.fromkeys(urls))
        track = Track(
            urls[0],
            {
                k: v
                for k, v in downloader.headers_config.items()
                if k.lower() in ("user-agent", "referer")
            },
            alternates=urls[1:3],
        )
        duration, text = _seconds(video.get("duration"), 1000), detail.get("desc")
    else:
        from app.downloaders.kuaishou_downloader import KuaiShou, duration_seconds

        photo = downloader._extract_photo(KuaiShou().run(url))
        if not photo.get("photoUrl"):
            raise ValueError("快手没有返回视频地址，请检查分享链接和平台登录状态")
        track = Track(photo["photoUrl"], {"Referer": "https://www.kuaishou.com/"})
        duration = duration_seconds(photo)
        text = photo.get("caption")
    check_cancel(cancel_event)
    return Media(
        track,
        duration=duration,
        proxy=proxy,
        chapters=description_chapters(text, duration),
    )


def resolve_media(url, platform, downloader, cancel_event):
    """Extract metadata only, preferring indexed HTTPS MP4 over playlists."""
    check_cancel(cancel_event)
    assert_public_http_url(url)
    from app.services.proxy_config_manager import ProxyConfigManager

    proxy = ProxyConfigManager().get_proxy_url()
    if platform == "generic" and urlsplit(url).path.lower().endswith(
        (".mp4", ".mov", ".m4v")
    ):
        return Media(Track(url), proxy=proxy)
    if platform in ("xiaohongshu", "douyin", "kuaishou"):
        # Login walls and deleted posts are not a reason to ask for a full download.
        return _short_media(platform, url, downloader, cancel_event, proxy)
    try:
        import yt_dlp

        from app.downloaders.youtube_downloader import (
            _apply_browser_headers,
            _apply_js_challenge,
        )

        opts = dict(
            quiet=True,
            no_warnings=True,
            noplaylist=True,
            skip_download=True,
            playlistend=1,
            check_formats=False,
            socket_timeout=15,
            format="bv[ext=mp4][protocol^=http][height<=720]+ba[ext=m4a][protocol^=http]/b[ext=mp4][protocol^=http]/bv[ext=mp4][protocol^=http]",
        )
        if platform == "bilibili":
            opts["http_headers"] = {"Referer": "https://www.bilibili.com/"}
            proxy = None
        else:
            _apply_browser_headers(opts)
            if proxy:
                opts["proxy"] = proxy
        if platform == "youtube":
            _apply_js_challenge(opts)
            if downloader._browser:
                opts["cookiesfrombrowser"] = (downloader._browser,)
        if (
            platform in ("youtube", "bilibili")
            and "cookiesfrombrowser" not in opts
            and downloader._cookiefile
        ):
            opts["cookiefile"] = downloader._cookiefile
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        check_cancel(cancel_event)
        if info.get("is_live") or info.get("entries") is not None:
            raise ValueError("直播或播放列表无法按单个视频定位，请提供单条录播视频链接")
        if platform == "bilibili":
            check_media_id(url, info)
        tracks = info.get("requested_formats") or [info]

        def track(item):
            if (
                item.get("protocol") not in ("http", "https")
                or item.get("fragments")
                or item.get("has_drm")
            ):
                raise PartialUnavailable("该媒体流没有可直接定位的 MP4 索引")
            return Track(
                item["url"],
                item.get("http_headers") or {},
                _file_size(item.get("filesize"))
                or _file_size(item.get("filesize_approx")),
            )

        duration = _seconds(info.get("duration"))
        return Media(
            track(tracks[0]),
            track(tracks[1]) if len(tracks) > 1 else None,
            duration,
            proxy,
            info.get("chapters")
            or description_chapters(info.get("description"), duration),
        )
    except (TaskCancelledError, PartialUnavailable, PartMismatch, ValueError):
        raise
    except Exception as exc:
        check_cancel(cancel_event)
        if message := platform_access_message(platform, exc):
            raise ValueError(message) from None
        raise PartialUnavailable("平台未提供可定位的 MP4 流，或需要登录") from None


class Budget:
    def __init__(self, cancel_event, progress):
        self.cancel_event = cancel_event
        self.progress = progress
        self.used = 0
        self.last = 0
        self.deadline = time.monotonic() + 120

    def check(self):
        check_cancel(self.cancel_event)
        if time.monotonic() > self.deadline or self.used >= MAX_BYTES:
            raise PartialUnavailable("片段读取超时或超过 32 MiB，已停止")

    def add(self, n):
        self.used += n
        if time.monotonic() - self.last >= 1:
            self.progress(f"正在读取片段，已读取 {self.used / 1024**2:.2f} MiB")
            self.last = time.monotonic()


class RangeFile:
    """Minimal seekable PyAV input, with a bounded per-window block cache."""

    def __init__(self, session, track, budget, *, probing=False):
        self.session, self.track, self.budget = session, track, budget
        self.position = 0
        self.block_size = 32 * 1024 if track.size and track.size < 4 * BLOCK else BLOCK
        self.probing = probing
        if probing:
            self.block_size = (
                32 * 1024 if not track.size or track.size < 4 * BLOCK else 128 * 1024
            )
        # Unknown short files may fit entirely in a normal 256 KiB first request.
        self.first_size = self.block_size if track.size else 32 * 1024
        self.failure = None
        self.blocks = {}
        self.received = 0
        self.size = None
        self.headers = {
            k: v
            for k, v in track.headers.items()
            if k.lower()
            in ("user-agent", "referer", "origin", "accept", "accept-language")
        }
        # Never splice blocks from different renditions or CDNs. Switch only
        # before any bytes have been consumed, then keep that URL for this track.
        urls = (track.url, *track.alternates)
        for index, url in enumerate(urls):
            self.track.url = url
            try:
                self._block(0)
            except (PartialUnavailable, OSError):
                if index + 1 == len(urls):
                    raise
                self.budget.progress("首个媒体地址无法分段读取，正在尝试备用地址")
                self.track.size = self.size = None
            else:
                self.track.alternates = urls[index + 1 :]
                if self.size < 4 * BLOCK:
                    self.block_size = 32 * 1024
                break

    def _block(self, offset):
        if offset in self.blocks:
            return self.blocks[offset]
        self.budget.check()
        size_hint = self.block_size if offset else self.first_size
        last = offset + min(size_hint, MAX_BYTES - self.budget.used) - 1
        headers = {
            **self.headers,
            "Range": f"bytes={offset}-{last}",
            "Accept-Encoding": "identity",
        }
        with self.session.get(
            self.track.url, headers=headers, stream=True, timeout=(6, 12)
        ) as response:
            if response.status_code in (401, 403):
                raise PartialUnavailable(
                    f"媒体服务器拒绝读取（HTTP {response.status_code}），请检查登录状态或链接有效期"
                )
            if (
                response.status_code != 206
                or response.headers.get("Content-Encoding", "identity") != "identity"
            ):
                if (
                    response.status_code == 200
                    and response.headers.get("Content-Length", "").isdigit()
                ):
                    self.track.size = int(response.headers["Content-Length"])
                raise PartialUnavailable("服务器未接受分段读取，已停止")
            match = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not match:
                raise PartialUnavailable("服务器未返回有效媒体范围")
            begin, end, size = map(int, match.groups())
            if (
                begin != offset
                or end != min(last, size - 1)
                or end < begin
                or self.size not in (None, size)
            ):
                raise PartialUnavailable("服务器返回了错误的媒体范围")
            self.size = self.track.size = size
            if self.probing and self.budget.used + end - begin + 1 > min(
                8 * 1024**2, size // 3
            ):
                raise ProbeLimit("定位读取已达到 8 MiB 或该媒体流的三分之一")
            if not self.probing and self.received + end - begin + 1 >= size:
                raise PartialUnavailable("读取该片段需要获取整条媒体流，已停止")
            data = response.raw.read(end - begin + 1)
            self.budget.add(len(data))
            if len(data) != end - begin + 1:
                raise PartialUnavailable("片段数据不完整")
            self.received += len(data)
            self.blocks[offset] = data
            return data

    def tell(self):
        return self.position

    def seek(self, n, whence=os.SEEK_SET):
        pos = {os.SEEK_SET: 0, os.SEEK_CUR: self.position, os.SEEK_END: self.size}[
            whence
        ] + n
        if pos < 0:
            raise ValueError("无效的片段位置")
        self.position = pos
        return pos

    def read(self, n):
        # libavformat may retry a failed read. Stop without repeated requests or
        # emitting callback tracebacks containing signed media URLs.
        if self.failure:
            return b""
        if self.position >= self.size or n == 0:
            return b""
        index = (
            self.position
            if self.position < self.first_size
            else (self.position - self.first_size) % self.block_size
        )
        try:
            check_cancel(self.budget.cancel_event)
            block = self._block(self.position - index)
        except Exception as exc:
            self.failure = exc
            return b""
        data = block[index : index + n] if n > 0 else block[index:]
        self.position += len(data)
        return data


def _remux(reader, dest, start, end, **kwargs):
    try:
        return _copy_packets(reader, dest, start, end, **kwargs)
    finally:
        if reader.failure:
            raise reader.failure from None


def _open_mp4(reader):
    import av

    return av.open(
        reader,
        format="mov",
        options={
            "protocol_whitelist": "pipe",
            "enable_drefs": "0",
            "use_absolute_path": "0",
        },
    )


def probe_duration(reader):
    """Read only the MP4 index through the same bounded cache used for probing."""
    try:
        with _open_mp4(reader) as src:
            return _seconds(src.duration, 1_000_000)
    except Exception:
        check_cancel(reader.budget.cancel_event)
        raise PartialUnavailable("无法读取视频时长和索引") from None
    finally:
        if reader.failure:
            raise reader.failure from None


def _copy_packets(reader, dest, start, end, *, audio_only=False, with_audio=True):
    """Copy packets from the preceding keyframe; FFmpeg trims the preroll locally."""
    import av

    with _open_mp4(reader) as src:
        primary = (src.streams.audio if audio_only else src.streams.video)[0]
        tb = primary.time_base
        zero = primary.start_time or 0
        duration = float(primary.duration * tb) if primary.duration else None
        if duration and start >= duration:
            raise OutOfRange("起始时间超出视频时长")
        src.seek(zero + int(start / tb), stream=primary, backward=True)
        streams = [primary]
        if not audio_only and with_audio and src.streams.audio:
            streams.append(src.streams.audio[0])
        origin = None
        last = None
        with av.open(str(dest), "w", format="mp4") as out:
            # Copy packets with the source codec. AV1 decoders such as libdav1d
            # have no namesake encoder, and remuxing does not need one.
            targets = {
                s.index: out.add_stream_from_template(s, opaque=True) for s in streams
            }
            for packet in src.demux(*streams):
                check_cancel(reader.budget.cancel_event)
                if packet.dts is None or packet.pts is None:
                    continue
                if packet.stream.index == primary.index:
                    at = (packet.pts - zero) * tb
                    if origin is None:
                        origin = at
                        if (
                            float(at) > start + 0.15
                            or start - float(at) > 30
                            or (not audio_only and not packet.is_keyframe)
                        ):
                            raise PartialUnavailable("无法定位到目标附近的关键帧")
                    if (packet.dts - zero) * tb >= end:
                        break
                    last = max(last or 0, float(at + (packet.duration or 0) * tb))
                if origin is None:
                    continue
                delta = round((origin + zero * tb) / packet.time_base)
                packet.pts -= delta
                packet.dts -= delta
                packet.stream = targets[packet.stream.index]
                out.mux(packet)
        if (
            last is None
            or last <= start
            or (duration and last + 0.25 < min(end, duration))
        ):
            raise PartialUnavailable("未能读取请求的完整片段")
        return float(origin), min(end, last), duration


def read_audio_sample(reader, dest, start, end):
    """Reuse the same range cache for the index and adjacent audio probes."""
    reader.seek(0)
    try:
        return _remux(reader, dest, start, end, audio_only=True)
    except (ProbeLimit, PartialUnavailable, TaskCancelledError, OutOfRange):
        raise
    except IndexError:
        raise ProbeLimit("媒体没有可用音轨") from None
    except Exception:
        check_cancel(reader.budget.cancel_event)
        raise PartialUnavailable("无法按时间读取音频片段") from None


def read_window(media, folder: Path, start, end, budget, with_audio):
    """Only temporary local MP4 files leave this function. No signed URL is persisted."""
    if media.duration and start >= media.duration:
        raise ValueError("起始时间超出视频时长")
    try:
        with PublicOnlySession() as session:
            if media.proxy:
                session.proxies.update(http=media.proxy, https=media.proxy)
            video = folder / "window.mp4"
            origin, stop, duration = _remux(
                RangeFile(session, media.video, budget),
                video,
                start,
                end,
                with_audio=with_audio,
            )
            media.duration = duration or media.duration
            audio = None
            audio_origin = None
            if with_audio and media.audio:
                try:
                    audio_origin, _, _ = _remux(
                        RangeFile(session, media.audio, budget),
                        folder / "window.m4a",
                        start,
                        stop,
                        audio_only=True,
                    )
                    audio = folder / "window.m4a"
                except TaskCancelledError:
                    raise
                except Exception:
                    # The video is usable. A missing optional track must never
                    # cause a full-video download prompt.
                    check_cancel(budget.cancel_event)
                    budget.progress("独立音轨读取失败，继续使用已有画面")
            return video, audio, origin, audio_origin, stop
    except (PartialUnavailable, TaskCancelledError, OutOfRange):
        raise
    except Exception:
        check_cancel(budget.cancel_event)
        raise PartialUnavailable("该媒体没有可用的区间索引或分段读取失败") from None
