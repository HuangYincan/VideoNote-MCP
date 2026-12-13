"""Real MP4 packets, a range-only HTTP fixture, and no external service."""

import json
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.downloaders import partial
from app.exceptions.task import TaskCancelledError
from app.models.transcriber_model import TranscriptSegment
from app.services import pipeline, video_analysis
from app.services.segment_intent import locate_step, target
from app.video_providers import VideoSettings
from videonote_mcp import server
from videonote_mcp.segment import SegmentRequest, review

URL = "https://example.org/video.mp4"


@pytest.fixture(scope="module")
def long_video(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("requires ffmpeg")
    path = tmp_path_factory.mktemp("ranges") / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=256x144:duration=210:rate=5",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=210",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "20",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def ranged(long_video, monkeypatch):
    calls = []

    @contextmanager
    def get(self, url, *, headers, stream, timeout):
        assert stream and "Cookie" not in headers
        a, b = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
        src = Path(url.split("#")[1]) if "#" in url else long_video
        size = src.stat().st_size
        b = min(b, size - 1)
        calls.append((a, b))
        with src.open("rb") as f:
            f.seek(a)
            yield SimpleNamespace(
                status_code=206,
                headers={"Content-Range": f"bytes {a}-{b}/{size}"},
                raw=f,
            )

    monkeypatch.setattr(partial.PublicOnlySession, "get", get)
    monkeypatch.setattr(server, "_guard_remote_url", lambda *_: None)
    monkeypatch.setattr(partial, "assert_public_http_url", lambda *_: None)
    monkeypatch.setattr(
        server, "video_settings", lambda _: VideoSettings("native", "gguf", model="4B")
    )
    monkeypatch.setattr(
        pipeline,
        "get_downloader",
        Mock(
            return_value=Mock(
                download_video=Mock(side_effect=AssertionError("full download"))
            )
        ),
    )
    return calls


def poll(task_id):
    for _ in range(120):
        result = json.loads(server.task(task_id))
        if result["status"] in ("SUCCESS", "FAILED", "CANCELLED"):
            assert result["status"] == "SUCCESS", result
            return result["result"]
        time.sleep(0.1)
    pytest.fail("worker timed out")


@pytest.mark.parametrize(
    "query,expected",
    [
        ("第1分钟37秒在干什么", {"at": 97}),
        ("第一分钟37秒的时候干了什么", {"at": 97}),
        ("看 1 分 37 秒", {"at": 97}),
        ("在第 97 秒左右", {"at": 97}),
        ("十一分二十秒左右的团战", {"at": 680}),
        ("11：20 的团战", {"at": 680}),
        ("1 小时 2 分 3 秒", {"at": 3723}),
        ("第一分钟37秒至两分零五秒", {"start": 97, "end": 125}),
        ("把视频总结成 30 秒的文案", {}),
        ("请概括一个小时的教程", {}),
        ("1 分 75 秒", {}),
        ("12:70", {}),
        ("看 01:37", {"at": 97}),
        ("1:02:03", {"at": 3723}),
        ("00:04 到 00:30", {"start": 4, "end": 30}),
        ("告诉我第二步的操作过程", {"step": 2}),
        ("第 12 个步骤", {"step": 12}),
        ("Step two", {"step": 2}),
        ("总结所有步骤", {}),
        ("对比第二步和第三步", {}),
    ],
)
def test_scope(query, expected):
    assert target(query) == expected


def test_unclear_step_does_not_fetch_media(tmp_path, monkeypatch):
    monkeypatch.setattr(
        pipeline,
        "get_downloader",
        Mock(side_effect=AssertionError("unexpected download")),
    )
    monkeypatch.setattr(pipeline, "fetch_subtitles", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="未下载"):
        review(
            SegmentRequest("", None, None, "", None, None, step=2),
            tmp_path,
            URL,
            "generic",
            VideoSettings(),
            None,
        )
    markers = [
        TranscriptSegment(10, 12, "第二步，安装"),
        TranscriptSegment(14, 16, "回顾第一步"),
    ]
    with pytest.raises(ValueError, match="结束边界"):
        locate_step(markers, 2)
    markers.append(TranscriptSegment(40, 41, "第三步，配置"))
    assert locate_step(markers, 2).end == 40
    markers.append(TranscriptSegment(60, 62, "第二步，再次出现"))
    with pytest.raises(ValueError, match="多个候选"):
        locate_step(markers, 2)


@pytest.mark.parametrize("query", ["01:37 做了什么", "第一分钟37秒的时候干了什么", "告诉我第二步的操作过程"])
def test_scoped_question_direct_from_url(
    ranged, long_video, monkeypatch, query, tmp_path
):
    provider = Mock()
    provider.analyze.return_value = "observed"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    captions = Mock(
        return_value={
            "segments": [
                {"start": 0, "end": 2, "text": "第一步"},
                {"start": 92, "end": 94, "text": "接下来是第二步，创建文件"},
                {"start": 102, "end": 104, "text": "第三步，导出"},
            ]
        }
    )
    monkeypatch.setattr(pipeline, "fetch_subtitles", captions)
    task = json.loads(
        server.prepare_note_material(
            URL, media_mode="auto", intent=query, use_video_model=True
        )
    )
    assert task["kind"] == "segment"
    result = poll(task["task_id"])
    assert result["acquisition"] == "range" and not result["video_path"]
    assert result["start"] == 92 and result["end"] == 102
    assert result["visual_analysis"]["segments"][0] == {
        "start": 92,
        "end": 102,
        "text": "observed",
        "has_audio": True,
    }
    assert not list((server.NOTE_OUTPUT_DIR / task["task_id"] / "raw").iterdir())
    assert (
        0
        < result["downloaded_bytes"]
        == sum(b - a + 1 for a, b in ranged)
        < long_video.stat().st_size / 2
    )
    if "第二步" in query:
        assert len(result["evidence"]) == 2 and len(result["captions"]) == 1
    else:
        captions.assert_not_called()
    path = tmp_path / "sent.mp4"
    path.write_bytes(provider.analyze.call_args.args[0])
    assert video_analysis.probe(path).duration == pytest.approx(10, abs=0.3)


def test_seek_with_separate_audio_and_preroll(
    ranged, monkeypatch, tmp_path, long_video
):
    audio = tmp_path / "external.m4a"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(long_video),
            "-vn",
            "-c:a",
            "copy",
            str(audio),
        ],
        check=True,
    )
    media = partial.Media(partial.Track(URL), partial.Track(URL + "#" + str(audio)))
    monkeypatch.setattr(partial, "resolve_media", lambda *a: media)
    provider = Mock()
    provider.analyze.return_value = "ok"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    updates = []
    result = review(
        SegmentRequest("", 94, 101, "?", None, None),
        tmp_path,
        URL,
        "generic",
        VideoSettings("native", model="4B"),
        None,
        progress=lambda phase, msg: updates.append(phase),
    )
    assert {"PARSING", "DOWNLOADING", "ANALYZING"} <= set(updates)
    assert result["visual_analysis"]["segments"][0]["start"] == 94
    assert provider.analyze.call_args.kwargs["has_audio"]
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(provider.analyze.call_args.args[0])
    assert video_analysis.probe(clip).duration == pytest.approx(7, abs=0.3)


