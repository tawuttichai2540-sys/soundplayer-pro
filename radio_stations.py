"""Curated Thai online radio stations and Radio-Browser API fetcher."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Optional


RADIO_CATEGORIES = [
    "All",
    "Pop / Hits",
    "News / Talk",
    "Looktung / Regional",
    "Dhamma / Religion",
    "Custom",
]


@dataclass
class RadioStation:
    name: str
    url: str
    category: str = "Pop / Hits"
    frequency: str = ""
    bitrate: int = 128
    is_custom: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RadioStation":
        return cls(
            name=str(data.get("name", "Unknown Station")).strip(),
            url=str(data.get("url", "")).strip(),
            category=str(data.get("category", "Custom")).strip() or "Custom",
            frequency=str(data.get("frequency", "")).strip(),
            bitrate=int(data.get("bitrate", 128) or 128),
            is_custom=bool(data.get("is_custom", False)),
        )

    def display_label(self) -> str:
        freq = f" [{self.frequency}]" if self.frequency else ""
        br = f" ({self.bitrate}k)" if self.bitrate > 0 else ""
        return f"{self.name}{freq} - {self.category}{br}"


BUILTIN_THAI_STATIONS: list[RadioStation] = [
    # Pop / Hits
    RadioStation(
        name="COOLfahrenheit 93",
        url="https://coolism-web.cdn.byteark.com/;stream/1",
        category="Pop / Hits",
        frequency="FM 93.0",
        bitrate=128,
    ),
    RadioStation(
        name="Green Wave 106.5",
        url="https://atimeonline.smartclick.co.th/green",
        category="Pop / Hits",
        frequency="FM 106.5",
        bitrate=128,
    ),
    RadioStation(
        name="Flex 104.5",
        url="https://streaming.flexconnect.net/voiceflex/voiceflex/playlist.m3u8",
        category="Pop / Hits",
        frequency="FM 104.5",
        bitrate=128,
    ),
    RadioStation(
        name="Smooth 105.5 (MCOT)",
        url="http://rstream.mcot.net:8000/fm1055",
        category="Pop / Hits",
        frequency="FM 105.5",
        bitrate=185,
    ),
    RadioStation(
        name="BKK.FM (Alternative / Rock / EDM)",
        url="https://rsas.bkk.fm/radio",
        category="Pop / Hits",
        frequency="Online",
        bitrate=56,
    ),
    RadioStation(
        name="Chili Radio Thailand (70s-90s Hits)",
        url="https://stream.chiliradio.app/chiliclassics",
        category="Pop / Hits",
        frequency="Online",
        bitrate=256,
    ),
    RadioStation(
        name="Radio Samui Online (Chill / Jazz)",
        url="https://stream.mixadance.fm/radiosamui",
        category="Pop / Hits",
        frequency="Online",
        bitrate=128,
    ),
    RadioStation(
        name="Yesterday 106.5",
        url="http://radio4.thzhost.com:4122/",
        category="Pop / Hits",
        frequency="FM 106.5",
        bitrate=128,
    ),
    RadioStation(
        name="94 Bangkok Smile",
        url="http://fm94.tv5.co.th:8000/fm94ch3",
        category="Pop / Hits",
        frequency="FM 94.0",
        bitrate=128,
    ),
    RadioStation(
        name="Fabulous 103 (Pattaya)",
        url="https://fabulous.thailandstreaming.net/fabulous.mp3",
        category="Pop / Hits",
        frequency="FM 103.0",
        bitrate=128,
    ),
    RadioStation(
        name="Phuket LIVE 89.5",
        url="https://4118.radio4.thzhost.com/",
        category="Pop / Hits",
        frequency="FM 89.5",
        bitrate=128,
    ),
    RadioStation(
        name="Radio Red Phuket",
        url="https://stream.chiliradio.app/radiored",
        category="Pop / Hits",
        frequency="Online",
        bitrate=256,
    ),
    RadioStation(
        name="Bluewave 97 (Chiang Rai)",
        url="http://112.121.151.133:8109/live",
        category="Pop / Hits",
        frequency="FM 97.0",
        bitrate=128,
    ),
    RadioStation(
        name="Rad Radio Nonstop",
        url="http://radio1.serverradio.net:8592/;?type=http",
        category="Pop / Hits",
        frequency="Online",
        bitrate=128,
    ),
    # News / Talk
    RadioStation(
        name="สวพ.91 (FM 91 Traffic & News)",
        url="https://www.fm91bkk.com:8900/;stream.mp3",
        category="News / Talk",
        frequency="FM 91.0",
        bitrate=320,
    ),
    RadioStation(
        name="JS100 (จส.100 ข่าวสาร-จราจร)",
        url="http://103.246.19.203:8004/stream",
        category="News / Talk",
        frequency="FM 100.0",
        bitrate=128,
    ),
    RadioStation(
        name="MCOT FM 96.5 คลื่นความคิด",
        url="https://live-org-01-cdn.mcot.net/radiocdn_edge/fm965.stream_aac/chunklist.m3u8",
        category="News / Talk",
        frequency="FM 96.5",
        bitrate=128,
    ),
    RadioStation(
        name="MCOT FM 100.5 News Network",
        url="https://lcdn.mcot.net/RadioLive/smil:fm1005_live.smil/playlist.m3u8",
        category="News / Talk",
        frequency="FM 100.5",
        bitrate=128,
    ),
    RadioStation(
        name="90.5 Smart News มิติข่าว",
        url="http://live3.smartbomb.co.th:8624/;stream.mp3",
        category="News / Talk",
        frequency="FM 90.5",
        bitrate=128,
    ),
    RadioStation(
        name="106 Family News Radio",
        url="https://radio11.plathong.net/7138/;stream.mp3",
        category="News / Talk",
        frequency="FM 106.0",
        bitrate=320,
    ),
    # Looktung / Regional
    RadioStation(
        name="ลูกทุ่ง รักไทย 90",
        url="http://radio11.plathong.net:8896/;stream.mp3",
        category="Looktung / Regional",
        frequency="FM 90.0",
        bitrate=96,
    ),
    RadioStation(
        name="ลูกทุ่งเน็ตเวิร์ค (Looktung Network)",
        url="http://media.login.in.th:8200/;stream.mp3",
        category="Looktung / Regional",
        frequency="FM 94.5",
        bitrate=64,
    ),
    RadioStation(
        name="ลูกทุ่งอิงดอย (Looktung Eingdoi)",
        url="https://inter.lannaradio.com/radio/8000/radio.mp3",
        category="Looktung / Regional",
        frequency="Online",
        bitrate=320,
    ),
    RadioStation(
        name="Isan FM 98",
        url="http://radio11.plathong.net:8900/stream.mp3",
        category="Looktung / Regional",
        frequency="FM 98.0",
        bitrate=96,
    ),
    RadioStation(
        name="MCOT อุดรธานี (Udon Thani)",
        url="http://rstream.mcot.net:9044/;.mp3",
        category="Looktung / Regional",
        frequency="FM 91.5",
        bitrate=185,
    ),
    RadioStation(
        name="MCOT บุรีรัมย์ (Buriram)",
        url="http://rstream.mcot.net:9050/",
        category="Looktung / Regional",
        frequency="FM 92.0",
        bitrate=185,
    ),
    RadioStation(
        name="MCOT เลย (Loei)",
        url="https://lb-media.mcot.net/RegionRadio/Loei.stream_aac/playlist.m3u8",
        category="Looktung / Regional",
        frequency="FM 100.0",
        bitrate=128,
    ),
    RadioStation(
        name="MCOT ชุมพร หลังสวน (Chumphon)",
        url="https://lb-media.mcot.net/RegionRadio/ChumphonLangsuan.stream_aac/playlist.m3u8",
        category="Looktung / Regional",
        frequency="FM 104.75",
        bitrate=128,
    ),
    RadioStation(
        name="FM 93.50 บ้านใหม่ เรดิโอ",
        url="https://radio10.plathong.net/7590/;stream.mp3",
        category="Looktung / Regional",
        frequency="FM 93.5",
        bitrate=192,
    ),
    # Dhamma / Religion
    RadioStation(
        name="บ้านธัมมะ (Dhamma Study)",
        url="https://radio10.plathong.net/7238/;stream.mp3",
        category="Dhamma / Religion",
        frequency="Online",
        bitrate=64,
    ),
    RadioStation(
        name="สังฆทานธรรม (Sanghathan Dhamma)",
        url="https://cdn-th2.livestreaming.in.th/shoutcast/8615",
        category="Dhamma / Religion",
        frequency="Online",
        bitrate=40,
    ),
    RadioStation(
        name="วัดป่าไทรงาม กำแพงเพชร",
        url="https://radio10.plathong.net/7110/;stream.mp3",
        category="Dhamma / Religion",
        frequency="FM 98.25",
        bitrate=128,
    ),
    RadioStation(
        name="วิทยุวัดปากบ่อ",
        url="http://radio1.siamlivehost.com:8001/;",
        category="Dhamma / Religion",
        frequency="FM 91.75",
        bitrate=64,
    ),
    RadioStation(
        name="วิทยุวัดนายโรง",
        url="http://103.7.56.219:4106/",
        category="Dhamma / Religion",
        frequency="FM 94.75",
        bitrate=64,
    ),
    RadioStation(
        name="วิทยุเสียงอิสลาม",
        url="https://radio12.plathong.net/7234/;stream.mp3",
        category="Dhamma / Religion",
        frequency="Online",
        bitrate=192,
    ),
]


def _classify_tags(name: str, tags: str) -> str:
    text = f"{name} {tags}".lower()
    if any(k in text for k in ("news", "traffic", "talk", "ข่าว", "จราจร", "ความคิด", "สวพ", "js100")):
        return "News / Talk"
    if any(k in text for k in ("ธรรม", "วัด", "dhamma", "islam", "อิสลาม", "พุทธ")):
        return "Dhamma / Religion"
    if any(k in text for k in ("ลูกทุ่ง", "looktung", "isan", "mcot", "local radio", "regional")):
        return "Looktung / Regional"
    return "Pop / Hits"


def fetch_online_thai_stations(limit: int = 80, timeout: int = 12) -> list[RadioStation]:
    """Fetch active Thailand radio stations from Radio-Browser public directory."""
    endpoints = [
        f"https://de1.api.radio-browser.info/json/stations/bycountrycodeexact/TH?order=votes&reverse=true&limit={limit}",
        f"https://nl1.api.radio-browser.info/json/stations/bycountrycodeexact/TH?order=votes&reverse=true&limit={limit}",
    ]
    last_exc: Exception | None = None
    for endpoint in endpoints:
        try:
            req = urllib.request.Request(endpoint, headers={"User-Agent": "SoundPlayer/2.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            stations: list[RadioStation] = []
            seen_urls: set[str] = set()
            for item in raw:
                if item.get("lastcheckok") != 1:
                    continue
                url = (item.get("url_resolved") or item.get("url") or "").strip()
                name = (item.get("name") or "").strip().replace("\n", " ")
                if not url or not name or url in seen_urls:
                    continue
                # Skip video-only TV streams where possible
                tags = (item.get("tags") or "").strip()
                if "hls video" in tags.lower() or "pbs tv" in name.lower():
                    continue
                seen_urls.add(url)
                br = int(item.get("bitrate") or 128)
                stations.append(
                    RadioStation(
                        name=name,
                        url=url,
                        category=_classify_tags(name, tags),
                        frequency="",
                        bitrate=br if br > 0 else 128,
                        is_custom=False,
                    )
                )
            return stations
        except Exception as exc:
            last_exc = exc
    if last_exc:
        raise last_exc
    return []


SUPPORTED_RADIO_SCHEMES = (
    "http://",
    "https://",
    "rtsp://",
    "rtmp://",
    "rtmps://",
    "rtp://",
    "mms://",
    "mmsh://",
    "icyx://",
    "udp://",
)

_YTDLP_HOST_HINTS = (
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "twitch.tv",
    "soundcloud.com",
    "mixcloud.com",
    "vimeo.com",
    "dailymotion.com",
    "facebook.com",
    "fb.watch",
)


def is_valid_radio_url(url: str) -> bool:
    """Return True if URL uses a supported radio or media stream scheme."""
    lower = url.strip().lower()
    return any(lower.startswith(scheme) for scheme in SUPPORTED_RADIO_SCHEMES)


def normalize_radio_url(url: str) -> str:
    """Normalize shorthand/legacy radio schemes such as icyx://."""
    cleaned = url.strip()
    if cleaned.lower().startswith("icyx://"):
        return "http://" + cleaned[7:]
    return cleaned


