"""Part identity, bounded Bilibili lookup and visual fallback, all offline."""

import json
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from app.downloaders import bilibili_segment, partial, storyboard
from app.downloaders.bilibili_subtitle import BilibiliSubtitleFetcher
from app.models.transcriber_model import TranscriptSegment
from app.services import pipeline, segment_locator
from app.services.segment_intent import bili_markers, target
from app.video_providers import VideoSettings
from videonote_mcp import segment, server

URL = "https://www.bilibili.com/video/BV1TestPage"


@pytest.mark.parametrize("suffix", ["/p4", "?p=4", "/?p=4&vd_source=test"])
def test_one_part_for_captions_and_playback(tmp_path, monkeypatch, suffix):
    cid = Mock(return_value=404)
    monkeypatch.setattr(BilibiliSubtitleFetcher, "_get_cid", cid)
    captions = Mock(
        return_value=[
            TranscriptSegment(21, 24, "任务二（1）准备数据"),
            TranscriptSegment(48, 51, "第2小题，导出"),
        ]
    )
    monkeypatch.setattr(segment, "_captions", captions)
    result = segment.review(
        segment.SegmentRequest(
            "", None, None, "", None, None, exercise=(2, 1), locate_only=True
        ),
        tmp_path,
        URL + suffix,
        "bilibili",
        VideoSettings(),
        None,
    )
    assert result["bilibili"] == {"bvid": "BV1TestPage", "p": 4, "cid": 404}
    assert captions.call_args.args[2] == URL + "?p=4"
    assert result["play_url"] == URL + "?p=4&t=21"
    assert result["evidence"][1]["play_url"] == URL + "?p=4&t=48"
    assert result["locator"]["method"] == "captions"
    cid.assert_called_once_with("BV1TestPage", 4, cancel_event=None)


def test_shortlink_preserves_part(monkeypatch):
    monkeypatch.setattr(
        bilibili_segment,
        "resolve_bilibili_short_url",
        lambda _: URL + "?spm_id_from=test",
    )
    monkeypatch.setattr(BilibiliSubtitleFetcher, "_get_cid", lambda *a, **kw: 101)
    url, page = bilibili_segment.resolve_page("https://b23.tv/some?p=2", None)
    assert url == URL + "?p=2" and page["cid"] == 101