def test_refuse_200_without_reading_body(monkeypatch, tmp_path):
    body = Mock()

    @contextmanager
    def ignore_range(*args, **kwargs):
        yield SimpleNamespace(
            status_code=200, headers={"Content-Length": "900000000"}, raw=body
        )

    monkeypatch.setattr(partial.PublicOnlySession, "get", ignore_range)
    monkeypatch.setattr(partial, "assert_public_http_url", lambda *_: None)
    downloader = Mock()
    monkeypatch.setattr(pipeline, "get_downloader", lambda _: downloader)
    result = review(
        SegmentRequest("", 90, 100, "?", None, None),
        tmp_path,
        URL,
        "generic",
        VideoSettings(),
        None,
    )
    assert result["needs_confirmation"] and result["estimated_bytes"] == 900000000
    assert result["downloaded_bytes"] == 0 and "整片" in result["message"]
    body.read.assert_not_called()
    downloader.download_video.assert_not_called()
    downloader.download.assert_not_called()


def test_cancel_or_budget_exhausted_before_read(ranged):
    event = threading.Event()
    budget = partial.Budget(event, lambda _: None)
    budget.used = partial.MAX_BYTES
    with pytest.raises(partial.PartialUnavailable):
        partial.RangeFile(partial.PublicOnlySession(), partial.Track(URL), budget)
    event.set()
    with pytest.raises(TaskCancelledError):
        partial.RangeFile(partial.PublicOnlySession(), partial.Track(URL), budget)
    assert not ranged


