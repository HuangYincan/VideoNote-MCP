"""One-shot Tencent native CLI, with bounded concurrency and no network downloads."""

import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from app.exceptions.task import check_cancel

from . import VideoSettings, wemm_models
from .chat import DEFAULT_QUESTION

_inference_lock = threading.Lock()


class NativeWeMMProvider:
    def __init__(self, settings: VideoSettings):
        self.settings = settings

    def analyze(
        self, clip: bytes, *, has_audio: bool, question: str = "", cancel_event=None
    ) -> str:
        check_cancel(cancel_event)
        runner = wemm_models.runner()
        if not runner:
            raise RuntimeError("未找到 wemm-native，请安装运行程序并检查 PATH")
        if not wemm_models.installed(self.settings.model, self.settings.weights_dir):
            raise RuntimeError("WeMM 权重不完整，请在 videonote setup 中重新选择")
        root = wemm_models.model_dir(self.settings.model, self.settings.weights_dir)
        with tempfile.TemporaryDirectory(prefix="videonote_wemm_") as tmp:
            media, output = Path(tmp) / "clip.mp4", Path(tmp) / "result.json"
            media.write_bytes(clip)
            cmd = [
                runner,
                "--model",
                str(root / "language.gguf"),
                "--mmproj",
                str(root / "mmproj.gguf"),
                "--audio-proj",
                str(root / "audio.gguf"),
                "--audio-compute",
                "bf16",
                "--gpu-layers",
                str(int(os.getenv("VIDEONOTE_WEMM_GPU_LAYERS", "0"))),
                "--max-new-tokens",
                "1024",
                "--prompt",
                question or DEFAULT_QUESTION,
                "--video-audio" if has_audio else "--video",
                str(media),
                "--output",
                str(output),
            ]
            while not _inference_lock.acquire(timeout=0.2):
                check_cancel(cancel_event)
            try:
                check_cancel(cancel_event)
                with subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ) as proc:
                    deadline = time.monotonic() + 1800
                    try:
                        while proc.poll() is None:
                            check_cancel(cancel_event)
                            if time.monotonic() >= deadline:
                                raise RuntimeError("WeMM 推理超时")
                            time.sleep(0.2)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                    if proc.returncode:
                        raise RuntimeError(
                            "wemm-native 推理失败，请检查权重、运行程序与可用内存"
                        )
            finally:
                _inference_lock.release()
            check_cancel(cancel_event)
            data = json.loads(output.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or data.get("status") != "completed"
                or not isinstance(data.get("text"), str)
                or not data["text"].strip()
            ):
                raise RuntimeError("wemm-native 返回结果无效")
            return data["text"].strip()
