"""Video inference adapters. Configuration comes exclusively from the host."""

import re
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit


@dataclass(frozen=True)
class VideoSettings:
    deployment: str = "grid"
    protocol: str = "video_url"
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)

    weights_dir: str = field(default="", repr=False)
    device: str = "auto"

    @property
    def gateway(self):
        return self.deployment in ("local", "remote") and self.protocol in (
            "auto",
            "frames",
            "responses",
            "text",
            "responses_text",
        )

    @property
    def text_only(self):
        return self.gateway and self.protocol in ("text", "responses_text")

    def __post_init__(self):
        if self.deployment == "grid":
            return
        if not all(isinstance(item, str) for item in (
            self.model, self.base_url, self.api_key, self.weights_dir, self.protocol, self.device,
        )):
            raise ValueError("视频模型设置格式无效，请重新选择辅助模型")
        if self.deployment == "native":
            from .wemm_models import BUNDLES

            if self.model not in BUNDLES:
                raise ValueError("未知的 WeMM GGUF 规格")
            if self.device not in ("auto", "cpu", "gpu"):
                raise ValueError("WeMM 计算设备必须为 auto / cpu / gpu")
            return
        if self.deployment == "gemini":
            if not self.api_key or not re.fullmatch(
                r"gemini-[a-zA-Z0-9._-]+", self.model
            ):
                raise ValueError("请填写 Gemini API Key 和有效的 gemini- 模型 ID")
            return
        if not self.gateway and (
            self.deployment not in ("local", "remote")
            or self.protocol
            not in (
                "video_url",
                "wemm",
            )
        ):
            raise ValueError("无法识别视频服务部署方式或协议，请检查视频理解设置")
        if not self.model.strip():
            raise ValueError("请配置视频模型名称")
        try:
            url = urlsplit(self.base_url)
            valid = (
                url.hostname
                and url.port != 0
                and url.username is None
                and not url.query
                and not url.fragment
                and not any(c.isspace() or c == chr(92) for c in self.base_url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("视频服务地址无效，不能包含凭证、查询参数或片段")
        if self.deployment == "local":
            if url.scheme not in ("http", "https") or url.hostname not in (
                "127.0.0.1",
                "::1",
                "localhost",
            ):
                raise ValueError("本地视频服务必须使用回环地址")
        elif url.scheme != "https":
            raise ValueError("远程视频服务必须使用 HTTPS")


class VideoProvider(Protocol):
    def analyze(
        self, clip: bytes, *, has_audio: bool, question: str, cancel_event=None
    ) -> str: ...


def create_provider(settings: VideoSettings) -> VideoProvider:
    from .chat import ChatVideoProvider, WeMMProvider

    if settings.deployment == "grid":
        raise ValueError("拼图模式不调用视频服务")
    if settings.deployment == "native":
        from .native import NativeWeMMProvider

        return NativeWeMMProvider(settings)
    if settings.deployment == "gemini":
        from .gemini import GeminiProvider

        return GeminiProvider(settings)
    if settings.gateway:
        raise ValueError("图文或字幕协议请使用 Gateway.ask")
    adapter = WeMMProvider if settings.protocol == "wemm" else ChatVideoProvider
    return adapter(settings)
