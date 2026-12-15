"""Curated Thai online TV channels, M3U IPTV fetcher, and FFmpeg video window."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional

import cv2
import numpy as np
import wx

from media_utils import get_ffmpeg_exe
from pdf_converter import _ocr_pixmap_bgra
from radio_stations import is_valid_radio_url, normalize_radio_url, resolve_radio_stream_url


TV_CATEGORIES = [
    "All",
    "Audio Description (AD)",
    "News / Public",
    "Entertainment",
    "Education / Kids",
    "Parliament / Gov",
    "Custom",
]

IPTV_ORG_TH_M3U = "https://iptv-org.github.io/iptv/countries/th.m3u"

VIDEO_WIDTH = 640
VIDEO_HEIGHT = 360
FRAME_BYTES = VIDEO_WIDTH * VIDEO_HEIGHT * 3


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass
class TvChannel:
    name: str
    url: str
    category: str = "News / Public"
    is_custom: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TvChannel":
        return cls(
            name=str(data.get("name", "Unknown TV")).strip(),
            url=str(data.get("url", "")).strip(),
            category=str(data.get("category", "Custom")).strip() or "Custom",
            is_custom=bool(data.get("is_custom", False)),
        )

    def display_label(self) -> str:
        return f"{self.name} - {self.category}"


BUILTIN_THAI_TV: list[TvChannel] = [
    TvChannel(
        name="Channel 7 HD (ช่อง 7 สี)",
        url="https://live-cdn.ch7.com/out/v1/eafeb02c55b64a15b278b1e66c7fc776/playlist_10.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="Channel 3 HD (ช่อง 33)",
        url="https://live-us1.thaimomo.com/live-as/ch3hd-3/playlist.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="Thai PBS HD",
        url="https://live-us1.thaimomo.com/live-as/chThaipbshd-2/playlist.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="NBT 2 HD",
        url="https://cdn-edge.iiptvcdn.com/live_event/smil:f180-054a-38d7-ce66-f7cf.smil/playlist.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="MCOT HD (ช่อง 9)",
        url="https://live-us1.thaimomo.com/live-as/chmcothd-3/playlist.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="Thairath TV (ไทยรัฐทีวี)",
        url="https://live-us1.thaimomo.com/live-as/chthairathhd-3/playlist.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="Amarin TV (อมรินทร์ทีวี)",
        url="https://live-us1.thaimomo.com/live-as/chamarin-3/playlist.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="Workpoint TV (เวิร์คพอยท์ 23)",
        url="https://rumble.com/live-hls-dvr/QK6l2_u7Kds/playlist.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="MONO 29",
        url="https://live-us1.thaimomo.com/live-as/chmono29-2/playlist.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="Channel 8 (ช่อง 8)",
        url="https://live-us1.thaimomo.com/live-as/cheight-3/playlist.m3u8",
        category="Entertainment",
    ),
    TvChannel(
        name="Nation TV (เนชั่นทีวี 22)",
        url="https://live-us1.thaimomo.com/live-as/chNation-3/playlist.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="Top News",
        url="https://live.topnews.co.th/hls/topnews_a_720.m3u8",
        category="News / Public",
    ),
    TvChannel(
        name="TPTV (สถานีวิทยุโทรทัศน์รัฐสภา)",
        url="https://tv-live.tpchannel.org/live/tv.m3u8",
        category="Parliament / Gov",
    ),
]


def _classify_tv_group(name: str, group: str) -> str:
    text = f"{name} {group}".lower()
    if any(k in text for k in ("news", "pbs", "nbt", "tnn", "nation", "mcot", "thairath", "ข่าว", "public")):
        return "News / Public"
    if any(k in text for k in ("edu", "dltv", "altv", "kids", "cartoon", "ศึกษา")):
        return "Education / Kids"
    if any(k in text for k in ("parliament", "gov", "รัฐสภา", "tptv", "legislative")):
        return "Parliament / Gov"
    return "Entertainment"


def parse_iptv_m3u(text: str) -> list[TvChannel]:
    """Parse an #EXTM3U playlist (such as iptv-org th.m3u) into TvChannel items."""
    channels: list[TvChannel] = []
    seen_urls: set[str] = set()
    pending_name: Optional[str] = None
    pending_group: str = ""

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            group_match = re.search(r'group-title\s*=\s*"([^"]*)"', line, re.IGNORECASE)
            pending_group = group_match.group(1).strip() if group_match else ""
            if "," in line:
                pending_name = line.rsplit(",", 1)[1].strip()
            else:
                pending_name = "Thai TV Channel"
            continue
        if line.startswith("#"):
            continue

        url = normalize_radio_url(line)
        if not is_valid_radio_url(url) or url in seen_urls:
            pending_name = None
            pending_group = ""
            continue

        seen_urls.add(url)
        name = pending_name or url
        channels.append(
            TvChannel(
                name=name,
                url=url,
                category=_classify_tv_group(name, pending_group),
                is_custom=False,
            )
        )
        pending_name = None
        pending_group = ""

    return channels