def test_direct_local_source_boundaries(long_video, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_VIDEO_DEPLOYMENT", "grid")
    monkeypatch.delenv("VIDEONOTE_ALLOW_EXTERNAL_PATHS", raising=False)
    with pytest.raises(ValueError):
        server.inspect_video_segment(video_url=str(long_video), at=97)
    with pytest.raises(ValueError):
        server.inspect_video_segment(video_url=URL, task_id="x", at=97)
    src = server.DATA_DIR / "range-demo.mp4"
    shutil.copyfile(long_video, src)
    result = poll(
        json.loads(server.inspect_video_segment(video_url=src.as_uri(), at=97))[
            "task_id"
        ]
    )
    assert (
        result["acquisition"] == "local"
        and Path(result["clip_path"]).is_file()
        and result["downloaded_bytes"] == 0
    )


def test_exercise_ordinal_is_scoped_to_parent():
    from app.services.segment_intent import locate_exercise

    assert target("下载第二题第一小问的解题步骤") == {"exercise": (2, 1)}
    rows = [
        TranscriptSegment(t, t + 1, s)
        for t, s in [
            (10, "第一题第一问"),
            (50, "第二问"),
            (212, "任务二：处理气象数据"),
            (220, "第一小问，清洗"),
            (342, "第2问，插值"),
        ]
    ]
    loc = locate_exercise(rows, 2, 1)
    assert (loc.start, loc.end) == (220, 342)
    with pytest.raises(ValueError, match="无法唯一"):
        locate_exercise(rows[:-1], 2, 1)


@pytest.mark.parametrize("step", [2, None])
def test_long_step_uses_multiple_windows(ranged, monkeypatch, tmp_path, step):
    provider = Mock()
    provider.analyze.return_value = "observed"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    monkeypatch.setattr(
        pipeline,
        "fetch_subtitles",
        lambda *a, **kw: {
            "segments": [
                {"start": 45, "end": 47, "text": "第二步，创建文件"},
                {"start": 120, "end": 124, "text": "第三步，导出"},
            ]
        },
    )
    updates = []
    result = review(
        SegmentRequest("", None, None, "", None, None, step=2)
        if step
        else SegmentRequest("", 45, 120, "", None, None),
        tmp_path,
        URL,
        "generic",
        VideoSettings("native", model="4B"),
        None,
        progress=lambda phase, message: updates.append(message),
    )
    assert [(s["start"], s["end"]) for s in result["visual_analysis"]["segments"]] == [
        (45, 105),
        (105, 120),
    ]
    assert any("2/2" in m for m in updates)
    assert provider.analyze.call_count == 2


def test_later_range_rejected_once(ranged, monkeypatch, tmp_path):
    count = 0
    original = partial.PublicOnlySession.get

    @contextmanager
    def get(self, url, **kwargs):
        nonlocal count
        count += 1
        if count > 1:
            yield SimpleNamespace(status_code=403, headers={})
        else:
            with original(self, url, **kwargs) as r:
                yield r

    monkeypatch.setattr(partial.PublicOnlySession, "get", get)
    result = review(
        SegmentRequest("", 92, 102, "", None, None),
        tmp_path,
        URL,
        "generic",
        VideoSettings(),
        None,
    )
    assert result["needs_confirmation"] and "403" in result["message"]
    assert count == 2


def test_confirm_requires_previous_task():
    with pytest.raises(ValueError, match="待确认"):
        server.inspect_video_segment(video_url=URL, at=97, allow_full_download=True)


@pytest.fixture
def no_captions(monkeypatch):
    from app.services import segment_locator
    from app.transcriber import transcriber_provider

    monkeypatch.setattr("videonote_mcp.segment._captions", lambda *a: [])
    monkeypatch.setattr(
        segment_locator.TranscriberConfigManager,
        "is_model_ready",
        lambda self: dict(
            ready=True, transcriber_type="fast-whisper", model_size="tiny"
        ),
    )
    asr = Mock()
    monkeypatch.setattr(transcriber_provider, "get_transcriber", lambda **kw: asr)
    return asr


def test_find_chapter_and_skip_model_calls(ranged, no_captions, monkeypatch):
    monkeypatch.setattr(
        server, "video_settings", Mock(side_effect=AssertionError("locate only"))
    )
    media = partial.Media(
        partial.Track(URL),
        duration=400,
        chapters=[{"start_time": 15, "end_time": 45, "title": "第二步，设置颜色"}],
    )
    monkeypatch.setattr(partial, "resolve_media", lambda *a: media)
    task = json.loads(
        server.inspect_video_segment(
            video_url="https://www.youtube.com/watch?v=abcdefghijk",
            question="第二步",
            locate_only=True,
            agent_can_view_video=False,
        )
    )
    result = poll(task["task_id"])
    assert (result["start"], result["end"]) == (15, 45)
    assert result["locator"]["method"] == "chapters"
    assert not ranged
    no_captions.transcript.assert_not_called()


def test_audio_probe_uses_real_packets_then_analyzes_only_target(
    tmp_path, ranged, no_captions, monkeypatch, long_video
):
    from app.downloaders import storyboard

    media = partial.Media(partial.Track(URL), duration=210)
    monkeypatch.setattr(partial, "resolve_media", lambda *a: media)
    monkeypatch.setattr(storyboard, "bilibili_cuts", lambda *a: iter([70]))
    no_captions.transcript.return_value = SimpleNamespace(
        segments=[
            TranscriptSegment(10, 12, "第二步，创建文件"),
            TranscriptSegment(20, 23, "第三步，保存"),
        ]
    )
    provider = Mock()
    provider.analyze.return_value = "observed"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    result = review(
        SegmentRequest("", None, None, "第二步", None, None, step=2),
        tmp_path,
        URL,
        "bilibili",
        VideoSettings("native", model="4B"),
        None,
    )
    assert result["start"] == pytest.approx(62, abs=0.1)
    assert result["end"] == pytest.approx(72, abs=0.1)
    assert result["locator"]["method"] == "local_asr"
    assert 0 < result["locator"]["audio_bytes"] <= long_video.stat().st_size // 3
    assert result["downloaded_bytes"] == sum(b - a + 1 for a, b in ranged)
    assert not list((tmp_path / "raw").iterdir())
    provider.analyze.assert_called_once()


def test_implicit_cues_require_separate_visual_and_spoken_evidence():
    from app.services.segment_intent import infer_first_part

    samples = [
        (
            100,
            [
                TranscriptSegment(95, 98, "第三个任务完成了"),
                TranscriptSegment(100, 105, "然后下一个就是数据分析"),
                TranscriptSegment(106, 110, "首先需要处理重复值"),
            ],
        ),
        (
            260,
            [
                TranscriptSegment(254, 259, "可以看到已经保存好了"),
                TranscriptSegment(261, 264, "然后下一个是导出图层"),
            ],
        ),
    ]
    loc = infer_first_part(samples, 4)
    assert (loc.start, loc.end) == (100, 261)
    assert infer_first_part(samples, 2) is None
    assert infer_first_part(samples[:1], 4) is None
    assert infer_first_part([samples[0], (220, samples[1][1])], 4) is None
    assert (
        infer_first_part(samples + [(155, [TranscriptSegment(155, 160, "第五题")])], 4)
        is None
    )


def test_preview_cuts_do_not_send_account_cookies(monkeypatch):
    from io import BytesIO

    from PIL import Image

    from app.downloaders import storyboard

    buf = BytesIO()
    img = Image.new("RGB", (150, 30))
    img.paste("white", (50, 0, 150, 30))
    img.save(buf, "PNG")
    payload = json.dumps(
        {
            "data": {
                "index": [0, 45, 55],
                "img_x_len": 3,
                "img_y_len": 1,
                "image": [
                    "//example.hdslb.com/1.png",
                    "https://hdslb.com.example.org/fake",
                ],
            }
        }
    ).encode()
    calls = []

    @contextmanager
    def get(url, **kw):
        calls.append(url)
        assert (
            "Cookie" not in kw["headers"] and kw["stream"] and not kw["allow_redirects"]
        )
        raw = Mock()
        raw.read.return_value = payload if len(calls) == 1 else buf.getvalue()
        yield SimpleNamespace(status_code=200, raw=raw)

    monkeypatch.setattr(storyboard, "public_get", get)
    monkeypatch.setattr(
        storyboard.BilibiliSubtitleFetcher, "_get_cid", lambda *a, **kw: 10
    )
    stats = {"preview_bytes": 0}
    assert list(
        storyboard.bilibili_cuts(
            "https://www.bilibili.com/video/BVabcdef", stats, None, Mock()
        )
    ) == [45]
    assert len(calls) == 2 and stats["preview_bytes"] == len(payload) + len(
        buf.getvalue()
    )


def test_probe_range_refusal_waits_for_confirmation(no_captions, ranged, monkeypatch):
    @contextmanager
    def ignored(*a, **kw):
        yield SimpleNamespace(
            status_code=200, headers={}, raw=Mock(read=Mock(side_effect=AssertionError))
        )

    monkeypatch.setattr(partial.PublicOnlySession, "get", ignored)
    monkeypatch.setattr(
        partial,
        "resolve_media",
        lambda *a: partial.Media(partial.Track(URL), duration=300),
    )
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    task = json.loads(
        server.inspect_video_segment(video_url=url, question="第二步", locate_only=True)
    )
    result = poll(task["task_id"])
    assert result["needs_confirmation"] and result["ordinal"]["step"] == 2
    assert result["start"] is None and result["downloaded_bytes"] == 0
    no_captions.transcript.assert_not_called()
    pipeline.get_downloader.return_value.download_video.assert_not_called()
    submit = Mock()
    monkeypatch.setattr(server, "_submit_registered_task", submit)
    server.inspect_video_segment(task_id=task["task_id"], allow_full_download=True)
    request = submit.call_args.kwargs["segment"]
    assert request.confirmed and request.step == 2 and request.locate_only


def test_probe_limit_returns_reviewable_candidates(no_captions, ranged, monkeypatch):
    monkeypatch.setattr(
        partial,
        "resolve_media",
        lambda *a: partial.Media(partial.Track(URL), duration=210),
    )
    no_captions.transcript.return_value = SimpleNamespace(
        segments=[TranscriptSegment(2, 4, "没有明确题号")]
    )
    job = json.loads(
        server.inspect_video_segment(
            video_url="https://www.youtube.com/watch?v=abcdefghijk", step=4
        )
    )
    result = poll(job["task_id"])
    assert result["needs_time_range"] and "needs_confirmation" not in result
    assert result["locator"]["candidates"][0]["text"] == "没有明确题号"
    assert json.loads(server.task(job["task_id"]))["needs_time_range"]
    assert not result["visual_analysis"]


def test_probe_cancel_inside_asr(tmp_path, no_captions, ranged, monkeypatch):
    monkeypatch.setattr(
        partial,
        "resolve_media",
        lambda *a: partial.Media(partial.Track(URL), duration=210),
    )
    event = threading.Event()

    def stop(**kw):
        event.set()
        return SimpleNamespace(segments=[])

    no_captions.transcript.side_effect = stop
    with pytest.raises(TaskCancelledError):
        review(
            SegmentRequest("", None, None, "第二步", None, None, step=2),
            tmp_path,
            URL,
            "youtube",
            VideoSettings(),
            event,
        )
    assert not list((tmp_path / "raw").iterdir())


def test_online_asr_never_receives_probe_data(
    tmp_path, no_captions, ranged, monkeypatch
):
    from app.services import segment_locator

    monkeypatch.setattr(
        segment_locator.TranscriberConfigManager,
        "is_model_ready",
        lambda self: dict(ready=True, transcriber_type="groq"),
    )
    monkeypatch.setattr(
        partial,
        "resolve_media",
        lambda *a: partial.Media(partial.Track(URL), duration=210),
    )
    result = review(
        SegmentRequest("", None, None, "第二步", None, None, step=2),
        tmp_path,
        URL,
        "youtube",
        VideoSettings(),
        None,
    )
    assert result["needs_time_range"] and not ranged
    no_captions.transcript.assert_not_called()


@pytest.mark.parametrize(
    "fallback_args", [{"use_video_model": True}, {"agent_can_view_video": False}]
)
def test_agent_first_and_explicit_model_reuses_clip(ranged, monkeypatch, fallback_args):
    import base64
    from io import BytesIO

    from PIL import Image

    provider = Mock()
    provider.analyze.return_value = "辅助分析"
    factory = Mock(return_value=provider)
    monkeypatch.setattr(video_analysis, "create_provider", factory)
    job = json.loads(
        server.prepare_note_material(URL, media_mode="auto", intent="01:37 做了什么")
    )
    result = poll(job["task_id"])
    factory.assert_not_called()
    assert result["analysis_by"] == "agent" and not result["visual_analysis"]
    assert result["analysis_status"] == "ready_for_agent"
    assert not result["video_model_requested"]
    assert result["clip_path"] == result["clips"][0]["path"]
    assert Path(result["clip_path"]).is_file() and result["clips"][0]["has_audio"]
    assert not result["frames"] and "sheet" not in result["clips"][0]
    assert not Path(result["clip_path"]).with_suffix(".jpg").exists()
    steps = " ".join(json.loads(server.task(job["task_id"]))["next_steps"])
    assert "agent_can_view_video=False" in steps and "media_type=" not in steps
    count = len(ranged)
    for kind in ("sheet", "frame", "audio"):
        payload = server.task(
            job["task_id"],
            action="media",
            media_type=kind,
            at=97 if kind == "frame" else None,
        )
        content = payload.content[1]
        data = base64.b64decode(content.data)
        if kind == "audio":
            assert content.type == "audio" and data[:4] == b"RIFF"
        else:
            assert content.type == "image"
            Image.open(BytesIO(data)).verify()
            if kind == "frame":
                assert json.loads(payload.content[0].text)["clip_time"] == 5
            else:
                times = json.loads(payload.content[0].text)["frame_times"]
                assert times and all(92 <= x < 102 for x in times)
    for bad in (91, 102, float("nan")):
        with pytest.raises(ValueError):
            server.task(job["task_id"], action="media", media_type="frame", at=bad)
    with pytest.raises(ValueError):
        server.task(job["task_id"], action="media", clip_index=2)
    fallback = poll(
        json.loads(
            server.inspect_video_segment(
                task_id=job["task_id"], question="01:39 做了什么", **fallback_args
            )
        )["task_id"]
    )
    assert (
        fallback["acquisition"] == "cached_clip" and fallback["downloaded_bytes"] == 0
    )
    assert fallback["analysis_by"] == "video_model"
    assert (
        fallback["analysis_status"] == "model_result"
        and fallback["video_model_requested"]
    )
    assert fallback["visual_analysis"]["model"] == "4B"
    assert fallback["visual_analysis"]["segments"][0]["start"] == 92
    provider.analyze.assert_called_once()
    assert len(ranged) == count


@pytest.mark.parametrize("via_material", [False, True])
def test_image_only_agent_goes_straight_to_video_model(
    ranged, monkeypatch, via_material
):
    provider = Mock()
    provider.analyze.return_value = "连续画面"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    monkeypatch.setattr(
        "videonote_mcp.segment.prepare_clip", Mock(side_effect=AssertionError)
    )
    args = dict(video_url=URL, agent_can_view_video=False)
    question = "01:37 发生了什么"
    job = json.loads(
        server.prepare_note_material(intent=question, **args)
        if via_material
        else server.inspect_video_segment(question=question, **args)
    )
    result = poll(job["task_id"])
    assert result["analysis_by"] == "video_model" and result["video_model_requested"]
    assert result["visual_analysis"]["segments"][0]["text"] == "连续画面"
    assert not result["frames"] and not result["clips"]
    provider.analyze.assert_called_once()
    assert question in provider.analyze.call_args.kwargs["question"]
    assert provider.analyze.call_args.args[0][4:8] == b"ftyp"


@pytest.mark.parametrize(
    "protocol", ["grid", "frames", "auto", "responses", "text", "responses_text"]
)
def test_image_only_agent_requires_mp4_provider_before_read(
    ranged, monkeypatch, protocol
):
    settings = (
        VideoSettings()
        if protocol == "grid"
        else VideoSettings("remote", protocol, "https://example.org", "alias")
    )
    monkeypatch.setattr(server, "video_settings", lambda _: settings)
    with pytest.raises(ValueError, match="辅助模型"):
        server.inspect_video_segment(video_url=URL, at=97, agent_can_view_video=False)
    assert not ranged


def test_failed_video_model_does_not_suggest_images(ranged, monkeypatch):
    provider = Mock()
    provider.analyze.side_effect = RuntimeError("unavailable")
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    job = json.loads(
        server.inspect_video_segment(video_url=URL, at=97, agent_can_view_video=False)
    )
    result = poll(job["task_id"])
    assert result["analysis_by"] is None and result["analysis_status"] == "model_failed"
    assert not result["frames"] and Path(result["clip_path"]).exists()
    assert "检查辅助模型" in result["message"]
    assert "media_type=" not in str(
        json.loads(server.task(job["task_id"]))["next_steps"]
    )
    provider.analyze.assert_called_once()


def test_partial_model_result_has_contiguous_media_indices(ranged, monkeypatch):
    provider = Mock()
    provider.analyze.side_effect = ["observed", RuntimeError("unavailable")]
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    job = json.loads(
        server.inspect_video_segment(
            video_url=URL, start=45, end=110, use_video_model=True
        )
    )
    result = poll(job["task_id"])
    assert result["analysis_status"] == "partial"
    assert result["clips"][0]["start"] == 105
    reply = server.task(job["task_id"], action="media", media_type="frame", at=106)
    assert json.loads(reply.content[0].text)["clip_time"] == 1
    assert reply.content[1].type == "image"


def test_unavailable_audio_does_not_discard_video(
    ranged, monkeypatch, tmp_path, long_video
):
    silent = tmp_path / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(long_video),
            "-an",
            "-c:v",
            "copy",
            str(silent),
        ],
        check=True,
    )
    media = partial.Media(partial.Track(URL + "#" + str(silent)), partial.Track(URL))
    monkeypatch.setattr(partial, "resolve_media", lambda *a: media)
    original = partial.PublicOnlySession.get

    @contextmanager
    def get(self, url, **kwargs):
        if url == URL:
            yield SimpleNamespace(status_code=403, headers={})
        else:
            with original(self, url, **kwargs) as response:
                yield response

    monkeypatch.setattr(partial.PublicOnlySession, "get", get)
    job = json.loads(server.inspect_video_segment(video_url=URL, at=97))
    result = poll(job["task_id"])
    assert not result.get("needs_confirmation")
    assert "独立音轨" in result["warnings"][0] and not result["clips"][0]["has_audio"]
    with pytest.raises(ValueError, match="音轨"):
        server.task(job["task_id"], action="media", media_type="audio")
    path = Path(result["clip_path"])
    original_path = path.rename(path.with_name("renamed.mp4"))
    try:
        path.symlink_to(original_path)
    except OSError:
        pytest.skip("symlinks not available")
    with pytest.raises(ValueError, match="路径无效"):
        server.task(job["task_id"], action="media", media_type="frame", at=97)


