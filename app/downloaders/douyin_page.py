"""Read one public Douyin video's metadata from an isolated desktop page."""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from app.downloaders.share_cache import ShareCache
from app.exceptions.task import TaskCancelledError, check_cancel
from app.utils.url_safety import host_matches, is_public_http_url

_DETAIL = "/aweme/v1/web/aweme/detail/"
_HOME = "https://www.douyin.com"
_pages = ShareCache()
_HELP = "抖音未返回目标视频详情，请确认作品在官网可播放，或运行 videonote login douyin 检查登录状态"


class PageUnavailable(RuntimeError):
    """A user-facing failure without Playwright's request URLs."""


def cached_public_info(aweme_id):
    return _pages.get(_pages.key(aweme_id))


def _is_detail(url):
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.netloc == "www.douyin.com"
        and parts.path == _DETAIL
    )


def _allowed(request, target):
    """Never play the feed. Only load the page, its scripts and metadata."""
    url = request.url
    if request.method != "GET" or not url.startswith("https://"):
        return False
    if request.resource_type == "document":
        return url == target and is_public_http_url(url)
    if request.resource_type in ("xhr", "fetch"):
        return _is_detail(url) and is_public_http_url(url)
    if request.resource_type != "script":
        return False
    return host_matches(
        url,
        "douyin.com",
        "douyinstatic.com",
        "bytegoofy.com",
        "bytedance.com",
        "bytedance.net",
        "byteimg.com",
        "bytescm.com",
        "bytetos.com",
    ) and is_public_http_url(url)


def _read_page(aweme_id, cancel_event):
    from playwright.sync_api import Error, sync_playwright

    target = f"{_HOME}/video/{aweme_id}"
    with sync_playwright() as pw:
        for channel in ("chrome", "msedge", None):
            check_cancel(cancel_event)
            try:
                browser = pw.chromium.launch(
                    channel=channel,
                    headless=True,
                    chromium_sandbox=True,
                    timeout=8000,
                )
                break
            except Error:
                continue
        else:
            raise PageUnavailable(
                "抖音详情接口不可用，请安装 Chrome 或 Edge 后重试，或检查抖音登录状态"
            )
        try:
            context = browser.new_context(
                locale="zh-CN", service_workers="block", accept_downloads=False
            )
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if _allowed(route.request, target)
                    else route.abort()
                ),
            )
            page = context.new_page()
            found = []

            def capture(response):
                if response.status != 200 or not _is_detail(response.url):
                    return
                try:
                    data = response.json()
                except (ValueError, Error):
                    return
                detail = data.get("aweme_detail") if isinstance(data, dict) else None
                if isinstance(detail, dict) and str(detail.get("aweme_id")) == aweme_id:
                    found.append({"aweme_detail": detail})

            page.on("response", capture)
            check_cancel(cancel_event)
            deadline = time.monotonic() + 16
            page.goto(target, wait_until="commit", timeout=8000)
            while not found and time.monotonic() < deadline:
                check_cancel(cancel_event)
                page.wait_for_timeout(150)
            check_cancel(cancel_event)
            if found:
                return found[0]
            raise PageUnavailable(_HELP)
        finally:
            browser.close()


def public_video_info(aweme_id, cancel_event=None):
    """Sync Playwright needs its own thread when called from an async MCP host."""
    if not re.fullmatch(r"[0-9]{1,24}", aweme_id):
        raise ValueError("无法确认抖音视频 ID，请提供单条视频链接")
    check_cancel(cancel_event)
    key = _pages.key(aweme_id)
    saved = _pages.get(key)
    if saved is not None:
        return saved
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(_read_page, aweme_id, cancel_event).result()
        check_cancel(cancel_event)
        _pages.put(key, result)
        return result
    except TaskCancelledError:
        raise
    except PageUnavailable:
        raise
    except Exception:
        check_cancel(cancel_event)
        raise ValueError(_HELP) from None
