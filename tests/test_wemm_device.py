"""WeMM runner contracts on Windows, Linux and macOS without real GPU dependencies."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.video_providers import VideoSettings, wemm_device, wemm_models
from app.video_providers.native import NativeWeMMProvider


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("VIDEONOTE_WEMM_GPU_LAYERS", raising=False)
    wemm_device._probe.cache_clear()


@pytest.mark.parametrize(
    "platform,backend,label",
    [
        ("darwin", "MTL", "Metal"),
        ("win32", "CUDA", "CUDA"),
        ("linux", "CUDA", "CUDA"),
    ],
)
def test_probe_and_auto(tmp_path, monkeypatch, platform, backend, label):
    runner = tmp_path / "WeMM Tools" / "wemm-native.exe"
    runner.parent.mkdir()
    runner.touch()
    monkeypatch.setattr(wemm_device.sys, "platform", platform)
    info = json.dumps(dict(gpu=True, backend=backend, device="Example GPU"))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, info.encode()))
    monkeypatch.setattr(subprocess, "run", run)
    assert wemm_device.probe(str(runner)).gpu == f"{label} · Example GPU"
    assert wemm_device.plan(str(runner), "auto") == (99, True)
    assert run.call_count == 1
    assert run.call_args.args[0] == [str(runner.resolve()), "--videonote-probe"]
    assert label in wemm_device.platform_hint()


@pytest.mark.parametrize(
    "result",
    [
        subprocess.CompletedProcess([], 2, b""),
        subprocess.CompletedProcess([], 0, b'{"gpu":false}'),
        subprocess.CompletedProcess([], 0, b'{"gpu":"true"}'),
        subprocess.CompletedProcess([], 0, b"bad"),
        subprocess.TimeoutExpired("probe", 30),
    ],
)
def test_auto_unknown_backend_stays_on_cpu(tmp_path, monkeypatch, result):
    runner = tmp_path / "runner"
    runner.touch()
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=[result]))
    assert wemm_device.plan(str(runner), "auto") == (0, False)
    assert wemm_device.probe(str(runner)).reason


def test_explicit_layers(monkeypatch):
    assert wemm_device.plan("runner", "gpu") == (99, False)
    assert wemm_device.plan("runner", "cpu") == (0, False)
    monkeypatch.setenv("VIDEONOTE_WEMM_GPU_LAYERS", "7")
    assert wemm_device.plan("runner", "cpu") == (7, False)
    monkeypatch.setenv("VIDEONOTE_WEMM_GPU_LAYERS", "0")
    assert wemm_device.plan("runner", "gpu") == (0, False)
    monkeypatch.setenv("VIDEONOTE_WEMM_GPU_LAYERS", "oops")
    with pytest.raises(ValueError, match="GPU_LAYERS"):
        wemm_device.plan("runner", "auto")
    with pytest.raises(ValueError, match="计算设备"):
        VideoSettings("native", model="2B", device="oops")


@pytest.mark.parametrize("failure", ["exit", "zero_layers"])
def test_retry_once_without_claiming_gpu(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(wemm_models, "runner", lambda: "wemm-native")
    monkeypatch.setattr(wemm_models, "installed", lambda *_: True)
    monkeypatch.setattr(wemm_models, "model_dir", lambda *_: tmp_path)
    monkeypatch.setattr(wemm_device, "probe", lambda _: wemm_device.Probe("CUDA"))
    calls = []

    class Process:
        def __init__(self, cmd, **kwargs):
            layers = cmd[cmd.index("--gpu-layers") + 1]
            dest = Path(cmd[cmd.index("--output") + 1])
            assert all(previous != dest for _, previous in calls)
            calls.append((layers, dest))
            self.returncode = int(layers != "0" and failure == "exit")
            if failure == "zero_layers":
                kwargs["stderr"].write(b"offloaded 0/30 layers to GPU\n")
            dest.write_text(json.dumps(dict(status="completed", text="blue")))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def poll(self):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Process)
    provider = NativeWeMMProvider(VideoSettings("native", model="2B"))
    assert provider.analyze(b"clip", has_audio=True) == "blue"
    assert [layers for layers, _ in calls] == ["99", "0"]
    assert "回退到 CPU" in provider.last_device
    provider = NativeWeMMProvider(VideoSettings("native", model="2B", device="gpu"))
    with pytest.raises(RuntimeError, match="GPU"):
        provider.analyze(b"clip", has_audio=True)
    assert len(calls) == 3
