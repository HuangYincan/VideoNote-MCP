"""Offline fixtures for the native GGUF runner and Google API."""

import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import httpx
import huggingface_hub
import pytest

from app.exceptions.task import TaskCancelledError
from app.video_providers import VideoSettings, create_provider, wemm_models
from videonote_mcp import cli, server
from videonote_mcp.config import get_app_config
from videonote_mcp.video_config import GEMINI_DEFAULT, video_settings


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_MODEL_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)
    values = {f: b"GGUF" + f.encode() for f in wemm_models.FILES}
    manifest = tuple(
        (len(data), hashlib.sha256(data).hexdigest()) for data in values.values()
    )
    monkeypatch.setitem(wemm_models.BUNDLES, "2B", ("a" * 40, manifest))

    def fetch(**kwargs):
        assert (
            kwargs["revision"] == "a" * 40
            and kwargs["repo_id"] == "tencent/WeMM-Video-2B-GGUF"
        )
        name = kwargs["filename"]
        (Path(kwargs["local_dir"]) / name).write_bytes(values[name])

    stub = Mock(side_effect=fetch)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", stub)
    return stub


def test_download_and_repair(bundle):
    folder = wemm_models.download("2B")
    assert bundle.call_count == 3
    cli._wemm_cli(["verify", "2b"])
    wemm_models.download("2B")
    assert bundle.call_count == 3
    (folder / "audio.gguf").write_bytes(b"GGUFbad")
    assert not wemm_models.installed("2B")
    wemm_models.download("2B")
    assert bundle.call_count == 4 and bundle.call_args.kwargs["force_download"]
    assert wemm_models.installed("2B", verify=True)
    assert not wemm_models.installed("4B", str(folder))


def test_bad_download_not_selected(bundle):
    bundle.side_effect = lambda **_: None
    with pytest.raises(RuntimeError, match="校验失败"):
        wemm_models.download("2B")
    assert not get_app_config()


def test_native_activation_requires_runtime(bundle, monkeypatch):
    wemm_models.download("2B")
    monkeypatch.setattr(wemm_models, "runner", lambda: None)
    with pytest.raises(SystemExit):
        cli._wemm_cli(["use", "2B"])
    assert not get_app_config()
    with pytest.raises(RuntimeError, match="wemm-native"):
        create_provider(VideoSettings("native", "gguf", model="2B")).analyze(
            b"x", has_audio=False
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX CLI fixture")
@pytest.mark.parametrize("audio", [False, True])
def test_existing_directory_and_native_process(bundle, tmp_path, monkeypatch, audio):
    folder = wemm_models.download("2B").rename(tmp_path / "manual weights")
    program = tmp_path / "wemm-native"
    program.write_text(f"""#!{sys.executable}
import json,sys
from pathlib import Path
args = sys.argv[1:]
def file(flag):
    return Path(args[args.index(flag)+1])
assert file('--model').name=='language.gguf'
assert file('--mmproj').name=='mmproj.gguf'
assert file('--audio-proj').name=='audio.gguf'
assert file('{"--video-audio" if audio else "--video"}').read_bytes()==b'clip'
assert args[args.index('--prompt')+1]=='Which color?'
file('--output').write_text(json.dumps(dict(status='completed',text='blue')))
""")
    program.chmod(0o700)
    monkeypatch.setenv("VIDEONOTE_WEMM_RUNNER", str(program))
    cli._wemm_cli(["use", "2B", "--directory", str(folder)])
    config = server.get_config()
    assert (
        str(folder) not in config
        and json.loads(config)["app_config"]["video_weights_found"]
    )
    provider = create_provider(video_settings(get_app_config()))
    assert provider.analyze(b"clip", has_audio=audio, question="Which color?") == "blue"
    event = threading.Event()
    event.set()
    with pytest.raises(TaskCancelledError):
        provider.analyze(b"clip", has_audio=audio, cancel_event=event)
    assert bundle.call_count == 3


def test_gemini_setup_and_video(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    for k in ("DEPLOYMENT", "GEMINI_API_KEY", "GEMINI_MODEL"):
        monkeypatch.delenv("VIDEONOTE_VIDEO_" + k, raising=False)
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["auto", "gemini"] * 2
    inq.text.return_value.execute.side_effect = [GEMINI_DEFAULT, GEMINI_DEFAULT, "6"]
    inq.secret.return_value.execute.return_value = "test-credential"
    inq.confirm.return_value.execute.side_effect = [False, True, False]
    cli._wizard_video(inq)
    assert not get_app_config()
    cli._wizard_video(inq)
    assert "test-credential" not in (tmp_path / "app_config.json").read_text()
    assert "test-credential" not in server.get_config()

    def post(client, url, *, json, headers):
        assert (
            url
            == "https://generativelanguage.googleapis.com/v1beta/models/"
            + GEMINI_DEFAULT
            + ":generateContent"
        )
        assert headers == {"x-goog-api-key": "test-credential"}
        assert json["contents"][0]["parts"] == [
            {"inlineData": {"mimeType": "video/mp4", "data": "Y2xpcA=="}},
            {"text": "Q"},
        ]
        assert not client.follow_redirects
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "hidden"},
                                {"text": "blue"},
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    provider = create_provider(video_settings(get_app_config()))
    assert provider.analyze(b"clip", has_audio=True, question="Q") == "blue"
    with pytest.raises(ValueError):
        provider.analyze(bytes(14_000_001), has_audio=False)


def test_gemini_rejects_bad_model_or_missing_key():
    with pytest.raises(ValueError):
        VideoSettings("gemini", model="gemini-../bad", api_key="test")
    with pytest.raises(ValueError):
        VideoSettings("gemini", model=GEMINI_DEFAULT)
