"""Public-share preflight must agree with the clip downloader, including access errors."""

import json
import threading
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
import yt_dlp

from app.downloaders import partial
from app.downloaders.kuaishou_downloader import KuaiShouDownloader
from app.downloaders.kuaishou_helper import kuaishou as ks
from app.downloaders.share_cache import ShareCache
from app.services.inspect import inspect_video
from app.utils.media_source import detect_platform, share_url

SHORT = "https://v.kuaishou.com/demo"
VIDEO = "https://www.kuaishou.com/short-video/3xexample"
TIKTOK = "https://www.tiktok.com/@example/video/1234567890123456789"


def details(**changes):
    photo = {
        "id": "3xexample",
        "caption": "示例教程",
        "duration": 65250,
        "photoUrl": "https://media.example.com/video.mp4?token=private",
    }
    return {"data": {"visionVideoDetail": {"photo": {**photo, **changes}}}}


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr("app.services.inspect.assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(partial, "assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(
        "app.services.proxy_config_manager.ProxyConfigManager.get_proxy_url",
        lambda *_: None,
    )
    monkeypatch.setattr(
        yt_dlp.YoutubeDL,
        "extract_info",
        Mock(side_effect=AssertionError("wrong extractor")),
    )
    monkeypatch.setattr(ks, "_details", ShareCache())
    mgr = Mock()
    mgr.get.return_value = "session=first"
    monkeypatch.setattr(ks, "_get_cfm", lambda: mgr)
    response = Mock(url=VIDEO)
    get = Mock(return_value=nullcontext(response))
    monkeypatch.setattr(ks, "public_get", get)
    fetch = Mock(return_value=details())
    monkeypatch.setattr(ks.KuaiShou, "get_video_details", fetch)
    return mgr, get, fetch


@pytest.mark.parametrize("url,platform", [(SHORT, "kuaishou"), (TIKTOK, "tiktok")])
def test_short_platform_copied_text(url, platform):
    text = f"这条视频 {url}，复制后打开"
    assert share_url(text) == url and detect_platform(text) == platform
    assert share_url(text + " " + SHORT) == text + " " + SHORT


def test_kuaishou_preflight_to_clip_same_video_and_account(transport):
    mgr, get, fetch = transport
    result = inspect_video(f"看这个 {SHORT}?token=private 复制后打开")
    assert result["ok"] and result["platform"] == "kuaishou"
    assert "private" not in json.dumps(result)
    assert result["entries"] == [
        {
            "p": 1,
            "url": VIDEO,
            "video_id": "3xexample",
            "duration": 65.25,
            "title": "示例教程",
        }
    ]
    meta = partial.resolve_media(
        result["entries"][0]["url"], "kuaishou", KuaiShouDownloader(), None
    )
    assert meta.duration == 65.25 and meta.video.url.endswith("?token=private")
    assert "Cookie" not in meta.video.headers
    assert "Cookie" not in get.call_args.kwargs["headers"]
    get.assert_called_once()
    fetch.assert_called_once()
    mgr.get.return_value = "session=second"
    assert inspect_video(VIDEO)["ok"]
    assert fetch.call_count == 2


def test_kuaishou_challenge_stops_before_full_download_and_allows_retry(transport):
    _, _, fetch = transport
    blocked = {
        "data": {
            "result": 2,
            "jsSdkUrl": "https://example.com/?token=private",
            "url": "private",
        }
    }
    fetch.side_effect = [blocked, blocked, details()]
    result = inspect_video(VIDEO)
    assert (
        not result["ok"]
        and "验证" in result["error"]
        and "private" not in result["error"]
    )
    with pytest.raises((ValueError, RuntimeError), match="验证") as error:
        partial.resolve_media(
            VIDEO, "kuaishou", KuaiShouDownloader(), threading.Event()
        )
    assert not isinstance(error.value, partial.PartialUnavailable)
    assert inspect_video(VIDEO)["ok"]
    assert fetch.call_count == 3


@pytest.mark.parametrize("value", ["", "another", "../invalid", None])
def test_wrong_or_missing_photo_is_not_cached(value, transport):
    _, _, fetch = transport
    fetch.side_effect = [details(id=value), details()]
    assert not inspect_video(VIDEO)["ok"]
    assert inspect_video(VIDEO)["ok"]


def test_unrelated_host_never_gets_session_or_resolves_a_kuaishou_id(transport):
    mgr, get, fetch = transport
    url = "https://notkuaishou.com/short-video/3xexample"
    assert not inspect_video(url, "kuaishou")["ok"]
    mgr.get.assert_not_called()
    get.assert_not_called()
    fetch.assert_not_called()
    get.return_value = nullcontext(Mock(url=url))
    assert not inspect_video(SHORT)["ok"]
    fetch.assert_not_called()


@pytest.mark.parametrize("value", [None, False, "NaN", "Infinity", -1, "invalid"])
def test_bad_duration_is_unknown_and_missing_title_has_fallback(value, transport):
    _, _, fetch = transport
    fetch.return_value = details(caption=None, duration=value)
    entry = inspect_video(VIDEO)["entries"][0]
    assert entry["title"] == "快手视频" and entry["duration"] is None


def test_tiktok_network_denial_is_not_a_range_failure(transport, monkeypatch):
    error = yt_dlp.utils.DownloadError(
        "ERROR: [TikTok] Your IP address is blocked from accessing this post"
    )
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", Mock(side_effect=error))
    result = inspect_video(TIKTOK)
    assert (
        not result["ok"]
        and "当前网络" in result["error"]
        and "本地视频" in result["error"]
    )
    with pytest.raises(ValueError, match="当前网络"):
        partial.resolve_media(TIKTOK, "tiktok", object(), None)


def test_missing_media_is_retryable_and_not_cached(transport):
    _, _, fetch = transport
    fetch.side_effect = [details(photoUrl=None), details()]
    result = inspect_video(VIDEO)
    assert not result["ok"] and "视频地址" in result["error"]
    assert inspect_video(VIDEO)["ok"] and fetch.call_count == 2


def test_kuaishou_transcription_metadata_uses_seconds(transport, tmp_path):
    result = KuaiShouDownloader().download(
        VIDEO, output_dir=str(tmp_path), skip_download=True
    )
    assert result.duration == 65.25 and result.video_id == "3xexample"
    assert result.video_path is None and not list(tmp_path.glob("*.mp4"))