def test_small_unknown_size_uses_partial_first_read(ranged, tmp_path):
    path = tmp_path / "short.mp4"
    path.write_bytes(bytes(range(251)) * 800)
    reader = partial.RangeFile(
        partial.PublicOnlySession(),
        partial.Track(URL + "#" + str(path)),
        partial.Budget(None, Mock()),
    )
    assert reader.received == 32 * 1024
    reader.seek(32766)
    assert reader.read(4) + reader.read(2) == path.read_bytes()[32766:32770]
    assert reader.received < path.stat().st_size


def test_agent_does_not_require_a_working_video_provider(monkeypatch):
    invalid = Mock(side_effect=ValueError("broken profile"))
    monkeypatch.setattr(server, "video_settings", invalid)
    assert server._media_options("quality", True)["video_settings"].deployment == "grid"
    assert (
        server._media_options("speed", None, use_video_model=True)["video_settings"]
        is None
    )
    invalid.assert_not_called()
    with pytest.raises(ValueError, match="broken"):
        server._media_options("quality", True, use_video_model=True)


@pytest.mark.parametrize(
    "platform,link",
    [
        (
            "xiaohongshu",
            "https://www.xiaohongshu.com/explore/6411cf99000000001300b6d9?xsec_token=secret",
        ),
        ("douyin", "https://www.douyin.com/video/1234567890123456789"),
        ("kuaishou", "https://www.kuaishou.com/short-video/1234567890"),
        ("youtube", "https://youtu.be/abcdefghijk"),
        ("tiktok", "https://www.tiktok.com/@example/video/1234567890123456789"),
    ],
)
def test_platform_description_then_agent_clip(platform, link, ranged, monkeypatch):
    import yt_dlp

    from app.downloaders.kuaishou_downloader import KuaiShou
    from app.downloaders.xiaohongshu_auth import XiaohongshuNote

    desc = "教程\n00:00 第一步\n00:15 步骤2 配置\n00:25 第三步\n01:00 结束"
    mock = pipeline.get_downloader.return_value
    mock._browser = mock._cookiefile = None
    mock._fetch.return_value = XiaohongshuNote(
        "test", video_url=URL, desc=desc, duration=80
    )
    mock.fetch_video_info.return_value = {
        "aweme_detail": {
            "desc": desc,
            "video": {"duration": 80000, "play_addr": {"url_list": [URL]}},
        }
    }
    mock.headers_config = {"Cookie": "session"}
    mock._extract_photo.return_value = {
        "photoUrl": URL,
        "caption": desc,
        "duration": 80000,
    }
    monkeypatch.setattr(KuaiShou, "run", lambda *_: {})
    monkeypatch.setattr(
        yt_dlp.YoutubeDL,
        "extract_info",
        lambda *a, **kw: {
            "id": "abcdefghijk",
            "url": URL,
            "duration": 80,
            "protocol": "https",
            "description": desc,
        },
    )
    monkeypatch.setattr(pipeline, "fetch_subtitles", lambda *a, **kw: None)
    monkeypatch.setattr(
        "app.services.note_cache.lookup_transcript", lambda *args: False
    )
    meta = partial.resolve_media(link, platform, mock, None)
    assert meta.duration == 80
    lookup = json.loads(
        server.inspect_video_segment(
            video_url=link,
            question="步骤2",
            locate_only=True,
            search_start=10,
            search_end=35,
        )
    )
    location = poll(lookup["task_id"])
    assert not ranged and location["locator"]["method"] == "chapters"
    assert (location["start"], location["end"]) == (15, 25)
    if platform == "youtube":
        assert location["play_url"].endswith("v=abcdefghijk&t=15")
    assert (
        "secret"
        not in (server.NOTE_OUTPUT_DIR / lookup["task_id"] / "source.json").read_text()
    )
    result = poll(
        json.loads(server.inspect_video_segment(task_id=lookup["task_id"], start=15, end=25))[
            "task_id"
        ]
    )
    assert result["platform"] == platform and result["acquisition"] == "range"
    assert result["clips"][0]["has_audio"] and not result["frames"]
    if platform == "xiaohongshu":
        assert mock._fetch.call_args.args[0] == link
        assert "secret" not in json.dumps(result)
    mock.download_video.assert_not_called()


