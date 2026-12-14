import os
import re
from urllib.parse import urlsplit

from dotenv import load_dotenv

from app.downloaders.share_cache import ShareCache
from app.services.cookie_manager import CookieConfigManager
from app.utils.logger import get_logger
from app.utils.media_source import share_url
from app.utils.url_safety import host_matches, public_get, public_post, sanitize_url

KUAISHOU_API_BASE = 'https://www.kuaishou.com/graphql'
KUAISHOU_URL = "https://www.kuaishou.com/"
if not os.environ.get("VIDEONOTE_DATA_DIR"):
    load_dotenv()
headers = {
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Cache-Control': 'no-cache',
    'Connection': 'keep-alive',
    'Origin': 'https://www.kuaishou.com',
    'Pragma': 'no-cache',
    'Referer': 'https://www.kuaishou.com/',
    'Sec-Fetch-Dest': 'empty',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Site': 'same-origin',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
    'accept': '*/*',
    'content-type': 'application/json',
    'sec-ch-ua': '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
}

logger = get_logger(__name__)

_details = ShareCache()
_HOSTS = ("kuaishou.com", "gifshow.com")


def _photo_id(url):
    if not host_matches(url, *_HOSTS):
        return None
    match = re.fullmatch(r"/short-video/([a-zA-Z0-9_-]{1,80})/?", urlsplit(url).path)
    return match.group(1) if match else None


cfm = None  # 惰性单例（B13）：import 不构造 CookieConfigManager，避免落空 downloader.json


def _get_cfm():
    global cfm
    if cfm is None:
        cfm = CookieConfigManager()
    return cfm


class KuaiShou:
    def __init__(self):
        self.header = headers.copy()
        self.cookie = None

    @staticmethod
    def _extract_kuaishou_link(text):
        url = share_url(text)
        if re.fullmatch(r"https?://\S+", url, re.I) and host_matches(url, *_HOSTS):
            return url
        return None

    def get_photo_id(self, url):
        if not host_matches(url, *_HOSTS):
            return None
        direct = _photo_id(url)
        if direct:
            return direct
        # Resolve shares anonymously. Only the fixed HTTPS detail endpoint needs the session.
        with public_get(url, headers=headers.copy(), stream=True, timeout=(5, 10)) as response:
            return _photo_id(response.url)

    def get_temp_cookies(self):
        self.cookie = _get_cfm().get('kuaishou')
        if self.cookie:
            return self.cookie
        res = public_get(url=KUAISHOU_URL, headers=headers.copy(), allow_redirects=True, timeout=(5, 10))
        cookie_string = '; '.join([f"{k}={v}" for k, v in res.cookies.get_dict().items()])
        return cookie_string

    def get_video_details(self, url, photo_id):
        json_data = {
            'operationName': 'visionVideoDetail',
            "variables": {"photoId": photo_id, "page": "detail"},
            "query": "query visionVideoDetail($photoId: String, $type: String, $page: String, $webPageArea: String) {\n  visionVideoDetail(photoId: $photoId, type: $type, page: $page, webPageArea: $webPageArea) {\n    status\n    type\n    author {\n      id\n      name\n      following\n      headerUrl\n      __typename\n    }\n    photo {\n      id\n      duration\n      caption\n      likeCount\n      realLikeCount\n      coverUrl\n      photoUrl\n      liked\n      timestamp\n      expTag\n      llsid\n      viewCount\n      videoRatio\n      stereoType\n      croppedPhotoUrl\n      manifest {\n        mediaType\n        businessType\n        version\n        adaptationSet {\n          id\n          duration\n          representation {\n            id\n            defaultSelect\n            backupUrl\n            codecs\n            url\n            height\n            width\n            avgBitrate\n            maxBitrate\n            m3u8Slice\n            qualityType\n            qualityLabel\n            frameRate\n            featureP2sp\n            hidden\n            disableAdaptive\n            __typename\n          }\n          __typename\n        }\n        __typename\n      }\n      __typename\n    }\n    tags {\n      type\n      name\n      __typename\n    }\n    commentLimit {\n      canAddComment\n      __typename\n    }\n    llsid\n    danmakuSwitch\n    __typename\n  }\n}\n"
        }
        response = public_post(url=KUAISHOU_API_BASE, headers=self.header, json=json_data, timeout=(5, 10))
        # 旧实现 raise_for_status 写在 200 分支内永不触发——非 200 静默返回 None，
        # 外层只能报「详情解析失败」掩盖真实 HTTP 状态码（#124 B9）
        response.raise_for_status()
        return response.json()

    def run(self, url):
        real_url = KuaiShou._extract_kuaishou_link(url)
        if not real_url:
            raise RuntimeError("快手视频 URL 解析失败，请提供单条快手作品链接")

        cookies = self.get_temp_cookies()
        if not cookies:
            raise RuntimeError("快手视频 cookies 解析失败，请在「平台登录」中更新快手登录状态")

        photo_id = self.get_photo_id(real_url)
        if photo_id is None:
            raise RuntimeError("快手视频 ID 解析失败，请重新分享单条作品链接")
        key = _details.key(photo_id, self.cookie)
        cached = _details.get(key)
        if cached is not None:
            return cached
        self.header['Cookie'] = cookies.strip()
        video_details = self.get_video_details(real_url, photo_id)
        logger.debug("快手视频详情已获取")
        if not isinstance(video_details, dict):
            raise RuntimeError(f"快手视频详情解析失败 {sanitize_url(real_url)}")
        data = video_details.get('data')
        if not isinstance(data, dict):
            raise RuntimeError(f"快手视频详情响应无 data(接口可能变更): {sanitize_url(real_url)}")
        detail = data.get("visionVideoDetail")
        if not detail and "jsSdkUrl" in data:
            raise RuntimeError(
                "快手要求页面验证。请在浏览器确认作品可播放，并在「平台登录」中更新快手登录状态，或提供本地视频。"
            )
        photo = detail.get("photo") if isinstance(detail, dict) else None
        if not isinstance(photo, dict) or not photo.get("id"):
            raise RuntimeError("快手未返回作品详情，请确认链接有效且有权查看该作品")
        if str(photo["id"]) != photo_id:
            raise RuntimeError("快手返回的作品编号与链接不一致，请重新分享单条作品")
        if photo.get("photoUrl"):
            _details.put(key, data)
        return data


if __name__ == '__main__':
    ks = KuaiShou()
    ks.run(
        'https://v.kuaishou.com/2vBqX74 王宝强携手刘昊然、岳云鹏上演精彩名场面 全程高能 看一遍笑一遍 "唐探1900 "快成长计划 ...更多')