def fetch_online_thai_tv(timeout: int = 12) -> list[TvChannel]:
    """Fetch public Thailand TV channels from iptv-org M3U directory."""
    req = urllib.request.Request(IPTV_ORG_TH_M3U, headers={"User-Agent": "SoundPlayer/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return parse_iptv_m3u(raw)


def fetch_thai_ad_catalog(max_results: int = 45) -> list[TvChannel]:
    """Fetch public Thai Audio Description (เสียงบรรยายภาพ) programs via yt-dlp search."""
    from downloader import search_youtube

    queries = [
        "เสียงบรรยายภาพ",
        "Thai PBS เสียงบรรยายภาพ AD",
        "ละคร เสียงบรรยายภาพ AD",
        "สารคดี เสียงบรรยายภาพ AD",
        "ภาพยนตร์ หนัง เสียงบรรยายภาพ AD",
        "การ์ตูน นิทาน เสียงบรรยายภาพ AD",
        "พรรณนา Pannana เสียงบรรยายภาพ",
        "Audio Description ไทย",
    ]
    per_query = max(6, max_results // len(queries) + 2)
    channels: list[TvChannel] = []
    seen_urls: set[str] = set()
    for q in queries:
        try:
            items = search_youtube(q, max_results=per_query)
        except Exception:
            continue
        for item in items:
            if not item.url or item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            label = f"{item.title} ({item.channel})" if item.channel else item.title
            channels.append(
                TvChannel(
                    name=label,
                    url=item.url,
                    category="Audio Description (AD)",
                    is_custom=False,
                )
            )
            if len(channels) >= max_results:
                return channels
    return channels


def probe_stream_audio_tracks(url: str, timeout: int = 8) -> list[str]:
    """Inspect available audio streams in a TV/media URL via bundled FFmpeg."""
    ffmpeg = get_ffmpeg_exe()
    target_url = resolve_radio_stream_url(url)
    cmd = [ffmpeg, "-hide_banner"]
    if target_url.lower().startswith("rtsp://"):
        cmd.extend(["-rtsp_transport", "tcp"])
    cmd.extend(["-i", target_url])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        stderr = proc.stderr or ""
    except Exception:
        return []

    tracks: list[str] = []
    for line in stderr.splitlines():
        if "Stream #" in line and "Audio:" in line:
            tracks.append(line.strip())
    return tracks


class TvVideoFrame(wx.Frame):
    """Resizable video window that renders live TV frames decoded via bundled FFmpeg."""

    def __init__(
        self,
        parent: wx.Window,
        on_close_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(
            parent,
            title="SoundPlayer TV - Live Video",
            size=(VIDEO_WIDTH + 16, VIDEO_HEIGHT + 44),
            style=wx.DEFAULT_FRAME_STYLE,
        )
        self._on_close_callback = on_close_callback
        self._stop_event = threading.Event()
        self._generation = 0
        self._proc: Optional[subprocess.Popen] = None
        self._frame_lock = threading.Lock()
        self._latest_rgb: Optional[bytes] = None
        self._status_text = "Connecting to TV stream..."

        self.SetBackgroundColour(wx.Colour(10, 10, 14))
        self.panel = wx.Panel(self)
        self.panel.SetBackgroundColour(wx.Colour(10, 10, 14))
        self.panel.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.panel.Bind(wx.EVT_PAINT, self._on_paint)
        self.panel.Bind(wx.EVT_LEFT_DCLICK, lambda _e: self.ShowFullScreen(not self.IsFullScreen()))
        self.panel.Bind(wx.EVT_KEY_DOWN, self._on_key_down)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.panel, 1, wx.EXPAND)
        self.SetSizer(sizer)

        self.Bind(wx.EVT_CLOSE, self._on_close)

    def _on_key_down(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code == wx.WXK_F11:
            self.ShowFullScreen(not self.IsFullScreen())
            return
        if code == wx.WXK_ESCAPE and self.IsFullScreen():
            self.ShowFullScreen(False)
            return
        event.Skip()

    def start_stream(self, url: str, title: str) -> None:
        self.stop_stream()
        self.SetTitle(f"SoundPlayer TV - {title} (Double-click / F11: Fullscreen)")
        self._stop_event.clear()
        self._generation += 1
        gen = self._generation
        with self._frame_lock:
            self._latest_rgb = None
            self._status_text = f"Buffering video: {title}..."
        self.panel.Refresh(False)

        if not self.IsShown():
            self.Show()
        self.Raise()

        def worker() -> None:
            ffmpeg = get_ffmpeg_exe()
            target_url = resolve_radio_stream_url(url)
            cmd = [ffmpeg]
            if target_url.lower().startswith(("http://", "https://")):
                cmd.extend([
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
                ])
            elif target_url.lower().startswith("rtsp://"):
                cmd.extend(["-rtsp_transport", "tcp"])
            cmd.extend([
                "-v", "error",
                "-i", target_url,
                "-an",
                "-vf", f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
                "-r", "24",
                "-f", "rawvideo",
                "-pix_fmt", "rgb24",
                "pipe:1",
            ])
            proc: Optional[subprocess.Popen] = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=_creation_flags(),
                )
                self._proc = proc
                assert proc.stdout is not None
                buf = bytearray()
                while not self._stop_event.is_set() and gen == self._generation:
                    chunk = proc.stdout.read(FRAME_BYTES - len(buf))
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) >= FRAME_BYTES:
                        frame_bytes = bytes(buf[:FRAME_BYTES])
                        del buf[:FRAME_BYTES]
                        with self._frame_lock:
                            self._latest_rgb = frame_bytes
                            self._status_text = ""
                        wx.CallAfter(self._safe_refresh)
            except Exception as exc:
                with self._frame_lock:
                    self._status_text = f"Video error: {exc}"
                wx.CallAfter(self._safe_refresh)
            finally:
                if proc is not None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass
                if self._proc is proc:
                    self._proc = None

        threading.Thread(target=worker, daemon=True).start()

    def _safe_refresh(self) -> None:
        try:
            if self and not self.IsBeingDeleted() and self.panel:
                self.panel.Refresh(False)
        except Exception:
            pass

    def get_latest_frame(self) -> tuple[Optional[bytes], int, int]:
        with self._frame_lock:
            return self._latest_rgb, VIDEO_WIDTH, VIDEO_HEIGHT

    def stop_stream(self) -> None:
        self._generation += 1
        self._stop_event.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            self._proc = None
        with self._frame_lock:
            self._latest_rgb = None
            self._status_text = "TV stopped."
        self._safe_refresh()

    def _on_paint(self, _event: wx.PaintEvent) -> None:
        dc = wx.BufferedPaintDC(self.panel)
        w, h = self.panel.GetClientSize()
        dc.SetBackground(wx.Brush(wx.Colour(10, 10, 14)))
        dc.Clear()

        with self._frame_lock:
            rgb = self._latest_rgb
            status = self._status_text

        if rgb is not None and len(rgb) == FRAME_BYTES:
            img = wx.Image(VIDEO_WIDTH, VIDEO_HEIGHT, rgb)
            if w > 0 and h > 0 and (w != VIDEO_WIDTH or h != VIDEO_HEIGHT):
                scale = min(w / VIDEO_WIDTH, h / VIDEO_HEIGHT)
                draw_w = max(1, int(VIDEO_WIDTH * scale))
                draw_h = max(1, int(VIDEO_HEIGHT * scale))
                img = img.Scale(draw_w, draw_h, wx.IMAGE_QUALITY_BILINEAR)
                x = (w - draw_w) // 2
                y = (h - draw_h) // 2
            else:
                x, y = 0, 0
            dc.DrawBitmap(wx.Bitmap(img), x, y, False)
        elif status:
            dc.SetTextForeground(wx.Colour(160, 240, 180))
            dc.DrawText(status, 16, max(16, h // 2 - 10))

    def _on_close(self, event: wx.CloseEvent) -> None:
        self.stop_stream()
        if self.IsFullScreen():
            self.ShowFullScreen(False)
        self.Hide()
        if self._on_close_callback:
            self._on_close_callback()
        event.Veto()


def capture_stream_snapshot(url: str, timeout: int = 10) -> Optional[bytes]:
    """Grab a single RGB24 video frame from a live TV/video stream via FFmpeg."""
    ffmpeg = get_ffmpeg_exe()
    target_url = resolve_radio_stream_url(url)
    cmd = [ffmpeg, "-v", "error"]
    if target_url.lower().startswith("rtsp://"):
        cmd.extend(["-rtsp_transport", "tcp"])
    cmd.extend([
        "-i", target_url,
        "-an",
        "-vframes", "1",
        "-vf", f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "pipe:1",
    ])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        if proc.returncode == 0 and len(proc.stdout) >= FRAME_BYTES:
            return proc.stdout[:FRAME_BYTES]
    except Exception:
        pass
    return None


def describe_video_frame(
    rgb_bytes: bytes,
    width: int = VIDEO_WIDTH,
    height: int = VIDEO_HEIGHT,
    prev_gray: Optional[np.ndarray] = None,
    ocr_lang: str = "auto",
) -> tuple[str, Optional[np.ndarray]]:
    """Analyze brightness, scene change, and on-screen text (Windows OCR) for Audio Description."""
    if not rgb_bytes or len(rgb_bytes) < width * height * 3:
        return "ยังไม่มีภาพจากสตรีม", prev_gray

    arr = np.frombuffer(rgb_bytes[: width * height * 3], dtype=np.uint8).reshape((height, width, 3))
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    parts: list[str] = []
    if prev_gray is not None and prev_gray.shape == gray.shape:
        diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
        if diff > 22.0:
            parts.append("เปลี่ยนฉาก")

    mean_luma = float(np.mean(gray))
    if mean_luma < 35.0:
        parts.append("ฉากมืด")
    elif mean_luma < 85.0:
        parts.append("แสงน้อย")
    elif mean_luma > 200.0:
        parts.append("ฉากสว่างมาก")
    else:
        parts.append("แสงปกติ")

    bgra = cv2.cvtColor(arr, cv2.COLOR_RGB2BGRA)
    ocr_text = ""
    try:
        ocr_text = asyncio.run(_ocr_pixmap_bgra(bgra.tobytes(), width, height, ocr_lang)).strip()
    except Exception:
        ocr_text = ""

    if ocr_text:
        compact = " ".join(ocr_text.split())
        if len(compact) > 180:
            compact = compact[:177] + "..."
        parts.append(f"ข้อความบนจอ: {compact}")
    else:
        parts.append("ไม่พบข้อความบนจอ")

    return ", ".join(parts), gray