def test_short_scoped_asr_and_unknown_duration(
    no_captions, ranged, monkeypatch, tmp_path
):
    for duration in (80, None):
        media = partial.Media(partial.Track(URL), duration=duration)
        monkeypatch.setattr(partial, "resolve_media", lambda *args: media)
        no_captions.transcript.return_value = SimpleNamespace(
            segments=[
                TranscriptSegment(1, 2, "步骤二"),
                TranscriptSegment(8, 9, "步骤三"),
            ]
        )
        result = review(
            SegmentRequest(
                "",
                None,
                None,
                "",
                None,
                None,
                step=2,
                locate_only=True,
                search_range=(30, 46),
            ),
            tmp_path,
            URL,
            "xiaohongshu",
            VideoSettings(),
            None,
        )
        assert result["locator"]["method"] == "local_asr"
        assert 30 <= result["start"] < result["end"] <= 46
        assert result["downloaded_bytes"] <= 8 * 1024**2
        assert media.duration


def test_short_video_no_silent_full_read(monkeypatch):
    body = Mock()

    @contextmanager
    def tiny(*args, **kwargs):
        yield SimpleNamespace(
            status_code=206, headers={"Content-Range": "bytes 0-1023/1024"}, raw=body
        )

    monkeypatch.setattr(partial.PublicOnlySession, "get", tiny)
    with pytest.raises(partial.PartialUnavailable, match="整条"):
        partial.RangeFile(
            partial.PublicOnlySession(),
            partial.Track(URL),
            partial.Budget(None, Mock()),
        )
    body.read.assert_not_called()


