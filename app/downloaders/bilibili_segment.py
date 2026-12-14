"""Resolve a Bilibili segment to one consistent BV and part before fetching it."""

import re
from urllib.parse import parse_qs, urlsplit

from app.downloaders.bilibili_subtitle import BilibiliSubtitleFetcher
from app.exceptions.task import check_cancel
from app.utils.url_parser import resolve_bilibili_short_url
from app.utils.url_safety import host_matches


class PartMismatch(ValueError):
    """A different page must never trigger a full-download offer."""


def _part(url):
    parsed = urlsplit(url)
    values = parse_qs(parsed.query, keep_blank_values=True).get("p", [])
    path_part = re.search(r"/p(\d+)/?$", parsed.path)
    if path_part:
        values.append(path_part[1])
    if any(not re.fullmatch(r"[0-9]{1,6}", v) or int(v) < 1 for v in values):
        raise ValueError("B 站分 P 参数无效，请使用 ?p=1 这样的正整数")
    if len(set(map(int, values))) > 1:
        raise ValueError("B 站链接含有冲突的分 P 序号")
    return int(values[0]) if values else None


def resolve_page(url, cancel_event):
    check_cancel(cancel_event)
    part = _part(url)
    if host_matches(url, "b23.tv"):
        url = resolve_bilibili_short_url(url) or ""
        resolved_part = _part(url)
        if part and resolved_part and part != resolved_part:
            raise ValueError("B 站短链与跳转后的分 P 序号不一致，请提供完整链接")
        part = part or resolved_part
        if not host_matches(url, "bilibili.com"):
            raise ValueError("无法确认短链对应的视频，请提供 B 站视频页链接")
    match = re.fullmatch(r"/video/(BV[a-zA-Z0-9]+)(?:/p\d+)?/?", urlsplit(url).path)
    if not match or not host_matches(url, "bilibili.com"):
        return url, None  # Other Bilibili URL types use their existing extractor.
    bvid = match[1]
    page = {"bvid": bvid, "p": part or 1}
    url = f"https://www.bilibili.com/video/{bvid}"
    if part:
        cid = BilibiliSubtitleFetcher()._get_cid(bvid, part, cancel_event=cancel_event)
        if not cid:
            raise ValueError(
                f"无法确认第 {part} P，请核对分 P 序号或稍后重试，未读取媒体"
            )
        page["cid"] = cid
        url += f"?p={part}"
    return url, page


def check_media_id(url, info):
    match = re.fullmatch(
        r"https://www\.bilibili\.com/video/(BV[a-zA-Z0-9]+)(?:\?p=(\d+))?", url
    )
    if not match:
        return
    bvid, part = match[1], int(match[2] or 1)
    expected = {f"{bvid}_p{part}"}
    if part == 1:
        expected.add(bvid)
    if info.get("id") not in expected:
        raise PartMismatch(f"B 站媒体与目标第 {part} P 不匹配，已停止读取")


def add_time_links(result, page):
    """Return clean links without share tracking fields or CDN credentials."""
    if not page:
        return
    result["bilibili"] = page
    base = f"https://www.bilibili.com/video/{page['bvid']}?p={page['p']}&t="
    if result.get("start") is not None:
        result["play_url"] = base + str(int(result["start"]))
    for group in (result["evidence"], result.get("locator", {}).get("candidates", [])):
        for entry in group:
            entry["play_url"] = base + str(int(entry["time"]))
