"""Adaptive media, generic video providers and non-destructive review."""

import base64
import json
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict
from unittest.mock import Mock

import httpx
import pytest

from app.exceptions.task import TaskCancelledError
from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services import pipeline, video_analysis
from app.services.media_plan import plan_media
from app.services.note import NoteGenerator
from app.video_providers import VideoSettings, create_provider
from videonote_mcp import server
from videonote_mcp.config import get_app_config, update_app_config
from videonote_mcp.segment import SegmentRequest
from videonote_mcp.video_config import video_settings

LOCAL = VideoSettings("local", "video_url", "http://127.0.0.1:8000/v1", "test-video")
REMOTE = VideoSettings(
    "remote", "wemm", "https://video.example.org/v1", "wemm-test", "dummy-key"
)


def transcript(*texts):
    return TranscriptResult(
        "zh",
        "".join(texts),
        [TranscriptSegment(i * 15, i * 15 + 3, t) for i, t in enumerate(texts)],
    )


def test_media_plan():
    cues = transcript("看这张图", "点击这里")
    assert plan_media("auto", "", cues).cues == (0, 15)
    assert plan_media("auto", "", cues).selected == "quality"
    assert plan_media("auto", "简要概括", cues).selected == "speed"
    assert plan_media("auto", "", cues, visual=False).selected == "speed"
    assert plan_media("auto", "", None).selected == "audio"
    assert plan_media("auto", "复现操作步骤", None).selected == "quality"
    assert (
        plan_media("auto", "", transcript("我看这个问题"), title="访谈").selected
        == "speed"
    )
    assert plan_media("quality", "", cues, audio_only=True).selected == "speed"
    with pytest.raises(ValueError, match="speed"):
        plan_media("speed", "", None)
    with pytest.raises(ValueError, match="speed"):
        server._media_options("speed", None, True)
    with pytest.raises(ValueError, match="quality"):
        server._media_options("quality", False)


def test_windows():
    assert list(video_analysis.windows(121)) == [(0, 60), (60, 120), (120, 121)]
    windows = list(video_analysis.windows(3600, limit=6))
    assert len(windows) == 6 and windows[0][0] == 0 and windows[-1][1] == 3600
    assert list(video_analysis.windows(90, (5, 15, 84), limit=6)) == [(0, 25), (74, 90)]


@pytest.mark.parametrize(
    "deployment,url",
    [
        ("local", "http://example.org/v1"),
        ("local", "http://localhost@evil.example/v1"),
        ("remote", "https://user:pass@example.org"),
        ("remote", "http://example.org"),
        ("remote", "https://example.org/api?key=123"),
    ],
)
def test_reject_insecure_settings(deployment, url):
    with pytest.raises(ValueError):
        VideoSettings(deployment, "video_url", url, "test")


def test_config_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)
    update_app_config(
        {
            "video_deployment": "remote",
            "video_remote_base_url": REMOTE.base_url,
            "video_remote_protocol": "wemm",
            "video_remote_model": REMOTE.model,
            "video_remote_api_key": REMOTE.api_key,
        }
    )
    assert REMOTE.api_key not in (tmp_path / "app_config.json").read_text()
    assert video_settings(get_app_config()) == REMOTE
    assert REMOTE.api_key not in repr(REMOTE)
    assert REMOTE.api_key not in server.get_config()
    monkeypatch.setenv("VIDEONOTE_VIDEO_REMOTE_BASE_URL", "https://another.example/v1")
    monkeypatch.setenv("VIDEONOTE_VIDEO_REMOTE_MODEL", "another")
    assert not video_settings(get_app_config()).api_key


@pytest.mark.parametrize("profile", [LOCAL, REMOTE])
def test_protocol_and_redirects(monkeypatch, profile):
    def post(client, url, *, json, headers):
        assert not client.follow_redirects and not client.trust_env
        assert url == profile.base_url + "/chat/completions"
        assert headers == (
            {"Authorization": "Bearer dummy-key"} if profile == REMOTE else {}
        )
        video, prompt = json["messages"][0]["content"]
        assert prompt["text"] == "问题"
        assert video["video_url"]["url"].startswith("data:video/mp4;base64,")
        if profile.protocol == "wemm":
            assert video["video_url"]["use_audio"] is False
        else:
            assert set(video["video_url"]) == {"url"}
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "答案"}}]},
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    assert (
        create_provider(profile).analyze(b"clip", has_audio=False, question="问题")
        == "答案"
    )
    monkeypatch.setattr(
        httpx.Client,
        "post",
        lambda *a, **k: httpx.Response(
            302,
            request=httpx.Request("POST", profile.base_url),
            headers={"location": "https://bad.example"},
        ),
    )
    with pytest.raises(RuntimeError, match="302"):
        create_provider(profile).analyze(b"clip", has_audio=True, question="问题")


