"""No external endpoints or credentials required."""

import base64
import json
import shutil
import subprocess
from unittest.mock import Mock

import httpx
import pytest

from app.models.transcriber_model import TranscriptSegment
from app.services import video_analysis
from app.video_providers import VideoSettings
from app.video_providers.gateway import Gateway, RequestRejected, normalize_url
from videonote_mcp import cli, server
from videonote_mcp.config import get_app_config
from videonote_mcp.video_config import video_settings


def profile(protocol="auto"):
    return VideoSettings(
        "remote",
        protocol,
        "https://gateway.example/",
        "owner/any-alias",
        "dummy-test-key",
    )


def test_custom_gateway_setup(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)

    def get(client, url, headers):
        assert not client.follow_redirects
        assert url == "https://gateway.example/v1/models"
        assert headers == {"Authorization": "Bearer dummy-test-key"}
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"data": [{"id": "alias"}, {"id": "alias"}, {"id": "another"}]},
        )

    monkeypatch.setattr(httpx.Client, "get", get)
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["remote", "auto", "alias"]
    inq.text.return_value.execute.side_effect = ["https://gateway.example/"]
    inq.confirm.return_value.execute.side_effect = [True, True, False]
    inq.secret.return_value.execute.return_value = "dummy-test-key"
    cli._wizard_video(inq)
    settings = video_settings(get_app_config())
    assert (
        settings.model == "alias" and settings.base_url == "https://gateway.example/v1"
    )
    assert settings.api_key == "dummy-test-key"
    assert "dummy-test-key" not in (tmp_path / "app_config.json").read_text()
    assert "dummy-test-key" not in server.get_config()
    assert (
        normalize_url("https://example.com/subpath/v1/responses")
        == "https://example.com/subpath/v1"
    )


def test_auto_switches_to_responses(monkeypatch):
    calls = []

    def post(client, url, *, json, headers):
        calls.append(url)
        assert json["model"] == "owner/any-alias"
        if url.endswith("/chat/completions"):
            msg = json["messages"][0]["content"]
            assert msg[1]["type"] == "image_url" and "字幕内容" in msg[0]["text"]
            return httpx.Response(404)
        assert url.endswith("/v1/responses")
        parts = json["input"][0]["content"]
        assert parts[0]["type"] == "input_text" and parts[1]["type"] == "input_image"
        assert not json["store"]
        return httpx.Response(
            200,
            json={
                "output": [
                    {"type": "reasoning"},
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "answer"}],
                    },
                ]
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    gateway = Gateway(profile())
    for _ in range(2):
        assert gateway.ask([b"JPEG"], "字幕内容") == ("answer", "frames")
    assert len(calls) == 3


@pytest.mark.parametrize("code", [401, 403, 429, 500])
def test_no_billing_auth_retry(monkeypatch, code):
    post = Mock(return_value=httpx.Response(code, text="secret image error"))
    monkeypatch.setattr(httpx.Client, "post", post)
    with pytest.raises(RequestRejected) as err:
        Gateway(profile()).ask([b"x"], "caption")
    assert "secret" not in str(err.value) and post.call_count == 1


def test_text_fallback(monkeypatch):
    monkeypatch.setattr(video_analysis.secrets, "randbelow", lambda _: 2345)
    post = Mock(
        side_effect=[
            httpx.Response(400, text="Model does not support image input"),
            httpx.Response(
                200, json={"choices": [{"message": {"content": "3345"}}]}
            ),
        ]
    )
    monkeypatch.setattr(httpx.Client, "post", post)
    assert video_analysis.test_connection(profile()) == "text"
    assert isinstance(post.call_args.kwargs["json"]["messages"][0]["content"], str)


@pytest.mark.parametrize("protocol", ["text", "responses_text"])
def test_text_probe_rejects_unrelated_responses(monkeypatch, protocol):
    monkeypatch.setattr(Gateway, "ask", Mock(return_value=("请求已收到", "text")))
    with pytest.raises(RuntimeError, match="测试口令"):
        video_analysis.test_connection(profile(protocol))


def test_text_only_no_frames(monkeypatch):
    post = Mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": "文字摘要"}}]}
        )
    )
    monkeypatch.setattr(httpx.Client, "post", post)
    monkeypatch.setattr(
        video_analysis, "_gateway_frames", Mock(side_effect=AssertionError)
    )
    result = video_analysis.analyze_gateway(
        profile("text"),
        None,
        [TranscriptSegment(0, 8, "之前"), TranscriptSegment(10, 12, "现在")],
        interval=(10, 12),
    )
    assert result["text_segments"][0]["input"] == "text" and not result["segments"]
    payload = json.dumps(post.call_args.kwargs["json"], ensure_ascii=False)
    assert "之前" not in payload and "现在" in payload and "image_url" not in payload


def test_frames_from_actual_clip(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("requires ffmpeg")
    video = tmp_path / "test.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=320x240:d=8",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )

    def post(client, url, *, json, headers):
        items = json["messages"][0]["content"]
        assert "配套字幕" in items[0]["text"] and len(items) == 3
        for part in items[1:]:
            data = part["image_url"]["url"]
            assert data.startswith("data:image/jpeg;base64,")
            assert base64.b64decode(data.split(",")[1]).startswith(bytes([255, 216]))
        return httpx.Response(200, json={"choices": [{"message": {"content": "红色"}}]})

    monkeypatch.setattr(httpx.Client, "post", post)
    result = video_analysis.analyze_gateway(
        profile(), video, [TranscriptSegment(2, 4, "配套字幕")], interval=(1, 7)
    )
    assert result["segments"][0]["frame_count"] == 2
    assert result["segments"][0]["text"] == "红色"
    assert not result["segments"][0]["has_audio"]


@pytest.mark.parametrize(
    "status,reason", [(400, "image is too large"), (404, "model_not_found")]
)
def test_no_unsupported_modality_guess(monkeypatch, status, reason):
    post = Mock(return_value=httpx.Response(status, text=reason))
    monkeypatch.setattr(httpx.Client, "post", post)
    with pytest.raises(RequestRejected):
        Gateway(profile()).ask([b"jpeg"], "caption")
    post.assert_called_once()


def test_gateway_http_error_preserves_status_only(monkeypatch):
    post = Mock(return_value=httpx.Response(401, text="do-not-echo"))
    monkeypatch.setattr(httpx.Client, "post", post)
    result = video_analysis.analyze_gateway(
        profile("text"), None, [TranscriptSegment(0, 1, "caption")]
    )
    assert "401" in result["warning"]
    assert "do-not-echo" not in str(result)
    assert "dummy-test-key" not in str(result)
