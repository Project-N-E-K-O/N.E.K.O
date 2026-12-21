# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Music crawler module, for searching and fetching music from different platforms.

-   **Features**:
    -   Picks suitable music sources based on the user's region (China/non-China).
    -   Supports fetching from NetEase Cloud Music, Musopen (classical), FMA (royalty-free), etc.
    -   All crawlers return APlayer-compatible audio formats.
-   **Design**:
    -   A unified `BaseMusicCrawler` base class encapsulates common `httpx` request logic, logging and User-Agent management.
    -   Each platform is implemented as a `BaseMusicCrawler` subclass that only overrides the `search` method.
    -   The main function `fetch_music_content` runs multiple crawlers concurrently via `asyncio.gather`, scheduling intelligently by region, keyword and diversity strategy.
    -   Short-term dedupe prevents the same song from being re-fetched within a short window.
"""

import asyncio
import base64
import difflib
import hashlib
import httpx2 as httpx
import random
import re
import json
import time
import urllib.parse
from typing import List, Dict, Any
from collections import Counter
from utils.logger_config import get_module_logger
from utils.music_audio import MUSIC_SOURCE_DOMAINS as MUSIC_SOURCE_DOMAINS, filter_playable_candidates


# bs4 is expensive and needed only for fetch parsing, outside startup: import on first use,
# prewarmed by module_warmup.
_BeautifulSoup = None


def _get_beautifulsoup():
    global _BeautifulSoup
    if _BeautifulSoup is None:
        from bs4 import BeautifulSoup
        _BeautifulSoup = BeautifulSoup
    return _BeautifulSoup


# ==================================================
# 1. Module-level settings.
# ==================================================

logger = get_module_logger(__name__)

# User-Agent pool.
USER_AGENTS = [
    # Chrome - Windows
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
    # Chrome - macOS
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
    # Chrome - Linux
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
    # Firefox - Windows
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:122.0) Gecko/20100101 Firefox/122.0',
    # Firefox - macOS
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:123.0) Gecko/20100101 Firefox/123.0',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:122.0) Gecko/20100101 Firefox/122.0',
    # Firefox - Linux
    'Mozilla/5.0 (X11; Linux x86_64; rv:123.0) Gecko/20100101 Firefox/123.0',
    'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:122.0) Gecko/20100101 Firefox/122.0',
    # Safari - macOS
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Safari/605.1.15',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15',
    # Safari - iOS
    'Mozilla/5.0 (iPhone; CPU iPhone OS 17_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Mobile/15E148 Safari/604.1',
    'Mozilla/5.0 (iPad; CPU OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1',
    # Edge - Windows
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 Edg/122.0.0.0',
    # Edge - macOS
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 Edg/122.0.0.0',
    # Opera - macOS
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 OPR/108.0.0.0',
]

# Proactive music recommendations target single tracks. Long DJ collections, podcasts, and whole albums may have covers,
# but direct audio URLs often face CDN, preview-permission, or file-size limits and do not belong in the song player.
MAX_RECOMMENDED_TRACK_DURATION_SECONDS = 10 * 60


class MusicAuthorizationUnavailable(RuntimeError):
    """The authorization request could not establish a usable current result."""


# Keep personalized logged-in music data in memory only, with bounded reads.
NETEASE_TASTE_SNAPSHOT_TTL_SECONDS = 30 * 60
NETEASE_PLAYLIST_LIST_LIMIT = 100
NETEASE_TASTE_TRACKS_PER_PLAYLIST = 5
NETEASE_TASTE_TRACK_CANDIDATE_LIMIT = 25
NETEASE_TASTE_SUBSCRIPTION_LIMIT = 10
NETEASE_PERSONALIZATION_REQUEST_INTERVAL_SECONDS = 1.0
NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS = 30 * 60
NETEASE_AUTH_COOKIE_NAMES = frozenset({'MUSIC_U', 'MUSIC_A', '__csrf'})
NETEASE_PERSONALIZATION_SOURCE_ORDER = (
    'liked', 'daily_playlist', 'liked', 'daily', 'liked', 'artist',
)


# -- Intelligent scheduling routing vocabulary --
# Module scope is for testability, not reuse: these keywords match users' song requests;
# Simplified/Traditional use different code points, so missing either breaks the entire route for that spelling,
# sending Traditional keywords to regional fallback. Function-local lists cannot be tested; missing words require visual discovery.
# Read-only here; scheduling below references them unchanged.
# 1. Strong classical keywords ensure Musopen routing.
ROUTING_STRONG_CLASSICAL_KEYWORDS = [
    # Include Simplified and Traditional forms: actual user keywords use different code points.
    # Taiwan names are not mechanical conversion: Mozart is 莫札特 there, while s2t produces 莫扎特.
    "古典", "肖邦", "貝多芬", "贝多芬", "莫扎特", "莫札特",
    "交响", "交響", "夜曲", "协奏曲", "協奏曲", "奏鸣曲", "奏鳴曲",
    "classical", "chopin", "beethoven", "mozart", "symphony", "nocturne", "concerto", "sonata",
    "クラシック", "ショパン", "ベートーヴェン", "モーツァルト", "交響", "夜想曲",
    "클래식", "쇼팽", "베토벤", "모차르트", "교향곡", "야상곡",
    "классическая", "шопен", "бетховен", "моцарт", "симфония", "ноктюрн",
]

# 2. Instrument keywords are ambiguous between classical and modern music.
ROUTING_INSTRUMENT_KEYWORDS = ["钢琴", "鋼琴", "piano", "ピアノ", "피아노", "фортепиано",
               "violin", "小提琴", "cello", "大提琴"]

# 3. Modern-style keywords always exclude Musopen, even with instrument names.
ROUTING_MODERN_STYLE_KEYWORDS = ["lofi", "chill", "relax", "remix", "cover", "说唱", "說唱",
                 "hiphop", "电子", "電子", "electronic", "放松", "放鬆", "伴奏"]

ROUTING_INDIE_KEYWORDS = [
    "独立", "獨立", "电音", "電音", "小众", "小眾", "环境音", "環境音",
    "electronic", "chill", "lofi",
    "インディーズ", "電子音楽",
     "인디", "전자음악",
    "инди", "электронная", "лоуфай",
]
ROUTING_CHINESE_KEYWORDS = [
    # zh
    "华语", "華語", "中文", "国语", "國語", "华语流行", "華語流行", "中文歌",
    # en
    "mandarin", "c-pop", "chinese pop",
    # ja
    "中国語", "中文", "華語",
    # ko
    "중국어", "중국 음악", "중국 팝",
    # ru
    "китайская музыка", "китайский поп",
    # Mandarin singers: common Chinese-language artist names.
    "周杰伦", "周杰倫", "jay chou", "蔡依林", "jolin tsai", "林俊杰", "林俊傑", "jj lin",
    "王心凌", "cyndi wang", "五月天", "mayday", "告五人",
    "邓紫棋", "鄧紫棋", "g.e.m.", "陈奕迅", "陳奕迅", "eason chan",
    "张学友", "張學友", "jacky cheung",
    "刘德华", "劉德華", "andy lau", "王菲", "faye wong", "梁静茹", "梁靜茹", "fish leong",
    "李荣浩", "李榮浩", "毛不易", "薛之谦", "薛之謙", "赵雷", "趙雷",
    "许嵩", "許嵩", "徐佳莹", "徐佳瑩",
    # Taiwanese pop.
    "台式", "台客", "闽南语", "閩南語", "台语", "台語",
]

def sync_pyncm_session_cookies(session, cookies: Dict[str, str]) -> bool:
    """Update NetEase credentials without clearing unrelated session cookies."""
    cookie_jars = []
    seen_jars = set()
    for cookie_jar in (
        getattr(session, 'cookies', None),
        getattr(getattr(session, 'client', None), 'cookies', None),
    ):
        if cookie_jar is None or id(cookie_jar) in seen_jars:
            continue
        if callable(getattr(cookie_jar, 'set', None)):
            cookie_jars.append(cookie_jar)
            seen_jars.add(id(cookie_jar))

    synced = False
    for cookie_jar in cookie_jars:
        setter = cookie_jar.set
        deleter = getattr(cookie_jar, 'delete', None)
        try:
            for name in NETEASE_AUTH_COOKIE_NAMES - cookies.keys():
                if callable(deleter):
                    try:
                        deleter(name)
                    except KeyError:
                        pass
                else:
                    setter(name, '')
            for key, value in cookies.items():
                setter(key, value)
        except Exception as exc:
            logger.warning("[网易云音乐] pyncm Cookie 同步失败，尝试下一 CookieJar: %s", exc)
            continue
        synced = True

    try:
        session.csrf_token = str(cookies.get('__csrf') or '')
    except Exception as exc:
        logger.warning("[网易云音乐] pyncm CSRF 同步失败: %s", exc)

    if not synced:
        logger.warning("[网易云音乐] pyncm Session 不支持 Cookie 同步")
    return synced


def _parse_duration_seconds(value: Any, *, milliseconds: bool = False) -> float | None:
    """Normalize numeric or HH:MM:SS duration values; unknown values stay unfiltered."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str) and ':' in value:
            parts = [float(part) for part in value.strip().split(':')]
            if not parts or len(parts) > 3:
                return None
            seconds = 0.0
            for part in parts:
                seconds = seconds * 60 + part
        else:
            seconds = float(value)
            if milliseconds:
                seconds /= 1000.0
        return seconds if seconds >= 0 else None
    except (TypeError, ValueError):
        return None


def _is_recommendable_duration(duration_seconds: float | None) -> bool:
    return duration_seconds is None or duration_seconds < MAX_RECOMMENDED_TRACK_DURATION_SECONDS


# ==================================================
# Deduplication and diversity management.
# ==================================================

