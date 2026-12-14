"""Choose GGML acceleration independently of ASR (MLX / CTranslate2)."""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class Probe:
    gpu: str = ""
    reason: str = ""


def platform_hint() -> str:
    if sys.platform == "win32":
        return "Windows 可使用兼容的 wemm-native.exe，或在 WSL2 中运行 VideoNote 和 CUDA 版 WeMM。"
    if sys.platform == "darwin":
        return "Apple Silicon 可用 Metal 版，CPU 版无法启用 Metal。"
    return "Linux + NVIDIA 可用 CUDA 版，其他设备可用 CPU 版或本机 HTTP 服务。"


def probe(runner: str) -> Probe:
    try:
        path = Path(runner).resolve()
        return _probe(str(path), path.stat().st_mtime_ns)
    except OSError:
        return Probe(reason="无法访问运行程序")


@lru_cache(maxsize=8)
def _probe(runner: str, mtime_ns: int) -> Probe:
    # Stock Tencent builds lack this extension. A display adapter alone is
    # insufficient evidence that this specific executable can offload layers.
    try:
        proc = subprocess.run(
            [runner, "--videonote-probe"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if proc.returncode:
            return Probe(reason="运行程序不支持 GPU 检测或检测失败")
        info = json.loads(proc.stdout)
        if isinstance(info, dict) and info.get("gpu") is False:
            return Probe(reason="运行程序没有可用的 GPU 后端")
        if isinstance(info, dict) and info.get("gpu") is True:
            backend = info.get("backend")
            device = info.get("device")
            if all(
                isinstance(s, str) and s and s.isprintable() for s in (backend, device)
            ):
                return Probe(f"{'Metal' if backend == 'MTL' else backend} · {device}")
    except subprocess.TimeoutExpired:
        return Probe(reason="GPU 检测超时")
    except (ValueError, OSError):
        pass
    return Probe(reason="未能验证运行程序的 GPU 能力")


def override_layers() -> int | None:
    raw = os.getenv("VIDEONOTE_WEMM_GPU_LAYERS")
    if not raw:
        return None
    try:
        layers = int(raw)
        if -1 <= layers <= 2147483647:
            return layers
    except ValueError:
        pass
    raise ValueError("VIDEONOTE_WEMM_GPU_LAYERS 必须是 -1、0 或正整数")


def plan(runner: str, device: str) -> tuple[int, bool]:
    """Return GPU layer request and whether CPU retry is allowed."""
    override = override_layers()
    if override is not None:
        return override, False
    if device == "cpu":
        return 0, False
    if device == "gpu":
        return 99, False
    return (99, True) if probe(runner).gpu else (0, False)