def test_xhs_backup_does_not_forward_credentials(ranged, monkeypatch):
    from app.downloaders.xiaohongshu_auth import XiaohongshuNote

    original = partial.PublicOnlySession.get

    @contextmanager
    def get(self, url, **kwargs):
        assert "Cookie" not in kwargs["headers"]
        if url == URL:
            yield SimpleNamespace(status_code=403, headers={})
        else:
            with original(self, url, **kwargs) as response:
                yield response

    monkeypatch.setattr(partial.PublicOnlySession, "get", get)
    backup = "https://other.example.org/signed.mp4?token=private"
    raw = {
        "video": {
            "media": {"stream": {"h264": [{"masterUrl": URL, "backupUrls": [backup]}]}}
        }
    }
    d = Mock()
    d._fetch.return_value = XiaohongshuNote("123", video_url=URL, duration=210, raw=raw)
    media = partial.resolve_media(URL, "xiaohongshu", d, None)
    partial.RangeFile(
        partial.PublicOnlySession(), media.video, partial.Budget(None, Mock())
    )
    assert media.video.url == backup and "private" not in repr(media)


def test_invalid_time_menus_do_not_create_chapters():
    for invalid in (
        "00:10 第二步",
        "00:22 第二步\n00:11 第三步",
        "00:00 第二步\n10:00 第三步",
    ):
        assert not partial.description_chapters(invalid, 45)