@pytest.fixture
def generator(monkeypatch):
    g = NoteGenerator()
    d = Mock()
    d.download_subtitles.return_value = transcript("普通访谈")
    d.download.return_value = AudioDownloadResult(
        None, "访谈", 12, None, "youtube", "example1234", {}
    )
    for method in ("_save_metadata", "_update_status"):
        monkeypatch.setattr(g, method, Mock())
    monkeypatch.setattr(g, "_get_downloader", lambda _: d)
    monkeypatch.setattr(
        g, "_get_transcript", Mock(side_effect=AssertionError("unexpected ASR"))
    )
    for name in (
        "lookup_transcript",
        "lookup_media",
        "promote_transcript",
        "promote_media",
    ):
        monkeypatch.setattr("app.services.note_cache." + name, Mock(return_value=None))
    return g, d


def run(g, **kwargs):
    return g.generate(
        "https://www.youtube.com/watch?v=example1234",
        "youtube",
        task_id=uuid.uuid4().hex,
        material_only=True,
        **kwargs,
    )


def test_speed_strict(generator):
    g, d = generator
    d.download.side_effect = RuntimeError("metadata unavailable")
    result = run(g, media_mode="speed", video_settings=REMOTE)
    assert (
        result.material["audio_path"] is None and result.material["video_path"] is None
    )
    d.download.assert_called_once()
    assert d.download.call_args.kwargs["skip_download"]
    d.download_video.assert_not_called()
    d.download_subtitles.return_value = None
    assert run(g, media_mode="speed") is None
    d.download.assert_called_once()
    g._get_transcript.assert_not_called()


def test_cached_audio_upgrade(generator, tmp_path, monkeypatch):
    g, d = generator
    audio, video = tmp_path / "sound.mp3", tmp_path / "video.mp4"
    audio.write_bytes(b"audio")
    video.write_bytes(b"video")
    meta = d.download.return_value
    meta.file_path = str(audio)
    cache = tmp_path / "gen" / "audio.json"
    cache.parent.mkdir()
    cache.write_text(json.dumps(asdict(meta)))
    d.download_video.return_value = str(video)
    monkeypatch.setattr(g, "_read_grid", Mock())
    for _ in range(2):
        g.video_path = None
        result = g._download_media(
            d,
            "url",
            "medium",
            cache,
            "DOWNLOADING",
            "youtube",
            None,
            False,
            True,
            6,
            [],
            skip_download=False,
        )
        assert result.file_path == str(audio) and g.video_path == video
    assert g._read_grid.call_count == 2
    d.download_video.assert_called_once()
    d.download.assert_not_called()


@pytest.fixture
def media(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("needs ffmpeg and ffprobe")
    video, audio = tmp_path / "silent.mp4", tmp_path / "sound.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=320x240:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-map",
            "0:v",
            "-c:v",
            "libx264",
            str(video),
            "-map",
            "1:a",
            str(audio),
        ],
        check=True,
    )
    return video, audio


def test_real_clip_and_audio_merge(media, monkeypatch):
    video, audio = media

    def post(client, url, *, json, headers):
        payload = json["messages"][0]["content"][0]["video_url"]
        assert payload["use_audio"] is True
        received = video.parent / "received.mp4"
        received.write_bytes(base64.b64decode(payload["url"].split(",")[1]))
        info = video_analysis.probe(received)
        assert info.video and info.audio and 0.95 <= info.duration <= 1.1
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "有声红色画面"}}]},
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    result = video_analysis.analyze_video(REMOTE, video, str(audio), interval=(1, 2))
    assert result["segments"] == [
        {"start": 1, "end": 2, "has_audio": True, "text": "有声红色画面"}
    ]
    event = threading.Event()
    event.set()
    with pytest.raises(TaskCancelledError):
        video_analysis.analyze_video(REMOTE, video, None, cancel_event=event)