def parse_playlist_text(text: str, base_url: str = "") -> Optional[str]:
    """Extract the first playable stream URL from .pls, .m3u, .asx, .xspf, or .ram text."""
    stripped = text.strip()
    if not stripped:
        return None

    # .pls (Shoutcast/Icecast)
    for line in stripped.splitlines():
        m = re.match(r"^\s*File\d+\s*=\s*(.+?)\s*$", line, re.IGNORECASE)
        if m:
            candidate = normalize_radio_url(m.group(1))
            if is_valid_radio_url(candidate):
                return candidate

    # .xspf
    xspf_match = re.search(r"<location>\s*([^<]+?)\s*</location>", stripped, re.IGNORECASE)
    if xspf_match:
        candidate = normalize_radio_url(xspf_match.group(1))
        if is_valid_radio_url(candidate):
            return candidate

    # .asx / Windows Media metafiles
    asx_match = re.search(r'href\s*=\s*["\']([^"\']+)["\']', stripped, re.IGNORECASE)
    if asx_match:
        candidate = normalize_radio_url(asx_match.group(1))
        if is_valid_radio_url(candidate):
            return candidate

    # .m3u / .ram plain URL lines
    for line in stripped.splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        if base_url and not is_valid_radio_url(item) and "://" not in item:
            item = urllib.parse.urljoin(base_url, item)
        item = normalize_radio_url(item)
        if is_valid_radio_url(item):
            return item

    return None


