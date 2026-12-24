import hashlib
import os
import re
import json
import shutil
import tempfile
import time
import uuid
import asyncio
import subprocess
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
import yt_dlp
import logging
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import audio as audio_utils
import config
import cookie_import
from engines import Segment
from text_utils import (
    BILI_RISK_HINT,
    BILI_SHORT_LINK_HINT,
    CAPTION_CONTEXT_MAX,
    CHARGE_NEED_LOGIN_HINT,
    CHARGE_VIDEO_HINT,
    LOGIN_PARSE_HINT,
    NO_MEDIA_HINT,
    TEMPORARY_PARSE_HINT,
    WECHAT_HINT,
    YOUTUBE_DISABLED_HINT,
    YOUTUBE_UNREACHABLE_HINT,
    bili_block_hint,
    bilibili_part_query,
    extract_share_url,
    is_charge_gated,
    is_douyin_url,
    is_weixin_url,
    is_xiaohongshu_url,
    merge_page_meta,
    normalize_xiaohongshu_url,
    strip_ansi as _clean,
    to_simplified as _to_simplified,
)

logger = logging.getLogger(__name__)

# Bilibili's wbi mixin. Official player API, not a page scrape.
_WBI_MIXIN = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
)
_GENERIC_PARTS = {"正片", "完整版", "全集", "视频"}


def _wbi_filename_key(url: str) -> str:
    name = (url or "").rsplit("/", 1)[-1]
    return name.split(".", 1)[0]


def _mixin_key(img_key: str, sub_key: str) -> str:
    raw = f"{img_key}{sub_key}"
    if len(raw) <= max(_WBI_MIXIN):
        return ""
    return "".join(raw[i] for i in _WBI_MIXIN)[:32]


def _sign_wbi(params: dict, img_key: str, sub_key: str) -> dict:
    mixin = _mixin_key(img_key, sub_key)
    if not mixin:
        return {}
    cleaned = {}
    for key, value in params.items():
        cleaned[key] = "".join(ch for ch in str(value) if ch not in "!'()*")
    cleaned["wts"] = str(int(time.time()))
    query = urlencode(sorted(cleaned.items()))
    cleaned["w_rid"] = hashlib.md5((query + mixin).encode("utf-8")).hexdigest()
    return cleaned


def _subtitle_tracks(obj: dict) -> list:
    if not isinstance(obj, dict):
        return []
    sub = obj.get("subtitle") or {}
    if not isinstance(sub, dict):
        return []
    raw = sub.get("subtitles") or sub.get("list") or []
    return [item for item in raw if isinstance(item, dict)]


def _track_is_ai(track: dict) -> bool:
    lan = str(track.get("lan") or "").lower()
    if lan.startswith("ai"):
        return True
    if "ai_subtitle" in str(track.get("subtitle_url") or ""):
        return True
    try:
        return int(track.get("ai_status") or 0) > 0
    except (TypeError, ValueError):
        return False


def _track_is_zh(track: dict) -> bool:
    lan = str(track.get("lan") or "").lower()
    doc = str(track.get("lan_doc") or "")
    return lan.startswith("zh") or lan.startswith("ai-zh") or "中文" in doc


def _open_subtitle_tracks(tracks: list) -> list:
    usable = []
    for track in tracks:
        if track.get("is_lock"):
            continue
        if not str(track.get("subtitle_url") or "").strip():
            continue
        usable.append(track)
    usable.sort(key=lambda track: (not _track_is_zh(track), _track_is_ai(track)))
    return usable


def _useful_part(part: str, title: str, show: str) -> str:
    part = (part or "").strip()
    if not part or part in (title, show) or part in _GENERIC_PARTS:
        return ""
    if re.fullmatch(r"(?:[Pp]|EP|ep|第)?\d{1,3}(?:集|话|期)?", part):
        return ""
    return part


def _use_certifi() -> None:
    """Make urllib trust certifi's CA bundle.

    The Windows embeddable Python often has no usable system certificate
    store, so the Bilibili API fails there while the same call works on the
    server. yt-dlp already ships its own bundle; urllib does not.
    """
    try:
        import certifi
        import ssl
    except Exception:
        return
    cafile = certifi.where()
    if not cafile:
        return
    os.environ.setdefault("SSL_CERT_FILE", cafile)
    os.environ.setdefault("REQUESTS_CA_BUNDLE", cafile)
    if getattr(ssl, "_mt_certifi", None) == cafile:
        return
    ssl._create_default_https_context = lambda: ssl.create_default_context(cafile=cafile)
    ssl._mt_certifi = cafile


class _BiliBlocked(Exception):
    """Bilibili answered HTTP 412. Internal only; callers map it to user copy."""