class MusicCache:
    """
    Song cache manager, implementing short-term dedupe and diversity evaluation
    """
    
    def __init__(self, expire_seconds: int = 300):
        self.cache = []
        self.expire_seconds = expire_seconds
        self.last_cleanup = time.time()
    
    def _cleanup(self):
        """
        Clean expired cache entries (deleting by per-song TTL)
        """
        current_time = time.time()
        # Remove expired entries.
        self.cache = [
            item for item in self.cache
            if current_time - item.get('timestamp', 0) < self.expire_seconds
        ]
        self.last_cleanup = current_time
    
    def is_duplicate(self, url: str, name: str, artist: str) -> bool:
        """
        Check for duplicates
        """
        self._cleanup()
        for item in self.cache:
            # Check truthiness to prevent erroneous matches between empty strings.
            if url and item['url'] == url:
                return True
            if name and artist and item['name'] == name and item['artist'] == artist:
                return True
        return False
    
    def add(self, track: Dict[str, Any]):
        """
        Add a song to the cache
        """
        self._cleanup()
        self.cache.append({
            'url': track.get('url', ''),
            'name': track.get('name', ''),
            'artist': track.get('artist', ''),
            'timestamp': time.time()
        })
    
    def filter_duplicates(self, tracks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Filter duplicate songs (filter only; no cache writes)
        """
        self._cleanup()
        filtered = []
        for track in tracks:
            if not self.is_duplicate(track.get('url', ''), track.get('name', ''), track.get('artist', '')):
                filtered.append(track)
        return filtered
    
    def mark_as_played(self, tracks: List[Dict[str, Any]]):
        """
        Mark actually returned songs as played (write into the cache)
        """
        for track in tracks:
            self.add(track)
    
    def get_diversity_score(self, tracks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Evaluate song diversity
        """
        if not tracks:
            return {'score': 0, 'artist_diversity': 0, 'style_notes': []}
        
        artists = [t.get('artist', '未知') for t in tracks]
        artist_counter = Counter(artists)
        unique_artists = len(artist_counter)
        
        # Cleanup: emptiness is already guarded above; calculate directly.
        artist_diversity = unique_artists / len(tracks)
        
        # Keyword-based style-diversity assessment.
        style_notes = []
        if anykw(tracks, ['lofi', 'chill', 'relax', 'ambient']):
            style_notes.append('放松氛围')
        if anykw(tracks, ['pop', '流行']):
            style_notes.append('流行')
        if anykw(tracks, ['rock', '摇滚']):
            style_notes.append('摇滚')
        if anykw(tracks, ['电子', 'electronic', 'edm']):
            style_notes.append('电子')
        if anykw(tracks, ['hiphop', 'rap', '说唱']):
            style_notes.append('说唱')
        if anykw(tracks, ['古典', '钢琴', 'classical', 'piano']):
            style_notes.append('古典')
        
        # Calculate the diversity score.
        style_score = min(len(style_notes) / 6.0, 1.0)  # At most six styles.
        overall_score = (artist_diversity * 0.6 + style_score * 0.4) * 100
        
        return {
            'score': round(overall_score, 1),
            'artist_diversity': round(artist_diversity * 100, 1),
            'unique_artists': unique_artists,
            'style_notes': style_notes
        }

def anykw(tracks: List[Dict[str, Any]], keywords: List[str]) -> bool:
    """
    Check whether tracks contain any of the keywords
    """
    for track in tracks:
        text = f"{track.get('name', '')} {track.get('artist', '')}".lower()
        if any(kw.lower() in text for kw in keywords):
            return True
    return False

# Global cache instance.
music_cache = MusicCache(expire_seconds=300)


def mark_music_as_played(track: Dict[str, Any] | None) -> None:
    """Record only the track that was actually selected for playback."""
    if track:
        music_cache.mark_as_played([track])


def get_random_user_agent() -> str:
    """
    Get a random User-Agent
    """
    return random.choice(USER_AGENTS)

# Region detection, consistent with web_scraper.py.
try:
    from utils.language_utils import is_china_region
except ImportError:
    import locale
    def is_china_region() -> bool:
        try:
            loc = locale.getdefaultlocale()[0]
            return loc and 'zh' in loc.lower() and 'cn' in loc.lower()
        except Exception:
            return False

try:
    from utils.source_locale import source_region_from_locale
except ImportError:
    def source_region_from_locale(source_locale: str | None) -> str | None:
        return None

# =======================================================
# 2. Crawler base class.
# =======================================================

class BaseMusicCrawler:
    """
    Base class for music crawlers, encapsulating common request logic and formatting.
    """
    def __init__(self, platform_name: str):
        self.platform_name = platform_name
        self.client = httpx.AsyncClient(
            headers={'User-Agent': get_random_user_agent()},
            timeout=10.0,
            follow_redirects=True
        )

    async def search(self, keyword: str = "", limit: int = 1) -> List[Dict[str, Any]]:
        """
        Core search method each subclass must implement.
        
        Args:
            keyword: search keyword.
            limit: desired number of results.

        Returns:
            A list of APlayer-format dicts.
        """
        raise NotImplementedError

    def _refresh_user_agent(self):
        """Refresh the User-Agent dynamically to avoid bans"""
        self.client.headers.update({'User-Agent': get_random_user_agent()})

    def _format_item(
        self,
        name: str,
        url: str,
        artist: str = "未知艺术家",
        cover: str = "",
        duration_seconds: float | None = None,
    ) -> Dict[str, Any]:
        """
        Normalize fetched data into the APlayer-compatible format.
        """
        item = {
            'name': name,
            'artist': artist,
            'url': url,
            # Leave missing covers empty; visual placeholders belong to frontend state, not music data.
            'cover': cover or '',
            'theme': '#44b7fe'  # Use a consistent blue theme.
        }
        if duration_seconds is not None:
            item['duration'] = duration_seconds
        return item

    async def close(self):
        """
        Close the httpx client
        """
        await self.client.aclose()

# =======================================================
# 3. Platform-specific crawlers.
# =======================================================

def _normalize_netease_cover_url(value: Any) -> str:
    cover = str(value or '').strip()
    candidate = f'https:{cover}' if cover.startswith('//') else cover
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return cover
    hostname = (parsed.hostname or '').lower()
    if parsed.scheme in {'http', 'https'} and (
        hostname == 'music.126.net' or hostname.endswith('.music.126.net')
    ):
        return urllib.parse.urlunsplit(parsed._replace(scheme='https'))
    return cover


def _netease_album_cover(album: Any) -> str:
    if not isinstance(album, dict):
        return ''
    cover = _normalize_netease_cover_url(album.get('picUrl'))
    if cover:
        return cover
    pic_id = str(album.get('picId') or '').strip()
    if not pic_id.isdecimal():
        return ''
    magic = b'3go8&$8*3*3h0k(2)2'
    encoded = bytearray(pic_id.encode())
    for index in range(len(encoded)):
        encoded[index] ^= magic[index % len(magic)]
    key = base64.b64encode(hashlib.md5(encoded).digest()).decode('ascii')
    key = key.replace('/', '_').replace('+', '-')
    return f'https://p2.music.126.net/{key}/{pic_id}.jpg?param=130y130'


class NeteaseCrawler(BaseMusicCrawler):
    """
    NetEase Cloud Music crawler; supports search with VIP/paid song filtering.
    Cookie hot-reload: before each search, detects credential file changes and syncs the latest login state.
    """
    def __init__(self):
        super().__init__("网易云音乐")
        self.client.headers.update({
            'Referer': 'https://music.163.com/',
            'Content-Type': 'application/x-www-form-urlencoded'
        })
        self._has_cookies = False
        self._is_vip = False
        self._vip_checked = False
        self._cookie_file_mtime = 0.0   # Record cookie-file modification time.
        self._cookie_invalid = False    # Music-credential validity.
        self._cookies: Dict[str, str] = {}
        self._account_profile: Dict[str, Any] = {}
        self._taste_snapshot: Dict[str, Any] | None = None
        self._taste_snapshot_at = 0.0
        self._taste_snapshot_retry_after = 0.0
        self._taste_snapshot_lock = asyncio.Lock()
        self._visible_playlists: List[Dict[str, Any]] = []
        self._visible_playlists_at = 0.0
        self._visible_playlists_user_id = 0
        self._visible_playlists_lock = asyncio.Lock()
        self._playlist_tracks_cache: Dict[int, tuple[float, List[Dict[str, Any]]]] = {}
        self._daily_recommend_tracks: List[Dict[str, Any]] = []
        self._daily_recommend_date = ''
        self._daily_recommend_user_id = 0
        self._daily_recommend_retry_after = 0.0
        self._daily_recommend_error_code = ''
        self._daily_recommend_lock = asyncio.Lock()
        self._daily_playlist_tracks: List[Dict[str, Any]] = []
        self._daily_playlist_date = ''
        self._daily_playlist_user_id = 0
        self._daily_playlist_retry_after = 0.0
        self._daily_playlist_error_code = ''
        self._daily_playlist_lock = asyncio.Lock()
        self._exploration_tracks: List[Dict[str, Any]] = []
        self._exploration_tracks_at = 0.0
        self._exploration_keyword = ''
        self._exploration_retry_after = 0.0
        self._exploration_retry_keyword = ''
        self._exploration_lock = asyncio.Lock()
        self._personalization_api_lock = asyncio.Lock()
        self._personalization_last_request_at = 0.0
        self._personalization_source_index = 0
        self._personalization_error_code = ''
        self._load_cookies()

    def _invalidate_taste_snapshot(self) -> None:
        self._taste_snapshot = None
        self._taste_snapshot_at = 0.0
        self._taste_snapshot_retry_after = 0.0
        self._visible_playlists = []
        self._visible_playlists_at = 0.0
        self._visible_playlists_user_id = 0
        self._playlist_tracks_cache = {}
        self._daily_recommend_tracks = []
        self._daily_recommend_date = ''
        self._daily_recommend_user_id = 0
        self._daily_recommend_retry_after = 0.0
        self._daily_recommend_error_code = ''
        self._daily_playlist_tracks = []
        self._daily_playlist_date = ''
        self._daily_playlist_user_id = 0
        self._daily_playlist_retry_after = 0.0
        self._daily_playlist_error_code = ''
        self._exploration_tracks = []
        self._exploration_tracks_at = 0.0
        self._exploration_keyword = ''
        self._exploration_retry_after = 0.0
        self._exploration_retry_keyword = ''
        self._account_profile = {}
        self._personalization_source_index = 0
        self._personalization_error_code = ''

    def _get_cookie_file_mtime(self) -> float:
        """Get the last-modified time of the NetEase cookie file; returns 0 when absent"""
        try:
            from utils.cookies_login import COOKIE_FILES
            cookie_path = COOKIE_FILES.get('netease')
            if cookie_path and cookie_path.exists():
                return cookie_path.stat().st_mtime
        except Exception:
            pass
        return 0.0

    def _load_cookies(self):
        """Dynamically load the locally configured NetEase cookies"""
        try:
            from utils.cookies_login import load_cookies_from_file
            cookies = load_cookies_from_file('netease')
            if cookies:
                cookie_str = "; ".join([f"{k}={v}" for k, v in cookies.items()])
                self.client.headers.update({'Cookie': cookie_str})
                self._cookies = dict(cookies)
                self._has_cookies = True
                self._cookie_file_mtime = self._get_cookie_file_mtime()
                logger.info(f"[{self.platform_name}] 成功自适应加载媒体凭证 (MUSIC_U)")
            else:
                # Reset login state if the cookie file is emptied or deleted.
                had_cookies = self._has_cookies
                if had_cookies:
                    self.client.headers.pop('Cookie', None)
                    self._has_cookies = False
                    logger.info(f"[{self.platform_name}] 凭证已被清除，回退到未登录状态")
                self._cookies = {}
                self._invalidate_taste_snapshot()
                self._cookie_file_mtime = self._get_cookie_file_mtime()
                if had_cookies:
                    try:
                        self._sync_personalization_session()
                    except Exception as exc:
                        logger.warning(f"[{self.platform_name}] 清理 pyncm 登录态失败: {exc}")
        except Exception as e:
            logger.warning(f"[{self.platform_name}] 加载 Cookie 失败 (此异常不影响服务启动): {e}")

    def _check_cookie_freshness(self):
        """Detect cookie file changes; hot-reload and reset the VIP cache when changed"""
        current_mtime = self._get_cookie_file_mtime()
        if current_mtime != self._cookie_file_mtime:
            logger.info(f"[{self.platform_name}] 检测到凭证文件变动 (mtime: {self._cookie_file_mtime} → {current_mtime})，执行热重载")
            self._load_cookies()
            self._cookie_invalid = False
            self._is_vip = False
            self._vip_checked = False
            self._invalidate_taste_snapshot()

    async def _personalization_http_get(self, url: str) -> httpx.Response:
        """Run a direct account GET through the shared account request limiter."""
        async with self._personalization_api_lock:
            elapsed = time.monotonic() - self._personalization_last_request_at
            wait_seconds = NETEASE_PERSONALIZATION_REQUEST_INTERVAL_SECONDS - elapsed
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
            try:
                return await self.client.get(url)
            finally:
                self._personalization_last_request_at = time.monotonic()

    async def _check_vip_status(self):
        """Asynchronously check the user's VIP status (lazily triggered on first search())"""
        if self._vip_checked:
            return
        try:
            resp = await self._personalization_http_get(
                'https://music.163.com/api/nuser/account/get'
            )
            data = resp.json()
            code = data.get('code')

            if code != 200:
                if code in (301, 302):
                    logger.warning(f"[{self.platform_name}] 凭证失效 (code: {code}, 重定向)")
                    self._cookie_invalid = True
                    self._is_vip = False
                    self._vip_checked = True
                else:
                    logger.warning(f"[{self.platform_name}] 接口异常 (code: {code})，允许重试")
                return

            profile = data.get('profile') or {}
            data_field = data.get('data', {}) or {}
            account = data.get('account') or {}
            user_id = profile.get('userId') or account.get('id') or data_field.get('userId') or 0
            self._account_profile = {
                'user_id': int(user_id or 0),
                'nickname': str(profile.get('nickname') or ''),
            }

            vip_type = profile.get('vipType', 0)
            alt_vip_type = data_field.get('vipType', 0)

            assoc = data_field.get('associator') or profile.get('associator') or {}
            is_assoc_vip = assoc.get('isVip', False) or (assoc.get('vipCode', 0) > 0)

            self._is_vip = (vip_type > 0) or (alt_vip_type > 0) or is_assoc_vip
            self._vip_checked = True

            if self._is_vip:
                logger.info(f"[{self.platform_name}] VIP 身份探测成功 (VipType:{vip_type}, Assoc:{is_assoc_vip})")
            else:
                logger.info(f"[{self.platform_name}] 确认为普通账号 (无有效会员特征)")
                logger.debug(f"[{self.platform_name}] 响应结构摘要: {list(data.keys())}")
        except Exception as e:
            logger.warning(f"[{self.platform_name}] VIP 状态检查链路异常: {e}")

    def _sync_personalization_session(self) -> None:
        """Sync the current MUSIC_U cookies into pyncm_async's shared session."""
        import pyncm_async

        session = pyncm_async.GetCurrentSession()
        sync_pyncm_session_cookies(session, self._cookies)

    async def _personalization_api_call(self, call):
        """Serialize account API calls and keep a minimum interval between them."""
        async with self._personalization_api_lock:
            elapsed = time.monotonic() - self._personalization_last_request_at
            wait_seconds = NETEASE_PERSONALIZATION_REQUEST_INTERVAL_SECONDS - elapsed
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
            self._sync_personalization_session()
            try:
                result = await call()
            finally:
                self._personalization_last_request_at = time.monotonic()
            if isinstance(result, dict) and result.get('code') not in (None, 200):
                code = result.get('code')
                if code in (301, 302):
                    self._cookie_invalid = True
                raise RuntimeError(f"NetEase API code={code}")
            return result

    @staticmethod
    def _normalize_library_track(song: Dict[str, Any]) -> Dict[str, Any] | None:
        if not isinstance(song, dict):
            return None
        song_id = song.get('id')
        name = str(song.get('name') or '').strip()
        if not song_id or not name:
            return None
        artists = song.get('ar') or song.get('artists') or []
        artist = ' / '.join(
            str(item.get('name') or '').strip()
            for item in artists
            if isinstance(item, dict) and item.get('name')
        )
        album = song.get('al') or song.get('album') or {}
        duration = _parse_duration_seconds(song.get('dt') or song.get('duration'), milliseconds=True)
        if not _is_recommendable_duration(duration):
            return None
        track = {
            'id': int(song_id),
            'name': name,
            'artist': artist,
            'url': f"/api/music/play/netease/{song_id}",
            'cover': _netease_album_cover(album),
            'theme': '#44b7fe',
            'fee': song.get('fee'),
        }
        if duration is not None:
            track['duration'] = duration
        return track

    async def _fetch_playlist_tracks(self, playlist_id: int) -> List[Dict[str, Any]]:
        """Read at most five tracks from one visible playlist and cache them briefly."""
        now = time.time()
        cached = self._playlist_tracks_cache.get(playlist_id)
        if cached and now - cached[0] < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS:
            return [dict(item) for item in cached[1]]

        from pyncm_async.apis.playlist import GetPlaylistInfo
        from pyncm_async.apis.track import GetTrackDetail

        playlist_info = await self._personalization_api_call(
            lambda: GetPlaylistInfo(
                playlist_id,
                limit=NETEASE_TASTE_TRACK_CANDIDATE_LIMIT,
            ),
        )
        track_ids = [
            item['id']
            for item in ((playlist_info or {}).get('playlist') or {}).get('trackIds') or []
            if isinstance(item, dict) and item.get('id')
        ][:NETEASE_TASTE_TRACK_CANDIDATE_LIMIT]
        if not track_ids:
            return []

        payload = await self._personalization_api_call(lambda: GetTrackDetail(track_ids))
        tracks: List[Dict[str, Any]] = []
        for song in (payload or {}).get('songs') or []:
            track = self._normalize_library_track(song)
            if not track or (not self._is_vip and track.get('fee') not in (0, 8, None)):
                continue
            tracks.append(track)
            if len(tracks) >= NETEASE_TASTE_TRACKS_PER_PLAYLIST:
                break
        self._playlist_tracks_cache[playlist_id] = (time.time(), tracks)
        return [dict(item) for item in tracks]

    async def _fetch_visible_playlists(self, user_id: int) -> List[Dict[str, Any]]:
        now = time.time()
        if (
            self._visible_playlists_user_id == user_id
            and self._visible_playlists_at > 0
            and now - self._visible_playlists_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS
        ):
            return [dict(item) for item in self._visible_playlists]

        async with self._visible_playlists_lock:
            now = time.time()
            if (
                self._visible_playlists_user_id == user_id
                and self._visible_playlists_at > 0
                and now - self._visible_playlists_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS
            ):
                return [dict(item) for item in self._visible_playlists]

            from pyncm_async.apis.user import GetUserPlaylists

            payload = await self._personalization_api_call(
                lambda: GetUserPlaylists(user_id, limit=NETEASE_PLAYLIST_LIST_LIMIT),
            )
            playlists = [
                {
                    'id': int(item['id']),
                    'name': str(item.get('name') or ''),
                    'special_type': item.get('specialType'),
                }
                for item in (payload or {}).get('playlist') or []
                if isinstance(item, dict) and item.get('id')
            ]
            self._visible_playlists = playlists
            self._visible_playlists_at = time.time()
            self._visible_playlists_user_id = user_id
            return [dict(item) for item in playlists]

    async def _build_taste_snapshot(self) -> Dict[str, Any] | None:
        """Build a bounded snapshot from liked songs, visible playlists and artists."""
        user_id = await self._get_personalization_user_id()
        if not user_id:
            return None

        from pyncm_async.apis.user import GetUserArtistSubs

        playlists = await self._fetch_visible_playlists(user_id)
        artists_raw = await self._personalization_api_call(
            lambda: GetUserArtistSubs(limit=NETEASE_TASTE_SUBSCRIPTION_LIMIT),
        )
        liked_playlist = next(
            (item for item in playlists if str(item.get('special_type') or '') == '5'),
            None,
        )
        liked_tracks = (
            await self._fetch_playlist_tracks(int(liked_playlist['id']))
            if liked_playlist else []
        )
        for track in liked_tracks:
            track['recommendation_source'] = 'liked'

        artists = list((artists_raw or {}).get('data') or (artists_raw or {}).get('artists') or [])
        return {
            'user_id': user_id,
            'nickname': self._account_profile.get('nickname', ''),
            'playlists': playlists,
            'liked_playlist_id': int(liked_playlist['id']) if liked_playlist else 0,
            'liked_tracks': liked_tracks,
            'liked_track_ids': {item['id'] for item in liked_tracks},
            'subscribed_artists': [
                {'id': item.get('id'), 'name': item.get('name', '')}
                for item in artists if isinstance(item, dict) and item.get('id')
            ],
        }

    async def _get_personalization_user_id(self) -> int:
        self._check_cookie_freshness()
        if not self._has_cookies:
            self._personalization_error_code = 'login_required'
            return 0
        if self._cookie_invalid:
            self._personalization_error_code = 'cookie_invalid'
            return 0
        if not self._vip_checked:
            await self._check_vip_status()
        if self._cookie_invalid:
            self._personalization_error_code = 'cookie_invalid'
            return 0
        user_id = int(self._account_profile.get('user_id') or 0)
        if not user_id:
            self._personalization_error_code = 'upstream_error'
        return user_id

    @staticmethod
    def _resolve_playlist(
        snapshot: Dict[str, Any],
        playlist_id: int | None,
        playlist_name: str,
    ) -> Dict[str, Any] | None:
        playlists = list(snapshot.get('playlists') or [])
        if playlist_id:
            return next(
                (item for item in playlists if int(item.get('id') or 0) == int(playlist_id)),
                None,
            )
        normalized_name = playlist_name.strip().casefold()
        if not normalized_name:
            return None
        matches = [
            item for item in playlists
            if str(item.get('name') or '').strip().casefold() == normalized_name
        ]
        return matches[0] if len(matches) == 1 else None

    async def get_daily_recommendations(self, user_id: int) -> List[Dict[str, Any]]:
        """Fetch the account's real daily songs at most once per local calendar day."""
        today = time.strftime('%Y-%m-%d')
        if (
            self._daily_recommend_tracks
            and self._daily_recommend_date == today
            and self._daily_recommend_user_id == user_id
        ):
            return [dict(item) for item in self._daily_recommend_tracks]
        if time.time() < self._daily_recommend_retry_after:
            self._personalization_error_code = self._daily_recommend_error_code
            return []

        async with self._daily_recommend_lock:
            if (
                self._daily_recommend_tracks
                and self._daily_recommend_date == today
                and self._daily_recommend_user_id == user_id
            ):
                return [dict(item) for item in self._daily_recommend_tracks]
            if time.time() < self._daily_recommend_retry_after:
                self._personalization_error_code = self._daily_recommend_error_code
                return []

            from pyncm_async.apis import WeapiCryptoRequest

            @WeapiCryptoRequest
            def GetDailyRecommendedSongs():
                return '/api/v3/discovery/recommend/songs', {}

            try:
                payload = await self._personalization_api_call(GetDailyRecommendedSongs)
            except Exception as exc:
                self._daily_recommend_error_code = (
                    'cookie_invalid' if self._cookie_invalid else 'upstream_error'
                )
                self._personalization_error_code = self._daily_recommend_error_code
                self._daily_recommend_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
                logger.warning(
                    "[%s] 每日推荐获取失败，已进入冷却: %s: %s",
                    self.platform_name,
                    type(exc).__name__,
                    exc,
                )
                return []

            songs = ((payload or {}).get('data') or {}).get('dailySongs') or []
            tracks: List[Dict[str, Any]] = []
            seen_ids = set()
            for song in songs:
                track = self._normalize_library_track(song)
                if not track or track['id'] in seen_ids:
                    continue
                if not self._is_vip and track.get('fee') not in (0, 8, None):
                    continue
                track['recommendation_source'] = 'daily'
                seen_ids.add(track['id'])
                tracks.append(track)

            if not tracks:
                self._daily_recommend_error_code = 'source_empty'
                self._personalization_error_code = self._daily_recommend_error_code
                self._daily_recommend_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
                return []
            self._daily_recommend_tracks = tracks
            self._daily_recommend_date = today
            self._daily_recommend_user_id = user_id
            self._daily_recommend_retry_after = 0.0
            self._daily_recommend_error_code = ''
            return [dict(item) for item in tracks]

    async def get_daily_playlist_recommendations(
        self,
        user_id: int,
    ) -> List[Dict[str, Any]]:
        """Fetch up to five tracks from the first playable daily playlist."""
        if self._cookie_invalid:
            self._personalization_error_code = 'cookie_invalid'
            return []
        today = time.strftime('%Y-%m-%d')
        if (
            self._daily_playlist_date == today
            and self._daily_playlist_user_id == user_id
        ):
            if not self._daily_playlist_tracks:
                self._personalization_error_code = self._daily_playlist_error_code
            return [dict(item) for item in self._daily_playlist_tracks]
        if time.time() < self._daily_playlist_retry_after:
            self._personalization_error_code = self._daily_playlist_error_code
            return []

        async with self._daily_playlist_lock:
            if (
                self._daily_playlist_date == today
                and self._daily_playlist_user_id == user_id
            ):
                if not self._daily_playlist_tracks:
                    self._personalization_error_code = self._daily_playlist_error_code
                return [dict(item) for item in self._daily_playlist_tracks]
            if time.time() < self._daily_playlist_retry_after:
                self._personalization_error_code = self._daily_playlist_error_code
                return []

            from pyncm_async.apis import WeapiCryptoRequest

            @WeapiCryptoRequest
            def GetDailyRecommendedPlaylists():
                return '/api/v1/discovery/recommend/resource', {}

            try:
                payload = await self._personalization_api_call(
                    GetDailyRecommendedPlaylists,
                )
            except Exception as exc:
                self._daily_playlist_error_code = (
                    'cookie_invalid' if self._cookie_invalid else 'upstream_error'
                )
                self._personalization_error_code = self._daily_playlist_error_code
                self._daily_playlist_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
                logger.warning(
                    "[%s] 每日推荐歌单获取失败，已进入冷却: %s: %s",
                    self.platform_name,
                    type(exc).__name__,
                    exc,
                )
                return []

            playlist = None
            tracks: List[Dict[str, Any]] = []
            candidate_error_code = ''
            for candidate in (payload or {}).get('recommend') or []:
                if not isinstance(candidate, dict) or not candidate.get('id'):
                    continue
                try:
                    candidate_tracks = await self._fetch_playlist_tracks(
                        int(candidate['id'])
                    )
                except Exception as exc:
                    if self._cookie_invalid:
                        candidate_error_code = 'cookie_invalid'
                        logger.warning(
                            "[%s] 候选歌单 %s 抓取时凭证失效，停止后续请求",
                            self.platform_name,
                            candidate.get('id'),
                        )
                        break
                    logger.warning(
                        "[%s] 候选歌单 %s 抓取失败，已跳过: %s",
                        self.platform_name,
                        candidate.get('id'),
                        exc,
                    )
                    continue
                if candidate_tracks:
                    playlist = candidate
                    tracks = candidate_tracks
                    break

            playlist_id = int(playlist['id']) if playlist else 0
            playlist_name = str((playlist or {}).get('name') or '').strip()
            daily_tracks: List[Dict[str, Any]] = []
            seen_ids = set()
            for track in tracks[:NETEASE_TASTE_TRACKS_PER_PLAYLIST]:
                if track.get('id') in seen_ids:
                    continue
                item = dict(track)
                item['recommendation_source'] = 'daily_playlist'
                item['playlist_id'] = playlist_id
                item['playlist_name'] = playlist_name
                seen_ids.add(item.get('id'))
                daily_tracks.append(item)

            self._daily_playlist_tracks = daily_tracks
            if daily_tracks:
                self._daily_playlist_date = today
                self._daily_playlist_user_id = user_id
                self._daily_playlist_retry_after = 0.0
                self._daily_playlist_error_code = ''
            else:
                self._daily_playlist_error_code = (
                    candidate_error_code or 'source_empty'
                )
                self._personalization_error_code = self._daily_playlist_error_code
                self._daily_playlist_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
            return [dict(item) for item in daily_tracks]

    async def get_taste_snapshot(self) -> Dict[str, Any] | None:
        self._check_cookie_freshness()
        if not self._has_cookies or self._cookie_invalid:
            return None
        now = time.time()
        if now < self._taste_snapshot_retry_after:
            return None
        if self._taste_snapshot and now - self._taste_snapshot_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS:
            return self._taste_snapshot
        async with self._taste_snapshot_lock:
            now = time.time()
            if now < self._taste_snapshot_retry_after:
                return None
            if self._taste_snapshot and now - self._taste_snapshot_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS:
                return self._taste_snapshot
            try:
                snapshot = await self._build_taste_snapshot()
            except Exception as exc:
                self._taste_snapshot_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
                logger.warning(f"[{self.platform_name}] 个性化音乐数据更新失败，已改用常规推荐: {type(exc).__name__}: {exc}")
                return None
            if snapshot:
                self._taste_snapshot = snapshot
                self._taste_snapshot_at = time.time()
                self._taste_snapshot_retry_after = 0.0
                logger.info(
                    "[%s] 个性化音乐数据已更新：可见歌单=%d，我喜欢=%d，收藏歌手=%d",
                    self.platform_name,
                    len(snapshot['playlists']),
                    len(snapshot['liked_tracks']),
                    len(snapshot['subscribed_artists']),
                )
            else:
                self._taste_snapshot_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
            return snapshot

    async def _fetch_exploration_tracks(
        self,
        snapshot: Dict[str, Any],
        keyword: str,
        limit: int,
    ) -> List[Dict[str, Any]]:
        artists = list(snapshot.get('subscribed_artists') or [])
        if not artists or limit <= 0:
            return []
        keyword_key = keyword.strip().casefold()
        now = time.time()
        if (
            self._exploration_tracks
            and self._exploration_keyword == keyword_key
            and now - self._exploration_tracks_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS
        ):
            tracks = list(self._exploration_tracks)
            random.shuffle(tracks)
            return tracks[:limit]
        if self._exploration_retry_keyword == keyword_key and now < self._exploration_retry_after:
            return []
        async with self._exploration_lock:
            now = time.time()
            if (
                self._exploration_tracks
                and self._exploration_keyword == keyword_key
                and now - self._exploration_tracks_at < NETEASE_TASTE_SNAPSHOT_TTL_SECONDS
            ):
                tracks = list(self._exploration_tracks)
                random.shuffle(tracks)
                return tracks[:limit]
            if self._exploration_retry_keyword == keyword_key and now < self._exploration_retry_after:
                return []
            matching = [
                item for item in artists
                if keyword_key and keyword_key in str(item.get('name') or '').casefold()
            ]
            artist = random.choice(matching or artists)
            from pyncm_async.apis.artist import GetArtistTracks

            try:
                payload = await self._personalization_api_call(
                    lambda: GetArtistTracks(
                        str(artist['id']),
                        limit=min(5, max(1, limit * 2)),
                        order='hot',
                    ),
                )
            except Exception:
                self._exploration_retry_after = (
                    time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
                )
                self._exploration_retry_keyword = keyword_key
                raise
            songs = (payload or {}).get('songs') or (payload or {}).get('hotSongs') or []
            familiar_ids = set(snapshot.get('liked_track_ids') or set())
            tracks: List[Dict[str, Any]] = []
            for song in songs:
                track = self._normalize_library_track(song)
                if not track or track['id'] in familiar_ids:
                    continue
                if not self._is_vip and track.get('fee') not in (0, 8, None):
                    continue
                track['recommendation_source'] = 'artist'
                tracks.append(track)
            self._exploration_tracks = tracks
            self._exploration_tracks_at = time.time()
            self._exploration_keyword = keyword_key
            self._exploration_retry_after = (
                0.0 if tracks else time.time() + NETEASE_PERSONALIZATION_RETRY_COOLDOWN_SECONDS
            )
            self._exploration_retry_keyword = '' if tracks else keyword_key
            random.shuffle(tracks)
            return tracks[:limit]

    async def personalized_recommendations(
        self,
        keyword: str = "",
        limit: int = 5,
        *,
        playlist_id: int | None = None,
        playlist_name: str = "",
        personalization_source: str = "auto",
    ) -> List[Dict[str, Any]]:
        """Return account candidates, optionally restricted to one visible playlist."""
        self._personalization_error_code = ''
        bounded_limit = max(1, int(limit))

        if playlist_id or playlist_name:
            user_id = await self._get_personalization_user_id()
            if not user_id:
                return []
            playlists = await self._fetch_visible_playlists(user_id)
            requested_playlist = self._resolve_playlist(
                {'playlists': playlists},
                playlist_id,
                playlist_name,
            )
            if not requested_playlist:
                normalized_name = playlist_name.strip().casefold()
                matching_names = [
                    item for item in playlists
                    if str(item.get('name') or '').strip().casefold() == normalized_name
                ]
                if not playlist_id and normalized_name and len(matching_names) > 1:
                    self._personalization_error_code = 'playlist_ambiguous'
                    return []
                logger.info(
                    "[%s] 指定歌单不存在，回退每日推荐歌单",
                    self.platform_name,
                )
                daily_playlist = await self.get_daily_playlist_recommendations(user_id)
                return (await self.filter_playable_tracks(daily_playlist))[:bounded_limit]
            tracks = await self._fetch_playlist_tracks(int(requested_playlist['id']))
            for track in tracks:
                track['recommendation_source'] = 'playlist'
                track['playlist_id'] = int(requested_playlist['id'])
                track['playlist_name'] = requested_playlist.get('name', '')
            random.shuffle(tracks)
            if not tracks:
                self._personalization_error_code = 'source_empty'
            return (await self.filter_playable_tracks(tracks))[:bounded_limit]

        if personalization_source == 'daily':
            user_id = await self._get_personalization_user_id()
            if not user_id:
                return []
            daily = await self.get_daily_recommendations(user_id)
            daily_error_code = self._personalization_error_code
            if self._cookie_invalid:
                self._personalization_error_code = 'cookie_invalid'
                return []
            daily_playlist = await self.get_daily_playlist_recommendations(user_id)
            daily_playlist_error_code = self._personalization_error_code
            combined_daily: List[Dict[str, Any]] = []
            seen_ids = set()
            for track in daily + daily_playlist:
                if track.get('id') in seen_ids:
                    continue
                seen_ids.add(track.get('id'))
                combined_daily.append(track)
            random.shuffle(combined_daily)
            if combined_daily:
                self._personalization_error_code = ''
            else:
                source_errors = (daily_error_code, daily_playlist_error_code)
                self._personalization_error_code = next(
                    (
                        code
                        for code in ('cookie_invalid', 'upstream_error', 'source_empty')
                        if code in source_errors
                    ),
                    'source_empty',
                )
            return (await self.filter_playable_tracks(combined_daily))[:bounded_limit]

        if personalization_source == 'liked':
            user_id = await self._get_personalization_user_id()
            if not user_id:
                return []
            playlists = await self._fetch_visible_playlists(user_id)
            liked_playlist = next(
                (item for item in playlists if str(item.get('special_type') or '') == '5'),
                None,
            )
            liked = (
                await self._fetch_playlist_tracks(int(liked_playlist['id']))
                if liked_playlist else []
            )
            for track in liked:
                track['recommendation_source'] = 'liked'
            random.shuffle(liked)
            if not liked:
                self._personalization_error_code = 'source_empty'
            return (await self.filter_playable_tracks(liked))[:bounded_limit]

        snapshot = await self.get_taste_snapshot()
        if not snapshot:
            return []

        candidate_limit = min(100, max(20, bounded_limit * 3))
        liked = list(snapshot.get('liked_tracks') or [])
        random.shuffle(liked)

        daily = await self.get_daily_recommendations(int(snapshot['user_id']))
        random.shuffle(daily)

        daily_playlist = await self.get_daily_playlist_recommendations(
            int(snapshot['user_id']),
        )
        random.shuffle(daily_playlist)

        try:
            artist = await self._fetch_exploration_tracks(
                snapshot,
                keyword,
                bounded_limit,
            )
        except Exception as exc:
            logger.warning(
                f"[{self.platform_name}] 收藏歌手候选获取失败，继续使用我喜欢和日推: {type(exc).__name__}"
            )
            artist = []

        keyword_key = keyword.strip().casefold()
        has_artist_hint = bool(
            keyword_key
            and any(
                keyword_key in str(item.get('name') or '').casefold()
                for item in snapshot.get('subscribed_artists') or []
            )
        )
        if has_artist_hint and artist:
            lead_source = 'artist'
        else:
            lead_source = NETEASE_PERSONALIZATION_SOURCE_ORDER[
                self._personalization_source_index % len(NETEASE_PERSONALIZATION_SOURCE_ORDER)
            ]
            self._personalization_source_index += 1
        source_order = [lead_source] + [
            source for source in ('liked', 'daily_playlist', 'daily', 'artist')
            if source != lead_source
        ]
        pools = {
            'liked': liked,
            'daily_playlist': daily_playlist,
            'daily': daily,
            'artist': artist,
        }
        combined: List[Dict[str, Any]] = []
        seen_ids = set()
        while len(combined) < candidate_limit and any(pools.values()):
            for source in source_order:
                pool = pools[source]
                while pool and pool[0].get('id') in seen_ids:
                    pool.pop(0)
                if not pool:
                    continue
                track = pool.pop(0)
                seen_ids.add(track.get('id'))
                combined.append(track)
                if len(combined) >= candidate_limit:
                    break
        if combined:
            self._personalization_error_code = ''
        return (await self.filter_playable_tracks(combined))[:bounded_limit]

    async def filter_playable_tracks(self, tracks: List[Dict[str, Any]], *, allow_unverified=False, raise_on_unavailable=False) -> List[Dict[str, Any]]:
        """Authorize tracks, optionally distinguishing an unavailable request from denials."""
        candidates = []
        seen_ids = set()
        for track in tracks[:100]:
            if not isinstance(track, dict):
                continue
            # Keep the stable local URL: short-lived CDN tokens are not song identities.
            try:
                path = urllib.parse.urlsplit(str(track.get('url') or '')).path
            except ValueError:
                continue
            prefix = '/api/music/play/netease/'
            song_id = path.removeprefix(prefix)
            if not path.startswith(prefix) or len(song_id) > 20 or not song_id.isascii() or not song_id.isdecimal():
                continue
            song_id = int(song_id)
            if song_id in seen_ids:
                continue
            seen_ids.add(song_id)
            candidates.append((song_id, track))
        if not candidates:
            return []

        # An unavailable authorization service does not erase public search
        # metadata. Recommendations always leave this fallback disabled.
        unverified = [{key: value for key, value in track.items() if key != '_audio_url'}
                      for _, track in candidates] if allow_unverified else []

        def unavailable():
            if raise_on_unavailable:
                raise MusicAuthorizationUnavailable('Music authorization unavailable')
            return unverified

        cookies = dict(self._cookies)
        cookie_mtime = self._cookie_file_mtime
        if await asyncio.to_thread(self._get_cookie_file_mtime) != cookie_mtime:
            return unavailable()
        try:
            response = await asyncio.wait_for(
                self.client.post(
                    'https://music.163.com/api/song/enhance/player/url',
                    # Match GetTrackAudio's default used by /api/music/play/netease.
                    data={'ids': json.dumps([song_id for song_id, _ in candidates]), 'br': 320000},
                    headers={'Cookie': '; '.join(f'{key}={value}' for key, value in cookies.items())},
                    timeout=5.0,
                ),
                timeout=6.0,
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or payload.get('code') != 200 or not isinstance(payload.get('data'), list):
                return unavailable()
            playable_urls = {}
            for item in payload['data']:
                if not isinstance(item, dict) or item.get('code') != 200:
                    continue
                if item.get('freeTrialInfo') is not None:
                    continue
                song_id = item.get('id')
                if not isinstance(song_id, int) or isinstance(song_id, bool):
                    continue
                try:
                    url = urllib.parse.urlsplit(str(item.get('url') or ''))
                except ValueError:
                    continue
                if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
                    continue
                playable_urls[song_id] = str(item['url'])
            current_mtime = await asyncio.to_thread(self._get_cookie_file_mtime)
            if self._cookies != cookies or self._cookie_file_mtime != cookie_mtime or current_mtime != cookie_mtime:
                return unavailable()
            return [{**track, '_audio_url': playable_urls[song_id]} for song_id, track in candidates if song_id in playable_urls]
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError):
            logger.debug('[%s] 音源授权检查失败，跳过本批候选', self.platform_name)
            return unavailable()

    async def search(self, keyword: str, limit: int = 1, *, allow_unverified=False) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        if not keyword:
            logger.debug(f"[{self.platform_name}] 因关键词为空而跳过")
            return []

        # Check cookie-file changes before every search so search and playback states stay consistent.
        await asyncio.to_thread(self._check_cookie_freshness)

        # Lazily check VIP status on first search or credential changes.
        if self._has_cookies and not self._vip_checked:
            await self._check_vip_status()


        logger.info(f"[{self.platform_name}] 正在搜索 (keyword_len={len(keyword or '')})")
        search_url = "https://music.163.com/api/search/get/web"
        search_limit = min(10, max(5, limit * 2))
        data = {'s': keyword, 'type': 1, 'offset': 0, 'limit': search_limit}
        
        try:
            # Search is public reading without account credentials; login is used only for personalized reads and playback authorization.
            response = await self.client.post(
                search_url,
                data=data,
                headers={'Cookie': ''},
                timeout=5.0,
            )
            response.raise_for_status()
            result = response.json()

            if result.get("code") != 200 or not result.get("result", {}).get("songs"):
                logger.warning(f"[{self.platform_name}] API 未返回有效歌曲: {result}")
                return []

            songs = result["result"]["songs"]
            if not songs:
                return []

            # VIP users get full access without fee filtering.
            if self._is_vip:
                found_songs = songs
                logger.info(f"[{self.platform_name}] VIP 会员身份，跳过 fee 过滤，保留完整搜索结果")
            else:
                found_songs = [song for song in songs if song.get("fee", 1) in (0, 8)]
                if self._has_cookies:
                    logger.info(f"[{self.platform_name}] 普通已登录用户，仅返回免费歌曲")
                if len(found_songs) < limit and len(songs) >= search_limit:
                    try:
                        fallback_data = {
                            **data,
                            'offset': search_limit,
                            'limit': 100 - search_limit,
                        }
                        fallback_response = await self.client.post(
                            search_url,
                            data=fallback_data,
                            headers={'Cookie': ''},
                            timeout=5.0,
                        )
                        fallback_response.raise_for_status()
                        fallback_result = fallback_response.json()
                        fallback_songs = (
                            fallback_result.get("result", {}).get("songs") or []
                            if fallback_result.get("code") == 200
                            else []
                        )
                        found_songs.extend(
                            song for song in fallback_songs
                            if song.get("fee", 1) in (0, 8)
                        )
                    except Exception as exc:
                        logger.warning(
                            "[%s] 补充搜索请求失败，沿用首页结果: %s",
                            self.platform_name,
                            exc,
                        )
            if not found_songs:
                return []

            final_results = []
            for song in found_songs:
                duration_seconds = _parse_duration_seconds(
                    song.get("duration") or song.get("dt"), milliseconds=True
                )
                if not _is_recommendable_duration(duration_seconds):
                    logger.info(
                        "[%s] 跳过超长候选: %s (%ss)",
                        self.platform_name, song.get("name", "未知曲目"), int(duration_seconds),
                    )
                    continue
                song_id = song.get("id")
                song_name = song.get("name", "未知曲目")
                artists = song.get("artists", [])
                artist_name = ' / '.join(
                    str(artist.get('name') or '').strip()
                    for artist in artists
                    if isinstance(artist, dict) and artist.get('name')
                ) or "未知"
                cover_url = _netease_album_cover(song.get("album"))
                # Use local proxy routes supporting VIP-song resolution redirects.
                audio_url = f"/api/music/play/netease/{song_id}"
                final_results.append(self._format_item(
                    name=song_name,
                    url=audio_url,
                    artist=artist_name,
                    cover=cover_url,
                    duration_seconds=duration_seconds,
                ))
            if allow_unverified:
                return (await self.filter_playable_tracks(final_results, allow_unverified=True))[:limit]
            return (await self.filter_playable_tracks(final_results))[:limit]

        except httpx.TimeoutException:
            logger.warning(f"[{self.platform_name}] 搜索超时 (keyword_len={len(keyword or '')})")
        except Exception as e:
            logger.error(f"[{self.platform_name}] 搜索失败 (keyword_len={len(keyword or '')}): {type(e).__name__}")
        
        return []


class QQMusicCrawler(BaseMusicCrawler):
    """QQ Music search and playable-stream resolver.

    QQ Music exposes search metadata and temporary playback URLs through its
    Musicu endpoint. Playback permissions are evaluated by QQ for every song,
    so a result is only returned after a non-empty, HTTPS ``purl`` is resolved.
    A locally imported QQ Music cookie is optional, but improves the range of
    tracks that can receive a playable URL.
    """

    _MUSICU_API = "https://u.y.qq.com/cgi-bin/musicu.fcg"
    _STREAM_FALLBACK_BASE = "https://dl.stream.qqmusic.qq.com/"
    _SEARCH_REQUEST_KEY = "music.search.SearchCgiService"

    def __init__(self):
        super().__init__("QQ音乐")
        self._cookies: Dict[str, str] = {}
        self._cookie_file_mtime = -1.0
        self._guid = str(random.randint(10_000_000, 99_999_999))
        self._refresh_cookies_if_needed(force=True)

    def _refresh_cookies_if_needed(self, *, force: bool = False) -> None:
        """Hot-reload optional QQ Music cookies without exposing their values."""
        try:
            from utils.cookies_login import COOKIE_FILES, load_cookies_from_file

            cookie_path = COOKIE_FILES.get("qqmusic")
            mtime = cookie_path.stat().st_mtime if cookie_path and cookie_path.exists() else 0.0
            if not force and mtime == self._cookie_file_mtime:
                return
            cookies = load_cookies_from_file("qqmusic")
            self._cookies = dict(cookies)
            self._cookie_file_mtime = mtime
            if cookies:
                self.client.headers.update({
                    "Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items()),
                    "Referer": "https://y.qq.com/",
                    "Origin": "https://y.qq.com",
                })
                logger.info("[%s] 已加载 QQ 音乐登录凭证", self.platform_name)
            else:
                self.client.headers.pop("Cookie", None)
                self.client.headers.pop("Referer", None)
                self.client.headers.pop("Origin", None)
        except Exception as exc:
            logger.warning("[%s] 加载 QQ 音乐凭证失败，继续使用公开访问: %s", self.platform_name, type(exc).__name__)

    def _uin(self) -> str:
        """Return the numeric QQ UIN expected by Musicu, or ``0`` anonymously."""
        raw_uin = str(self._cookies.get("uin") or self._cookies.get("p_uin") or "0")
        return raw_uin.lstrip("o") if raw_uin.lstrip("o").isdigit() else "0"

    async def _resolve_playable_url(self, song_mid: str, media_mid: str = "") -> str:
        """Ask QQ Music for a short-lived direct URL; return empty when unavailable."""
        stream_mid = media_mid.strip() or song_mid
        payload = {
            "comm": {
                "ct": 24,
                "cv": 0,
                "uin": self._uin(),
                "format": "json",
                "platform": "yqq.json",
                "needNewCode": 1,
            },
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "guid": self._guid,
                    "songmid": [song_mid],
                    "songtype": [0],
                    "filename": [f"C400{stream_mid}.m4a"],
                    "uin": self._uin(),
                    "loginflag": 1,
                    "platform": "20",
                },
            },
        }
        try:
            response = await self.client.post(self._MUSICU_API, json=payload)
            response.raise_for_status()
            data = response.json()
            response_data = (data.get("req_0") or {}).get("data") or {}
            stream_info = (response_data.get("midurlinfo") or [{}])[0] or {}
            purl = str(stream_info.get("purl") or "")
            if not purl:
                return ""
            base_url = next(
                (
                    str(url)
                    for url in (response_data.get("sip") or [])
                    if isinstance(url, str) and url.startswith("https://")
                ),
                self._STREAM_FALLBACK_BASE,
            )
            url = urllib.parse.urljoin(base_url, purl)
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme != "https" or not parsed.hostname or url.lower().split("?", 1)[0].endswith(".m3u8"):
                return ""
            return url
        except (httpx.HTTPError, TypeError, ValueError, KeyError, IndexError) as exc:
            logger.debug("[%s] 曲目 %s 无法解析播放地址: %s", self.platform_name, song_mid, type(exc).__name__)
            return ""

    async def search(self, keyword: str = "", limit: int = 1) -> List[Dict[str, Any]]:
        keyword = keyword.strip()
        if not keyword:
            return []
        self._refresh_user_agent()
        self._refresh_cookies_if_needed()
        logger.info("[%s] 正在搜索 (keyword_len=%d)", self.platform_name, len(keyword or ""))
        payload = {
            self._SEARCH_REQUEST_KEY: {
                "module": self._SEARCH_REQUEST_KEY,
                "method": "DoSearchForQQMusicDesktop",
                "param": {
                    "query": keyword,
                    "page_num": 1,
                    "num_per_page": min(max(limit * 3, 5), 50),
                    "search_type": 0,
                },
            },
        }
        try:
            response = await self.client.post(self._MUSICU_API, json=payload)
            response.raise_for_status()
            data = response.json()
            # The current endpoint normally echoes the service name as the
            # response key.  ``req_0`` is retained for old deployments which
            # still use the batched Musicu envelope.
            response_entry = data.get(self._SEARCH_REQUEST_KEY) or data.get("req_0") or {}
            response_data = response_entry.get("data") or {}
            response_body = response_data.get("body") or {}
            songs = (response_body.get("song") or {}).get("list") or []
            candidates = []
            for song in songs:
                song_mid = str(song.get("mid") or "").strip()
                duration_seconds = _parse_duration_seconds(song.get("interval"))
                if not song_mid or not _is_recommendable_duration(duration_seconds):
                    continue
                media_mid = str((song.get("file") or {}).get("media_mid") or song_mid).strip()
                candidates.append((song, song_mid, media_mid, duration_seconds))
                if len(candidates) >= limit * 3:
                    break

            resolved_urls = await asyncio.gather(
                *(self._resolve_playable_url(song_mid, media_mid) for _, song_mid, media_mid, _ in candidates),
                return_exceptions=True,
            )
            results = []
            for (song, _song_mid, _media_mid, duration_seconds), audio_url in zip(candidates, resolved_urls):
                if not isinstance(audio_url, str) or not audio_url:
                    continue
                singers = song.get("singer") or []
                artist = " / ".join(
                    str(singer.get("name") or "").strip()
                    for singer in singers
                    if isinstance(singer, dict) and singer.get("name")
                ) or "未知艺术家"
                album_mid = str((song.get("album") or {}).get("mid") or "").strip()
                cover = (
                    f"https://y.qq.com/music/photo_new/T002R300x300M000{album_mid}.jpg"
                    if album_mid else ""
                )
                results.append(self._format_item(
                    name=str(song.get("name") or "未知曲目"),
                    url=audio_url,
                    artist=artist,
                    cover=cover,
                    duration_seconds=duration_seconds,
                ))
                if len(results) >= limit:
                    break
            return results
        except httpx.TimeoutException:
            logger.warning("[%s] 搜索超时 (keyword_len=%d)", self.platform_name, len(keyword or ""))
        except (httpx.HTTPError, TypeError, ValueError, KeyError) as exc:
            logger.warning("[%s] 搜索失败 (keyword_len=%d): %s", self.platform_name, len(keyword or ""), type(exc).__name__)
        return []