def extract_stream_with_ytdlp(url: str) -> Optional[str]:
    """Use yt-dlp to resolve a direct audio stream URL for web/live media pages."""
    try:
        import yt_dlp

        opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "bestaudio/best",
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return None
            if "entries" in info and info["entries"]:
                info = next((e for e in info["entries"] if e), None)
                if not info:
                    return None
            direct = info.get("url")
            if direct and is_valid_radio_url(str(direct)):
                return str(direct)
    except Exception:
        pass
    return None


def resolve_radio_stream_url(url: str, timeout: int = 8, force_probe: bool = False) -> str:
    """Resolve playlist files (.pls/.m3u/.asx/.xspf/.ram) and media pages into a playable URL."""
    norm = normalize_radio_url(url)
    lower = norm.lower()
    if not lower.startswith(("http://", "https://")):
        return norm

    parsed = urllib.parse.urlparse(norm)
    host = (parsed.hostname or "").lower()
    path_lower = parsed.path.lower()

    if any(h in host for h in _YTDLP_HOST_HINTS):
        direct = extract_stream_with_ytdlp(norm)
        if direct:
            return direct

    is_playlist_ext = path_lower.endswith((".pls", ".m3u", ".asx", ".xspf", ".ram"))
    if is_playlist_ext or force_probe:
        try:
            req = urllib.request.Request(norm, headers={"User-Agent": "SoundPlayer/2.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                is_playlist_ctype = any(
                    k in ctype
                    for k in ("scpls", "mpegurl", "x-ms-asf", "xspf", "text/plain")
                )
                if is_playlist_ext or is_playlist_ctype:
                    raw = resp.read(262144).decode("utf-8", errors="replace")
                    extracted = parse_playlist_text(raw, base_url=norm)
                    if extracted and extracted != norm:
                        return extracted
                elif "text/html" in ctype:
                    direct = extract_stream_with_ytdlp(norm)
                    if direct:
                        return direct
        except Exception:
            if force_probe:
                direct = extract_stream_with_ytdlp(norm)
                if direct:
                    return direct

    return norm
