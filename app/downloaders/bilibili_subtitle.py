"""
直接调用 B 站 player API 拿字幕，绕过 yt-dlp。

流程：
1. 从 URL 提 BV id（已有 utils.url_parser.extract_video_id）
2. 从 URL 提 p 参数（分 P 序号，已有 utils.url_parser.extract_bilibili_p_number）
3. GET /x/web-interface/view?bvid=BVxxx&p=N → 拿第 N 集的 cid
4. GET /x/player/wbi/v2?bvid=...&cid=... → 返回 data.subtitle.subtitles[]
   每条带 subtitle_url（B 站后端已经签好 auth_key 的完整地址）
5. 按优先级（人工 zh-CN > AI zh-CN > 任意 zh > 任意非空）选一条
6. fetch subtitle_url → JSON {body:[{from,to,content,...}]}
7. 解析为 TranscriptResult

AI 字幕需要登录态 cookie（SESSDATA）；通过 CookieConfigManager 注入。
"""

import threading
from typing import List, Optional

from app.downloaders.common import public_get_retry
from app.exceptions.task import TaskCancelledError, check_cancel
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.cookie_manager import CookieConfigManager
from app.utils.logger import get_logger
from app.utils.url_parser import (
    extract_bilibili_p_number,
    extract_video_id,
    resolve_bilibili_short_url,
)
from app.utils.url_safety import sanitize_error_text