class SoundCloudCrawler(BaseMusicCrawler):
    """
    SoundCloud crawler, dynamically fetching the auth token automatically
    """
    def __init__(self):
        super().__init__("SoundCloud")
        self.client_id = None

    async def _get_dynamic_client_id(self):
        """
        Dynamically extract the latest client_id from SoundCloud's JS scripts
        """
        if self.client_id:
            return self.client_id
        
        try:
            res = await self.client.get("https://soundcloud.com/")
            # Find all homepage JS scripts with a regex tolerant of unrelated attribute changes.
            scripts = re.findall(r'<script[^>]*src="([^"]+)"[^>]*>', res.text)
            # Accept future query parameters such as xxx.js?v=123.
            scripts = [s for s in scripts if s.split('?')[0].endswith('.js')]
            # Tokens usually occur in the final scripts; scan in reverse, limited to the latest ten to avoid excessive overhead.
            for js_url in reversed(scripts[-10:]):
                try:
                    js_res = await self.client.get(js_url)
                    # Match 32-character client_id with regex.
                    match = re.search(r'client_id:"([^"]{32})"', js_res.text)
                    if match:
                        self.client_id = match.group(1)
                        logger.info(f"[{self.platform_name}] 成功动态获取 Client ID")
                        return self.client_id
                except Exception as inner_e:
                    logger.debug(f"[{self.platform_name}] 跳过无法访问的 JS 文件 ({js_url}): {inner_e}")
                    continue  # Skip a failed file and inspect the next.
                    
        except Exception as e:
            logger.warning(f"[{self.platform_name}] 动态获取 Client ID 失败: {e}")
        
        return None

    async def search(self, keyword: str = "lofi", limit: int = 1) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        logger.info(f"[{self.platform_name}] 正在搜索 (keyword_len={len(keyword or '')})")
        
        # Retry at most twice to handle sudden token expiry.
        for attempt in range(2):
            client_id = await self._get_dynamic_client_id()
            
            if not client_id:
                logger.warning(f"[{self.platform_name}] 无法获取有效的 Client ID，跳过搜索")
                return []
            
            try:
                search_url = "https://api-v2.soundcloud.com/search/tracks"
                params = {
                    'q': keyword,
                    'limit': min(limit * 3, 50),
                    'client_id': client_id,
                }
                
                response = await self.client.get(search_url, params=params)
                
                if response.status_code in [401, 403]:
                    logger.warning(f"[{self.platform_name}] API 认证失败 (尝试 {attempt+1}/2)，清空 Token 准备重试")
                    self.client_id = None  # Core mechanism: clear the expired token.
                    continue               # Immediately continue the loop to obtain a fresh homepage token.
                
                if response.status_code != 200:
                    return []
                
                data = response.json()
                collection = data.get('collection', [])
                
                if not collection:
                    return []

                async def fetch_stream_url(track, client_id):
                    try:
                        title = track.get('title', '未知曲目')
                        artist = track.get('user', {}).get('username', '未知艺术家')
                        duration_seconds = _parse_duration_seconds(track.get('duration'), milliseconds=True)
                        if not _is_recommendable_duration(duration_seconds):
                            logger.info(
                                "[%s] 跳过超长候选: %s (%ss)",
                                self.platform_name, title, int(duration_seconds),
                            )
                            return None
                        
                        transcodings = track.get('media', {}).get('transcodings', [])
                        if not transcodings:
                            return None

                        # Chromium/APlayer's plain <audio> path cannot play SoundCloud's
                        # encrypted HLS/CBCS playlists. Only accept progressive endpoints;
                        # returning no candidate lets the recommendation pipeline try the
                        # next track instead of surfacing a guaranteed playback failure.
                        progressive = [
                            item for item in transcodings
                            if (item.get('format') or {}).get('protocol') == 'progressive'
                        ]
                        if not progressive:
                            return None
                        mp3_progressive = [
                            item for item in progressive
                            if (item.get('format') or {}).get('mime_type') == 'audio/mpeg'
                        ]
                        selected_transcoding = (mp3_progressive or progressive)[0]
                        stream_api = selected_transcoding.get('url')
                        if not stream_api:
                            return None
                        
                        stream_res = await self.client.get(f"{stream_api}?client_id={client_id}")
                        # Check status codes so 429/500 responses cannot crash .json() parsing.
                        if stream_res.status_code != 200:
                            return None
                        real_audio_url = stream_res.json().get('url')
                        
                        if not real_audio_url:
                            return None
                        try:
                            resolved_path = urllib.parse.urlparse(real_audio_url).path.lower()
                        except (TypeError, ValueError):
                            return None
                        if resolved_path.endswith('.m3u8'):
                            return None
                        
                        cover_url = track.get('artwork_url') or ''
                        if cover_url:
                            cover_url = cover_url.replace('-large', '-t500x500')

                        return self._format_item(
                            name=title,
                            url=real_audio_url,
                            artist=artist,
                            cover=cover_url,
                            duration_seconds=duration_seconds,
                        )
                    except Exception as e:
                        logger.debug(f"[{self.platform_name}] 解析音频流内部错误: {e}")
                        return None

                stream_tasks = [fetch_stream_url(track, client_id) for track in collection[:limit * 3]]
                stream_results = await asyncio.gather(*stream_tasks, return_exceptions=True)
                
                # Filter valid results and take the first limit entries.
                valid_results = [r for r in stream_results if isinstance(r, dict)]
                results = valid_results[:limit]
                return results # On success, return immediately and leave the retry loop.

            except Exception as e:
                logger.error(f"[{self.platform_name}] 搜索失败 (keyword_len={len(keyword or '')}): {type(e).__name__}")
                break # Network/parsing failures unrelated to permissions need no retry; exit directly.
        
        return []


