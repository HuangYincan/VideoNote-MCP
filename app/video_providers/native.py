"""One-shot Tencent native CLI, with bounded concurrency and no network downloads."""

import json
import logging
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from app.exceptions.task import check_cancel

from . import VideoSettings, wemm_device, wemm_models
from .chat import DEFAULT_QUESTION

_inference_lock = threading.Lock()


class NativeWeMMProvider:
    def __init__(self, settings: VideoSettings):
        self.settings = settings
        self.last_device = "未测试"

    def analyze(
        self, clip: bytes, *, has_audio: bool, question: str = "", cancel_event=None
    ) -> str:
        check_cancel(cancel_event)
        runner = wemm_models.runner()
        if not runner:
            raise RuntimeError("未找到 wemm-native，请安装运行程序并检查 PATH")
        if not wemm_models.installed(self.settings.model, self.settings.weights_dir):
            raise RuntimeError("WeMM 权重不完整，请在 videonote setup 中重新选择")
        while not _inference_lock.acquire(timeout=0.2):
            check_cancel(cancel_event)
        try:
            check_cancel(cancel_event)
            layers, retry_cpu = wemm_device.plan(runner, self.settings.device)
            deadline = time.monotonic() + 1800
            for count in [layers, 0] if retry_cpu else [layers]:
                check_cancel(cancel_event)
                result = self._run(
                    runner, count, clip, has_audio, question, cancel_event, deadline
                )
                if result is not None:
                    if retry_cpu and not count:
                        self.last_device = "GPU 运行失败，已回退到 CPU"
                    return result
                if not count:
                    raise RuntimeError(
                        "wemm-native 推理失败，请检查权重、运行程序与可用内存"
                    )
                if not retry_cpu:
                    raise RuntimeError(
                        "WeMM GPU 推理失败或未卸载模型层，请检查后端和显存，或改选 CPU"
                    )
                logging.getLogger(__name__).warning(
                    "WeMM GPU 运行失败，改用 CPU 重试一次"
                )
        finally:
            _inference_lock.release()

    def _run(self, runner, layers, clip, has_audio, question, cancel_event, deadline):
        # Each attempt needs a fresh directory: Tencent rejects existing evidence.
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
                str(layers),
                "--max-new-tokens",
                "1024",
                "--prompt",
                question or DEFAULT_QUESTION,
                "--video-audio" if has_audio else "--video",
                str(media),
                "--output",
                str(output),
            ]
            check_cancel(cancel_event)
            with tempfile.TemporaryFile() as log:
                with subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                ) as proc:
                    try:
                        while proc.poll() is None:
                            check_cancel(cancel_event)
                            if time.monotonic() >= deadline:
                                raise RuntimeError("WeMM 推理超时")
                            time.sleep(0.2)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                check_cancel(cancel_event)
                if proc.returncode:
                    return None
                self.last_device = "CPU"
                if layers:
                    # Never forward raw logs: they may contain local file names or prompts.
                    log.seek(0)
                    match = re.search(
                        rb"offloaded (\d+)/(\d+) layers to GPU", log.read(1024 * 1024)
                    )
                    if match and int(match[1]) == 0:
                        return None
                    if match:
                        self.last_device = (
                            f"GPU 已加载 {int(match[1])}/{int(match[2])} 层"
                        )
                    else:
                        self.last_device = "已请求 GPU，运行程序未报告实际加载层数"
            data = json.loads(output.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or data.get("status") != "completed"
                or not isinstance(data.get("text"), str)
                or not data["text"].strip()
            ):
                raise RuntimeError("wemm-native 返回结果无效")
            return data["text"].strip()