class VideoProcessor:
    """视频/音频处理器，使用 yt-dlp 下载和转换视频"""

    COOKIE_FILE = str(config.COOKIE_FILE)
    _UA = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
    _XHS_UA = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
        "Mobile/15E148 Safari/604.1"
    )

    # ffmpeg 路径（自动探测，兼容 Homebrew on Apple Silicon）
    @staticmethod
    def _find_ffmpeg() -> str:
        import shutil
        for candidate in [
            os.environ.get("MT_FFMPEG", ""),
            '/opt/homebrew/bin/ffmpeg',   # Apple Silicon Homebrew
            '/usr/local/bin/ffmpeg',       # Intel Homebrew
            shutil.which('ffmpeg') or '',
        ]:
            if candidate and __import__('os').path.isfile(candidate):
                return candidate
        return 'ffmpeg'  # 回退到 PATH 查找

    def __init__(self):
        ffmpeg_path = self._find_ffmpeg()
        logger.info(f"使用 ffmpeg: {ffmpeg_path}")
        opts: dict = {
            'format': 'bestaudio/best',
            'ffmpeg_location': ffmpeg_path,
            'outtmpl': '%(title)s.%(ext)s',
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'm4a',
                'preferredquality': '192'
            }],
            'postprocessor_args': ['-ac', '1', '-ar', '16000', '-movflags', '+faststart'],
            'prefer_ffmpeg': True,
            'quiet': True,
            'no_warnings': True,
            'noplaylist': True,
            'socket_timeout': 15,
            'retries': 1,
            'http_headers': {
                'User-Agent': self._UA,
            },
        }
        self.ydl_opts = opts
        self.runtime_cookiefile: Optional[str] = None
        self._cookie_temps: list[str] = []
        self._guest_buvid3 = ""
        self._guest_buvid4 = ""
        self._guest_buvid_ready = False
        self._prefer_guest_buvid = False
        self._bili_input_short = False
        # Last successful official-API resolution. Jobs run one at a time, so
        # a single slot is enough. cid and audio_url belong to one part; a
        # different `p` must not reuse them. A later yt-dlp 412 must not
        # throw the slot away.
        self._bili_hit: dict = {}
        _use_certifi()
        if config.PUBLIC_WEB:
            logger.info("公网版不落盘 Cookie，解析时使用当前会话的临时登录状态")
        elif Path(self.COOKIE_FILE).exists():
            logger.info(f"已加载 Cookie 文件: {self.COOKIE_FILE}")
        else:
            logger.info("未找到 cookies.txt，以匿名模式访问（B站等平台可能受限）")
        if config.YOUTUBE_PROXY:
            logger.info("已配置 YouTube 代理出口")

    def _headers_for(self, url: str) -> dict:
        headers = {"User-Agent": self._UA}
        u = (url or "").lower()
        if "bilibili.com" in u or "b23.tv" in u or "bili2233.cn" in u:
            headers["Referer"] = "https://www.bilibili.com/"
        elif "xiaohongshu.com" in u or "xhslink.com" in u or "xhslink.cn" in u:
            headers["User-Agent"] = self._XHS_UA
            headers["Referer"] = "https://www.xiaohongshu.com/"
            headers["Origin"] = "https://www.xiaohongshu.com"
        elif "youtube.com" in u or "youtu.be" in u:
            headers["Referer"] = "https://www.youtube.com/"
        elif "douyin.com" in u or "iesdouyin.com" in u:
            headers["Referer"] = "https://www.douyin.com/"
        elif "weixin.qq.com" in u or "channels.weixin.qq.com" in u:
            headers["Referer"] = "https://channels.weixin.qq.com/"
        return headers

    def _cookie_path(self) -> Optional[Path]:
        runtime = (self.runtime_cookiefile or "").strip()
        if runtime:
            path = Path(runtime)
            return path if path.is_file() else None
        if config.PUBLIC_WEB:
            return None
        path = Path(self.COOKIE_FILE)
        return path if path.is_file() else None

    def bilibili_login_report(self) -> dict:
        path = self._cookie_path()
        if path is None:
            return cookie_import.login_report("", "bilibili")
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return cookie_import.login_report("", "bilibili")
        return cookie_import.login_report(text, "bilibili")

    def discard_cookie_temps(self) -> None:
        while self._cookie_temps:
            tmp = self._cookie_temps.pop()
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _ytdlp_cookiefile(self) -> Optional[str]:
        """Cookie file yt-dlp will actually send. Expiry 0 is treated as already expired."""
        path = self._cookie_path()
        if path is None:
            return None
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return str(path)
        refreshed = cookie_import._refresh_session_expiry(text)
        if refreshed == text:
            return str(path)
        fd, tmp = tempfile.mkstemp(prefix="mt-ck-", suffix=".txt")
        try:
            os.write(fd, refreshed.encode("utf-8"))
        finally:
            os.close(fd)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        self._cookie_temps.append(tmp)
        return tmp

    def _ydl_opts(self, url: str, extra: dict) -> dict:
        opts = dict(extra)
        headers = self._headers_for(url)
        if self._is_bilibili(url):
            visitor = self._bilibili_visitor_header()
            if visitor:
                headers["Cookie"] = visitor
        opts["http_headers"] = headers
        cookie_file = self._ytdlp_cookiefile()
        if cookie_file:
            opts["cookiefile"] = cookie_file
        else:
            opts.pop("cookiefile", None)
        u = (url or "").lower()
        if "youtube.com" in u or "youtu.be" in u:
            opts["extractor_args"] = {
                "youtube": {"player_client": ["android", "ios", "web"]}
            }
            opts["retries"] = 0
            opts["extractor_retries"] = 0
            if config.YOUTUBE_PROXY:
                opts["proxy"] = config.YOUTUBE_PROXY
        return opts

    def _ensure_youtube_reachable(self, url: str) -> None:
        if not self._is_youtube(url):
            return
        if config.PUBLIC_WEB:
            raise Exception(YOUTUBE_DISABLED_HINT)
        # urllib cannot speak SOCKS; when a proxy is set, let yt-dlp try it.
        if config.YOUTUBE_PROXY:
            return
        req = urllib.request.Request(
            "https://www.youtube.com/",
            headers=self._headers_for("https://www.youtube.com/"),
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                resp.read(32)
        except Exception:
            raise Exception(YOUTUBE_UNREACHABLE_HINT)

    def _is_youtube(self, url: str) -> bool:
        u = (url or "").lower()
        return "youtube.com" in u or "youtu.be" in u

    def _is_bilibili(self, url: str) -> bool:
        u = (url or "").lower()
        return "bilibili.com" in u or "b23.tv" in u or "bili2233.cn" in u

    def _is_bili_short(self, url: str) -> bool:
        """b23.tv and bili2233.cn. The latter is the current 复制链接 host."""
        host = self._url_host(url)
        return (
            host == "b23.tv"
            or host.endswith(".b23.tv")
            or host == "bili2233.cn"
            or host.endswith(".bili2233.cn")
        )

    def _is_xiaohongshu(self, url: str) -> bool:
        return is_xiaohongshu_url(url)

    def _is_douyin(self, url: str) -> bool:
        return is_douyin_url(url)

    def _is_weixin(self, url: str) -> bool:
        return is_weixin_url(url)

    def _follow_redirect(self, url: str) -> str:
        req = urllib.request.Request(url, headers=self._headers_for(url))
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.geturl() or url
        except Exception as e:
            logger.info("短链跳转失败，沿用原地址: %s", _clean(str(e))[:200])
            return url

    def _one_hop_location(self, url: str) -> Optional[str]:
        """One redirect only. Following a short link all the way hits the video page and gets blocked."""

        class _StopRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        headers = self._headers_for(url)
        if self._is_bilibili(url):
            cookie = self._bilibili_api_cookie()
            if cookie:
                headers["Cookie"] = cookie
        opener = urllib.request.build_opener(_StopRedirect)
        req = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(req, timeout=12) as resp:
                resp.read(1)
            return None
        except _BiliBlocked:
            raise
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location") if e.headers else None
                return (loc or "").strip() or None
            if e.code == 412:
                raise _BiliBlocked()
            logger.info("短链跳转失败，沿用原地址: %s", _clean(str(e))[:200])
            return None
        except Exception as e:
            logger.info("短链跳转失败，沿用原地址: %s", _clean(str(e))[:200])
            return None

    def _expand_b23_hops(self, url: str) -> str:
        current = url
        for _ in range(3):
            if not self._is_bili_short(current):
                break
            loc = self._one_hop_location(current)
            if not loc:
                break
            nxt = urljoin(current, loc)
            if nxt == current:
                break
            current = nxt
        return current

    def _expand_b23(self, url: str) -> str:
        return self._with_bili_412_retry(lambda: self._expand_b23_hops(url))

    def _expand_other_short(self, url: str) -> str:
        def once() -> str:
            current = url
            for _ in range(3):
                if self._bvid(current) or self._avid(current):
                    break
                low = (current or "").lower()
                if "bilibili.com" not in low and not self._is_bili_short(current):
                    break
                loc = self._one_hop_location(current)
                if not loc:
                    break
                nxt = urljoin(current, loc)
                if nxt == current:
                    break
                current = nxt
            return current

        return self._with_bili_412_retry(once)

    def _with_bili_412_retry(self, fn: Callable[[], str]) -> str:
        try:
            return fn()
        except _BiliBlocked:
            logger.info("B站短链被拒绝，刷新访客标识后重试一次")
            self._refresh_bilibili_visitor()
            time.sleep(1.2)
            try:
                return fn()
            except _BiliBlocked:
                self._raise_bili_block("")

    def _is_full_bilibili_video_url(self, url: str) -> bool:
        """True only for https://www.bilibili.com/video/BV… or av…."""
        raw = extract_share_url(url) or (url or "").strip()
        if not raw:
            return False
        if not re.match(r"^https?://", raw, re.I):
            raw = "https://" + raw.lstrip("/")
        try:
            parsed = urlparse(raw)
        except Exception:
            return False
        host = (parsed.hostname or "").lower()
        if host != "www.bilibili.com":
            return False
        path = parsed.path or ""
        return re.search(r"^/video/(?:BV[0-9A-Za-z]+|av\d+)/?$", path, re.I) is not None

    def _avid(self, url: str) -> Optional[str]:
        m = re.search(r"/video/av(\d+)", str(url or ""), re.I)
        return m.group(1) if m else None

    def _bilibili_page_query(self, url: str) -> str:
        return bilibili_part_query(url)

    def _url_host(self, url: str) -> str:
        try:
            return (urlparse(str(url or "")).hostname or "").lower()
        except Exception:
            return ""

    def _canonical_bilibili_video_url(self, url: str) -> str:
        if self._is_bili_short(url):
            return ""
        page = self._bilibili_page_query(url)
        bvid = self._bvid(url)
        if bvid:
            base = f"https://www.bilibili.com/video/{bvid}"
        else:
            avid = self._avid(url)
            if not avid:
                return ""
            base = f"https://www.bilibili.com/video/av{avid}"
        if page:
            return f"{base}?p={page}"
        return base

    def _bili_block_message(self) -> str:
        if self._bili_input_short:
            return BILI_SHORT_LINK_HINT
        return BILI_RISK_HINT

    def _raise_bili_block(self, text: str) -> None:
        raw = _clean(text or "")
        if BILI_SHORT_LINK_HINT in raw:
            raise Exception(BILI_SHORT_LINK_HINT)
        if BILI_RISK_HINT in raw:
            raise Exception(BILI_RISK_HINT)
        raise Exception(self._bili_block_message())

    def _is_bili_block_text(self, text: str) -> bool:
        return bool(bili_block_hint(text))

    def _prepare_bilibili_url(self, raw: str) -> str:
        self._bili_input_short = not self._is_full_bilibili_video_url(raw)
        current = raw
        if self._is_bili_short(current):
            current = self._expand_b23(current)
        elif self._bili_input_short and not (self._bvid(current) or self._avid(current)):
            current = self._expand_other_short(current)
        canon = self._canonical_bilibili_video_url(current)
        if not canon and not self._is_bili_short(current):
            canon = self._canonical_bilibili_video_url(raw)
        if not canon and (self._bvid(raw) or self._avid(raw)) and self._is_bili_short(raw):
            # Slug already carries the id; still expanded above. Use it if the hop had no Location.
            page = self._bilibili_page_query(raw)
            bvid = self._bvid(raw)
            if bvid:
                base = f"https://www.bilibili.com/video/{bvid}"
                return f"{base}?p={page}" if page else base
        if canon:
            return canon
        if self._bili_input_short:
            raise Exception(TEMPORARY_PARSE_HINT)
        return current or raw

    def prepare_url(self, url: str) -> str:
        raw = extract_share_url(url)
        if self._is_xiaohongshu(raw):
            prepared = normalize_xiaohongshu_url(raw)
            host = (prepared or "").lower()
            if "xhslink.com" in host or "xhslink.cn" in host:
                prepared = normalize_xiaohongshu_url(self._follow_redirect(prepared))
            return prepared
        if self._is_douyin(raw) and "v.douyin.com" in (raw or "").lower():
            return self._follow_redirect(raw)
        if self._is_weixin(raw) and "weixin.qq.com/sph/" in (raw or "").lower():
            return self._follow_redirect(raw)
        if self._is_bilibili(raw):
            return self._prepare_bilibili_url(raw)
        return raw

    def _cookie_header_for(self, domain_part: str) -> str:
        path = self._cookie_path()
        if path is None:
            return ""
        try:
            pairs = []
            for line in path.read_text(errors="replace").splitlines():
                raw = line.strip()
                if not raw:
                    continue
                if raw.startswith("#HttpOnly_"):
                    raw = raw[len("#HttpOnly_"):]
                elif raw.startswith("#"):
                    continue
                parts = raw.split("\t")
                if len(parts) < 7:
                    continue
                domain, _flag, _path, _secure, _exp, name, value = parts[:7]
                if domain_part in (domain or "").lower():
                    pairs.append(f"{name}={value}")
            return "; ".join(pairs)
        except Exception:
            return ""

    def _xiaohongshu_note_id(self, url: str) -> Optional[str]:
        m = re.search(r"/(?:explore|discovery/item)/([0-9a-f]+)", url or "", re.I)
        return m.group(1) if m else None

    def _xiaohongshu_initial_state(self, html: str) -> dict:
        m = re.search(r"window\.__INITIAL_STATE__\s*=", html or "")
        if not m:
            return {}
        raw = html[m.end():]
        end = raw.find("</script>")
        blob = (raw[:end] if end != -1 else raw[:400000]).strip().rstrip(";")
        if not blob:
            return {}
        try:
            from yt_dlp.utils import js_to_json
            parsed = json.loads(js_to_json(blob))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _xiaohongshu_note_from_state(self, state: dict, note_id: Optional[str]) -> dict:
        if not isinstance(state, dict):
            return {}
        from yt_dlp.utils.traversal import traverse_obj
        if note_id:
            note = traverse_obj(state, ("note", "noteDetailMap", note_id, "note"))
            if isinstance(note, dict) and note:
                return note
        note = traverse_obj(state, ("noteData", "data", "noteData"))
        if isinstance(note, dict) and note:
            return note
        return {}

    def _xiaohongshu_is_login_page(self, html: str, final_url: str) -> bool:
        """True only when the page itself is a login wall.

        A missing note, a 404, or error 300031 (当前笔记暂时无法浏览) is a
        parse miss, not a request for cookies.
        """
        final = (final_url or "").lower()
        body = html or ""
        if "300031" in final or "300031" in body:
            return False
        if "当前笔记暂时无法浏览" in body or "你访问的页面不见了" in body:
            return False
        if "/login" in final:
            return True
        return False

    def _xiaohongshu_fetch_note(self, url: str) -> dict:
        prepared = self.prepare_url(url)
        note_id = self._xiaohongshu_note_id(prepared)
        headers = self._headers_for(prepared)
        cookie = self._cookie_header_for("xiaohongshu")
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(prepared, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                final = resp.geturl() or prepared
                html = resp.read().decode("utf-8", "replace")
        except Exception as e:
            logger.info("小红书笔记页读取失败: %s", _clean(str(e))[:200])
            failed_url = getattr(e, "url", "") or ""
            if self._xiaohongshu_is_login_page("", failed_url):
                raise Exception(LOGIN_PARSE_HINT)
            raise Exception(TEMPORARY_PARSE_HINT)
        state = self._xiaohongshu_initial_state(html)
        note = self._xiaohongshu_note_from_state(state, note_id)
        if note:
            return note
        if self._xiaohongshu_is_login_page(html, final):
            raise Exception(LOGIN_PARSE_HINT)
        logger.info("小红书笔记未解析: 页面没有笔记内容")
        raise Exception(TEMPORARY_PARSE_HINT)

    def _xiaohongshu_media(self, note: dict) -> dict:
        from yt_dlp.utils.traversal import traverse_obj
        title = (note.get("title") or "").strip()
        desc = (note.get("desc") or note.get("description") or "").strip()
        if not title and desc:
            title = desc.split("\n", 1)[0].strip()[:80]
        ntype = str(note.get("type") or "").lower()
        user = note.get("user") or note.get("userInfo") or {}
        show = ""
        if isinstance(user, dict):
            show = (user.get("nickname") or user.get("nickName") or user.get("name") or "").strip()
        tags = []
        for item in note.get("tagList") or note.get("hashTag") or []:
            if isinstance(item, dict):
                name = item.get("name") or item.get("tag") or item.get("title")
                if name:
                    tags.append(str(name))
            elif item:
                tags.append(str(item))
        urls: list = []
        seen = set()

        def _keep(raw: str):
            u = (raw or "").strip()
            if not u:
                return
            if u.startswith("//"):
                u = "https:" + u
            elif u.startswith("http://"):
                u = "https://" + u[7:]
            if u not in seen:
                seen.add(u)
                urls.append(u)

        stream = traverse_obj(note, ("video", "media", "stream")) or {}
        if isinstance(stream, dict):
            for codec in ("h264", "h265", "av1", "h266"):
                for item in stream.get(codec) or []:
                    if not isinstance(item, dict):
                        continue
                    _keep(item.get("masterUrl") or item.get("url") or "")
                    for backup in item.get("backupUrls") or []:
                        _keep(backup)
        origin = traverse_obj(note, ("video", "consumer", "originVideoKey", {str}))
        if origin:
            _keep(f"https://sns-video-bd.xhscdn.com/{origin.lstrip('/')}")
        duration = None
        media_v2 = note.get("video") if isinstance(note.get("video"), dict) else {}
        inner = media_v2.get("mediaV2")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except Exception:
                inner = {}
        if not isinstance(inner, dict):
            inner = {}
        v2 = inner.get("video") if isinstance(inner.get("video"), dict) else {}
        if v2.get("duration"):
            try:
                duration = float(v2["duration"])
            except (TypeError, ValueError):
                duration = None
        if duration is None:
            for codec in ("h264", "h265"):
                items = (stream or {}).get(codec) or []
                if items and isinstance(items[0], dict) and items[0].get("duration"):
                    try:
                        raw_d = float(items[0]["duration"])
                        duration = raw_d / 1000.0 if raw_d > 1000 else raw_d
                    except (TypeError, ValueError):
                        duration = None
                    break
        images = note.get("imageList") or note.get("image_list") or []
        is_image = (not urls) and (ntype in ("normal", "image") or bool(images))
        return {
            "title": title,
            "description": desc,
            "show": show,
            "tags": tags[:16],
            "urls": urls,
            "duration": duration,
            "is_image": is_image,
            "type": ntype,
        }

    def _xiaohongshu_page_meta(self, media: dict) -> dict:
        return {
            "show": media.get("show") or "",
            "description": media.get("description") or "",
            "tags": media.get("tags") or [],
        }

    async def _download_xiaohongshu(
        self,
        url: str,
        output_dir: Path,
        unique_id: str,
        prefetched_title: Optional[str] = None,
    ) -> tuple:
        note = await asyncio.to_thread(self._xiaohongshu_fetch_note, url)
        media = self._xiaohongshu_media(note)
        title = prefetched_title or media.get("title") or "xiaohongshu"
        if media.get("is_image") and not media.get("urls"):
            raise Exception(NO_MEDIA_HINT)
        if not media.get("urls"):
            raise Exception(TEMPORARY_PARSE_HINT)
        dest = output_dir / f"audio_{unique_id}.m4a"
        last_err = None
        for video_url in media["urls"][:4]:
            try:
                logger.info("小红书直链下载音频: %s", title)
                converted = await asyncio.to_thread(
                    audio_utils.download_audio_url_to_m4a,
                    video_url,
                    dest,
                    self._XHS_UA,
                    "https://www.xiaohongshu.com/",
                )
                return converted, title
            except Exception as e:
                last_err = e
                logger.info("小红书直链失败，试下一条: %s", _clean(str(e))[:160])
        raise Exception(_clean(str(last_err) if last_err else TEMPORARY_PARSE_HINT))

    def _bvid(self, url: str, info: Optional[dict] = None) -> Optional[str]:
        for raw in (url, (info or {}).get("webpage_url"), (info or {}).get("id")):
            m = re.search(r"(BV[0-9A-Za-z]+)", str(raw or ""))
            if m:
                return m.group(1)
        return None

    def _cookie_pairs(self, cookie: str) -> list:
        pairs = []
        for part in (cookie or "").split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if name and value:
                pairs.append((name, value))
        return pairs

    def _has_cookie_name(self, cookie: str, name: str) -> bool:
        want = (name or "").lower()
        return any(n.lower() == want for n, _ in self._cookie_pairs(cookie))

    def _strip_buvid(self, cookie: str) -> str:
        kept = [
            (n, v) for n, v in self._cookie_pairs(cookie)
            if n.lower() not in ("buvid3", "buvid4")
        ]
        return "; ".join(f"{n}={v}" for n, v in kept)

    def _ensure_guest_buvid(self) -> tuple:
        """One visitor id for this processor. A later call reuses it."""
        if self._guest_buvid_ready:
            return self._guest_buvid3, self._guest_buvid4
        b3 = ""
        b4 = ""
        try:
            req = urllib.request.Request(
                "https://api.bilibili.com/x/frontend/finger/spi",
                headers=self._headers_for("https://www.bilibili.com/"),
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            data = (payload or {}).get("data") or {}
            b3 = str(data.get("b_3") or "").strip()
            b4 = str(data.get("b_4") or "").strip()
        except Exception as e:
            logger.info("B站访客标识获取失败: %s", _clean(str(e))[:120])
        self._guest_buvid3 = b3
        self._guest_buvid4 = b4
        self._guest_buvid_ready = True
        return b3, b4

    def _refresh_bilibili_visitor(self) -> None:
        """Drop the cached visitor id so the next request mints one new pair."""
        self._guest_buvid3 = ""
        self._guest_buvid4 = ""
        self._guest_buvid_ready = False
        self._prefer_guest_buvid = True

    def _bilibili_api_cookie(self) -> str:
        cookie = self._bilibili_cookie_header()
        if self._prefer_guest_buvid:
            cookie = self._strip_buvid(cookie)
        elif self._has_cookie_name(cookie, "buvid3"):
            return cookie
        b3, b4 = self._ensure_guest_buvid()
        extra = []
        if b3 and not self._has_cookie_name(cookie, "buvid3"):
            extra.append(f"buvid3={b3}")
        if b4 and not self._has_cookie_name(cookie, "buvid4"):
            extra.append(f"buvid4={b4}")
        if not extra:
            return cookie
        if cookie:
            return cookie + "; " + "; ".join(extra)
        return "; ".join(extra)

    def _bilibili_visitor_header(self) -> str:
        """buvid only. Login cookies stay in the cookie file and are not rewritten."""
        login = self._bilibili_cookie_header()
        if self._has_cookie_name(login, "buvid3") and not self._prefer_guest_buvid:
            return ""
        b3, b4 = self._ensure_guest_buvid()
        parts = []
        if b3:
            parts.append(f"buvid3={b3}")
        if b4:
            parts.append(f"buvid4={b4}")
        return "; ".join(parts)

    def _remember_bili(
        self,
        bvid: str,
        view: Optional[dict] = None,
        audio_url: Optional[str] = None,
        cid: Optional[int] = None,
    ) -> None:
        hit = self._bili_hit if self._bili_hit.get("bvid") == bvid else {"bvid": bvid}
        if view:
            hit["view"] = view
        new_cid = None
        if cid is not None:
            try:
                new_cid = int(cid)
            except (TypeError, ValueError):
                new_cid = None
        # Audio URLs are per cid. Switching parts must not keep the previous file.
        if new_cid is not None and hit.get("cid") != new_cid:
            hit.pop("audio_url", None)
            hit["cid"] = new_cid
        elif new_cid is not None:
            hit["cid"] = new_cid
        if audio_url:
            hit["audio_url"] = audio_url
        self._bili_hit = hit

    def _recall_bili(self, bvid: str) -> dict:
        hit = self._bili_hit or {}
        if hit.get("bvid") != bvid:
            return {}
        return hit

    def _bilibili_json(self, api_url: str) -> dict:
        last_err: Optional[Exception] = None
        for attempt in range(2):
            headers = self._headers_for("https://www.bilibili.com/")
            cookie = self._bilibili_api_cookie()
            if cookie:
                headers["Cookie"] = cookie
            try:
                req = urllib.request.Request(api_url, headers=headers)
                with urllib.request.urlopen(req, timeout=12) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "replace"))
                if not isinstance(payload, dict):
                    payload = {}
                code = int((payload or {}).get("code") or 0)
                if code in (-412, 412, -352):
                    if attempt == 0:
                        logger.info("B站接口拒绝访问，刷新访客标识后重试一次")
                        self._refresh_bilibili_visitor()
                        time.sleep(1.2)
                        continue
                    self._raise_bili_block("")
                if code in (-403, -799) and attempt == 0:
                    logger.info("B站接口返回 %s，稍后重试", code)
                    self._guest_buvid3 = ""
                    self._guest_buvid4 = ""
                    self._guest_buvid_ready = False
                    time.sleep(1.2)
                    continue
                return payload
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code == 412:
                    if attempt == 0:
                        logger.info("B站接口拒绝访问，刷新访客标识后重试一次")
                        self._refresh_bilibili_visitor()
                        time.sleep(1.2)
                        continue
                    self._raise_bili_block(str(e))
                if e.code == 403 and attempt == 0:
                    logger.info("B站接口 HTTP 403，稍后重试")
                    self._guest_buvid3 = ""
                    self._guest_buvid4 = ""
                    self._guest_buvid_ready = False
                    time.sleep(1.2)
                    continue
                raise
            except (json.JSONDecodeError, UnicodeError, TimeoutError, urllib.error.URLError) as e:
                # HTTPError is a URLError and is handled above.
                last_err = e
                if attempt == 0:
                    logger.info("B站接口没有返回可解析结果，稍后重试")
                    time.sleep(1.2)
                    continue
                raise
        if last_err:
            raise last_err
        raise Exception(TEMPORARY_PARSE_HINT)

    def _bilibili_view(self, bvid: str) -> dict:
        payload = self._bilibili_json(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
        )
        if int(payload.get("code") or 0) != 0:
            raise Exception(payload.get("message") or "暂时无法解析")
        data = payload.get("data") or {}
        if not data:
            raise Exception("暂时无法解析")
        return data

    def _bilibili_json_soft(self, api_url: str) -> dict:
        """One official-API read. A miss returns nothing and does not block download."""
        try:
            headers = self._headers_for("https://www.bilibili.com/")
            cookie = self._bilibili_api_cookie()
            if cookie:
                headers["Cookie"] = cookie
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            if not isinstance(payload, dict):
                return {}
            data = payload.get("data") or {}
            code = int(payload.get("code") or 0)
            if code == 0:
                return payload
            # Logged-out nav is code -101 and still carries the wbi keys.
            if isinstance(data, dict) and data.get("wbi_img"):
                return payload
            return {}
        except Exception as e:
            logger.info("B站补充信息没有拿到: %s", _clean(str(e))[:160])
            return {}

    def _read_json_url(self, url: str) -> dict:
        host = self._url_host(url)
        allowed = ("hdslb.com", "bilibili.com")
        if not any(host == root or host.endswith("." + root) for root in allowed):
            return {}
        try:
            headers = self._headers_for("https://www.bilibili.com/")
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            return payload if isinstance(payload, dict) else {}
        except Exception as e:
            logger.info("B站字幕没有拿到: %s", _clean(str(e))[:160])
            return {}

    def _bilibili_target(self, view: dict, url: str) -> tuple:
        """cid and part title for the requested page. Missing page stays on the view cid."""
        pages = [p for p in (view.get("pages") or []) if isinstance(p, dict)]
        want = 1
        raw = self._bilibili_page_query(url)
        if raw:
            try:
                want = int(raw)
            except ValueError:
                want = 1
        chosen = None
        for page in pages:
            try:
                number = int(page.get("page") or 0)
            except (TypeError, ValueError):
                continue
            if number == want:
                chosen = page
                break
        if chosen is None and pages and want == 1:
            chosen = pages[0]
        cid = None
        part = ""
        if chosen:
            if chosen.get("cid"):
                try:
                    cid = int(chosen["cid"])
                except (TypeError, ValueError):
                    cid = None
            part = (chosen.get("part") or "").strip()
        if cid is None and view.get("cid"):
            try:
                cid = int(view["cid"])
            except (TypeError, ValueError):
                cid = None
        title = (view.get("title") or "").strip()
        show = ((view.get("owner") or {}).get("name") or "").strip()
        page_duration = None
        if chosen and chosen.get("duration"):
            page_duration = chosen.get("duration")
        return cid, _useful_part(part, title, show), page_duration

    def _bilibili_description(self, view: dict) -> str:
        desc = (view.get("desc") or "").strip()
        if not desc:
            bits = []
            for item in view.get("desc_v2") or []:
                if isinstance(item, dict):
                    raw = (item.get("raw_text") or "").strip()
                else:
                    raw = str(item or "").strip()
                if raw:
                    bits.append(raw)
            desc = "\n".join(bits).strip()
        dynamic = (view.get("dynamic") or "").strip()
        if dynamic and dynamic not in desc:
            desc = f"{desc}\n{dynamic}".strip() if desc else dynamic
        return _to_simplified(desc)

    def _tag_names(self, items) -> list:
        if isinstance(items, dict):
            items = items.get("tags") or items.get("list") or []
        if not isinstance(items, list):
            return []
        names = []
        for item in items:
            if isinstance(item, dict):
                name = item.get("tag_name") or item.get("name") or ""
            else:
                name = item
            text = str(name or "").strip()
            if text and text not in names:
                names.append(text)
        return names

    def _bilibili_tags(self, bvid: str, view: dict) -> list:
        from_view = self._tag_names(view.get("tag"))
        payload = self._bilibili_json_soft(
            f"https://api.bilibili.com/x/tag/archive/tags?bvid={bvid}"
        )
        from_api = self._tag_names(payload.get("data"))
        return (from_api or from_view)[:16]

    def _bilibili_people(self, view: dict, show: str) -> list:
        names = []
        for item in view.get("staff") or []:
            if not isinstance(item, dict):
                continue
            name = (item.get("name") or "").strip()
            if name and name != show and name not in names:
                names.append(name)
        return names[:8]

    def _bilibili_wbi_keys(self) -> tuple:
        payload = self._bilibili_json_soft("https://api.bilibili.com/x/web-interface/nav")
        img = ((payload.get("data") or {}).get("wbi_img") or {})
        return _wbi_filename_key(img.get("img_url") or ""), _wbi_filename_key(img.get("sub_url") or "")

    def _bilibili_subtitle_tracks(self, view: dict, bvid: str, cid: int) -> list:
        tracks = _subtitle_tracks(view)
        if _open_subtitle_tracks(tracks):
            return tracks
        payload = self._bilibili_json_soft(
            f"https://api.bilibili.com/x/player/v2?bvid={bvid}&cid={int(cid)}"
        )
        tracks = _subtitle_tracks(payload.get("data") or {})
        if _open_subtitle_tracks(tracks):
            return tracks
        img_key, sub_key = self._bilibili_wbi_keys()
        signed = _sign_wbi({"bvid": bvid, "cid": str(int(cid))}, img_key, sub_key)
        if not signed:
            return tracks
        payload = self._bilibili_json_soft(
            "https://api.bilibili.com/x/player/wbi/v2?" + urlencode(signed)
        )
        wbi_tracks = _subtitle_tracks(payload.get("data") or {})
        return wbi_tracks or tracks

    def _caption_from_payload(self, payload: dict) -> str:
        lines = []
        seen = set()
        total = 0
        for item in payload.get("body") or []:
            if not isinstance(item, dict):
                continue
            text = re.sub(r"\s+", " ", _to_simplified((item.get("content") or "").strip())).strip()
            if len(text) < 2 or text in seen:
                continue
            seen.add(text)
            lines.append(text)
            total += len(text)
            if total >= CAPTION_CONTEXT_MAX:
                break
        return " ".join(lines)[:CAPTION_CONTEXT_MAX].strip()

    def _bilibili_caption_text(self, view: dict, bvid: str, cid: int) -> str:
        tracks = _open_subtitle_tracks(self._bilibili_subtitle_tracks(view, bvid, cid))
        if not tracks:
            return ""
        raw = str(tracks[0].get("subtitle_url") or "").strip()
        if raw.startswith("//"):
            raw = "https:" + raw
        if not raw.startswith("https://") and not raw.startswith("http://"):
            return ""
        return self._caption_from_payload(self._read_json_url(raw))

    def _bilibili_page_meta(self, view: dict, url: str = "") -> dict:
        owner = view.get("owner") or {}
        show = (owner.get("name") or "").strip()
        bvid = (view.get("bvid") or self._bvid(url) or "").strip()
        cid, part, page_duration = self._bilibili_target(view, url)
        tags = self._bilibili_tags(bvid, view) if bvid else self._tag_names(view.get("tag"))[:16]
        people = self._bilibili_people(view, show)
        captions = ""
        # Charge-locked videos still contribute the public view fields.
        # Their caption files are not pulled.
        if bvid and cid and not self._bilibili_charge_locked(view):
            captions = self._bilibili_caption_text(view, bvid, cid)
        if bvid and cid:
            self._remember_bili(bvid, cid=cid)
        logger.info(
            "B站上下文 tags=%s people=%s part=%s captions=%s",
            len(tags), len(people), int(bool(part)), len(captions),
        )
        meta = {
            "show": show,
            "description": self._bilibili_description(view),
            "tags": tags[:16],
            "part": part,
            "people": people,
            "captions": captions,
        }
        # Page 1 keeps the view duration the rest of the app already uses.
        # A later part is only as long as that part's audio.
        if self._bilibili_page_query(url) and page_duration:
            meta["duration"] = page_duration
        return meta

    def _bilibili_audio_url(self, bvid: str, cid: int) -> str:
        payload = self._bilibili_json(
            f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=64&fnval=16&fourk=1"
        )
        if int(payload.get("code") or 0) != 0:
            raise Exception(payload.get("message") or "暂时无法下载音频")
        data = payload.get("data") or {}
        audios = list((data.get("dash") or {}).get("audio") or [])
        audios.sort(key=lambda a: int(a.get("bandwidth") or 0), reverse=True)
        if audios:
            return (audios[0].get("baseUrl") or audios[0].get("base_url") or "").strip()
        durl = data.get("durl") or []
        if durl:
            return (durl[0].get("url") or "").strip()
        raise Exception("暂时无法下载音频")

    def _bilibili_cookie_header(self) -> str:
        path = self._cookie_path()
        if path is None:
            return ""
        try:
            pairs = []
            for line in path.read_text(errors="replace").splitlines():
                raw = line.strip()
                if not raw:
                    continue
                if raw.startswith("#HttpOnly_"):
                    raw = raw[len("#HttpOnly_"):]
                elif raw.startswith("#"):
                    continue
                parts = raw.split("\t")
                if len(parts) < 7:
                    continue
                domain, _flag, _path, _secure, _exp, name, value = parts[:7]
                if "bilibili" in (domain or "").lower():
                    pairs.append(f"{name}={value}")
            return "; ".join(pairs)
        except Exception:
            return ""

    def _bilibili_charge_locked(self, view: Optional[dict]) -> bool:
        """充电专属且当前账号不能完播。已充电账号 is_upower_play=True，应继续下载。"""
        if not view:
            return False
        exclusive = bool(view.get("is_upower_exclusive") or view.get("is_upower_preview"))
        can_play = bool(view.get("is_upower_play"))
        if exclusive:
            logger.info(
                "B站充电 exclusive=1 play=%s cookies=%s",
                int(can_play),
                int(self._cookie_path() is not None),
            )
        return exclusive and not can_play

    def _bilibili_is_charge(self, url: str, info: Optional[dict] = None) -> bool:
        """充电专属且当前账号不能完播（B 站 is_upower_*）。"""
        if not self._is_bilibili(url) and not self._bvid(url, info):
            return False
        bvid = self._bvid(url, info)
        if not bvid:
            return False
        try:
            return self._bilibili_charge_locked(self._bilibili_view(bvid))
        except Exception:
            logger.info("无法确认是否充电视频，按普通视频继续")
        return False

    def _is_429(self, err: BaseException) -> bool:
        low = str(err).lower()
        return "429" in low or "too many requests" in low

    def _retryable(self, err: BaseException) -> bool:
        if self._is_429(err):
            return False
        low = str(err).lower()
        if self._is_bili_block_text(low):
            return False
        return any(
            k in low
            for k in (
                "403",
                "forbidden",
                "not a bot",
                "confirm you",
            )
        )

    def _subtitle_priority(self, url: str) -> list:
        zh = ["zh-Hans", "zh-CN", "zh-hans", "zh-Hant", "zh-TW", "zh-hant", "zh"]
        en = ["en-orig", "en", "en-US", "en-GB"]
        other = ["ja", "ko", "fr", "de", "es"]
        # YouTube auto zh-Hans is usually a bad machine translation.
        if self._is_youtube(url):
            return en + zh + other
        return zh + en + other

    def _rank_subtitle_langs(self, url: str, available: dict) -> list:
        ranked = [lang for lang in self._subtitle_priority(url) if lang in available]
        if ranked:
            return ranked[:3]
        if self._is_youtube(url):
            return []
        return list(available.keys())[:1]

    async def _ydl_thread(self, fn):
        try:
            return await asyncio.to_thread(fn)
        except Exception as e:
            if self._is_bili_block_text(str(e)):
                if BILI_SHORT_LINK_HINT in str(e) or BILI_RISK_HINT in str(e):
                    raise
                logger.info("B站拒绝访问，刷新访客标识后重试一次")
                self._refresh_bilibili_visitor()
                await asyncio.sleep(1.2)
                try:
                    return await asyncio.to_thread(fn)
                except Exception as e2:
                    if self._is_bili_block_text(str(e2)):
                        self._raise_bili_block(str(e2))
                    raise
            if not self._retryable(e):
                raise
            logger.info("平台第一次拒绝访问，1.2 秒后重试一次")
            await asyncio.sleep(1.2)
            try:
                return await asyncio.to_thread(fn)
            except Exception as e2:
                if not self._retryable(e2):
                    raise
                logger.info("第二次仍被拒绝，2.4 秒后再试一次")
                await asyncio.sleep(2.4)
                return await asyncio.to_thread(fn)

    async def normalize_local_media_to_m4a(self, input_path: Path, output_dir: Path) -> str:
        output_dir.mkdir(parents=True, exist_ok=True)
        unique_id = str(uuid.uuid4())[:8]
        out_path = output_dir / f"upload_norm_{unique_id}.m4a"

        cmd = [
            "ffmpeg", "-y", "-nostdin", "-i", str(input_path.resolve()),
            "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(out_path.resolve()),
        ]

        def _run():
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                err = (r.stderr or r.stdout or "").strip()
                raise Exception(f"FFmpeg 转换失败: {err[:800]}")
            if not out_path.exists():
                raise Exception("FFmpeg 未生成输出文件")

        await asyncio.to_thread(_run)
        return str(out_path)

    async def download_audio_from_url(self, audio_url: str, output_dir: Path, title: str = "podcast") -> str:
        """
        直接下载音频直链并转换为 m4a，供 Whisper 使用。
        适用于播客提取后拿到的直链。
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        unique_id = str(uuid.uuid4())[:8]
        safe_title = re.sub(r'[^\w\-]', '_', title)[:40]
        out_path = output_dir / f"podcast_{safe_title}_{unique_id}.m4a"

        cmd = [
            "ffmpeg", "-y", "-nostdin",
            "-user_agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "-i", audio_url,
            "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(out_path.resolve()),
        ]

        def _run():
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                err = (r.stderr or r.stdout or "").strip()
                raise Exception(f"FFmpeg 下载音频失败: {err[:800]}")
            if not out_path.exists():
                raise Exception("FFmpeg 未生成输出文件")

        await asyncio.to_thread(_run)
        logger.info(f"音频已下载并转换: {out_path}")
        return str(out_path)

    async def _download_subs_once(self, url: str, dl_opts: dict) -> bool:
        def _dl():
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                ydl.download([url])

        try:
            await asyncio.to_thread(_dl)
            return True
        except Exception as e:
            if not self._is_429(e):
                logger.info(f"字幕下载失败: {e}")
                return False
            logger.info("字幕接口限流，4 秒后重试一次")
            await asyncio.sleep(4.0)
            try:
                await asyncio.to_thread(_dl)
                return True
            except Exception as e2:
                logger.info(f"字幕重试仍失败: {e2}")
                return False

    async def fetch_subtitles(self, url: str, output_dir: Path) -> tuple:
        url = await asyncio.to_thread(self.prepare_url, url)
        await asyncio.to_thread(self._ensure_youtube_reachable, url)
        output_dir.mkdir(exist_ok=True)
        unique_id = str(uuid.uuid4())[:8]
        sub_dir = output_dir / f"subs_{unique_id}"

        video_title = None
        video_duration = None
        charge = False
        page_meta = {"show": "", "description": ""}
        if self._is_xiaohongshu(url):
            try:
                note = await asyncio.to_thread(self._xiaohongshu_fetch_note, url)
                media = self._xiaohongshu_media(note)
                video_title = media.get("title") or video_title
                video_duration = media.get("duration") or video_duration
                page_meta = self._xiaohongshu_page_meta(media)
                logger.info("小红书笔记已解析: %s type=%s urls=%s", video_title, media.get("type"), len(media.get("urls") or []))
                if media.get("is_image") and not media.get("urls"):
                    raise Exception(NO_MEDIA_HINT)
                if not media.get("urls"):
                    raise Exception(TEMPORARY_PARSE_HINT)
                return None, video_title, None, video_duration, False, page_meta
            except Exception as e:
                clean_err = _clean(str(e))
                if clean_err in (NO_MEDIA_HINT, LOGIN_PARSE_HINT):
                    raise
                logger.info("小红书笔记解析失败，回退网页: %s", clean_err[:200])
        if self._is_bilibili(url):
            bvid = self._bvid(url)
            if bvid:
                try:
                    view = await asyncio.to_thread(self._bilibili_view, bvid)
                    video_title = view.get("title") or video_title
                    video_duration = view.get("duration") or video_duration
                    self._remember_bili(bvid, view=view)
                    page_meta = await asyncio.to_thread(self._bilibili_page_meta, view, url)
                    if page_meta.get("duration"):
                        video_duration = page_meta.pop("duration")
                    else:
                        page_meta.pop("duration", None)
                    charge = self._bilibili_charge_locked(view)
                    logger.info("B站接口已解析: %s", video_title)
                    # Grab the audio URL before yt-dlp. A 412 on the webpage
                    # refreshes the visitor id and must not discard this URL.
                    if not charge:
                        await self._take_bili_audio(bvid, view)
                except Exception as e:
                    if self._is_bili_block_text(str(e)):
                        raise
                    logger.info("B站接口解析失败，回退网页: %s", _clean(str(e))[:200])
        try:
            sub_opts = {"quiet": True, "no_warnings": True, "noplaylist": True}

            def _extract():
                opts = self._ydl_opts(url, sub_opts)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    return ydl.extract_info(url, False)

            info = await self._ydl_thread(_extract)

            video_title = info.get("title", "unknown")
            video_duration = info.get("duration")
            scraped = {
                "show": (
                    info.get("uploader")
                    or info.get("channel")
                    or info.get("creator")
                    or info.get("series")
                    or info.get("album")
                    or ""
                ).strip(),
                "description": (info.get("description") or "").strip(),
                "tags": [str(t) for t in (info.get("tags") or []) if t][:16],
            }
            if self._is_bilibili(url):
                page_meta = merge_page_meta(page_meta, scraped)
            else:
                page_meta = scraped
            charge = await asyncio.to_thread(self._bilibili_is_charge, url, info)
            manual_subs: dict = info.get("subtitles") or {}
            auto_caps: dict = info.get("automatic_captions") or {}

            manual_langs = [k for k in manual_subs if not k.startswith("live_chat")]
            auto_langs = [k for k in auto_caps if not k.startswith("live_chat")]

            if not manual_langs and not auto_langs:
                logger.info(f"视频无可用字幕: {url}")
                return None, video_title, None, video_duration, charge, page_meta

            all_langs_auto = {lang: "auto" for lang in auto_langs}
            all_langs_manual = {lang: "manual" for lang in manual_langs}
            all_langs = {**all_langs_auto, **all_langs_manual}
            ranked = self._rank_subtitle_langs(url, all_langs)
            if not ranked:
                logger.info(f"没有可优先使用的字幕语言，回退音频: {url}")
                return None, video_title, None, video_duration, charge, page_meta

            sub_dir.mkdir(exist_ok=True)
            for prefer_lang in ranked:
                prefer_manual = all_langs.get(prefer_lang) == "manual"
                logger.info(
                    f"字幕选择: lang={prefer_lang}, "
                    f"来源={'手动' if prefer_manual else '自动（ASR）'}, "
                    f"手动可选={manual_langs}, 自动可选={auto_langs}"
                )
                for leftover in sub_dir.glob("*"):
                    try:
                        leftover.unlink()
                    except OSError:
                        pass

                dl_opts = self._ydl_opts(url, {
                    "writesubtitles": prefer_manual,
                    "writeautomaticsub": not prefer_manual,
                    "subtitlesformat": "vtt/srt/best",
                    "subtitleslangs": [prefer_lang],
                    "skip_download": True,
                    "outtmpl": str(sub_dir / "sub.%(ext)s"),
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                })
                if not await self._download_subs_once(url, dl_opts):
                    continue

                sub_files = list(sub_dir.glob("*.vtt")) + list(sub_dir.glob("*.srt"))
                if not sub_files:
                    continue

                sub_file = sub_files[0]
                stem_parts = sub_file.stem.split(".")
                file_lang = stem_parts[-1] if len(stem_parts) > 1 else prefer_lang
                if sub_file.suffix == ".vtt":
                    entries = self._parse_vtt(str(sub_file))
                else:
                    entries = self._parse_srt(str(sub_file))
                if not entries:
                    continue

                segments = self._entries_to_segments(entries)
                logger.info(f"字幕获取成功: lang={file_lang}, {len(segments)} 条")
                return segments, video_title, file_lang, video_duration, charge, page_meta

            logger.info("字幕均不可用，将回退至音频下载")
            return None, video_title, None, video_duration, charge, page_meta

        except Exception as e:
            clean_err = _clean(str(e))
            low = clean_err.lower()
            if self._is_xiaohongshu(url) and "no video formats" in low:
                raise Exception(TEMPORARY_PARSE_HINT)
            if self._is_douyin(url) and (
                "fresh cookies" in low or "not necessarily logged in" in low
            ):
                raise Exception(LOGIN_PARSE_HINT)
            if self._is_weixin(url) and "unsupported url" in low:
                raise Exception(WECHAT_HINT)
            if self._is_bili_block_text(clean_err):
                if not video_title and self._is_bilibili(url):
                    recovered = await self._recover_bili_public(url)
                    if recovered:
                        video_title, video_duration, page_meta, charge = recovered
                        logger.info("B站页面被拒绝，接口已解析，改走音频")
                        return None, video_title, None, video_duration, charge, page_meta
                if video_title:
                    logger.info("B站字幕被拒绝，改走音频下载")
                    return None, video_title, None, video_duration, charge, page_meta
                self._raise_bili_block(clean_err)
            logger.warning(f"字幕获取失败（将回退至音频下载）: {e}")
            return None, video_title, None, video_duration, charge, page_meta
        finally:
            if sub_dir.exists():
                try:
                    shutil.rmtree(str(sub_dir))
                except Exception:
                    pass

    def _parse_vtt(self, filepath: str) -> list:
        raw_entries = []
        seen_texts: set = set()

        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            logger.error(f"读取 VTT 文件失败: {e}")
            return []

        content = re.sub(r"^WEBVTT[^\n]*\n", "", content)
        blocks = re.split(r"\n{2,}", content.strip())

        for block in blocks:
            block = block.strip()
            if not block:
                continue

            lines = block.split("\n")
            timing_idx = next((i for i, l in enumerate(lines) if "-->" in l), -1)
            if timing_idx < 0:
                continue

            timing_line = lines[timing_idx]
            text_lines = lines[timing_idx + 1:]

            match = re.match(
                r"(\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)\s*-->\s*"
                r"(\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)",
                timing_line,
            )
            if not match:
                continue

            start_str = self._normalize_time(match.group(1))
            end_str = self._normalize_time(match.group(2))

            raw_text = " ".join(text_lines)
            text = re.sub(r"<[^>]+>", "", raw_text)
            text = (
                text.replace("&amp;", "&")
                    .replace("&lt;", "<")
                    .replace("&gt;", ">")
                    .replace("&nbsp;", " ")
                    .replace("&#39;", "'")
                    .replace("&quot;", '"')
                    .strip()
            )
            text = re.sub(r"\s+", " ", text).strip()

            if not text or text in seen_texts:
                continue

            seen_texts.add(text)
            raw_entries.append({"start": start_str, "end": end_str, "text": text})

        if not raw_entries:
            return []

        entries = []
        for i, entry in enumerate(raw_entries):
            text = entry["text"]
            if len(text) < 2:
                continue
            is_intermediate = False
            for j in range(i + 1, min(i + 4, len(raw_entries))):
                next_text = raw_entries[j]["text"]
                if next_text.startswith(text) and len(next_text) > len(text):
                    is_intermediate = True
                    break
            if not is_intermediate:
                entries.append(entry)

        return entries

    def _parse_srt(self, filepath: str) -> list:
        entries = []
        seen_texts: set = set()

        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            logger.error(f"读取 SRT 文件失败: {e}")
            return []

        blocks = re.split(r"\n{2,}", content.strip())

        for block in blocks:
            lines = block.strip().split("\n")
            timing_idx = next((i for i, l in enumerate(lines) if "-->" in l), -1)
            if timing_idx < 0:
                continue

            timing_line = lines[timing_idx]
            text_lines = lines[timing_idx + 1:]

            match = re.match(
                r"(\d{1,2}:\d{2}:\d{2}[.,]\d+)\s*-->\s*(\d{1,2}:\d{2}:\d{2}[.,]\d+)",
                timing_line,
            )
            if not match:
                continue

            start_str = self._normalize_time(match.group(1))
            end_str = self._normalize_time(match.group(2))

            text = " ".join(text_lines)
            text = re.sub(r"<[^>]+>", "", text).strip()

            if not text or text in seen_texts:
                continue

            seen_texts.add(text)
            entries.append({"start": start_str, "end": end_str, "text": text})

        return entries

    def _normalize_time(self, time_str: str) -> str:
        time_str = re.sub(r"[.,]\d+$", "", time_str)
        parts = time_str.split(":")
        if len(parts) == 3:
            h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
            return f"{h * 60 + m:02d}:{s:02d}"
        elif len(parts) == 2:
            m, s = int(parts[0]), int(parts[1])
            return f"{m:02d}:{s:02d}"
        return time_str

    def _display_time_to_seconds(self, s: str) -> float:
        parts = (s or "0").split(":")
        try:
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            if len(parts) == 2:
                return int(parts[0]) * 60 + float(parts[1])
            return float(parts[0])
        except ValueError:
            return 0.0

    def _entries_to_segments(self, entries: list) -> List[Segment]:
        segs: List[Segment] = []
        for entry in entries:
            text = _to_simplified((entry.get("text") or "").strip())
            if not text:
                continue
            segs.append(Segment(
                text=text,
                start=self._display_time_to_seconds(entry.get("start") or "0"),
                end=self._display_time_to_seconds(entry.get("end") or "0"),
            ))
        return segs

    def _format_subtitle_entries(self, entries: list, language: str) -> str:
        lines = [
            "# Transcription",
            "",
            f"**Detected Language:** {language}",
            "**Language Probability:** 1.00",
            "",
            "## Transcription Content",
            "",
        ]
        for entry in entries:
            lines.append(f"**[{entry['start']} - {entry['end']}]**")
            lines.append("")
            lines.append(_to_simplified(entry["text"]))  # 繁 → 简
            lines.append("")
        return "\n".join(lines)

    async def _take_bili_audio(self, bvid: str, view: dict) -> None:
        hit = self._recall_bili(bvid)
        cid = hit.get("cid") or view.get("cid")
        if not cid:
            return
        try:
            audio_url = await asyncio.to_thread(self._bilibili_audio_url, bvid, int(cid))
        except Exception as e:
            logger.info("B站音频地址稍后再取: %s", _clean(str(e))[:160])
            return
        if audio_url:
            self._remember_bili(bvid, cid=int(cid), audio_url=audio_url)

    async def _recover_bili_public(self, url: str):
        """One more official-API resolve after the webpage was blocked."""
        bvid = self._bvid(url)
        if not bvid:
            return None
        try:
            view = await asyncio.to_thread(self._bilibili_view, bvid)
        except Exception as e:
            logger.info("B站接口重试未解析: %s", _clean(str(e))[:160])
            return None
        title = (view.get("title") or "").strip()
        if not title:
            return None
        self._remember_bili(bvid, view=view)
        page_meta = await asyncio.to_thread(self._bilibili_page_meta, view, url)
        duration = page_meta.pop("duration", None) or view.get("duration")
        charge = self._bilibili_charge_locked(view)
        if not charge:
            await self._take_bili_audio(bvid, view)
        return title, duration, page_meta, charge

    async def _download_bilibili_api(
        self,
        url: str,
        output_dir: Path,
        unique_id: str,
        prefetched_title: Optional[str] = None,
    ) -> tuple:
        bvid = self._bvid(url)
        if not bvid:
            raise Exception("链接无效，请重新填写")
        hit = self._recall_bili(bvid)
        view = hit.get("view")
        if not view:
            view = await asyncio.to_thread(self._bilibili_view, bvid)
            self._remember_bili(bvid, view=view)
            hit = self._recall_bili(bvid)
        title = prefetched_title or view.get("title") or "bilibili"
        # The URL's p= selects the part. A cached cid from an earlier part of
        # the same BV must not win, or P2 downloads P1's audio.
        cid, _part, _page_duration = self._bilibili_target(view, url)
        if not cid:
            cid = view.get("cid")
        if not cid:
            raise Exception("暂时无法下载音频")
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            raise Exception("暂时无法下载音频")
        audio_url = ""
        cached_cid = hit.get("cid")
        try:
            same_part = cached_cid is not None and int(cached_cid) == cid
        except (TypeError, ValueError):
            same_part = False
        if same_part:
            audio_url = (hit.get("audio_url") or "").strip()
        if not audio_url:
            audio_url = await asyncio.to_thread(self._bilibili_audio_url, bvid, cid)
            if audio_url:
                self._remember_bili(bvid, cid=cid, audio_url=audio_url)
        if not audio_url:
            raise Exception("暂时无法下载音频")
        dest = output_dir / f"audio_{unique_id}.m4a"
        logger.info("B站接口下载音频: %s", title)
        converted = await asyncio.to_thread(
            audio_utils.download_audio_url_to_m4a,
            audio_url,
            dest,
            self._UA,
            "https://www.bilibili.com/",
        )
        return converted, title

    async def download_and_convert(
        self,
        url: str,
        output_dir: Path,
        prefetched_title: Optional[str] = None,
        on_progress: Optional[Callable] = None,
    ) -> tuple:
        try:
            url = await asyncio.to_thread(self.prepare_url, url)
            await asyncio.to_thread(self._ensure_youtube_reachable, url)
            output_dir.mkdir(exist_ok=True)
            unique_id = str(uuid.uuid4())[:8]
            if self._is_xiaohongshu(url):
                try:
                    return await self._download_xiaohongshu(
                        url, output_dir, unique_id, prefetched_title
                    )
                except Exception as e:
                    clean_err = _clean(str(e))
                    if clean_err in (NO_MEDIA_HINT, LOGIN_PARSE_HINT):
                        raise
                    logger.warning("小红书直链下载失败，回退 yt-dlp: %s", clean_err[:200])
            if self._is_bilibili(url):
                try:
                    return await self._download_bilibili_api(
                        url, output_dir, unique_id, prefetched_title
                    )
                except Exception as e:
                    if self._is_bili_block_text(str(e)):
                        raise
                    logger.warning("B站接口下载失败，回退 yt-dlp: %s", _clean(str(e))[:200])
            output_template = str(output_dir / f"audio_{unique_id}.%(ext)s")

            base_opts = self.ydl_opts.copy()
            base_opts['outtmpl'] = output_template
            if on_progress:
                def _hook(d):
                    status = d.get("status")
                    if status == "downloading":
                        on_progress({
                            "phase": "download",
                            "downloaded_bytes": int(d.get("downloaded_bytes") or 0),
                            "total_bytes": int(
                                d.get("total_bytes")
                                or d.get("total_bytes_estimate")
                                or 0
                            ),
                            "eta": d.get("eta"),
                            "speed": d.get("speed"),
                        })
                    elif status == "finished":
                        on_progress({"phase": "convert", "fraction": 0.95})
                base_opts["progress_hooks"] = [_hook]
                base_opts["quiet"] = True
                base_opts["noprogress"] = True

            logger.info(f"开始下载视频: {url}")

            def _extract():
                opts = self._ydl_opts(url, base_opts)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    return ydl.extract_info(url, False)

            def _download():
                opts = self._ydl_opts(url, base_opts)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([url])

            if prefetched_title:
                video_title = prefetched_title
                logger.info(f"复用预取标题，跳过 extract_info: {video_title}")
            else:
                info = await self._ydl_thread(_extract)
                video_title = info.get('title', 'unknown')
                logger.info(f"视频标题: {video_title}")

            await self._ydl_thread(_download)

            audio_file = str(output_dir / f"audio_{unique_id}.m4a")

            if not os.path.exists(audio_file):
                for ext in ['webm', 'mp4', 'mp3', 'wav']:
                    potential_file = str(output_dir / f"audio_{unique_id}.{ext}")
                    if os.path.exists(potential_file):
                        audio_file = potential_file
                        break
                else:
                    raise Exception("未找到下载的音频文件")

            logger.info(f"音频文件已保存: {audio_file}")
            return audio_file, video_title

        except Exception as e:
            clean_err = _clean(str(e))
            if self._is_bili_block_text(clean_err):
                self._raise_bili_block(clean_err)
            logger.error(f"下载视频失败: {clean_err}")
            low = clean_err.lower()
            if self._is_xiaohongshu(url) and "no video formats" in low:
                raise Exception(TEMPORARY_PARSE_HINT)
            if self._is_douyin(url) and (
                "fresh cookies" in low or "not necessarily logged in" in low
            ):
                raise Exception(LOGIN_PARSE_HINT)
            if self._is_weixin(url) and "unsupported url" in low:
                raise Exception(WECHAT_HINT)
            gated = is_charge_gated(clean_err)
            if not gated:
                gated = await asyncio.to_thread(self._bilibili_is_charge, url)
            if gated:
                if self.bilibili_login_report().get("found"):
                    raise Exception(CHARGE_VIDEO_HINT)
                raise Exception(CHARGE_NEED_LOGIN_HINT)
            raise Exception(f"下载视频失败: {clean_err}")