class iTunesCrawler(BaseMusicCrawler):
    """
    iTunes/Apple Music crawler, for searching popular music.
    """
    def __init__(self):
        super().__init__("iTunes")
        self.api_base = "https://itunes.apple.com"

    async def search(self, keyword: str = "lofi", limit: int = 1) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        logger.info(f"[{self.platform_name}] 正在搜索 (keyword_len={len(keyword or '')})")
        
        try:
            search_url = f"{self.api_base}/search"
            params = {
                'term': keyword,
                'media': 'music',
                'entity': 'song',
                'limit': min(limit * 3, 50)
            }
            
            response = await self.client.get(search_url, params=params)
            response.raise_for_status()
            data = response.json()
            
            if not data or not data.get('results'):
                logger.warning(f"[{self.platform_name}] 未找到相关曲目 (keyword_len={len(keyword or '')})")
                return []

            results = []
            # Expand the candidate window to improve success rates.
            for track in data['results'][:limit * 3]:
                title = track.get('trackName', '未知曲目')
                artist = track.get('artistName', '未知艺术家')
                preview_url = track.get('previewUrl')
                duration_seconds = _parse_duration_seconds(track.get('trackTimeMillis'), milliseconds=True)
                if not _is_recommendable_duration(duration_seconds):
                    logger.info(
                        "[%s] 跳过超长候选: %s (%ss)",
                        self.platform_name, title, int(duration_seconds),
                    )
                    continue
                # iTunes covers include a bb suffix; fix replacement logic to obtain high-resolution images.
                cover_url = track.get('artworkUrl100', '').replace('100x100bb', '600x600bb')
                
                if preview_url:
                    results.append(self._format_item(
                        name=title,
                        url=preview_url,
                        artist=artist,
                        cover=cover_url,
                        duration_seconds=duration_seconds,
                    ))
                    if len(results) >= limit:
                        break
            
            return results

        except httpx.TimeoutException:
            logger.warning(f"[{self.platform_name}] 搜索超时 (keyword_len={len(keyword or '')})")
        except Exception as e:
            logger.error(f"[{self.platform_name}] 搜索失败 (keyword_len={len(keyword or '')}): {type(e).__name__}")
        
        return []

