"""Choose media independently of where video inference runs."""

import math
import re
from dataclasses import dataclass

from app.models.transcriber_model import TranscriptResult

_VISUAL = re.compile(
    r"(?:看|注意|点击|选中|拖动|修改|打开|勾选|调整|改成).{0,8}(?:这里|这个|这样|左边|右边|左侧|右侧|红框|屏幕|这张图|按钮|下拉框)"
    r"|如图所示|如屏幕所示|这[张幅]图|这行代码|这条曲线|这[个道]公式|看[黑白]板"
    r"|\b(?:click here|on (?:this|the) (?:screen|slide|chart)|as (?:shown|you can see) here)\b",
    re.IGNORECASE,
)
_DEMO = re.compile(
    r"录屏|实操|软件教程|操作演示|编程教程|板书|代码演示|screencast|screen recording",
    re.IGNORECASE,
)
_DETAIL = re.compile(
    r"复现|逐步操作|操作步骤|截图|板书|提取.{0,6}代码|界面|画面|reproduce|screenshot|step.by.step",
    re.IGNORECASE,
)
_BRIEF = re.compile(
    r"速览|值不值得看|快速了解|简要概括|一句话|只要摘要|brief summary|tldr",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MediaPlan:
    selected: str
    reason: str
    cues: tuple[float, ...] = ()


def plan_media(
    mode: str,
    intent: str,
    transcript: TranscriptResult | None,
    *,
    visual: bool | None = None,
    screenshot: bool = False,
    title: str = "",
    duration: float = 0,
    audio_only: bool = False,
) -> MediaPlan:
    if mode not in ("speed", "auto", "quality"):
        raise ValueError("media_mode 必须为 auto / speed / quality")
    if mode == "speed":
        if visual or screenshot:
            raise ValueError("speed 只读文字，与截图、视频理解冲突")
        if not transcript or not transcript.full_text.strip():
            raise ValueError("speed 没有可用字幕或缓存文字，改用 auto 可转写音频")
        return MediaPlan("speed", "指定只读文字")
    if visual is False and mode == "quality" and not screenshot:
        raise ValueError("quality 与显式关闭 video_understanding 冲突")
    text = "speed" if transcript else "audio"
    if audio_only:
        return MediaPlan(text, "纯音频来源，无画面")
    if mode == "quality" or visual or screenshot:
        return MediaPlan("quality", "指定音视频理解或截图")
    if visual is False:
        return MediaPlan(text, "已关闭画面理解")
    if _DETAIL.search(intent):
        return MediaPlan("quality", "任务需要核对画面细节")
    if _BRIEF.search(intent):
        return MediaPlan(text, "仅需快速概括")
    cues = []
    spans = []
    for seg in transcript.segments if transcript else []:
        try:
            t, end = float(seg.start), float(seg.end)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(t) or t < 0:
            continue
        if math.isfinite(end) and end > t and seg.text:
            spans.append((t, end))
        if _VISUAL.search(seg.text or "") and (not cues or t - cues[-1] >= 10):
            cues.append(t)
    # 静音或片头本身不触发下载。只有同时出现画面指代才把稀疏字幕视为信号。
    if cues and transcript:
        covered = last = 0.0
        for start, end in sorted(spans):
            covered += max(0.0, end - max(last, start))
            last = max(last, end)
        sparse = (
            isinstance(duration, (float, int))
            and duration >= 180
            and covered < 0.4 * duration
        )
        if transcript.truncated or sparse:
            return MediaPlan("quality", "字幕稀疏或不完整，且需要画面佐证", tuple(cues))
    if _DEMO.search(title) or len(cues) >= 2:
        return MediaPlan("quality", "演示类标题或多处字幕指向画面", tuple(cues))
    return MediaPlan(
        text, "文字优先" if transcript else "无字幕，先转写音频", tuple(cues)
    )