logger = get_logger(__name__)

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class BilibiliSubtitleFetcher:
    """通过 B 站官方 API 直拉字幕。"""

    def __init__(self):
        self._cookie = CookieConfigManager().get("bilibili") or ""

    def _headers(self) -> dict:
        h = {
            "User-Agent": UA,
            "Referer": "https://www.bilibili.com",
        }
        if self._cookie:
            h["Cookie"] = self._cookie
        return h

    def _get_cid(
        self,
        bvid: str,
        p: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[int]:
        url = "https://api.bilibili.com/x/web-interface/view"
        params = {"bvid": bvid}
        if p is not None and p >= 1:
            params["p"] = p
        try:
            check_cancel(cancel_event)
            if cancel_event is None:
                resp = public_get_retry(url, params=params, headers=self._headers(), timeout=10)
            else:
                resp = public_get_retry(
                    url,
                    params=params,
                    headers=self._headers(),
                    timeout=10,
                    cancel_event=cancel_event,
                )
            check_cancel(cancel_event)
            data = resp.json()
        except TaskCancelledError:
            raise
        except Exception as e:
            logger.warning(f"获取 cid 失败: {sanitize_error_text(e)}")
            return None
        if data.get("code") != 0:
            logger.warning(
                f"view API 返回错误: code={data.get('code')}, msg={sanitize_error_text(data.get('message'))}"
            )
            return None
        # 分 P 视频：data.pages[N-1] 对应第 N 集
        pages = data.get("data", {}).get("pages", [])
        if pages:
            if p is not None and 1 <= p <= len(pages):
                cid = pages[p - 1].get("cid")
                logger.info(f"分 P 视频: bvid={bvid} p={p} 共 {len(pages)} 集, 取第 {p} 集 cid={cid}")
                return int(cid) if cid else None
            if p is not None:
                # 显式 p 越界：返回 None 让上层走转写，绝不静默取第 1 集
                # （调用方会以为拿到了第 p 集的字幕/评论，实际是第 1 集内容，#121 B4）
                logger.warning(f"p 越界: bvid={bvid} p={p} 但共 {len(pages)} 集，返回 None")
                return None
            # 没给 p：默认取第 1 集
            cid = pages[0].get("cid")
            logger.info(f"非分 P 或 p 无效: bvid={bvid} 取第 1 集 cid={cid}")
            return int(cid) if cid else None
        # 单集视频
        if p is not None and p != 1:
            return None
        cid = data.get("data", {}).get("cid")
        return int(cid) if cid else None

    def _list_subtitles(
        self,
        bvid: str,
        cid: int,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[dict]:
        url = "https://api.bilibili.com/x/player/wbi/v2"
        try:
            check_cancel(cancel_event)
            kwargs = {"params": {"bvid": bvid, "cid": cid}, "headers": self._headers(), "timeout": 10}
            if cancel_event is not None:
                kwargs["cancel_event"] = cancel_event
            resp = public_get_retry(url, **kwargs)
            check_cancel(cancel_event)
            data = resp.json()
        except TaskCancelledError:
            raise
        except Exception as e:
            logger.warning(f"获取字幕列表失败: {sanitize_error_text(e)}")
            return []
        if data.get("code") != 0:
            logger.warning(
                f"player API 返回错误: code={data.get('code')}, msg={sanitize_error_text(data.get('message'))}"
            )
            return []
        subtitles = data.get("data", {}).get("subtitle", {}).get("subtitles", [])
        return subtitles or []

    def _pick(self, subtitles: List[dict]) -> Optional[dict]:
        """优先级：人工中文 > AI 中文 > 任意中文 > 任意非空。"""
        if not subtitles:
            return None

        def is_zh(s: dict) -> bool:
            lan = (s.get("lan") or "").lower()
            return lan.startswith("zh") or lan == "ai-zh"

        # 人工中文（type 0=AI, 1=人工 ；ai_type=0 视为人工）
        for s in subtitles:
            if is_zh(s) and not s.get("ai_type"):
                return s
        # AI 中文
        for s in subtitles:
            if is_zh(s):
                return s
        # 任意非空
        return subtitles[0]

    @staticmethod
    def _normalize_url(url: str) -> str:
        if url.startswith("//"):
            return "https:" + url
        return url

    def _fetch_body(
        self,
        subtitle_url: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[List[dict]]:
        try:
            check_cancel(cancel_event)
            kwargs = {
                "headers": self._headers(),
                "timeout": 15,
            }
            if cancel_event is not None:
                kwargs["cancel_event"] = cancel_event
            resp = public_get_retry(
                BilibiliSubtitleFetcher._normalize_url(subtitle_url),
                **kwargs,
            )
            check_cancel(cancel_event)
            data = resp.json()
            return data.get("body") or []
        except TaskCancelledError:
            raise
        except Exception as e:
            logger.warning(f"下载字幕 JSON 失败: {sanitize_error_text(e)}")
            return None

    def fetch_subtitles(
        self,
        video_url: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[TranscriptResult]:
        check_cancel(cancel_event)
        # 统一 resolve 短链，避免 extract_video_id 和 extract_bilibili_p_number 各 resolve 一次
        if "b23.tv" in video_url:
            check_cancel(cancel_event)
            video_url = resolve_bilibili_short_url(video_url) or video_url

        bvid = extract_video_id(video_url, "bilibili")
        if not bvid:
            logger.info("无法从 URL 提取 BV id")
            return None

        # 提取分 P 序号
        p = extract_bilibili_p_number(video_url)

        cid = self._get_cid(bvid, p, cancel_event=cancel_event)
        if not cid:
            logger.info(f"{bvid} (p={p}) 没有取到 cid")
            return None

        subtitles = self._list_subtitles(bvid, cid, cancel_event=cancel_event)
        if not subtitles:
            if not self._cookie:
                # B 站 AI 字幕需要登录态（SESSDATA cookie）；没配 cookie 时 API 返回空列表
                logger.info(
                    f"{bvid} (cid={cid}) 无字幕轨：未配置 B 站 SESSDATA cookie，"
                    "AI 字幕拿不到。配置请走 CLI：`! videonote login bilibili`（扫码）"
                    "或 `videonote setup` 向导；MCP 工具不收 cookie（安全红线）"
                )
            else:
                logger.info(f"{bvid} (cid={cid}) 没有可用字幕轨")
            return None

        track = self._pick(subtitles)
        if not track or not track.get("subtitle_url"):
            logger.info(f"{bvid} 字幕轨存在但没有 subtitle_url（可能未登录、需要 SESSDATA cookie）")
            return None

        lan = track.get("lan") or "zh"
        body = self._fetch_body(track["subtitle_url"], cancel_event=cancel_event)
        if not body:
            return None

        segments: List[TranscriptSegment] = []
        for item in body:
            check_cancel(cancel_event)
            text = (item.get("content") or "").strip()
            if not text:
                continue
            segments.append(TranscriptSegment(
                start=float(item.get("from", 0)),
                end=float(item.get("to", 0)),
                text=text,
            ))

        if not segments:
            return None

        full_text = " ".join(s.text for s in segments)
        logger.info(f"B站直拉字幕成功: {bvid} p={p} lan={lan} 共 {len(segments)} 段")
        return TranscriptResult(
            language=lan,
            full_text=full_text,
            segments=segments,
            raw={
                "source": "bilibili_player_api",
                "bvid": bvid,
                "cid": cid,
                "p": p,
                "lan": lan,
                "ai_type": track.get("ai_type"),
            },
        )
