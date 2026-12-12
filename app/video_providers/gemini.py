"""Google Gemini Developer API, inline MP4 via generateContent."""

import base64

import httpx

from . import VideoSettings
from .chat import DEFAULT_QUESTION


class GeminiProvider:
    def __init__(self, settings: VideoSettings):
        self.settings = settings

    def analyze(
        self, clip: bytes, *, has_audio: bool, question: str = "", cancel_event=None
    ) -> str:
        # Leave room for base64 expansion and prompts under the 20 MB inline limit.
        if len(clip) > 14_000_000:
            raise ValueError("Gemini 内嵌视频过大，请缩短片段")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.model}:generateContent"
        parts = [
            {
                "inlineData": {
                    "mimeType": "video/mp4",
                    "data": base64.b64encode(clip).decode("ascii"),
                }
            },
            {"text": question or DEFAULT_QUESTION},
        ]
        body = {"contents": [{"role": "user", "parts": parts}]}
        try:
            with httpx.Client(
                timeout=httpx.Timeout(120, connect=10),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    url, headers={"x-goog-api-key": self.settings.api_key}, json=body
                )
                response.raise_for_status()
                output = response.json()["candidates"][0]["content"]["parts"]
                answer = "".join(
                    p["text"]
                    for p in output
                    if isinstance(p, dict)
                    and not p.get("thought")
                    and isinstance(p.get("text"), str)
                )
                if not answer.strip():
                    raise ValueError
                return answer.strip()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Gemini 视频请求 HTTP {exc.response.status_code}"
            ) from None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError("Gemini 连接失败或未返回可用视频分析") from None