class MusopenCrawler(BaseMusicCrawler):
    """
    Musopen classical-music crawler, providing background music when no clear keyword exists.
    """
    def __init__(self):
        super().__init__("Musopen")

    async def search(self, keyword: str = "", limit: int = 1) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        logger.info(f"[{self.platform_name}] 正在获取免版权古典音乐... keyword_len={len(keyword or '')}")
        
        # Keyword-to-page mapping.
        raw_keyword_map = {
            'chopin': 'https://musopen.org/music/43-nocturnes-op-9/',
            'nocturne': 'https://musopen.org/music/43-nocturnes-op-9/',
            '夜曲': 'https://musopen.org/music/43-nocturnes-op-9/',
            '肖邦': 'https://musopen.org/music/43-nocturnes-op-9/',
            'debussy': 'https://musopen.org/music/801-claire-de-lune/',
            'claire de lune': 'https://musopen.org/music/801-claire-de-lune/',
            '月光': 'https://musopen.org/music/801-claire-de-lune/',
            '德彪西': 'https://musopen.org/music/801-claire-de-lune/',
            'vivaldi': 'https://musopen.org/music/449-the-four-seasons/',
            'four seasons': 'https://musopen.org/music/449-the-four-seasons/',
            '四季': 'https://musopen.org/music/449-the-four-seasons/',
            '维瓦尔第': 'https://musopen.org/music/449-the-four-seasons/',
            'beethoven': 'https://musopen.org/music/707-symphony-no-5-in-c-minor-op-67/',
            'symphony no.5': 'https://musopen.org/music/707-symphony-no-5-in-c-minor-op-67/',
            '第五交响曲': 'https://musopen.org/music/707-symphony-no-5-in-c-minor-op-67/',
            '贝多芬': 'https://musopen.org/music/707-symphony-no-5-in-c-minor-op-67/',
            'mozart': 'https://musopen.org/music/466-eine-kleine-nachtmusik/',
            'Eine Kleine Nachtmusik': 'https://musopen.org/music/466-eine-kleine-nachtmusik/',
            '小夜曲': 'https://musopen.org/music/466-eine-kleine-nachtmusik/',
            '莫扎特': 'https://musopen.org/music/466-eine-kleine-nachtmusik/',
            'bach': 'https://musopen.org/music/25172-cello-suite-no-1-in-g-major-bwv-1007/',
            'cello suite': 'https://musopen.org/music/25172-cello-suite-no-1-in-g-major-bwv-1007/',
            '巴赫': 'https://musopen.org/music/25172-cello-suite-no-1-in-g-major-bwv-1007/',
            'classical': 'https://musopen.org/music/43-nocturnes-op-9/',
            '古典': 'https://musopen.org/music/43-nocturnes-op-9/',
            'piano': 'https://musopen.org/music/43-nocturnes-op-9/',
            '钢琴': 'https://musopen.org/music/43-nocturnes-op-9/',
        }
        keyword_map = {k.lower(): v for k, v in raw_keyword_map.items()}
        
        # Random fallback pages.
        music_pages = [
            'https://musopen.org/music/43-nocturnes-op-9/',
            'https://musopen.org/music/801-claire-de-lune/',
            'https://musopen.org/music/449-the-four-seasons/'
        ]
        
        # Select a page by keyword.
        if keyword:
            keyword_lower = keyword.lower().strip()
            url = keyword_map.get(keyword_lower)
            if not url:
                # Try fuzzy matching.
                for key, page in keyword_map.items():
                    if key in keyword_lower or keyword_lower in key:
                        url = page
                        break
            if url:
                logger.info(f"[{self.platform_name}] 匹配到关键词 (keyword_len={len(keyword or '')}) -> {url}")
            else:
                logger.info(f"[{self.platform_name}] 关键词未匹配 (keyword_len={len(keyword or '')})，返回空结果以触发其他源兜底")
                return []
        else:
            url = random.choice(music_pages)
            logger.info(f"[{self.platform_name}] 无关键词，随机选择: {url}")

        try:
            search_term = {
                'https://musopen.org/music/43-nocturnes-op-9/': 'Chopin',
                'https://musopen.org/music/801-claire-de-lune/': 'Debussy',
                'https://musopen.org/music/449-the-four-seasons/': 'Vivaldi',
                'https://musopen.org/music/707-symphony-no-5-in-c-minor-op-67/': 'Beethoven',
                'https://musopen.org/music/466-eine-kleine-nachtmusik/': 'Mozart',
                'https://musopen.org/music/25172-cello-suite-no-1-in-g-major-bwv-1007/': 'Bach',
            }.get(url, keyword)
            pieces = []
            try:
                search_response = await self.client.get(
                    'https://api.musopen.org/v2/search/',
                    params={'query': search_term},
                )
                search_response.raise_for_status()
                pieces = [
                    item for item in search_response.json().get('results', [])
                    if item.get('entity') == 'piece' and item.get('id')
                ]
            except (httpx.HTTPError, AttributeError, TypeError, ValueError) as exc:
                logger.warning(
                    "[%s] API 搜索失败，尝试页面兜底: %s",
                    self.platform_name,
                    type(exc).__name__,
                )
            results = []
            for piece in pieces[:limit * 3]:
                try:
                    recordings_response = await self.client.get(
                        f"https://api.musopen.org/v2/pieces/{piece['id']}/recordings/"
                    )
                    recordings_response.raise_for_status()
                except httpx.HTTPError as exc:
                    logger.warning(
                        "[%s] 曲目 %s 的录音接口失败，继续尝试其他曲目: %s",
                        self.platform_name,
                        piece['id'],
                        type(exc).__name__,
                    )
                    continue
                for recording in recordings_response.json().get('results', []):
                    audio_url = recording.get('fileurl')
                    duration_seconds = _parse_duration_seconds(recording.get('length'))
                    if not audio_url or not _is_recommendable_duration(duration_seconds):
                        continue
                    performer = recording.get('performer') or {}
                    results.append(self._format_item(
                        name=recording.get('title') or piece.get('title') or '古典曲目',
                        url=audio_url,
                        artist=performer.get('name') or piece.get('description') or '古典音乐',
                        cover=piece.get('image') or '',
                        duration_seconds=duration_seconds,
                    ))
                    if len(results) >= limit:
                        return results

            if results:
                return results

            logger.warning(f"[{self.platform_name}] API 未找到与 '{search_term}' 相关的可播放录音，尝试页面兜底")
            response = await self.client.get(url)
            response.raise_for_status()
            # === Musopen cover retrieval ===
            soup = await asyncio.to_thread(_get_beautifulsoup(), response.text, 'lxml')
            cover_url = ""
            
            # 1. Extract the head's Open Graph image, usually the clearest original cover or portrait.
            og_image = soup.find('meta', property='og:image')
            if og_image and og_image.get('content'):
                cover_url = og_image['content']
                
            # 2. Fallback: find album thumbnails in the page.
            if not cover_url:
                main_img = soup.find('img', class_='composer-illustration') or soup.find('img', class_='work-illustration')
                if main_img and main_img.get('src'):
                    cover_url = main_img['src']
            # ===================================
            # Capture full URLs before filtering audio links with regex, preserving authorization parameters such as Expires.
            candidate_urls = re.findall(r'https?://[^\s"\'<>\[\]]+', response.text)
            audio_links = [
                u for u in candidate_urls
                if re.search(r'\.(?:mp3|m4a)(?:$|[?&])', u, re.IGNORECASE)
            ]
            unique_links = list(set(audio_links))
            
            if not unique_links:
                logger.warning(f"[{self.platform_name}] 在页面 {url} 未找到音频链接")
                return []

            random.shuffle(unique_links)
            results = []
            for link in unique_links[:limit]:
                # Try deriving the track name from the link's filename.
                try:
                    if 'filename=' in link:
                        filename_part = link.split('filename=')[-1].split('&')[0]
                        real_name = urllib.parse.unquote_plus(filename_part).replace('.mp3', '').replace('.m4a', '')
                    else:
                        # Fall back to the path's filename.
                        path_part = link.split('/')[-1].split('?')[0]
                        real_name = urllib.parse.unquote_plus(path_part).replace('.mp3', '').replace('.m4a', '') or "古典曲目"
                except Exception:
                    real_name = "古典曲目"
                # Pass the cover argument.
                results.append(self._format_item(name=real_name, url=link, artist="古典音乐", cover=cover_url))
            return results

        except httpx.TimeoutException:
            logger.warning(f"[{self.platform_name}] 访问 {url} 超时")
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "[%s] 访问 %s 被拒绝（HTTP %s）",
                self.platform_name,
                url,
                exc.response.status_code,
            )
        except Exception as e:
            logger.error(f"[{self.platform_name}] 抓取失败: {type(e).__name__}")
        
        return []