@pytest.mark.parametrize(
    "suffix", ["?p=0", "?p=-1", "?p=2&p=4", "/p2?p=3", "?p=4a", "?p=9999"]
)
def test_invalid_part_stops_before_downloader(tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(BilibiliSubtitleFetcher, "_get_cid", lambda *a, **kw: None)
    downloader = Mock()
    monkeypatch.setattr(pipeline, "get_downloader", downloader)
    with pytest.raises(ValueError, match="P"):
        segment.review(
            segment.SegmentRequest("", 1, 4, "", None, None),
            tmp_path,
            URL + suffix,
            "bilibili",
            VideoSettings(),
            None,
        )
    downloader.assert_not_called()


def test_mismatched_media_cannot_offer_full_download(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(partial, "assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(
        yt_dlp.YoutubeDL, "extract_info", lambda *a, **kw: {"id": "BV1TestPage_p1"}
    )
    with pytest.raises(bilibili_segment.PartMismatch):
        partial.resolve_media(URL + "?p=4", "bilibili", Mock(_cookiefile=None), None)


@pytest.mark.parametrize(
    "question,expected",
    [
        ("任务二（1）怎么做", {"exercise": (2, 1)}),
        ("第3大题(2)", {"exercise": (3, 2)}),
        ("请看第二题第一个小问", {"exercise": (2, 1)}),
        ("步骤 12", {"step": 12}),
        ("第一题第2小题", {"exercise": (1, 2)}),
        ("(2) 公式", {}),
    ],
)
def test_bili_headings(question, expected):
    assert target(bili_markers(question)) == expected


def test_scoped_search_from_mcp(monkeypatch):
    monkeypatch.setattr(server, "_guard_remote_url", lambda *a: None)
    monkeypatch.setattr(server, "_index_step_task", lambda *a: None)
    monkeypatch.setattr(server, "_write_status", lambda *a, **kw: None)
    submitted = Mock()
    monkeypatch.setattr(server, "_submit_registered_task", submitted)
    server.inspect_video_segment(
        video_url=URL,
        question="任务二（1）",
        search_start=3000,
        search_end=4300,
        locate_only=True,
    )
    req = submitted.call_args.kwargs["segment"]
    assert req.exercise == (2, 1) and req.search_range == (3000, 4300)
    assert req.start is None and req.end is None and req.locate_only
    for fields in (
        {"search_start": 5},
        {"search_start": 6, "search_end": 5},
        {"search_start": 1, "search_end": 2, "at": 5},
        {"search_start": 0, "search_end": float("inf")},
    ):
        with pytest.raises(ValueError):
            server.inspect_video_segment(video_url=URL, question="第二步", **fields)
    assert submitted.call_count == 1


def test_range_disambiguates_repeated_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(
        segment,
        "_captions",
        lambda *a: [
            TranscriptSegment(100, 110, "步骤2"),
            TranscriptSegment(180, 181, "第三步"),
            TranscriptSegment(5400, 5405, "第二步"),
            TranscriptSegment(5490, 5491, "步骤三"),
        ],
    )

    def locate(scope):
        return segment.review(
            segment.SegmentRequest(
                "",
                None,
                None,
                "",
                None,
                None,
                step=2,
                locate_only=True,
                search_range=scope,
            ),
            tmp_path,
            URL,
            "bilibili",
            VideoSettings(),
            None,
        )

    assert locate(None)["needs_time_range"]
    result = locate((5300, 5500))
    assert (result["start"], result["end"]) == (5400, 5490)


def _sprites(monkeypatch):
    monkeypatch.setattr(BilibiliSubtitleFetcher, "_get_cid", lambda *a, **kw: 201)
    payload = {
        "data": {
            "img_x_len": 4,
            "img_y_len": 1,
            "index": [i * 60 for i in range(64)],
            "image": [f"//x.hdslb.com/{i}" for i in range(16)],
        }
    }
    buf = BytesIO()
    im = Image.new("RGB", (160, 24), "white")
    im.paste("blue", (40, 0, 80, 24))
    im.paste("red", (120, 0, 160, 24))
    im.save(buf, format="PNG")
    monkeypatch.setattr(
        storyboard,
        "_get",
        lambda url, params, *a: (
            json.dumps(payload).encode() if params else buf.getvalue()
        ),
    )


def test_long_video_sheets_cover_later_parts(monkeypatch):
    _sprites(monkeypatch)
    stats = {"preview_bytes": 0}
    cuts = list(storyboard.bilibili_cuts(URL, stats, None, Mock()))
    assert len(cuts) <= 12 and min(cuts) < 240 and max(cuts) >= 3600
    assert len(stats["preview_sheets"]) == 6 and stats["preview_sheets"][-1] == 16
    # A skipped sprite must not create a fake cut on the next page.
    assert not any(t % 240 == 0 and t > 240 for t in cuts)


def test_agent_handoff_only_reads_requested_sprites(tmp_path, monkeypatch):
    _sprites(monkeypatch)
    monkeypatch.setattr(segment, "_captions", lambda *a: [])
    monkeypatch.setattr(
        partial,
        "resolve_media",
        lambda *a: partial.Media(partial.Track(URL), duration=3840),
    )
    monkeypatch.setattr(pipeline, "get_downloader", lambda *_: Mock())
    monkeypatch.setattr(
        segment_locator.TranscriberConfigManager,
        "is_model_ready",
        lambda self: {"ready": False},
    )
    result = segment.review(
        segment.SegmentRequest(
            "",
            None,
            None,
            "",
            None,
            None,
            step=9,
            locate_only=True,
            search_range=(3600, 3840),
        ),
        tmp_path,
        URL,
        "bilibili",
        VideoSettings(),
        None,
    )
    assert result["needs_time_range"] and not result.get("needs_confirmation")
    stats = result["locator"]
    assert result["downloaded_bytes"] == 0 and stats["preview_sheets"] == [16]
    assert stats["candidates"] and all(
        3600 <= c["time"] < 3840 and "?p=1&t=" in c["play_url"]
        for c in stats["candidates"]
    )
    path = tmp_path / "gen" / "bilibili-candidates.jpg"
    assert stats["preview_sheet"] == path.resolve().as_uri()
    with Image.open(path) as img:
        img.verify()