@pytest.mark.parametrize("mode", ["auto", "quality"])
def test_agent_reads_video_without_eager_grid(generator, media, monkeypatch, mode):
    g, d = generator
    video, audio = media
    d.download.return_value.title = "录屏教程"
    d.download.return_value.file_path = str(audio)
    d.download_video.return_value = str(video)
    monkeypatch.setattr(g, "_read_grid", Mock(side_effect=AssertionError("unexpected grid")))
    monkeypatch.setattr(video_analysis, "analyze_video", Mock(side_effect=AssertionError("unexpected model")))
    result = run(g, **server._media_options(mode, None))
    assert result.material["video_path"] == str(video)
    assert not result.material["frames"] and not result.material["visual_analysis"]
    assert result.material["media_decision"]["used"] == "agent_video"
    g._read_grid.assert_not_called()
    video_analysis.analyze_video.assert_not_called()


def test_auto_title_upgrade_and_grid_fallback(generator, media, monkeypatch):
    g, d = generator
    video, audio = media
    d.download.return_value.title = "录屏教程"
    d.download.return_value.file_path = str(audio)
    d.download_video.return_value = str(video)
    monkeypatch.setattr(
        httpx.Client, "post", Mock(side_effect=httpx.ConnectError("fail"))
    )
    result = run(g, media_mode="auto", video_settings=LOCAL)
    assert result.material["media_decision"]["used"] == "grid"
    assert result.material["media_decision"]["warnings"]
    assert result.material["frames"]
    d.download_video.assert_called_once()
    g._get_transcript.assert_not_called()


@pytest.mark.parametrize("mode", ["auto", "speed"])
def test_image_only_agent_text_sufficient_skips_provider(generator, mode):
    g, d = generator
    fallback = Mock(side_effect=AssertionError("unexpected provider"))
    result = run(g, media_mode=mode, video_fallback=fallback)
    assert result.material["media_decision"]["used"] == "text"
    d.download_video.assert_not_called()
    fallback.assert_not_called()


@pytest.mark.parametrize("mode", ["auto", "quality"])
@pytest.mark.parametrize("available", [True, False])
def test_image_only_agent_full_video_no_grid(generator, media, monkeypatch, mode, available):
    g, d = generator
    video, audio = media
    d.download.return_value.title = "录屏教程"
    d.download.return_value.file_path = str(audio)
    d.download_video.return_value = str(video)
    provider = Mock()
    if available:
        provider.analyze.return_value = "观察结果"
    else:
        provider.analyze.side_effect = RuntimeError("unavailable")
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    monkeypatch.setattr(g, "_read_grid", Mock(side_effect=AssertionError("unexpected grid")))
    monkeypatch.setattr(server, "video_settings", lambda _: LOCAL)
    result = run(g, **server._media_options(mode, None, agent_can_view_video=False))
    assert not result.material["frames"]
    provider.analyze.assert_called_once()
    if available:
        assert result.material["media_decision"]["used"] == "video"
    else:
        assert "未经核实" in str(result.material["media_decision"]["warnings"])
    g._read_grid.assert_not_called()


def test_summary_keeps_export_clean():
    source = asdict(transcript("原话"))
    material = {
        "transcript": source,
        "visual_analysis": {"segments": [{"start": 0, "end": 1, "text": "图表"}]},
    }
    gpt = Mock()
    pipeline.summarize_material(material, gpt)
    assert "图表" in gpt.summarize.call_args.args[0].segment[-1].text
    assert len(source["segments"]) == 1 and source["full_text"] == "原话"


def poll(task_id):
    for _ in range(160):
        payload = json.loads(server.task(task_id))
        if payload["status"] in ("SUCCESS", "FAILED", "CANCELLED"):
            assert payload["status"] == "SUCCESS", payload
            return payload["result"]
        time.sleep(0.1)
    pytest.fail("worker timeout")


@pytest.mark.parametrize("request_grid", [None, True])
def test_silent_local_then_review(media, monkeypatch, request_grid):
    monkeypatch.setenv("VIDEONOTE_VIDEO_DEPLOYMENT", "grid")
    source = server.DATA_DIR / (uuid.uuid4().hex + ".mp4")
    shutil.copyfile(media[0], source)
    parent = json.loads(
        server.prepare_note_material(str(source), media_mode="quality", video_understanding=request_grid)
    )["task_id"]
    first = poll(parent)
    assert first["audio_path"] is None and first["video_path"] == str(source)
    assert bool(first["frames"]) is bool(request_grid)
    assert first["media_decision"]["used"] == ("grid" if request_grid else "agent_video")
    previous = (server.NOTE_OUTPUT_DIR / parent / "result.json").read_bytes()
    review = json.loads(
        server.inspect_video_segment(parent, 0, 1.5, "画面是什么颜色？")
    )
    assert review["task_id"] != parent
    result = poll(review["task_id"])
    assert result["source_task_id"] == parent and result["clip_path"]
    assert (server.NOTE_OUTPUT_DIR / parent / "result.json").read_bytes() == previous
    assert source.is_file()


