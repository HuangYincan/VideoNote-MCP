"""Use progress-bar sprites to nominate cuts, never as proof of an ordinal."""

import json
import math
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageStat

from app.downloaders.bilibili_subtitle import UA, BilibiliSubtitleFetcher
from app.exceptions.task import check_cancel
from app.utils.url_parser import (
    extract_bilibili_p_number,
    extract_video_id,
    resolve_bilibili_short_url,
)
from app.utils.url_safety import host_matches, public_get

SHEET_LIMIT = 6
SHEET_BYTES = 2 * 1024**2


def _get(url, params, limit, stats):
    # Never forward account cookies to a sprite CDN.
    with public_get(
        url,
        params=params,
        headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA},
        stream=True,
        timeout=(5, 10),
        allow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise ValueError(f"预览图不可用 HTTP {response.status_code}")
        data = response.raw.read(limit + 1, decode_content=True)
        stats["preview_bytes"] += len(data)
        if len(data) > limit:
            raise ValueError("预览数据超出限制")
        return data


def _tiles(data, cols, rows):
    if not 1 <= cols * rows <= 256 or min(cols, rows) < 1:
        raise ValueError("预览图布局无效")
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as sheet:
        if sheet.width * sheet.height > 24_000_000:
            raise ValueError("预览图过大")
        w, h = sheet.width // cols, sheet.height // rows
        if not w or not h:
            raise ValueError("预览图尺寸无效")
        for i in range(cols * rows):
            x, y = i % cols * w, i // cols * h
            yield sheet.crop((x, y, x + w, y + h))


def spread(items, count):
    """Sample chronological positions with both endpoints, avoiding a prefix bias."""
    if count <= 1:
        return items[:count]
    if len(items) <= count:
        return items
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


def _pages(times, images, per_sheet, lower, upper):
    if not 1 <= per_sheet <= 256 or not isinstance(times, list):
        raise ValueError("预览索引无效")
    if any(
        not isinstance(t, (float, int)) or not math.isfinite(t) or t < 0 for t in times
    ):
        raise ValueError("预览时间无效")
    if any(b < a for a, b in zip(times, times[1:])):
        raise ValueError("预览时间顺序无效")
    pages = [
        k
        for k in range(min(len(images), math.ceil(len(times) / per_sheet)))
        if times[k * per_sheet] < upper
        and times[min((k + 1) * per_sheet, len(times)) - 1] >= lower
    ]
    # Keep the first consecutive pair for early steps and transitions at sheet seams.
    return pages[:1] + spread(pages[1:], SHEET_LIMIT - 1)


def _peaks(changes, limit):
    selected = []
    for score, at in sorted(changes, reverse=True):
        if all(abs(at - other) >= 40 for other in selected):
            selected.append(at)
            if len(selected) >= limit:
                break
    return sorted(selected)


def bilibili_cuts(url, stats, cancel_event, progress, thumbnails=None):
    """Nominate distinct scene changes across the requested part and time range."""
    check_cancel(cancel_event)
    if host_matches(url, "b23.tv"):
        url = resolve_bilibili_short_url(url) or url
    bvid = extract_video_id(url, "bilibili")
    if not bvid:
        return
    cid = stats.get("cid") or BilibiliSubtitleFetcher()._get_cid(
        bvid, extract_bilibili_p_number(url), cancel_event=cancel_event
    )
    if not cid:
        return
    stats["cid"] = cid
    payload = _get(
        "https://api.bilibili.com/x/player/videoshot",
        {"bvid": bvid, "cid": cid, "index": 1},
        512 * 1024,
        stats,
    )
    data = json.loads(payload).get("data") or {}
    cols, rows = int(data["img_x_len"]), int(data["img_y_len"])
    times, sheets = data["index"], data["image"]
    lower, upper = stats.get("search_range", (0, math.inf))
    pages = _pages(times, sheets, cols * rows, lower, upper)
    previous, last_page = None, -1
    stats["preview_sheets"] = []
    slots = stats.get("preview_slots", 12)
    if slots < 1:
        return
    pages = spread(pages, slots)
    for n, k in enumerate(pages):
        check_cancel(cancel_event)
        src = sheets[k]
        progress(
            "PARSING",
            f"正在检查 B 站预览图 {n + 1}/{len(pages)}，原片约 {times[k * cols * rows]:g} 秒起",
        )
        if src.startswith("//"):
            src = "https:" + src
        if not src.startswith("https://") or not host_matches(
            src, "hdslb.com", "bilibili.com"
        ):
            continue
        if k != last_page + 1:
            previous = None  # Do not infer a cut between non-adjacent sheets.
        try:
            blob = _get(src, None, SHEET_BYTES, stats)
        except (OSError, ValueError):
            stats["preview_unavailable"] = True
            continue
        last_page = k
        stats["preview_sheets"].append(k + 1)
        changes, images = [], {}
        for i, frame in enumerate(_tiles(blob, cols, rows)):
            check_cancel(cancel_event)
            pos = k * cols * rows + i
            if pos >= len(times) or times[pos] >= upper:
                break
            tile = frame.resize((48, 27)).convert("RGB")
            if previous is not None and times[pos] >= lower and tile.getbbox():
                delta = ImageStat.Stat(ImageChops.difference(previous, tile))
                score = sum(delta.mean) / 3
                if score >= 12:
                    changes.append((score, float(times[pos])))
                    if thumbnails is not None:
                        frame.thumbnail((360, 203))
                        images[times[pos]] = frame.convert("RGB")
            previous = tile
        # Share the ASR budget between sheets. Unused slots carry forward.
        picks = _peaks(changes, math.ceil(slots / (len(pages) - n)))
        slots -= len(picks)
        for at in picks:
            if thumbnails is not None:
                thumbnails[at] = images[at]
            yield at
        if slots <= 0:
            return


def save_candidates(thumbnails, path):
    """Only retain a small timestamped sheet when the agent needs to disambiguate."""
    width, height = 360, 228
    cols = min(3, len(thumbnails))
    canvas = Image.new(
        "RGB", (width * cols, height * math.ceil(len(thumbnails) / cols)), "#15191e"
    )
    draw = ImageDraw.Draw(canvas)
    for index, (at, frame) in enumerate(sorted(thumbnails.items())):
        x, y = index % cols * width, index // cols * height
        canvas.paste(frame, (x + (width - frame.width) // 2, y))
        minutes, seconds = divmod(int(at), 60)
        hours, minutes = divmod(minutes, 60)
        draw.text(
            (x + 8, y + 205),
            f"{hours:02}:{minutes:02}:{seconds:02}  ({at:g}s)",
            fill="white",
            font_size=15,
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, format="JPEG", quality=88)
    return path.resolve().as_uri()
