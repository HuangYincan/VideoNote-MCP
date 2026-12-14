"""Local intent parsing and conservative subtitle boundaries. No model call required."""

import math
import re
from dataclasses import dataclass

from app.models.transcriber_model import TranscriptSegment

_STEP = re.compile(
    r"第\s*([零一二三四五六七八九十两\d]{1,3})\s*(?:个步骤|步)|\bstep\s*([0-9]{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.I,
)
_TIME_NUM = r"(?:\d{1,4}|[零一二三四五六七八九十两]{1,3})"
_CLOCK = re.compile(
    r"(?<![\d:])(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,3}):(?P<s>[0-5]\d)(?![\d:])"
    rf"|(?<![\d.])(?:(?P<hours>{_TIME_NUM})\s*小时\s*)?"
    rf"(?P<minutes>{_TIME_NUM})\s*分钟?\s*(?P<seconds>{_TIME_NUM})\s*秒"
    # A bare duration such as “总结成 30 秒的文案” is not a playback position.
    rf"|(?:第|在|从|到|至)\s*(?P<offset>{_TIME_NUM})\s*秒"
    rf"|(?<![\d.])(?P<moment>{_TIME_NUM})\s*秒(?=左右|附近|处|时|的时候)"
)
_EN = "zero one two three four five six seven eight nine ten".split()
_NUM = r"([零一二三四五六七八九十两\d]{1,3})"
_PROBLEM = re.compile(rf"(?:第\s*{_NUM}\s*(?:个任务|大?题)|任务\s*{_NUM})")
_PART = re.compile(rf"第\s*{_NUM}\s*(?:个)?小?问")


def normalize_markers(text):
    """Expand common numbered chapter headings without interpreting arbitrary parentheses."""
    text = re.sub(rf"步骤\s*{_NUM}(?![\d一二三四五六七八九十])", r"第\1步", text)
    text = re.sub(
        rf"(第\s*{_NUM}\s*大?题|任务\s*{_NUM})\s*[（(]\s*{_NUM}\s*[）)]",
        r"\1第\4小问",
        text,
    )
    return re.sub(rf"第\s*{_NUM}\s*小题", r"第\1小问", text)


# Compatibility for callers of the original Bilibili helper.
bili_markers = normalize_markers


def _number_value(value):
    value = value.lower().replace("两", "二")
    if value in _EN:
        return _EN.index(value)
    if value.isdecimal():
        return int(value)
    digits = "零一二三四五六七八九"
    if "十" in value:
        a, b = value.split("十", 1)
        if len(a) <= 1 and len(b) <= 1 and a in digits and b in digits:
            return 10 * digits.index(a or "一") + digits.index(b or "零")
    if value and all(char in digits for char in value):
        return int("".join(str(digits.index(char)) for char in value))
    return None


def _number(match):
    return _number_value(match[1] or match[2]) or 0


def _seconds(match: re.Match) -> int | None:
    position = match["offset"] or match["moment"]
    if position:
        return _number_value(position)
    h = match["h"] or match["hours"]
    m = match["m"] or match["minutes"]
    s = match["s"] or match["seconds"]
    hours, minutes, seconds = map(_number_value, (h or "0", m, s))
    if None in (hours, minutes, seconds) or seconds >= 60 or (h and minutes >= 60):
        return None
    return hours * 3600 + minutes * 60 + seconds


def target(question: str) -> dict:
    """Only a single explicit position or ordinal is safe to infer."""
    question = normalize_markers(question)
    times = [_seconds(m) for m in _CLOCK.finditer(question.replace("：", ":"))]
    if None in times or len(times) > 2:
        return {}
    if len(times) == 1:
        return {"at": times[0]}
    if len(times) == 2:
        return {"start": times[0], "end": times[1]}
    problems = {_number(match) for match in _PROBLEM.finditer(question)}
    parts = {_number(match) for match in _PART.finditer(question)}
    if len(problems) == 1 and len(parts) == 1:
        return {"exercise": (problems.pop(), parts.pop())}
    steps = {_number(match) for match in _STEP.finditer(question)}
    if len(steps) == 1 and min(steps) > 0:
        return {"step": steps.pop()}
    return {}


@dataclass(frozen=True)
class Location:
    start: float
    end: float
    evidence: list[dict]


class UnresolvedMarkers(ValueError):
    """A known starting marker cannot safely be replaced by sparse probes."""

    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = candidates[:12]


def locate_exercise(segments, problem, part) -> Location:
    """Keep subquestion numbers scoped to their parent exercise."""
    current = None
    events = []
    for seg in sorted(segments, key=lambda s: s.start):
        if not 0 <= seg.start < seg.end or re.search(r"回顾|复习|预告|刚才", seg.text):
            continue
        major = list(_PROBLEM.finditer(seg.text))
        minor = list(_PART.finditer(seg.text))
        if len(major) > 1 or len(minor) > 1:
            continue
        if major:
            current = _number(major[0])
        if major or minor:
            events.append((current, _number(minor[0]) if minor else None, seg))
    hits = [i for i, (p, n, _) in enumerate(events) if (p, n) == (problem, part)]
    if len(hits) == 1:
        i = hits[0]
        if i + 1 < len(events):
            p, n, last = events[i + 1]
            first = events[i][2]
            if last.start > first.start and (
                (p == problem and n == part + 1) or p == problem + 1
            ):
                return Location(
                    first.start,
                    last.start,
                    [{"time": s.start, "text": s.text[:120]} for s in (first, last)],
                )
    candidates = "、".join(f"{events[i][2].start:g} 秒" for i in hits[:8]) or "无"
    message = f"字幕无法唯一确定第 {problem} 题第 {part} 问的范围，候选起点：{candidates}。请核对章节或预览图后指定起止时间。未下载音视频。"
    if hits:
        raise UnresolvedMarkers(
            message,
            [
                {"time": events[i][2].start, "text": events[i][2].text[:120]}
                for i in hits
            ],
        )
    raise ValueError(message)