@pytest.mark.parametrize(
    "start,end", [(0, 0), (-1, 1), (2, 1), (0, float("inf")), (float("nan"), 1)]
)
def test_reject_ranges(start, end):
    with pytest.raises(ValueError):
        SegmentRequest("source", start, end, "", None, None)


def test_sparse_captions_need_a_visual_cue():
    sparse = transcript("你好", "再见")
    assert plan_media("auto", "", sparse, duration=1200).selected == "speed"
    sparse = transcript("左侧的图", "点击这里")
    assert plan_media("auto", "", sparse, duration=1200).selected == "quality"


def test_quality_with_available_subtitles(generator, media, monkeypatch):
    g, d = generator
    video, audio = media
    d.download_video.return_value = str(video)
    d.download.return_value.file_path = str(audio)
    provider = Mock()
    provider.analyze.return_value = "画面观察"
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    result = run(g, media_mode="quality", video_settings=REMOTE)
    assert result.material["media_decision"]["used"] == "video"
    assert result.material["visual_analysis"]["segments"][0]["has_audio"]
    assert result.material["transcript"]["full_text"] == "普通访谈"
    d.download_video.assert_called_once()
    provider.analyze.assert_called_once()
    g._get_transcript.assert_not_called()


def test_review_subtitle_only_requires_full_download_consent(media, monkeypatch):
    from app.downloaders import partial

    monkeypatch.setattr(partial,"resolve_media",Mock(side_effect=partial.PartialUnavailable("不支持分段")))
    monkeypatch.setenv("VIDEONOTE_VIDEO_DEPLOYMENT", "grid")
    parent = uuid.uuid4().hex
    folder = server.NOTE_OUTPUT_DIR / parent
    folder.mkdir()
    url = "https://www.youtube.com/watch?v=example1234"
    (folder / "source.json").write_text(
        json.dumps({"input": url, "platform": "youtube"})
    )
    (folder / "status.json").write_text('{"status":"SUCCESS"}')
    (folder / "result.json").write_text(
        '{"kind":"material","video_path":null,"audio_path":null}'
    )
    d = Mock()

    def download(origin, output_dir, **kwargs):
        assert origin == url
        return shutil.copy(media[0], output_dir)

    d.download_video.side_effect = download
    monkeypatch.setattr(pipeline, "get_downloader", lambda _: d)
    child = json.loads(server.inspect_video_segment(parent, 0, 2))["task_id"]
    assert poll(child)["needs_confirmation"]
    assert "等待确认" in json.loads(server.task(child))["stage"]
    d.download_video.assert_not_called()
    with pytest.raises(ValueError):
        server.inspect_video_segment(parent, allow_full_download=True)
    with pytest.raises(ValueError):
        server.inspect_video_segment(child, 0, 1, allow_full_download=True)
    child = json.loads(server.inspect_video_segment(child, allow_full_download=True))["task_id"]
    assert poll(child)["clip_path"]
    follow = json.loads(server.inspect_video_segment(child, 1, 2))["task_id"]
    assert poll(follow)["clip_path"]
    d.download_video.assert_called_once()
    d.download.assert_not_called()


def test_setup_profiles_and_consent(monkeypatch, tmp_path):
    from videonote_mcp import cli

    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["remote", "wemm"] * 2
    inq.text.return_value.execute.side_effect = [REMOTE.base_url, REMOTE.model] * 2
    inq.secret.return_value.execute.return_value = REMOTE.api_key
    inq.confirm.return_value.execute.side_effect = [False, True, False]
    cli._wizard_video(inq)
    assert not get_app_config()
    cli._wizard_video(inq)
    assert video_settings(get_app_config()) == REMOTE


def test_auto_metadata_failure_keeps_captions(generator):
    g, d = generator
    d.download.side_effect = RuntimeError("metadata unavailable")
    result = run(g, media_mode="auto", video_settings=REMOTE)
    assert result.material["transcript"]["full_text"] == "普通访谈"
    assert result.material["media_decision"]["used"] == "text"
    d.download.assert_called_once()
    assert d.download.call_args.kwargs["skip_download"]
    d.download_video.assert_not_called()
    g._get_transcript.assert_not_called()