class FMACrawler(BaseMusicCrawler):
    """
    FMA (Free Music Archive) crawler, for searching royalty-free music.
    """
    def __init__(self):
        super().__init__("FMA")

    async def search(self, keyword: str = "piano", limit: int = 1) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        logger.info(f"[{self.platform_name}] 正在搜索 (keyword_len={len(keyword or '')})")
        
        # Separate the base URL from query parameters.
        search_url = 'https://freemusicarchive.org/search/'
        params = {
            'adv': '1',
            'quicksearch': keyword
        }
        
        try:
            # Let httpx safely encode URLs automatically.
            response = await self.client.get(search_url, params=params)
            response.raise_for_status()
            soup = await asyncio.to_thread(_get_beautifulsoup(), response.text, 'lxml')

            # FMA stores track information in data-track-info attributes.
            play_items = soup.find_all(attrs={"data-track-info": True})
            
            if not play_items:
                logger.warning(f"[{self.platform_name}] 未找到相关曲目 (keyword_len={len(keyword or '')})")
                return []

            results = []
            # Expand the candidate window so early corrupt records cannot starve valid results.
            for item in play_items[:limit * 5]:
                try:
                    # Catch per-entry JSON errors so one malformed item cannot abort the whole search.
                    track_info = json.loads(item['data-track-info'])
                except (json.JSONDecodeError, KeyError):
                    logger.debug(f"[{self.platform_name}] 跳过格式异常的音轨数据")
                    continue
                
                title = track_info.get('title', '未知FMA曲目')
                artist = track_info.get('artistName', '未知FMA艺术家')
                audio_url = track_info.get('playbackUrl')
                duration_seconds = _parse_duration_seconds(
                    track_info.get('duration') or track_info.get('durationText')
                )
                if not _is_recommendable_duration(duration_seconds):
                    logger.info(
                        "[%s] 跳过超长候选: %s (%ss)",
                        self.platform_name, title, int(duration_seconds),
                    )
                    continue

                # === FMA cover retrieval ===
                cover_url = ""
                # 1. Try extracting from hidden JSON data.
                if track_info.get('imageFileUrl'):
                    cover_url = track_info['imageFileUrl']
                elif track_info.get('image'):
                    cover_url = track_info['image']
                
                # 2. If JSON has no image, traverse DOM ancestors for a thumbnail.
                if not cover_url:
                    # Find the parent card containing this song.
                    card = item.find_parent('div', class_=re.compile(r'play-item|row|col'))
                    if card:
                        img = card.find('img')
                        if img:
                            # Support modern frontend lazy-loading conventions.
                            cover_url = img.get('src') or img.get('data-src', '')
                
                # 3. Filter decorative SVG icons, retaining actual album art.
                if cover_url and (cover_url.endswith('.svg') or 'icon' in cover_url.lower()):
                    cover_url = ""
                # =============================
                if audio_url:
                    results.append(self._format_item(
                        name=title,
                        url=audio_url,
                        artist=artist,
                        cover=cover_url,
                        duration_seconds=duration_seconds,
                    ))
                    # Exit once limit results are collected.
                    if len(results) >= limit:
                        break
            return results

        except httpx.TimeoutException:
            logger.warning(f"[{self.platform_name}] 搜索超时 (keyword_len={len(keyword or '')})")
        except Exception as e:
            logger.error(f"[{self.platform_name}] 搜索失败 (keyword_len={len(keyword or '')}): {type(e).__name__}")
        
        return []

class BandcampCrawler(BaseMusicCrawler):
    """
    Bandcamp indie-music crawler, extremely well suited for lofi, ambient and game fan OSTs.
    """
    def __init__(self):
        super().__init__("Bandcamp")

    @staticmethod
    def _normalize_autocomplete_url(value: str) -> str:
        """Repair the duplicated host prefix emitted for some album results."""
        first = value.find('https://')
        second = value.find('https://', first + 1)
        return value[second:] if second >= 0 else value

    async def search(self, keyword: str = "lofi", limit: int = 1) -> List[Dict[str, Any]]:
        self._refresh_user_agent()
        logger.info(f"[{self.platform_name}] 正在搜索 (keyword_len={len(keyword or '')})")
        results = []

        async def fetch_track(target_url: str):
            try:
                track_res = await self.client.get(target_url)
                if track_res.status_code != 200:
                    return None
                track_soup = await asyncio.to_thread(_get_beautifulsoup(), track_res.text, 'lxml')
                script_data = track_soup.find('script', attrs={'data-tralbum': True})
                if not script_data:
                    return None

                tralbum = json.loads(script_data['data-tralbum'])
                tracks = tralbum.get('trackinfo', [])
                if not tracks or not tracks[0].get('file') or 'mp3-128' not in tracks[0]['file']:
                    return None

                audio_url = tracks[0]['file']['mp3-128']
                title = tracks[0].get('title', '独立曲目')
                artist = tralbum.get('artist', 'Bandcamp 艺术家')
                duration_seconds = _parse_duration_seconds(tracks[0].get('duration'))
                if not _is_recommendable_duration(duration_seconds):
                    logger.info(
                        "[%s] 跳过超长候选: %s (%ss)",
                        self.platform_name, title, int(duration_seconds),
                    )
                    return None

                cover_art = track_soup.find('a', class_='popupImage')
                cover_url = cover_art.get('href', '') if cover_art else ''
                return self._format_item(
                    name=title,
                    url=audio_url,
                    artist=artist,
                    cover=cover_url,
                    duration_seconds=duration_seconds,
                )
            except Exception as e:
                logger.debug(f"[{self.platform_name}] 获取曲目失败: {e}")
                return None

        try:
            autocomplete = None
            try:
                autocomplete_url = 'https://bandcamp.com/api/fuzzysearch/2/app_autocomplete'
                autocomplete = await self.client.get(autocomplete_url, params={'q': keyword})
            except httpx.HTTPError as exc:
                logger.warning(
                    "[%s] 自动补全请求失败，尝试 HTML 搜索兜底: %s",
                    self.platform_name,
                    type(exc).__name__,
                )
            if autocomplete is not None and autocomplete.status_code == 200:
                try:
                    autocomplete_items = autocomplete.json().get('results') or []
                except (AttributeError, ValueError):
                    autocomplete_items = []
                candidate_urls = []
                for item in autocomplete_items:
                    if item.get('type') not in {'a', 't'}:
                        continue
                    target_url = self._normalize_autocomplete_url(str(item.get('url') or ''))
                    if target_url.startswith('https://') and target_url not in candidate_urls:
                        candidate_urls.append(target_url)
                    if len(candidate_urls) >= limit * 5:
                        break
                if candidate_urls:
                    random.shuffle(candidate_urls)
                    track_results = await asyncio.gather(
                        *(fetch_track(url) for url in candidate_urls[:limit * 3]),
                        return_exceptions=True,
                    )
                    results = [track for track in track_results if isinstance(track, dict)][:limit]
                    if results:
                        return results

            # Legacy HTML search remains as a compatibility fallback.
            url = 'https://bandcamp.com/search'
            params = {'q': keyword, 'item_type': 't'}
            
            response = await self.client.get(url, params=params) # httpx encodes automatically.
            if response.status_code != 200:
                return []

            soup = await asyncio.to_thread(_get_beautifulsoup(), response.text, 'lxml')
            if soup.title and soup.title.get_text(strip=True) == 'Client Challenge':
                logger.warning(f"[{self.platform_name}] 搜索页触发 Client Challenge")
                return []
            
            # Search-result links are inside .heading a.
            items = soup.select('.heading a')
            if not items:
                logger.warning(f"[{self.platform_name}] 未找到相关曲目 (keyword_len={len(keyword or '')})")
                return []
            
            # Shuffle only the first N candidates to preserve broad search relevance.
            top_items = items[:limit * 5]
            random.shuffle(top_items)
            
            track_tasks = [
                fetch_track(item.get('href', '').split('?')[0])
                for item in top_items[:limit * 3]
                if item.get('href', '').startswith('http')
            ]
            track_results = await asyncio.gather(*track_tasks, return_exceptions=True)
            
            for track in track_results:
                if isinstance(track, dict) and len(results) < limit:
                    results.append(track)
        except httpx.TimeoutException:
            logger.warning(f"[{self.platform_name}] 搜索超时 (keyword_len={len(keyword or '')})")
        except Exception as e:
            logger.error(f"[{self.platform_name}] 抓取失败: {type(e).__name__}")
            
        return results

# =======================================================
# Global crawler instances: httpx connection pooling improves speed by 30%.
# Lazy initialization on first access avoids creating AsyncClient during module import.
# =======================================================
_crawlers_cache = None

def get_crawlers() -> Dict[str, BaseMusicCrawler]:
    global _crawlers_cache
    if _crawlers_cache is None:
        _crawlers_cache = {
            'netease': NeteaseCrawler(),
            'qqmusic': QQMusicCrawler(),
            'fma': FMACrawler(),
            'musopen': MusopenCrawler(),
            'soundcloud': SoundCloudCrawler(),
            'itunes': iTunesCrawler(),
            'bandcamp': BandcampCrawler(),
        }
    return _crawlers_cache

def get_music_crawlers() -> Dict[str, BaseMusicCrawler]:
    """Lazy-loading accessor for music crawler instances"""
    return get_crawlers()

async def close_all_crawlers():
    """
    Close all global crawler instances together, releasing connection-pool resources.
    Recommended at service shutdown (e.g. main_server.on_shutdown).
    """
    global _crawlers_cache
    if _crawlers_cache is None:
        logger.info("音乐爬虫未初始化，无需关闭")
        return
    
    logger.info("正在关闭所有音乐爬虫实例...")
    crawlers = _crawlers_cache
    if crawlers:
        # return_exceptions=True ensures one crawler's close failure cannot interrupt overall cleanup.
        results = await asyncio.gather(
            *[crawler.close() for crawler in crawlers.values()], 
            return_exceptions=True
        )
        # Inspect close failures and log without raising.
        for i, res in enumerate(results):
            if isinstance(res, Exception):
                logger.warning(f"关闭第 {i+1} 个爬虫实例时发生异常: {res}")
                
    _crawlers_cache = None
    logger.info("所有音乐爬虫实例已清理完毕")

# =======================================================
# 4. Main scheduler.
# =======================================================

def _sample_distinct_background_sources(
    style_options: List[tuple[str, str | None]],
    limit: int = 3,
) -> List[tuple[str, str | None]]:
    """Pick at most one randomized style from each selected provider."""
    styles_by_source: Dict[str, List[str | None]] = {}
    for source, keyword in style_options:
        styles_by_source.setdefault(source, []).append(keyword)

    selected_sources = random.sample(
        list(styles_by_source),
        min(limit, len(styles_by_source)),
    )
    return [
        (source, random.choice(styles_by_source[source]))
        for source in selected_sources
    ]


