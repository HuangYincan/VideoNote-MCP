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
    monkeypatch.delenv("VIDEONOTE_WEMM_GPU_LAYERS", raising=False)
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


def native_wizard(*answers, folder="", device="auto"):
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["native", "2B", device]
    inq.text.return_value.execute.side_effect = [folder]
    inq.confirm.return_value.execute.side_effect = answers
    return inq


def test_setup_prepares_weights_without_runner(bundle, monkeypatch, capsys):
    monkeypatch.setattr(wemm_models, "runner", lambda: None)
    monkeypatch.delenv("VIDEONOTE_MEDIA_MODE", raising=False)
    original = {"video_deployment": "grid", "media_mode": "speed"}
    cli.update_app_config(original)
    cli._wizard_video(native_wizard(True))
    output = capsys.readouterr().out
    assert "下载完成" in output and "SHA-256 校验通过" in output
    assert str(wemm_models.model_dir("2B")) in output
    assert "未找到 wemm-native" in output and "配置未更改" in output
    assert "速度优先" in output and "仅用当前助手" in output
    cli._wizard_video(native_wizard())
    assert "SHA-256 校验通过" in capsys.readouterr().out
    assert bundle.call_count == 3
    assert get_app_config() == original


def test_setup_download_failure_and_cancel(bundle, monkeypatch, capsys):
    monkeypatch.setattr(wemm_models, "runner", lambda: None)
    cli._wizard_video(native_wizard(False))
    assert "已取消下载" in capsys.readouterr().out
    bundle.assert_not_called()
    bundle.side_effect = OSError("private URL")
    cli._wizard_video(native_wizard(True))
    output = capsys.readouterr().out
    assert "下载 language.gguf 失败" in output and "配置未保存" in output
    assert "private URL" not in output
    assert not get_app_config()


def test_setup_native_activation_is_optional(bundle, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(wemm_models, "runner", lambda: "/bin/wemm-native")
    folder = str(wemm_models.download("2B").rename(tmp_path / "existing"))
    cli._wizard_video(native_wizard(False, folder=folder))
    assert "配置未更改" in capsys.readouterr().out
    assert not get_app_config()
    cli._wizard_video(native_wizard(True, False, folder=folder, device="cpu"))
    output = capsys.readouterr().out
    assert "已找到 wemm-native" in output and "/bin/wemm-native" in output
    assert "已保存视频配置" in output and "WeMM-Video-2B" in output
    assert "未测试" in output
    assert video_settings(get_app_config()) == VideoSettings(
        "native", "gguf", model="2B", weights_dir=folder, device="cpu"
    )
    assert bundle.call_count == 3


def test_setup_failed_inference_keeps_weights_and_config(bundle, monkeypatch, capsys):
    from app.services import video_analysis

    monkeypatch.setattr(wemm_models, "runner", lambda: "/bin/wemm-native")
    monkeypatch.setattr(
        video_analysis, "test_connection", Mock(side_effect=RuntimeError("推理失败"))
    )
    cli._wizard_video(native_wizard(True, True, True))
    output = capsys.readouterr().out
    assert "SHA-256 校验通过" in output and "推理失败" in output
    assert "视频配置未保存" in output and "已保存视频配置" not in output
    assert wemm_models.installed("2B", verify=True) and not get_app_config()


def test_invalid_gpu_override_only_blocks_activation(bundle, monkeypatch, capsys):
    monkeypatch.setattr(wemm_models, "runner", lambda: "/bin/wemm-native")
    monkeypatch.setenv("VIDEONOTE_WEMM_GPU_LAYERS", "invalid")
    cli._wizard_video(native_wizard(True, True))
    output = capsys.readouterr().out
    assert "下载完成" in output and "GPU_LAYERS" in output and "配置未保存" in output
    assert wemm_models.installed("2B", verify=True) and not get_app_config()


def test_setup_video_env_override_and_save_error(bundle, monkeypatch, capsys):
    monkeypatch.setenv("VIDEONOTE_MEDIA_MODE", "speed")
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["mode", "quality", "back", "grid", "grid"]
    cli._video_menu(inq)
    cli._wizard_video(inq)
    output = capsys.readouterr().out
    assert "当前视频配置：速度优先" in output and "环境变量" in output
    assert get_app_config()["media_mode"] == "quality"
    monkeypatch.setattr(cli, "update_app_config", Mock(side_effect=OSError("只读目录")))
    cli._wizard_video(inq)
    output = capsys.readouterr().out
    assert "配置未保存" in output and "只读目录" in output
    assert "已保存视频配置" not in output


def test_video_result_visible_before_menu_redraw(bundle, monkeypatch, capsys):
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["interval", "engine", "grid", "back"]
    inq.text.return_value.execute.return_value = "5"
    monkeypatch.setattr(cli, "_llm_status_text", lambda: "")
    monkeypatch.setattr(
        cli, "_show_header", lambda *_: print("REDRAW", file=sys.stdout)
    )
    monkeypatch.setattr("builtins.input", lambda prompt: print(prompt, file=sys.stdout))
    cli._video_menu(inq)
    output = capsys.readouterr().out
    assert (
        output.index("已保存视频配置")
        < output.index("按回车返回")
        < output.rindex("REDRAW")
    )
    assert get_app_config()["video_interval"] == 5


@pytest.mark.skipif(os.name == "nt", reason="POSIX CLI fixture")
@pytest.mark.parametrize("audio", [False, True])
def test_existing_directory_and_native_process(bundle, tmp_path, monkeypatch, audio):
    folder = wemm_models.download("2B").rename(tmp_path / "manual weights")
    program = tmp_path / "wemm-native"
    program.write_text(f"""#!{sys.executable}
import json,sys
from pathlib import Path
args = sys.argv[1:]
if args == ['--videonote-probe']:
    print(json.dumps(dict(gpu=True,backend="CUDA",device="test")))
    sys.exit(0)
assert args[args.index('--gpu-layers')+1]=='99'
print('offloaded 21/21 layers to GPU', file=sys.stderr)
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
    assert provider.last_device == "GPU 已加载 21/21 层"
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
    inq.select.return_value.execute.side_effect = ["gemini"] * 2
    inq.text.return_value.execute.side_effect = [GEMINI_DEFAULT, GEMINI_DEFAULT]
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
