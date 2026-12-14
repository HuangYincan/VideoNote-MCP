"""Host-only video settings. A deployment override never inherits another endpoint's key."""

import os

from app.video_providers import VideoSettings

GEMINI_DEFAULT = "gemini-3.8-flash"


def media_mode(config: dict, requested: str | None = None) -> str:
    mode = (
        requested
        if requested is not None
        else (os.getenv("VIDEONOTE_MEDIA_MODE") or config.get("media_mode", "auto"))
    )
    if mode not in ("auto", "speed", "quality"):
        raise ValueError("media_mode 必须为 auto / speed / quality")
    return mode


def video_settings(config: dict) -> VideoSettings:
    deployment = os.getenv("VIDEONOTE_VIDEO_DEPLOYMENT") or config.get(
        "video_deployment", "grid"
    )
    if deployment == "grid":
        return VideoSettings()
    if deployment == "native":
        return VideoSettings(
            "native",
            "gguf",
            model=config.get("video_native_model", "2B"),
            weights_dir=config.get("video_native_dir", ""),
            device=config.get("video_native_device", "auto"),
        )
    if deployment == "gemini":
        return VideoSettings(
            "gemini",
            "generateContent",
            model=os.getenv("VIDEONOTE_VIDEO_GEMINI_MODEL")
            or config.get("video_gemini_model", GEMINI_DEFAULT),
            api_key=os.getenv("VIDEONOTE_VIDEO_GEMINI_API_KEY")
            or config.get("video_gemini_api_key", ""),
        )
    if deployment not in ("local", "remote"):
        raise ValueError("视频部署仅支持 grid/local/remote/native/gemini")
    prefix = f"video_{deployment}_"
    env = "VIDEONOTE_" + prefix.upper()
    # A URL override and credentials must come from the same source.
    if os.getenv(env + "BASE_URL"):
        return VideoSettings(
            deployment,
            os.getenv(env + "PROTOCOL", "auto"),
            os.environ[env + "BASE_URL"],
            os.getenv(env + "MODEL", ""),
            os.getenv(env + "API_KEY", ""),
        )
    return VideoSettings(
        deployment,
        config.get(prefix + "protocol", "auto"),
        config.get(prefix + "base_url", ""),
        config.get(prefix + "model", ""),
        config.get(prefix + "api_key", ""),
    )