def test_confirmation_keeps_exact_target_and_does_not_deliver_wrong_tail(ranged, monkeypatch, long_video):
    monkeypatch.setattr(partial, "resolve_media", Mock(side_effect=partial.PartialUnavailable("不支持分段")))
    first = json.loads(server.inspect_video_segment(video_url=URL, at=211))
    pending = poll(first["task_id"])
    assert pending["needs_confirmation"] and pending["at"] == 211
    assert (pending["start"], pending["end"]) == (206, 216)
    downloader = pipeline.get_downloader.return_value
    downloader.download_video.assert_not_called()
    downloader.download_video = Mock(return_value=str(long_video))
    task = json.loads(server.inspect_video_segment(task_id=first["task_id"], allow_full_download=True))
    for _ in range(100):
        result = json.loads(server.task(task["task_id"]))
        if result["status"] in ("SUCCESS", "FAILED", "CANCELLED"):
            break
        time.sleep(.05)
    assert result["status"] == "FAILED" and "超出视频时长" in result["message"]
    assert not result["result"]
    downloader.download_video.assert_called_once()


def test_signed_task_replay_is_scoped_to_account_and_source(monkeypatch):
    account = Mock(return_value="test-account-a")
    monkeypatch.setattr(server.CookieConfigManager, "get", account)
    public = "https://www.xiaohongshu.com/explore/6411cf99000000001300b6d9"
    key = server._share_key("task-a", public)
    assert key != server._share_key("task-b", public)
    assert key != server._share_key("task-a", public + "0")
    account.return_value = "test-account-b"
    assert key != server._share_key("task-a", public)
