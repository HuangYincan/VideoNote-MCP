"""Public-page resolution, transient metadata and copied share text."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.parse import urljoin

import pytest

from app.downloaders import douyin_downloader, douyin_page
from app.downloaders import xiaohongshu_auth as xhs
from app.downloaders.share_cache import ShareCache
from app.exceptions.task import TaskCancelledError
from app.services.inspect import inspect_video
from app.utils import url_parser
from app.utils.media_source import detect_platform, share_url

NOTE = "6411cf99000000001300b6d9"
SHORT = "https://xhslink.com/o/demo"
LONG = f"https://www.xiaohongshu.com/discovery/item/{NOTE}?xsec_token=private"
ID = "7664861474845658402"
VIDEO = "https://www.douyin.com/video/" + ID


@pytest.mark.parametrize(
    "link,platform",
    [
        (SHORT, "xiaohongshu"),
        ("https://v.douyin.com/abc/", "douyin"),
        (LONG, "xiaohongshu"),
    ],
)
def test_share_text(link, platform):
    text = f"这个视频讲了什么？ {link}，复制后打开"
    assert share_url(text) == link and detect_platform(text) == platform


def test_no_rewrite_unrelated_sources():
    for raw in (
        "/tmp/abc",
        "https://example.org/?url=" + SHORT,
        "标题 https://evilxhslink.com/demo",
        VIDEO + " " + SHORT,
    ):
        assert share_url(raw) == raw


def test_xhs_login_redirect_is_not_a_note_and_short_link_is_retained(monkeypatch):
    monkeypatch.setattr(url_parser, "assert_public_http_url", lambda *_: None)
    url_parser.resolve_xiaohongshu_short_url.cache_clear()
    assert (
        url_parser.extract_video_id(
            "https://www.xiaohongshu.com/login?next=" + LONG, "xiaohongshu"
        )
        is None
    )
    monkeypatch.setattr(
        url_parser,
        "public_head",
        Mock(return_value=SimpleNamespace(url=SHORT, status_code=404)),
    )
    response = MagicMock(
        url=SHORT, history=[], is_redirect=True, headers={"Location": LONG}
    )
    response.__enter__.return_value = response
    get = Mock(return_value=response)
    monkeypatch.setattr(url_parser, "public_get", get)
    assert url_parser.resolve_xiaohongshu_short_url(SHORT) == LONG
    assert get.call_args.kwargs["allow_redirects"] is False
    get.assert_called_once()
    monkeypatch.setattr("app.services.inspect.assert_public_http_url", lambda *_: None)
    auth = Mock()
    auth.fetch_note.return_value = xhs.XiaohongshuNote(
        NOTE, video_url="https://example.org/media", page_url=LONG
    )
    monkeypatch.setattr(xhs, "XiaohongshuAuth", lambda: auth)
    result = inspect_video(f"复制 {SHORT} 打开小红书")
    assert result["entries"][0]["url"] == SHORT and "private" not in json.dumps(result)
    auth.fetch_note.assert_called_once_with(SHORT)
    signed = inspect_video(LONG)
    assert signed["entries"][0]["use_original_url"] and "private" not in json.dumps(
        signed
    )
    url_parser.resolve_xiaohongshu_short_url.cache_clear()


def test_xhs_preflight_reuse_is_scoped_to_account_and_source(monkeypatch):
    monkeypatch.setattr(xhs, "_notes", ShareCache())
    monkeypatch.setattr(xhs, "assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(xhs, "canonicalize_note_url", lambda _: LONG)
    session = MagicMock()
    note = {
        "video": {
            "media": {"stream": {"h264": [{"masterUrl": "https://example.org/v.mp4"}]}}
        }
    }
    state = {"note": {"noteDetailMap": {NOTE: {"note": note}}}}
    session.get.return_value = SimpleNamespace(
        url=LONG, status_code=200, text="window.__INITIAL_STATE__=" + json.dumps(state)
    )
    monkeypatch.setattr(xhs, "PublicOnlySession", lambda: session)
    mgr = Mock()
    mgr.get.return_value = "web_session=first"

    def read(url):
        return xhs.XiaohongshuAuth(cookie_mgr=mgr).fetch_note(url)

    assert read(SHORT).video_url == read(SHORT).video_url
    session.get.assert_called_once()
    mgr.get.return_value = "web_session=second"
    read(SHORT)
    read(LONG)
    assert session.get.call_count == 3


def test_cache_expires_and_is_bounded(monkeypatch):
    now = [1]
    monkeypatch.setattr("app.downloaders.share_cache.time.monotonic", lambda: now[0])
    cache = ShareCache(ttl=5, limit=1)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") is None and cache.get("b") == 2
    now[0] += 5
    assert cache.get("b") is None


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setattr(douyin_page, "_pages", ShareCache())
    mgr = Mock()
    mgr.get.return_value = "synthetic-account"
    monkeypatch.setattr(douyin_downloader, "_get_cfm", lambda: mgr)
    monkeypatch.setattr(
        douyin_downloader.DouyinDownloader, "gen_real_msToken", lambda *a, **kw: ""
    )
    monkeypatch.setattr(douyin_downloader.ABogus, "get_value", lambda *a: "signature")
    response = Mock(status_code=403, content=b"unavailable")
    response.json.side_effect = ValueError()
    get = Mock(return_value=response)
    monkeypatch.setattr(douyin_downloader, "public_get", get)
    render = Mock(
        return_value={"aweme_detail": {"aweme_id": ID, "video": {"duration": 30000}}}
    )
    monkeypatch.setattr(douyin_page, "_read_page", render)
    return get, render


@pytest.mark.parametrize("status", [200, 403])
def test_douyin_public_page_single_read(native, status):
    get, render = native
    get.return_value.status_code = status
    get.return_value.content = b""
    for _ in range(2):
        data = douyin_downloader.DouyinDownloader().fetch_video_info(VIDEO)
        assert data["aweme_detail"]["aweme_id"] == ID
    get.assert_called_once()
    render.assert_called_once_with(ID, None)


def test_douyin_no_fallback_on_auth_required_or_different_id(native):
    get, render = native
    get.return_value.status_code = 401
    with pytest.raises(ValueError, match="登录状态"):
        douyin_downloader.DouyinDownloader().fetch_video_info(VIDEO)
    get.return_value.json.side_effect = None
    get.return_value.json.return_value = {"aweme_detail": {"aweme_id": "123"}}
    with pytest.raises(ValueError, match="作品 ID"):
        douyin_downloader.DouyinDownloader().fetch_video_info(VIDEO)
    render.assert_not_called()


def test_browser_limits_and_cancellation(native, monkeypatch):
    monkeypatch.setattr(douyin_page, "is_public_http_url", lambda _: True)

    def allowed(url, kind):
        return douyin_page._allowed(
            SimpleNamespace(method="GET", url=url, resource_type=kind), VIDEO
        )

    assert allowed(VIDEO, "document")
    assert allowed("https://www.douyin.com/aweme/v1/web/aweme/detail/?v=1", "xhr")
    assert not allowed(VIDEO + "1", "document")
    assert not allowed("https://www.douyin.com/play/123", "media")
    assert not allowed("https://example.com/script.js", "script")
    assert not allowed("https://www.douyin.com/aweme/v1/web/feed/", "fetch")
    event = threading.Event()
    event.set()
    with pytest.raises(TaskCancelledError):
        douyin_page.public_video_info(ID, event)
    with pytest.raises(ValueError):
        douyin_page.public_video_info("123/../")
    native[1].assert_not_called()


@pytest.mark.parametrize("returned", [NOTE, "other", None])
def test_xhs_mobile_requires_target_id(returned):
    video = {
        "noteId": returned,
        "title": "分享视频",
        "video": {
            "media": {
                "stream": {
                    "h264": [
                        {
                            "masterUrl": "https://example.org/video.mp4",
                            "duration": 219053,
                        }
                    ]
                }
            }
        },
    }
    state = {"noteData": {"data": {"noteData": video}}}
    note = xhs.note_from_state(state, NOTE, LONG)
    if returned == NOTE:
        assert note.duration == pytest.approx(219.053)
        assert note.title == "分享视频"
        assert note.video_url == "https://example.org/video.mp4"
    else:
        assert note.video_url is None and not note.raw


def test_xhs_mobile_page_accepts_app_schema(monkeypatch):
    monkeypatch.setattr(xhs, "assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(xhs, "canonicalize_note_url", lambda _: LONG)
    mgr = Mock()
    mgr.get.return_value = "web_session=fixture"
    session = MagicMock()
    data = {"noteData": {"data": {"noteData": {"noteId": NOTE, "type": "normal"}}}}
    session.get.return_value = SimpleNamespace(
        url=LONG, status_code=200, text="window.__INITIAL_STATE__=" + json.dumps(data)
    )
    note = xhs.XiaohongshuAuth(session=session, cookie_mgr=mgr).fetch_note(SHORT)
    assert "Mobile" in session.get.call_args.kwargs["headers"]["User-Agent"]
    assert note.raw["type"] == "normal" and not note.video_url


@pytest.mark.parametrize(
    "resolver,short,destination",
    [
        (
            url_parser.resolve_bilibili_short_url,
            "https://b23.tv/example",
            "https://www.bilibili.com/video/BV1xx411c7mD",
        ),
        (url_parser.resolve_douyin_short_url, "https://v.douyin.com/example/", VIDEO),
        (url_parser.resolve_xiaohongshu_short_url, SHORT, LONG),
    ],
)
@pytest.mark.parametrize("failure", ["timeout", "no_redirect", "login"])
def test_short_link_failure_does_not_poison_next_attempt(
    monkeypatch, resolver, short, destination, failure
):
    import requests

    resolver.cache_clear()
    monkeypatch.setattr(url_parser, "assert_public_http_url", lambda _: None)
    if failure == "timeout":
        first = requests.Timeout("temporary outage")
    elif failure == "login":
        first = SimpleNamespace(url=urljoin(destination, "/login?next=" + destination))
    else:
        first = SimpleNamespace(url=short)
    head = Mock(side_effect=[first, SimpleNamespace(url=destination)])
    monkeypatch.setattr(url_parser, "public_head", head)
    page = MagicMock(
        url=first.url if failure == "login" else short, history=[], is_redirect=False
    )
    page.__enter__.return_value = page
    monkeypatch.setattr(url_parser, "public_get", Mock(return_value=page))
    try:
        assert resolver(short) != destination
        assert resolver(short) == destination
        assert resolver(short) == destination
        assert head.call_count == 2
    finally:
        resolver.cache_clear()