def locate_step(segments: list[TranscriptSegment], step: int) -> Location:
    """Require an unambiguous transition. Do not infer a tail from video duration."""
    markers = []
    for seg in sorted(segments, key=lambda s: s.start):
        if not math.isfinite(seg.start) or not 0 <= seg.start < seg.end:
            continue
        text = seg.text.strip()
        matches = list(_STEP.finditer(text))
        if len(matches) != 1:
            continue
        match = matches[0]
        prefix, suffix = text[: match.start()], text[match.end() :]
        if re.search(
            r"回顾|回到|重复|刚才|之前|上面|复习|前面|预告|review|back to|repeat",
            prefix,
            re.I,
        ):
            continue
        if re.match(
            r"\s*(?:完成|结束|做完|就到这里|is done|is complete)", suffix, re.I
        ):
            if _number(match) == step:
                markers.append((step + 1, seg.end, text))
            continue
        if prefix and not re.search(
            r"(?:^|[，。！：,.!:\s])(?:好|接下来|下面|然后|现在|我们|进入|开始|来看|进行|是|就是|再|到了|到|做|第一个|\s)*$",
            prefix,
        ):
            continue
        markers.append((_number(match), seg.start, text))
    starts = [i for i, marker in enumerate(markers) if marker[0] == step]
    if not starts:
        raise ValueError(
            f"未在带时间戳的字幕中找到第 {step} 步，请提供时间点或起止时间。未下载音视频。"
        )
    if len(starts) != 1:
        times = "、".join(f"{markers[i][1]:g} 秒" for i in starts[:8])
        raise UnresolvedMarkers(
            f"第 {step} 步有多个候选起点（{times}），请指定时间范围。未下载音视频。",
            [{"time": markers[i][1], "text": markers[i][2][:120]} for i in starts],
        )
    i = starts[0]
    start = markers[i][1]
    if (
        i + 1 >= len(markers)
        or markers[i + 1][0] != step + 1
        or markers[i + 1][1] <= start
    ):
        raise UnresolvedMarkers(
            f"第 {step} 步可能从 {start:g} 秒开始，结束边界不明确，请指定起止时间。未下载音视频。",
            [{"time": start, "text": markers[i][2][:120]}],
        )
    end = markers[i + 1][1]
    return Location(
        start,
        end,
        [{"time": t, "text": text[:120]} for _, t, text in markers[i : i + 2]],
    )


def infer_first_part(samples, problem):
    """Infer an unnumbered first subquestion only at two corroborated scene cuts.

    Speech in different probes is not contiguous. Never join the end of one
    sample to the beginning of another to manufacture a transition.
    """
    if problem < 2:
        return None
    starts, ends = [], []
    for cut, rows in samples:
        for row in rows:
            if abs(row.start - cut) > 12 or not re.search(
                r"^(?:好|然后|那|么|接着|接下来|我们|看|[啊，,。\s])*下一个(?:就是|是|为|问题|任务|小问)",
                row.text,
            ):
                continue
            before = "".join(
                r.text for r in rows if row.start - 12 <= r.start < row.start
            )
            after = "".join(
                r.text for r in rows if row.start <= r.start < row.start + 12
            )
            if re.search(
                r"回顾|复习|刚才|预告|前面讲|下一个步骤|下一个按钮", before + after
            ):
                continue
            prior = list(_PROBLEM.finditer(before))
            evidence = {
                "time": row.start,
                "preview_time": cut,
                "text": (before[-55:] + after[:65]),
            }
            if (
                len(prior) == 1
                and _number(prior[0]) == problem - 1
                and re.search(r"完成|结束|做完", before[prior[0].end() :])
                and re.search(r"首先|第一[个小]*问|第一[个小]*题", after)
            ):
                starts.append(evidence)
            elif (
                not prior
                and re.search(
                    r"完成|结束|做完|可以看到.{0,8}已经|已经.{1,10}了", before
                )
                and len(after) >= 8
            ):
                ends.append(evidence)
    if len(starts) != 1:
        return None
    first = starts[0]
    for last in ends:
        if first["time"] < last["time"]:
            for _, rows in samples:
                for r in rows:
                    if first["time"] < r.start < last["time"] and (
                        any(_number(m) != problem for m in _PROBLEM.finditer(r.text))
                        or any(_number(m) != 1 for m in _PART.finditer(r.text))
                    ):
                        return None
            return Location(first["time"], last["time"], [first, last])
    return None