def _interleave_music_result_groups(
    result_groups: List[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Round-robin provider results so early playback fallbacks stay independent."""
    if not result_groups:
        return []

    interleaved: List[Dict[str, Any]] = []
    for index in range(max(len(group) for group in result_groups)):
        for group in result_groups:
            if index < len(group):
                interleaved.append(group[index])
    return interleaved


async def fetch_music_content(
    keyword: str,
    limit: int = 1,
    source_locale: str | None = None,
    *,
    personalized: bool = False,
    playlist_id: int | None = None,
    playlist_name: str = "",
    personalization_source: str = "auto",
    requested_song: str = "",
    requested_artist: str = "",
    bypass_recommendation_dedupe: bool = False,
    verify_audio: bool = False,
    strict_title: bool = False,
) -> Dict[str, Any]:
    """
    Fetch music content with staged fallback and locale-aware source ordering.

    ``strict_title`` (with ``requested_song``) keeps only candidates that are
    the requested title itself, possibly with a version tag
    (``requested_title_matches``), before a provider can win the race: a
    longer title another provider returns first cannot cancel a search that
    has the exact one.
    """
    source_region = source_region_from_locale(source_locale)
    china = is_china_region() if source_region is None else source_region == "china"
    logger.info(f"音乐搜索请求: keyword_len={len(keyword or '')}, limit={limit}, is_china_region={china}, source_locale={source_locale}")

    all_results = []
    deferred_results = []

    async def checked(rows):
        # Public search keeps metadata behavior; proactive callers require audio
        # before a provider can win the race and cancel its alternatives.
        if verify_audio and isinstance(rows, list) and rows:
            deferred = set()
            playable = await filter_playable_candidates(rows, deferred_urls=deferred)
            # Preserve unprobed metadata for the candidate pool without letting
            # it cancel another provider that may already have usable audio.
            deferred_results.extend(
                row for row in rows[:20] if row.get('url') in deferred
            )
            del deferred_results[20:]
            return playable
        return rows
    
    # Obtain crawler instances through lazy accessors.
    all_crawlers = get_music_crawlers()
    netease_used = False
    personalization_error_code = ''
    strict_request = bool(
        playlist_id
        or playlist_name
        or requested_song
        or requested_artist
        or personalization_source != "auto"
    )
    use_account_personalization = (
        personalized
        and not (requested_song or requested_artist)
        and (
            not keyword
            or bool(playlist_id or playlist_name)
            or personalization_source != "auto"
        )
    )
    strict_personalization = use_account_personalization and bool(
        playlist_id
        or playlist_name
        or personalization_source != "auto"
    )

    # Explicit song requests still use public search; other personalized requests respect the account candidate pool even with keywords.
    if use_account_personalization:
        netease_used = True
        try:
            personalized_results = await all_crawlers['netease'].personalized_recommendations(
                keyword=keyword,
                limit=limit,
                playlist_id=playlist_id,
                playlist_name=playlist_name,
                personalization_source=personalization_source,
            )
        except Exception as exc:
            logger.warning(f"[个性化推荐] 网易云账号候选获取失败，回退原调度: {type(exc).__name__}: {exc}")
            personalized_results = []
            personalization_error_code = (
                'cookie_invalid'
                if all_crawlers['netease']._cookie_invalid
                else 'upstream_error'
            )
        else:
            personalization_error_code = str(
                all_crawlers['netease']._personalization_error_code or ''
            )
        personalized_results = await checked(personalized_results)
        if personalized_results:
            all_results.extend(personalized_results)
            logger.info(f"[个性化推荐] 使用网易云个性化候选 {len(personalized_results)} 首")

    if not all_results and keyword and not strict_personalization:
        # Scenario A: explicit user keywords enable tiered fallback.
        kw_lower = keyword.lower()
        chinese_keywords = [kw.lower() for kw in ROUTING_CHINESE_KEYWORDS]
        primary_tasks = []
        
        # -- Build the first tier, racing optimal sources. --

        # 1. Classical intent: strong classical keyword OR instrument without modern-style keywords.
        is_classical = any(kw in kw_lower for kw in ROUTING_STRONG_CLASSICAL_KEYWORDS) or \
                       (any(kw in kw_lower for kw in ROUTING_INSTRUMENT_KEYWORDS) and not any(kw in kw_lower for kw in ROUTING_MODERN_STYLE_KEYWORDS))
        is_chinese_query = any(kw in kw_lower for kw in chinese_keywords)
        
        if is_classical:
            logger.info(f"[智能调度] 识别到古典/纯正乐器意图，优先调度 Musopen (keyword_len={len(keyword or '')})")
            primary_tasks.append(all_crawlers['musopen'].search(keyword, limit))
        
        # 2. Mandarin/pop routing: Chinese-language singers or keywords.
        elif is_chinese_query:
            logger.info(f"[智能调度] 识别到华语检索意图，优先调度网易云 (keyword_len={len(keyword or '')})")
            primary_tasks.append(all_crawlers['netease'].search(keyword, limit, allow_unverified=not verify_audio))
            netease_used = True

        # 3. Indie/electronic/lofi routing.
        elif any(kw in kw_lower for kw in ROUTING_INDIE_KEYWORDS):
            logger.info(f"[智能调度] 识别到独立/电子风格意图，优先调度 Bandcamp/SoundCloud (keyword_len={len(keyword or '')})")
            expanded_keywords = expand_style_keyword(keyword)
            for exp_kw in expanded_keywords[:2]:
                primary_tasks.append(all_crawlers['bandcamp'].search(exp_kw, limit))
                primary_tasks.append(all_crawlers['soundcloud'].search(exp_kw, limit))
            
        # 4. Default fallback: regional preferences.
        else:
            if china:
                primary_tasks.append(all_crawlers['netease'].search(keyword, limit, allow_unverified=not verify_audio))
                netease_used = True
            else:
                # Default first choice outside Chinese regions.
                primary_tasks.append(all_crawlers['soundcloud'].search(keyword, limit))
                primary_tasks.append(all_crawlers['itunes'].search(keyword, limit))

        # Race first-tier sources, stopping once any returns results.
        if primary_tasks:
            # Create tasks for later cancellation.
            primary_task_objs = [asyncio.create_task(coro) for coro in primary_tasks]
            
            for completed_task in asyncio.as_completed(primary_task_objs):
                try:
                    res = await completed_task
                    if isinstance(res, list) and res:
                        res = _filter_requested_music_results(
                            res,
                            requested_song=requested_song,
                            requested_artist=requested_artist,
                            strict_title=strict_title,
                        )
                    res = await checked(res)
                    if isinstance(res, list) and res:
                        all_results.extend(res)
                        logger.info("[智能调度] 第一梯队某源命中，取消其他任务")
                        # Cancel remaining tasks.
                        for task in primary_task_objs:
                            if not task.done():
                                task.cancel()
                        # Await cancellation completion.
                        await asyncio.gather(*primary_task_objs, return_exceptions=True)
                        break
                except asyncio.CancelledError:
                    for task in primary_task_objs:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*primary_task_objs, return_exceptions=True)
                    raise
                except Exception as e:
                    logger.warning(f"[智能调度] 第一梯队某源异常: {type(e).__name__}")
                
        # -- Build the second tier, with bounded fallback. --
        if not all_results:
            logger.info("[智能调度] 第一梯队未命中，触发第二级兜底引擎...")
            # Never replace keywords with "relax" here.
            # Forward the original keyword so genuine misses return empty and routing can invoke actual random selection.
            # Do not retry NetEase; retrying failed cookies is useless. Fall back to other platforms.
            qqmusic = all_crawlers.get('qqmusic')
            if qqmusic and (china or is_chinese_query):
                # QQ Music is the first Chinese-catalog fallback. Await it separately so open-source music races
                # cannot cancel it prematurely; continue to the next tier if no playable link exists.
                try:
                    qq_results = await qqmusic.search(keyword, limit)
                    if isinstance(qq_results, list) and qq_results:
                        qq_results = _filter_requested_music_results(
                            qq_results,
                            requested_song=requested_song,
                            requested_artist=requested_artist,
                            strict_title=strict_title,
                        )
                    qq_results = await checked(qq_results)
                    if isinstance(qq_results, list) and qq_results:
                        all_results.extend(qq_results)
                        logger.info("[智能调度] QQ 音乐备用源命中")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning(f"[智能调度] QQ 音乐备用源异常: {type(e).__name__}")

            if not all_results:
                fallback_tasks = [
                    all_crawlers['fma'].search(keyword, limit),
                    all_crawlers['soundcloud'].search(keyword, limit),
                    all_crawlers['bandcamp'].search(keyword, limit),
                ]

            # Race fallback-tier sources too.
                fallback_task_objs = [asyncio.create_task(coro) for coro in fallback_tasks]
                # Consistent naming: completed_task matches the main loop's variable.
                for completed_task in asyncio.as_completed(fallback_task_objs):
                    try:
                        res = await completed_task
                        if isinstance(res, list) and res:
                            res = _filter_requested_music_results(
                                res,
                                requested_song=requested_song,
                                requested_artist=requested_artist,
                                strict_title=strict_title,
                            )
                        res = await checked(res)
                        if isinstance(res, list) and res:
                            all_results.extend(res)
                            logger.info("[智能调度] 兜底源命中，取消其他任务")
                            # Cancel remaining tasks.
                            for task in fallback_task_objs:
                                if not task.done():
                                    task.cancel()
                            # Await cancellation completion.
                            await asyncio.gather(*fallback_task_objs, return_exceptions=True)
                            break
                    except asyncio.CancelledError:
                        for task in fallback_task_objs:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*fallback_task_objs, return_exceptions=True)
                        raise
                    except Exception as e:
                        logger.warning(f"[智能调度] 兜底源异常: {type(e).__name__}")

    elif not all_results and not strict_request:
        # Scenario B: background-music recommendations use concurrent blind selection.
        tasks = []
        if china:
            china_styles = [
                ('netease', '华语'), ('netease', '流行'), ('netease', '电子'), 
                ('netease', '说唱'), ('qqmusic', '华语'), ('qqmusic', '流行'),
                ('musopen', None), ('fma', 'lofi'),
                ('fma', 'chill'), ('fma', 'electronic'), ('fma', 'hiphop')
            ]
            selected_styles = _sample_distinct_background_sources([
                item for item in china_styles if item[0] in all_crawlers
            ])
        else:
            global_styles = [
                ('itunes', 'lofi'), ('itunes', 'chill'), ('fma', 'ambient'), 
                ('fma', 'electronic'), ('musopen', None), ('bandcamp', 'indie'), 
                ('bandcamp', 'vgm'), ('bandcamp', 'lofi')
            ]
            selected_styles = _sample_distinct_background_sources(global_styles)
        
        for source, kw in selected_styles:
            if source == 'musopen':
                tasks.append(all_crawlers['musopen'].search(limit=limit))
            elif source == 'netease':
                tasks.append(all_crawlers['netease'].search(kw, limit, allow_unverified=not verify_audio))
                netease_used = True
            else:
                tasks.append(all_crawlers[source].search(kw, limit))
                
        crawler_results = await asyncio.gather(*tasks, return_exceptions=True)
        result_groups = [
            res
            for res in crawler_results
            if isinstance(res, list) and res
        ]
        all_results.extend(await checked(_interleave_music_result_groups(result_groups)))

    if not all_results:
        all_results.extend(deferred_results)

    # Final safeguard: even if a future crawler omits filtering, standardized duration prevents excessively long content
    # entering proactive recommendations or the player.
    recommendable_results = []
    for item in all_results:
        duration_seconds = _parse_duration_seconds(item.get('duration'))
        if _is_recommendable_duration(duration_seconds):
            recommendable_results.append(item)
        else:
            logger.info(
                "[音乐推荐] 最终过滤超长候选: %s (%ss)",
                item.get('name', '未知曲目'), int(duration_seconds),
            )
    all_results = recommendable_results

    # Shared deduplication and return logic.
    netease_crawler = all_crawlers.get('netease')
    netease_cookie_invalid = bool(netease_used and netease_crawler and netease_crawler._cookie_invalid)

    if not all_results:
        logger.warning("所有音乐源（含兜底）均未返回任何结果")
        error_code = (
            personalization_error_code
            if strict_request and personalization_error_code
            else 'track_not_found'
        )
        return {
            'success': False,
            'error': '未能找到任何相关音乐',
            'error_code': error_code,
            'data': [],
            'netease_cookie_invalid': netease_cookie_invalid,
        }

    # A song returned by two providers (or with a refreshed CDN token) is one candidate.
    seen_urls = set()
    seen_tracks = set()
    unique_results = []
    for item in all_results:
        url = str(item.get('url') or '').strip()
        title = ' '.join(str(item.get('name') or '').casefold().split())
        artist = ' '.join(str(item.get('artist') or '').casefold().split())
        identity = (title, artist) if title and artist else None
        if not url or url in seen_urls or (identity is not None and identity in seen_tracks):
            continue
        unique_results.append(item)
        seen_urls.add(url)
        if identity is not None:
            seen_tracks.add(identity)
    
    # Proactive recommendations need short-term diversity; explicit user requests must allow recently recommended tracks to replay.
    if not bypass_recommendation_dedupe:
        unique_results = music_cache.filter_duplicates(unique_results)
    
    # Deduplication may empty results; correct return semantics accordingly.
    if not unique_results:
        logger.warning("去重后无可用音乐")
        return {
            'success': False,
            'error': '去重后无可用音乐',
            'error_code': 'track_not_found',
            'data': [],
            'netease_cookie_invalid': netease_cookie_invalid,
        }

    if requested_song:
        matched_results = _filter_requested_music_results(
            unique_results,
            requested_song=requested_song,
            requested_artist=requested_artist,
            strict_title=strict_title,
        )
        if not matched_results:
            logger.warning(
                "指定歌曲未找到可靠候选: song_len=%d artist_len=%d",
                len(requested_song or ""),
                len(requested_artist or ""),
            )
            return {
                'success': False,
                'error': '未能找到指定歌曲',
                'error_code': 'track_not_found',
                'data': [],
                'netease_cookie_invalid': netease_cookie_invalid,
            }
        unique_results = matched_results
    elif requested_artist:
        unique_results = _filter_requested_music_results(
            unique_results,
            requested_song=requested_song,
            requested_artist=requested_artist,
            strict_title=strict_title,
        )
        if not unique_results:
            logger.warning("指定歌手未找到可靠候选: artist_len=%d", len(requested_artist or ""))
            return {
                'success': False,
                'error': '未能找到指定歌手的歌曲',
                'error_code': 'track_not_found',
                'data': [],
                'netease_cookie_invalid': netease_cookie_invalid,
            }
    
    # Proactive requests opt into personalization; public search keeps match priority.
    randomize_recommendations = personalized and not (
        requested_song or requested_artist or bypass_recommendation_dedupe
    )
    if randomize_recommendations:
        random.shuffle(unique_results)

    # Identify the best match immediately after search and reorder explicit requests.
    match_target = " ".join(
        part for part in (requested_song or keyword, requested_artist) if part
    )
    best_match = identify_best_music_resource(
        target_song=match_target,
        search_results=unique_results,
    )
    
    if (
        not randomize_recommendations
        # A strict-title request is already ordered exact title first by
        # _filter_requested_music_results; this unnormalized score would put
        # a "(Live)" version ahead of the exact one.
        and not (strict_title and requested_song)
        and best_match['status'] == 'exact'
        and best_match['resource']
    ):
        # Move the best match first so both AI prompts and link cards prioritize it.
        matched_item = best_match['resource']
        if matched_item in unique_results:
            unique_results.remove(matched_item)
            unique_results.insert(0, matched_item)
            logger.info(
                "[智能调度] 精确匹配项已重排至首位 (platform=%s, title_len=%d)",
                matched_item.get("platform") or matched_item.get("source") or "-",
                len(str(best_match.get("real_name") or "")),
            )
    
    # Slice the actual data to deliver early.
    final_results = unique_results[:limit]

    # Assess diversity from songs actually returned.
    diversity_info = music_cache.get_diversity_score(final_results)
    logger.info(f"成功下发 {len(final_results)} 首音乐 (候选池总计 {len(unique_results)} 首)，下发队列多样性评分: {diversity_info['score']}% (风格: {diversity_info['style_notes']}, 独立艺术家: {diversity_info['unique_artists']})")
    
    # Log only delivered platforms and counts without raw song titles/artists.
    display_tracks = final_results[:5]
    platforms = [str(t.get("platform") or t.get("source") or "unknown") for t in display_tracks]
    logger.info("[音乐日志] 实际下发歌曲: count=%d platforms=%s", len(final_results), platforms)
    
    # Mark actually returned songs played in cache.
    if not personalized:
        music_cache.mark_as_played(final_results)

    return {
        'success': True,
        'data': final_results,
        'diversity': diversity_info,
        'best_match': best_match,
        'netease_cookie_invalid': netease_cookie_invalid,
    }

def expand_style_keyword(keyword: str) -> List[str]:
    """
    Expand a style keyword into a diversified list of search terms, avoiding overly uniform results.
    
    e.g.: "lofi" -> ["lofi hip hop", "chill beats", "study music", "lofi"]
    Includes cross-language mapping: Chinese style words automatically gain their English counterparts, and vice versa.
    """
    kw_lower = keyword.lower().strip()
    
    # Cross-language core-term mapping: Chinese <-> English.
    lang_mapping = {
        '钢琴': 'piano', '小提琴': 'violin', '大提琴': 'cello', '吉他': 'guitar',
        '夜曲': 'nocturne', '交响': 'symphony', '协奏曲': 'concerto', '爵士': 'jazz',
        '摇滚': 'rock', '民谣': 'folk', '说唱': 'rap', '蓝调': 'blues',
        '动漫': 'anime', '二次元': 'anime', '电子': 'electronic',
    }
    
    style_expansions = {
        # ---- English styles ----
        'lofi': ['lofi hip hop', 'chill beats', 'study music', 'relaxing piano', 'ambient lofi', 'city pop lofi'],
        'chill': ['chill music', 'chill vibes', 'relaxing', 'downtempo', 'ambient chill', 'coffee shop music'],
        'relax': ['relaxing music', 'calm', 'peaceful', 'meditation', 'ambient', 'sleep music'],
        'electronic': ['electronic music', 'synthwave', 'techno', 'house music', 'downtempo', 'future bass'],
        'ambient': ['ambient music', 'atmospheric', 'soundscape', 'drone', 'dark ambient'],
        'hiphop': ['hip hop beats', 'rap instrumental', 'trap beats', 'boom bap', 'jazz hop'],
        'indie': ['indie folk', 'indie rock', 'indie pop', 'shoegaze', 'alternative', 'dream pop'],
        'jazz': ['jazz music', 'smooth jazz', 'bebop', 'swing music', 'jazz fusion', 'cool jazz', 'bossa nova'],
        'blues': ['blues music', 'delta blues', 'chicago blues', 'blues rock', 'rhythm and blues'],
        'rock': ['rock music', 'hard rock', 'alternative rock', 'blues rock', 'psychedelic rock', 'grunge'],
        'metal': ['heavy metal', 'death metal', 'power metal', 'metalcore', 'doom metal', 'symphonic metal'],
        'punk': ['punk rock', 'pop punk', 'post-punk', 'hardcore punk', 'emo'],
        'folk': ['folk music', 'folk rock', 'indie folk', 'americana', 'acoustic folk'],
        'soul': ['soul music', 'neo soul', 'motown', 'r&b', 'funk'],
        'reggae': ['reggae music', 'dub', 'ska', 'dancehall', 'roots reggae'],
        'country': ['country music', 'country rock', 'bluegrass', 'americana'],
        'classical': ['classical music', 'orchestral', 'chamber music', 'baroque', 'romantic era'],
        'epic': ['epic music', 'cinematic', 'orchestral trailer', 'powerful instrumental', 'film score'],
        'ost': ['original soundtrack', 'movie music', 'film score', 'game soundtrack', 'anime ost'],
        'anime': ['anime music', 'j-pop', 'anison', 'vocaloid', 'game soundtrack', 'nightcore'],
        'vocaloid': ['vocaloid music', 'hatsune miku', 'vocaloid covers', 'utaite', 'anime music'],
        'kpop': ['k-pop', 'korean pop', 'kpop dance', 'k-r&b', 'korean music'],
        'jpop': ['j-pop', 'japanese pop', 'city pop', 'j-rock', 'anison'],
        'study': ['study music', 'concentration', 'focus music', 'deep focus', 'classical for studying'],
        'sleep': ['sleep music', 'white noise', 'delta waves', 'deep sleep ambient', 'rain sounds'],
        'workout': ['workout music', 'gym motivation', 'high energy', 'power beats', 'running music'],
        'piano': ['piano music', 'piano solo', 'piano covers', 'classical piano', 'romantic piano'],
        'guitar': ['acoustic guitar', 'guitar solo', 'fingerstyle', 'classical guitar', 'guitar covers'],
        # ---- Chinese styles ----
        '电音': ['electronic', 'EDM', 'house music', 'trance', 'techno'],
        '独立': ['indie', 'alternative', 'underground', 'indie pop'],
        '环境音': ['ambient', 'nature sounds', 'white noise', 'meditation', 'rain sounds'],
        '爵士': ['jazz', 'smooth jazz', 'bossa nova', 'swing music', 'jazz fusion'],
        '蓝调': ['blues', 'delta blues', 'blues rock', 'r&b'],
        '摇滚': ['rock', 'hard rock', 'alternative rock', 'grunge', 'indie rock'],
        '金属': ['metal', 'heavy metal', 'power metal', 'metalcore'],
        '朋克': ['punk rock', 'pop punk', 'post-punk', 'emo'],
        '民谣': ['folk music', 'indie folk', 'acoustic', 'singer songwriter', '校园民谣'],
        '说唱': ['rap', 'hip hop', 'trap', 'freestyle', 'boom bap'],
        '古风': ['chinese traditional', 'guzheng', 'erhu', '古典音乐', 'traditional chinese'],
        '二次元': ['anime music', 'anison', 'vocaloid', 'game music', 'acg'],
        '动漫': ['anime ost', 'anime opening', 'j-pop', 'anison', 'vocaloid'],
        '学习': ['study music', 'lofi study', 'concentration', 'focus playlist', 'piano study'],
        '放松': ['relaxing music', 'calm', 'peaceful', 'chill', 'meditation music'],
        '治愈': ['healing music', 'calming', 'peaceful piano', 'gentle', 'comfort music'],
        '激情': ['energetic', 'power music', 'epic', 'workout music', 'high energy'],
        '伤感': ['sad music', 'melancholy', 'emotional piano', 'heartbreak songs'],
        '怀旧': ['nostalgic', 'retro music', 'oldies', '80s music', '90s hits'],
        '流行': ['pop music', 'top hits', 'chart music', 'mainstream pop'],
        '轻音乐': ['light music', 'easy listening', 'soft instrumental', 'new age'],
        # ---- Japanese styles ----
        'シティポップ': ['city pop', 'japanese city pop', '80s japanese', 'j-pop retro'],
        'ボカロ': ['vocaloid', 'hatsune miku', 'vocaloid covers', 'anime music'],
        'アニソン': ['anison', 'anime opening', 'anime ending', 'anime ost'],
        # ---- Korean styles ----
        '케이팝': ['k-pop', 'korean pop', 'k-r&b', 'korean music'],
    }

    # The table above uses Simplified Chinese, while ROUTING_* already includes Traditional forms.
    # Thus 來點電音的歌 selects indie but gets no English expansion here,
    # searching Bandcamp/SoundCloud with untranslated keywords and often yielding track_not_found
    # (Codex P2). Add Traditional keys through Traditional-to-Simplified folding, pointing to the same expansions.
    # List only keys whose Simplified/Traditional forms differ. Keep the folding table here rather than copying each entry,
    # because the source table grows and manual copies inevitably lag.
    _STYLE_KEY_TWINS = str.maketrans({
        '电': '電', '独': '獨', '环': '環', '说': '說', '轻': '輕', '乐': '樂',
        '钢': '鋼', '众': '眾', '国': '國', '风': '風', '摇': '搖', '滚': '滾',
        '经': '經',
    })
    for _key in list(style_expansions):
        _twin = _key.translate(_STYLE_KEY_TWINS)
        if _twin != _key and _twin not in style_expansions:
            style_expansions[_twin] = style_expansions[_key]
    
    # Collect complementary-language terms first.
    lang_extras = []
    for src, tgt in lang_mapping.items():
        if src in kw_lower and tgt.lower() not in kw_lower:
            lang_extras.append(tgt)
        elif tgt.lower() in kw_lower and src not in kw_lower:
            lang_extras.append(src)
    
    for style_key, expansions in style_expansions.items():
        if style_key in kw_lower:
            expansion_list = [kw for kw in expansions if kw.lower() != kw_lower]
            random.shuffle(expansion_list)
            result = [keyword] + lang_extras + expansion_list
            return result
    
    # Return complementary-language terms even without a style match.
    if lang_extras:
        return [keyword] + lang_extras
    
    return [keyword]


def _normalize_song_match_text(value: str) -> str:
    return re.sub(r"[\s\-—_·,，。.!！?？:：'\"“”‘’《》〈〉「」『』【】()（）\[\]]+", "", value.casefold())


def _is_song_title_boundary_prefix(requested: str, candidate: str) -> bool:
    requested = requested.strip().casefold()
    candidate = candidate.strip().casefold()
    if not requested or not candidate.startswith(requested) or len(candidate) == len(requested):
        return False
    return candidate[len(requested)] in " \t-—_·([（【「『《〈"


def _select_requested_song(
    song_name: str,
    song_artist: str,
    search_results: List[Dict[str, Any]],
    *,
    strict_title: bool = False,
) -> Dict[str, Any] | None:
    """Pick the search result that is the requested song.

    ``strict_title`` decides the title by ``requested_title_matches`` alone
    (instead of the looser prefix / typo heuristics); the artist is checked
    the same way either way.
    """
    best_item = None
    best_score = 0.0
    for item in search_results:
        score = _requested_song_score(song_name, song_artist, item, strict_title=strict_title)
        if score is not None and score > best_score:
            best_item = item
            best_score = score
    return best_item


def _requested_song_score(
    song_name: str,
    song_artist: str,
    item: Dict[str, Any],
    *,
    strict_title: bool = False,
) -> float | None:
    """How well one search result matches the request; None when it is not the song."""
    target_name = _normalize_song_match_text(song_name)
    target_artist = _normalize_song_match_text(song_artist)
    if not target_name:
        return None
    candidate_name = _normalize_song_match_text(str(item.get('name') or ''))
    candidate_artist = _normalize_song_match_text(str(item.get('artist') or ''))
    if not candidate_name:
        return None

    title_ratio = difflib.SequenceMatcher(None, target_name, candidate_name).ratio()
    exact = target_name == candidate_name
    boundary_prefix = _is_song_title_boundary_prefix(song_name, str(item.get('name') or ''))
    single_typo = (
        len(target_name) >= 4
        and abs(len(target_name) - len(candidate_name)) <= 1
        and title_ratio >= 0.8
    )
    fuzzy_title = len(target_name) >= 4 and title_ratio >= 0.88
    if strict_title:
        # Admitted by the shared rule alone; the score keeps the real
        # title comparison, so the exact title ranks first.
        if not requested_title_matches(song_name, str(item.get('name') or '')):
            return None
    elif not (exact or boundary_prefix or single_typo or fuzzy_title):
        return None

    artist_score = 1.0
    if target_artist:
        if not candidate_artist:
            return None
        artist_score = difflib.SequenceMatcher(
            None, target_artist, candidate_artist
        ).ratio()
        artist_matches = (
            target_artist in candidate_artist
            or (
                len(candidate_artist) >= 2
                and candidate_artist in target_artist
            )
            or (
                len(target_artist) >= 4
                and len(candidate_artist) >= 4
                and artist_score >= 0.8
            )
        )
        if not artist_matches:
            return None

    title_score = 1.0 if exact else 0.95 if boundary_prefix else title_ratio
    score = (
        title_score
        if not target_artist
        else title_score * 0.75 + artist_score * 0.25
    )
    return score


# What may follow the requested title in a candidate's name: a version or
# edition tag such as "晴天 (Live)" or "Song - Remastered 2011".
_BRACKET_TAG_OPENERS = "([（【「『《〈"
_SEPARATOR_TAG_OPENERS = "-—–_·"


def requested_title_matches(requested: str, candidate: str) -> bool:
    """Whether ``candidate`` is the requested song itself, possibly with a version tag.

    Stricter than ``_select_requested_song``: "One" does not match "One More
    Time". The title body is compared as titles are compared here (case,
    apostrophes, punctuation and spaces aside); what follows it in the
    candidate's own text must then be nothing, a bracketed tag, or a dash or
    "feat." tag standing apart ("One - Live", not "One-Eyed").
    """
    wanted = _normalize_song_match_text(requested)
    if not wanted:
        return False
    name = str(candidate or "").strip()
    for end in range(1, len(name) + 1):
        if _normalize_song_match_text(name[:end]) != wanted:
            continue
        tail = name[end:]
        rest = tail.lstrip().casefold()
        if not rest or rest[:1] in _BRACKET_TAG_OPENERS:
            return True
        if tail[:1].isspace() and (
            rest[:1] in _SEPARATOR_TAG_OPENERS or rest.startswith(("feat.", "feat ", "ft.", "ft "))
        ):
            return True
    return False


def _filter_requested_music_results(
    search_results: List[Dict[str, Any]],
    *,
    requested_song: str,
    requested_artist: str,
    strict_title: bool = False,
) -> List[Dict[str, Any]]:
    if requested_song and strict_title:
        # Every candidate that is the requested song stays, the exact title
        # first: the audio check after this picks the first playable one, so
        # a dead link of one version does not hide another of the same song.
        wanted = _normalize_song_match_text(requested_song)
        scored = []
        for item in search_results:
            score = _requested_song_score(requested_song, requested_artist, item, strict_title=True)
            if score is not None:
                exact = _normalize_song_match_text(str(item.get("name") or "")) == wanted
                scored.append((not exact, -score, item))
        # Stable: equal keys keep the source's order.
        scored.sort(key=lambda entry: entry[:2])
        return [item for _, _, item in scored]
    if requested_song:
        match = _select_requested_song(
            requested_song,
            requested_artist,
            search_results,
            strict_title=strict_title,
        )
        return [match] if match else []
    if requested_artist:
        target_artist = _normalize_song_match_text(requested_artist)
        return [
            item
            for item in search_results
            if target_artist
            and target_artist
            in _normalize_song_match_text(str(item.get("artist") or ""))
        ]
    return search_results


def identify_best_music_resource(target_song: str, search_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Music resource identification/extraction logic (refactored core extraction logic).
    
    Args:
        target_song: target song name/keyword recognized by the AI
        search_results: search result list (non-empty, guaranteed by the caller)
        
    Returns:
        Dict: {"status": "exact" | "fuzzy" | "random", "resource": item, "real_name": name}
    """
    target_lower = (target_song or "").lower().strip()
    if not target_lower:
        return {
            "status": "random",
            "resource": search_results[0],
            "real_name": search_results[0].get('name')
        }

    best_item = None
    max_score = 0.0
    
    for item in search_results:
        name = (item.get('name') or "").lower()
        artist = (item.get('artist') or "").lower()
        
        score_name = difflib.SequenceMatcher(None, target_lower, name).ratio()
        full_title = f"{name} {artist}".lower()
        score_full = difflib.SequenceMatcher(None, target_lower, full_title).ratio()
        
        current_max = max(score_name, score_full)
        
        if target_lower in name or target_lower in full_title:
            current_max = max(current_max, 0.85)

        if current_max > max_score:
            max_score = current_max
            best_item = item

    if max_score > 0.6:
        return {
            "status": "exact",
            "resource": best_item,
            "real_name": best_item.get('name')
        }
    
    first_item = search_results[0]
    return {
        "status": "fuzzy",
        "resource": first_item,
        "real_name": first_item.get('name')
    }

# =======================================================
# 5. Standalone test entry point.
# =======================================================

async def main():
    """
    Full-coverage test function: tests standalone crawlers and the smart scheduler
    """
    print("==================================================")
    print(" 🚀 阶段一：测试独立爬虫模块")
    print("==================================================\n")

    # Test the new Bandcamp crawler.
    print("--- 1. 测试 Bandcamp 搜索 (关键词: lofi) ---")
    bandcamp_crawler = BandcampCrawler()
    bc_results = await bandcamp_crawler.search("lofi", limit=2)
    print(f"✅ Bandcamp 找到 {len(bc_results)} 首音乐:")
    for i, r in enumerate(bc_results, 1):
        print(f"  {i}. {r['name']} - {r['artist']}\n     🎵 直链: {r['url'][:70]}...")
    await bandcamp_crawler.close()
    print("\n")

    # Test the SoundCloud crawler.
    print("--- 2. 测试 SoundCloud 搜索 (关键词: electronic) ---")
    sc_crawler = SoundCloudCrawler()
    sc_results = await sc_crawler.search("electronic", limit=2)
    print(f"✅ SoundCloud 找到 {len(sc_results)} 首音乐:")
    for i, r in enumerate(sc_results, 1):
        print(f"  {i}. {r['name']} - {r['artist']}\n     🎵 直链: {r['url'][:70]}...")
    await sc_crawler.close()
    print("\n")

    print("==================================================")
    print(" 🧠 阶段二：测试并发智能调度引擎 (fetch_music_content)")
    print("==================================================\n")

    # Test 1: classical-music dispatch.
    print("--- 3. 智能调度测试: [肖邦夜曲] -> 预期命中 Musopen 或 网易云兜底 ---")
    results_classical = await fetch_music_content(keyword="肖邦夜曲", limit=1)
    print(json.dumps(results_classical, indent=2, ensure_ascii=False))
    print("\n")

    # Test 2: pop-music dispatch.
    print("--- 4. 智能调度测试: [周杰伦] -> 预期命中 网易云 ---")
    results_pop = await fetch_music_content(keyword="周杰伦", limit=1)
    print(json.dumps(results_pop, indent=2, ensure_ascii=False))
    print("\n")

    # Test 3: random recommendations without keywords.
    print("--- 5. 智能调度测试: [无关键词] -> 预期触发多平台随机并发抽选 ---")
    results_random = await fetch_music_content(keyword="", limit=2)
    print(json.dumps(results_random, indent=2, ensure_ascii=False))
    print("\n==================================================")
    print(" 🎉 全链路测试完毕！")
    await close_all_crawlers()

if __name__ == '__main__':
    # Prevent Windows asyncio errors, for tests only.
    # In production, apply this setting at the top of the main entry file, e.g. main.py.
    import sys
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