def test_repeat_review_keeps_original_caption_source(monkeypatch):
    parent = uuid.uuid4().hex
    folder = server.NOTE_OUTPUT_DIR / parent
    folder.mkdir()
    (folder / "source.json").write_text(
        json.dumps({"input": "https://example.com/watch", "platform": "generic"})
    )
    (folder / "status.json").write_text('{"status":"SUCCESS"}')
    (folder / "result.json").write_text(
        json.dumps(
            {"kind": "material", "transcript": asdict(transcript("第一段", "第二段"))}
        )
    )
    monkeypatch.setattr(
        server,
        "video_settings",
        lambda _: VideoSettings("remote", "text", "https://example.com/v1", "alias"),
    )
    monkeypatch.setattr(
        pipeline, "get_downloader", Mock(side_effect=AssertionError("no downloads"))
    )
    post = Mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": "摘要"}}]}
        )
    )
    monkeypatch.setattr(httpx.Client, "post", post)
    for start, text in ((0, "第一段"), (15, "第二段")):
        child = json.loads(server.inspect_video_segment(parent, start, start + 3, use_video_model=True))[
            "task_id"
        ]
        result = poll(child)
        assert result["source_task_id"] == parent
        assert result["visual_analysis"]["text_segments"]
        assert text in post.call_args.kwargs["json"]["messages"][0]["content"]
        parent = child


def test_service_outage_does_not_reroute_images_to_summary(
    generator, tmp_path, monkeypatch
):
    g, d = generator
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"audio")
    d.download.return_value.file_path = str(audio)
    d.download_video.return_value = str(video)
    monkeypatch.setattr(
        "app.services.note._extract_audio_from_video", lambda *_: str(audio)
    )
    monkeypatch.setattr(
        video_analysis, "analyze_video", Mock(side_effect=RuntimeError("unavailable"))
    )
    monkeypatch.setattr(
        g, "_read_grid", Mock(side_effect=AssertionError("unexpected grid"))
    )
    monkeypatch.setattr(g, "_get_gpt", Mock())
    summary = Mock(return_value="# 文字笔记")
    monkeypatch.setattr(g, "_summarize_text", summary)
    result = g.generate(
        "https://www.youtube.com/watch?v=example1234",
        "youtube",
        task_id=uuid.uuid4().hex,
        media_mode="quality",
        video_settings=REMOTE,
    )
    assert result.media_decision["used"] == "text"
    assert not summary.call_args.kwargs["video_img_urls"]
    assert any("未将图片" in msg for msg in result.media_decision["warnings"])


@pytest.mark.parametrize("answer,valid", [
    ("红、蓝", True), ("Red then blue", True), ("蓝色，红色", False),
    ("无法观看视频", False), ("红", False),
])
def test_video_check_requires_correct_temporal_order(answer, valid, tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("requires ffmpeg")
    provider = Mock()
    provider.analyze.return_value = answer
    monkeypatch.setattr(video_analysis, "create_provider", lambda _: provider)
    monkeypatch.setattr(video_analysis.secrets.SystemRandom, "sample", lambda *a: ["red", "blue"])
    if valid:
        video_analysis.test_connection(LOCAL)
    else:
        with pytest.raises(RuntimeError, match="颜色变化"):
            video_analysis.test_connection(LOCAL)
    provider.analyze.assert_called_once()
    params = provider.analyze.call_args
    assert "红" not in params.kwargs["question"] and "蓝" not in params.kwargs["question"]
    movie = tmp_path / "probe.mp4"
    movie.write_bytes(params.args[0])
    streams = video_analysis.probe(movie)
    assert streams.video and streams.audio and streams.duration == pytest.approx(4, abs=.2)


@pytest.mark.parametrize("field,value", [
    ("video_local_model", None), ("video_local_protocol", []),
    ("video_local_base_url", 42), ("video_local_api_key", {"key":"hidden"}),
])
def test_invalid_video_config_is_actionable_and_does_not_break_direct_handoff(field, value, monkeypatch):
    from videonote_mcp import cli

    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)
    monkeypatch.delenv("VIDEONOTE_VIDEO_LOCAL_BASE_URL", raising=False)
    cfg = {"video_deployment": "local", "video_local_model": "model",
           "video_local_base_url": "http://localhost:8100/v1", field: value}
    status = cli._video_status(cfg)
    assert "配置无效" in status and "hidden" not in status
    assert server._task_video_settings(cfg, False).deployment == "grid"
    with pytest.raises(ValueError, match="设置格式无效"):
        server._task_video_settings(cfg, True)
