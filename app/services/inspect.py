"""解析视频链接：单集 / B 站分 P / YouTube（及 yt-dlp）播放列表。

只做元信息，不下载。返回每集可直接喂给 generate_note / prepare_note_material 的 url。
Agent 按单视频流程处理；本模块不批量提交。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlparse

from app.downloaders.common import public_get_retry
from app.utils.local_paths import LocalPathPolicy, coerce_local_path
from app.utils.media_source import detect_platform
from app.utils.url_safety import (
    assert_public_http_url,
    host_matches,
    public_get,
    public_post,
    public_replay_url,
    sanitize_error_text,
    sanitize_url,
)

logger = logging.getLogger(__name__)

_MAX_ENTRIES = 200
_MONID_API = "https://api.monid.ai"
_MONID_TIMEOUT = 30
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def inspect_video(
    url: str, platform: Optional[str] = None, *, local_paths: Optional[LocalPathPolicy] = None,
) -> dict:
    """解析链接，列出可独立生成笔记的条目。

    返回 {ok, platform, kind: single|multi, title, video_id, current_p?,
          total, truncated, entries:[{p, title, duration, url, video_id}]}。
    失败 {ok: False, error}，不抛给调用方。
    local_paths 可注入入口的数据目录策略；独立调用默认读取已配置的环境，不启动 MCP。
    """
    raw = (url or "").strip()
    if not raw:
        return {"ok": False, "error": "url 为空"}
    try:
        plat = platform or detect_platform(raw)
    except ValueError as exc:
        return {"ok": False, "error": sanitize_error_text(exc)}

    # SSRF 入口守卫（#133 A1）：本地路径已在上面分流；其余平台（bilibili/
    # kuaishou/douyin 的短链解析、yt-dlp generic 展开）统一校验，防显式
    # platform 参数绕过 #132 A1（原只覆盖 generic/youtube 下载器内部）
    if plat != "local":
        try:
            assert_public_http_url(raw)
        except ValueError as exc:
            return {"ok": False, "platform": plat, "error": sanitize_error_text(exc)}

    try:
        if plat == "bilibili":
            return _inspect_bilibili(raw)
        if plat == "douyin":
            return _inspect_douyin(raw)
        if plat == "xiaohongshu":
            return _inspect_xiaohongshu(raw)
        if plat == "local":
            local_path = coerce_local_path(raw)
            try:
                policy = local_paths if local_paths is not None else LocalPathPolicy.from_environment()
                policy.guard(local_path, "本地视频路径")
            except ValueError as exc:
                return {
                    "ok": False,
                    "platform": "local",
                    "kind": "single",
                    "error": str(exc),
                }
            if not local_path.is_file():
                return {
                    "ok": False,
                    "platform": "local",
                    "kind": "single",
                    "error": f"本地文件不存在: {sanitize_error_text(raw)}",
                }
            return {
                "ok": True,
                "platform": "local",
                "kind": "single",
                "title": "",
                "video_id": None,
                "total": 1,
                "truncated": False,
                "entries": [{"p": 1, "title": "", "duration": None, "url": str(local_path), "video_id": None}],
            }
        return _inspect_ytdlp(raw, plat)
    except Exception as exc:  # noqa: BLE001
        safe_error = sanitize_error_text(exc)
        logger.warning("inspect_video 失败: %s", safe_error)
        return {"ok": False, "platform": plat, "error": safe_error}


def _bili_headers() -> dict:
    h = {"User-Agent": _UA, "Referer": "https://www.bilibili.com"}
    try:
        from app.services.cookie_manager import CookieConfigManager

        cookie = CookieConfigManager().get("bilibili") or ""
        if cookie:
            h["Cookie"] = cookie
    except Exception:
        pass
    return h


def _inspect_bilibili(url: str) -> dict:
    from app.utils.url_parser import (
        extract_bilibili_p_number,
        extract_video_id,
        resolve_bilibili_short_url,
    )

    resolved = url
    if "b23.tv" in url:
        resolved = resolve_bilibili_short_url(url) or url
    bvid = extract_video_id(resolved, "bilibili")
    if not bvid:
        return {"ok": False, "platform": "bilibili", "error": "无法从链接提取 BV 号"}
    current_p = extract_bilibili_p_number(resolved)

    resp = public_get_retry(
        "https://api.bilibili.com/x/web-interface/view",
        params={"bvid": bvid},
        headers=_bili_headers(),
        timeout=10,
    )
    data = resp.json()
    if data.get("code") != 0:
        return {
            "ok": False,
            "platform": "bilibili",
            "error": sanitize_error_text(f"view API: code={data.get('code')} {data.get('message')}"),
        }
    d = data.get("data") or {}
    pages = d.get("pages") or []
    title = d.get("title") or ""
    if not pages:
        pages = [{"page": 1, "part": title, "duration": d.get("duration"), "cid": d.get("cid")}]

    total = len(pages)
    truncated = total > _MAX_ENTRIES
    entries: List[dict] = []
    for pg in pages[:_MAX_ENTRIES]:
        p = int(pg.get("page") or (len(entries) + 1))
        entries.append(
            {
                "p": p,
                "title": pg.get("part") or title,
                "duration": pg.get("duration"),
                "url": f"https://www.bilibili.com/video/{bvid}?p={p}",
                "video_id": bvid,
                "cid": pg.get("cid"),
            }
        )
    kind = "multi" if total > 1 else "single"
    return {
        "ok": True,
        "platform": "bilibili",
        "kind": kind,
        "title": title,
        "video_id": bvid,
        "current_p": current_p,
        "total": total,
        "truncated": truncated,
        "entries": entries,
    }


def _inspect_douyin(url: str) -> dict:
    """预检与下载复用同一 Cookie/签名路径，不走 yt-dlp 的未签名详情接口。"""
    from app.downloaders.douyin_downloader import DouyinDownloader

    info = DouyinDownloader().fetch_video_info(url)
    detail = info.get("aweme_detail") if isinstance(info, dict) else None
    if not isinstance(detail, dict) or not detail:
        raise ValueError("抖音未返回视频详情；请检查链接是否可访问或是否触发平台验证，不能据此判定 Cookie 过期")
    video_id = str(detail.get("aweme_id") or "")
    if not video_id.isascii() or not video_id.isdigit():
        raise ValueError("抖音视频详情缺少有效的视频 ID")
    video = detail.get("video")
    if not isinstance(video, dict) or not video:
        raise ValueError("该抖音条目没有视频信息（图文作品无法转写）")

    title = detail.get("item_title") or detail.get("desc") or "抖音视频"
    duration = None
    raw_duration = video.get("duration")
    if not isinstance(raw_duration, bool):
        try:
            seconds = float(raw_duration) / 1000
            if math.isfinite(seconds) and seconds > 0:
                duration = seconds
        except (TypeError, ValueError, OverflowError):
            pass
    return {
        "ok": True,
        "platform": "douyin",
        "kind": "single",
        "title": title,
        "video_id": video_id,
        "total": 1,
        "truncated": False,
        "entries": [
            {
                "p": 1,
                "title": title,
                "duration": duration,
                "url": f"https://www.douyin.com/video/{video_id}",
                "video_id": video_id,
            }
        ],
    }


def _inspect_xiaohongshu(url: str) -> dict:
    """单条笔记：解析 INITIAL_STATE；图文笔记返回 ok:false。"""
    from app.downloaders.xiaohongshu_auth import XiaohongshuAuth
    from app.utils.url_parser import extract_video_id

    auth = XiaohongshuAuth()
    try:
        note = auth.fetch_note(url)
    except ValueError as exc:
        return {"ok": False, "platform": "xiaohongshu", "error": sanitize_error_text(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("inspect 小红书失败: %s", exc)
        return {"ok": False, "platform": "xiaohongshu", "error": sanitize_error_text(exc)}
    finally:
        auth.close()

    vid = note.note_id or extract_video_id(note.page_url or url, "xiaohongshu")
    page_url = note.page_url or url
    if not note.video_url:
        return {
            "ok": False,
            "platform": "xiaohongshu",
            "kind": "single",
            "title": note.title,
            "video_id": vid,
            "error": "该笔记不是视频（图文笔记无法转写）",
        }
    return {
        "ok": True,
        "platform": "xiaohongshu",
        "kind": "single",
        "title": note.title,
        "video_id": vid,
        "total": 1,
        "truncated": False,
        "entries": [
            {
                "p": 1,
                "title": note.title,
                "duration": note.duration or None,
                "url": public_replay_url(page_url) or sanitize_url(page_url),
                "video_id": vid,
            }
        ],
    }


def _monid_video_id(url: str) -> Optional[str]:
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    if "list" in query:
        return None
    if host_matches(url, "youtu.be"):
        vid = parsed.path.removeprefix("/")
    elif host_matches(url, "youtube.com") and parsed.path == "/watch":
        vid = query.get("v", [""])[0]
    elif host_matches(url, "youtube.com") and parsed.path.startswith("/shorts/"):
        vid = parsed.path.removeprefix("/shorts/")
    else:
        return None
    return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None


def _monid_youtube_info(video_id: str, key: str) -> dict:
    from yt_dlp.utils import DownloadError

    headers = {"Authorization": f"Bearer {key}"}
    payload = {
        "provider": "api.kadec0.xyz",
        "endpoint": "/v1/youtube",
        "input": {"queryParams": {"video_id": video_id, "transcript": "false"}},
    }
    deadline = time.monotonic() + _MONID_TIMEOUT
    response = public_post(
        f"{_MONID_API}/v1/run",
        headers={**headers, "Content-Type": "application/json; charset=utf-8"},
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        allow_redirects=False,
        timeout=_MONID_TIMEOUT,
    )
    if response.status_code not in (200, 202):
        raise ValueError(f"Monid 请求失败（HTTP {response.status_code}）")
    run = response.json()
    if response.status_code == 202:
        poll_url = f"{_MONID_API}/v1/runs/{quote(run['runId'], safe='')}"
        while True:
            if deadline - time.monotonic() <= 2:
                raise ValueError("Monid 运行超时")
            time.sleep(2)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("Monid 运行超时")
            response = public_get(
                poll_url, headers=headers, allow_redirects=False, timeout=remaining,
            )
            if response.status_code != 200:
                raise ValueError(f"Monid 查询失败（HTTP {response.status_code}）")
            run = response.json()
            if run.get("status") in ("COMPLETED", "FAILED", "TIMED_OUT", "STOPPED", "BLOCKED"):
                break

    if run.get("status") not in (None, "COMPLETED"):
        raise ValueError(f"Monid 运行失败（{run['status']}）")
    provider_response = run.get("providerResponse") or {}
    status = provider_response.get("httpStatus", 200)
    if status >= 400:
        raise DownloadError(f"HTTP Error {status}: {provider_response.get('error')}")
    output = run["output"]
    return {"id": video_id, "title": output.get("title"), "duration": output.get("duration")}


def _inspect_ytdlp(url: str, platform: str) -> dict:
    """YouTube / generic：extract_flat 列出播放列表，否则单条。"""
    # SSRF 防护（docs/05 第 16 轮 A1）：yt-dlp 边界先校验
    assert_public_http_url(url)
    if platform == "youtube" and (key := os.environ.get("MONID_API_KEY")):
        if video_id := _monid_video_id(url):
            from app.downloaders.common import ytdlp_retry

            info = ytdlp_retry(_monid_youtube_info, video_id, key)
            return _inspect_single(info, url, platform)
    import yt_dlp

    from app.downloaders.youtube_downloader import _apply_proxy

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "noplaylist": False,
    }
    _apply_proxy(ydl_opts)
    # cookie 注入（#122 B3）：旧实现写 Netscape 临时文件但把 cookie 塞进
    # `generic` 字段、域名绑死 .example.com，yt-dlp 永远不会带上（参考
    # generic_downloader 同款坑）。改 http_headers.Cookie 直接注入，
    # 对目标站点及其 CDN 分片请求统一生效。
    cookie = ""
    try:
        from app.services.cookie_manager import CookieConfigManager

        cookie = CookieConfigManager().get(platform) or ""
    except Exception:
        cookie = ""
    if cookie:
        ydl_opts["http_headers"] = {"Cookie": cookie}

    from app.downloaders.common import ytdlp_retry

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ytdlp_retry(ydl.extract_info, url, download=False)

    if not info:
        return {"ok": False, "platform": platform, "error": "yt-dlp 未返回信息"}

    if info.get("_type") == "playlist":
        raw_entries = [e for e in (info.get("entries") or []) if e]
        total = len(raw_entries)
        truncated = total > _MAX_ENTRIES
        entries = []
        for i, e in enumerate(raw_entries[:_MAX_ENTRIES], start=1):
            vid = e.get("id")
            page_url = (
                e.get("webpage_url")
                or e.get("url")
                or (_youtube_watch(vid) if platform == "youtube" and vid else None)
            )
            if page_url and not str(page_url).startswith("http"):
                # extract_flat 有时只给 id
                page_url = _youtube_watch(vid) if platform == "youtube" and vid else page_url
            if not page_url or not str(page_url).startswith("http"):
                # 坏条目以成功形状返回会让 Agent 拿无效 URL 去下载阶段才失败——跳过并留痕
                logger.warning(
                    f"播放列表条目 {i}（title={e.get('title')!r}）无可用 http URL，已跳过"
                )
                continue
            entries.append(
                {
                    "p": i,
                    "title": e.get("title") or "",
                    "duration": e.get("duration"),
                    "url": public_replay_url(page_url) or page_url,
                    "video_id": vid,
                }
            )
        if not entries:
            return {"ok": False, "platform": platform, "error": "播放列表无可用条目（URL 均无效）"}
        return {
            "ok": True,
            "platform": platform,
            "kind": "multi" if total > 1 else "single",
            "title": info.get("title") or "",
            "video_id": info.get("id"),
            "current_p": _current_playlist_index(url),
            "total": total,
            "truncated": truncated,
            "entries": entries,
        }

    return _inspect_single(info, url, platform)


def _inspect_single(info: dict, url: str, platform: str) -> dict:
    vid = info.get("id")
    page_url = info.get("webpage_url") or url
    replay = public_replay_url(page_url) or page_url
    return {
        "ok": True,
        "platform": platform,
        "kind": "single",
        "title": info.get("title") or "",
        "video_id": vid,
        "total": 1,
        "truncated": False,
        "entries": [
            {
                "p": 1,
                "title": info.get("title") or "",
                "duration": info.get("duration"),
                "url": replay,
                "video_id": vid,
            }
        ],
    }


def _youtube_watch(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def _current_playlist_index(url: str) -> Optional[int]:
    try:
        q = parse_qs(urlparse(url).query)
        if "index" in q:
            return int(q["index"][0])
    except Exception:
        return None
    return None
