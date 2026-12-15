"""SoundTube Player - Classic accessible UI (wxPython) with NVDA & JAWS support."""

from __future__ import annotations

import json
import os
import queue
import random
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import wx
import wx.lib.scrolledpanel as scrolled

from accessibility import CustomValueAccessible, ScreenReaderAnnouncer
from audio_engine import (
    NUM_BANDS,
    SUPPORTED_MEDIA_EXTS,
    AudioEngine,
    TrackInfo,
    format_time,
    probe_track_info,
)
from donate_dialog import DonateDialog
from downloader import (
    DownloadEvent,
    DownloadRequest,
    YouTubeDownloader,
    YouTubeSearchResult,
    search_youtube,
)
from pdf_converter import (
    ConversionEvent,
    ConversionRequest,
    PdfToWordWorker,
    list_ocr_languages,
)
from radio_stations import (
    BUILTIN_THAI_STATIONS,
    RADIO_CATEGORIES,
    RadioStation,
    fetch_online_thai_stations,
    is_valid_radio_url,
    normalize_radio_url,
)
from ai_describer import (
    GoogleTtsSpeaker,
    capture_video_file_frame,
    describe_frame_with_gemini,
    frames_differ,
    get_gemini_api_key,
)
from tv_channels import (
    BUILTIN_THAI_TV,
    TV_CATEGORIES,
    TvChannel,
    TvVideoFrame,
    capture_stream_snapshot,
    describe_video_frame,
    fetch_online_thai_tv,
    fetch_thai_ad_catalog,
)
from transcriber import (
    WHISPER_LANGUAGES,
    WHISPER_MODELS,
    AudioTranscriberWorker,
    TranscriptionEvent,
    TranscriptionRequest,
)
from vocal_separator import (
    SeparationEvent,
    SeparationRequest,
    VocalSeparator,
    find_existing_stems,
)
from voice_recorder import InputDeviceInfo, VoiceRecorder, list_input_devices

# --- Classic Studio Color Palette ---
COL_BG_DARK = wx.Colour(25, 26, 34)       # #191A22
COL_FRAME = wx.Colour(40, 42, 54)         # #282A36
COL_PANEL = wx.Colour(52, 55, 70)         # #343746
COL_HEADER = wx.Colour(32, 34, 46)        # #20222E
COL_GOLD = wx.Colour(212, 168, 67)        # #D4A843
COL_GOLD_DIM = wx.Colour(142, 110, 36)    # #8E6E24

COL_LCD_BG = wx.Colour(0, 0, 0)           # #000000
COL_LCD_BORDER = wx.Colour(28, 46, 28)    # #1C2E1C
COL_LCD_GREEN = wx.Colour(0, 255, 65)     # #00FF41
COL_LCD_GREEN_DIM = wx.Colour(22, 156, 51)
COL_LCD_AMBER = wx.Colour(255, 184, 0)
COL_LCD_RED = wx.Colour(255, 59, 48)

COL_PL_TEXT = wx.Colour(0, 230, 64)
COL_PL_SELECT_BG = wx.Colour(26, 61, 124)

COL_BTN_BG = wx.Colour(62, 66, 84)        # #3E4254
COL_BTN_TEXT = wx.Colour(236, 238, 244)
COL_LABEL_TEXT = wx.Colour(205, 210, 226)


class PlayerTitleBar(wx.Panel):
    """Classic header bar with amber accent lines."""

    def __init__(self, parent: wx.Window, title: str) -> None:
        super().__init__(parent, size=(-1, 22))
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._title = title
        self.Bind(wx.EVT_PAINT, self._on_paint)

    def _on_paint(self, _event: wx.PaintEvent) -> None:
        dc = wx.BufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(COL_HEADER))
        dc.Clear()

        dc.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        tw, th = dc.GetTextExtent(self._title)
        tx = max(8, (w - tw) // 2)
        ty = (h - th) // 2

        # Gold ribbed accent bars on left & right
        for offset in (-3, 0, 3):
            y = h // 2 + offset
            pen = wx.Pen(COL_GOLD if offset == 0 else COL_GOLD_DIM, 1)
            dc.SetPen(pen)
            if tx > 16:
                dc.DrawLine(6, y, tx - 8, y)
            rx = tx + tw + 8
            if rx < w - 6:
                dc.DrawLine(rx, y, w - 6, y)

        dc.SetTextForeground(COL_GOLD)
        dc.DrawText(self._title, tx, ty)


class SpectrumCanvas(wx.Panel):
    """Real-time 16-band Spectrum Analyzer / Oscilloscope panel (click to cycle mode)."""

    def __init__(self, parent: wx.Window, on_click) -> None:
        super().__init__(parent, size=(-1, 56), style=wx.BORDER_SIMPLE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetBackgroundColour(wx.Colour(5, 8, 5))
        self._on_click = on_click
        self.mode: str = "spectrum"  # "spectrum", "scope", "off"
        self._bar_levels = [0.0] * NUM_BANDS
        self._peak_levels = [0.0] * NUM_BANDS
        self._peak_hold = [0] * NUM_BANDS
        self._bands = [0.0] * NUM_BANDS
        self._wave = [0.0] * 48

        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_LEFT_DOWN, lambda _e: self._on_click())

    def update_data(self, bands: list[float], wave: list[float]) -> None:
        self._bands = bands
        self._wave = wave
        self.Refresh(False)

    def _on_paint(self, _event: wx.PaintEvent) -> None:
        dc = wx.BufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(wx.Colour(5, 8, 5)))
        dc.Clear()

        if self.mode == "off":
            dc.SetFont(wx.Font(8, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
            dc.SetTextForeground(wx.Colour(29, 74, 36))
            msg = "ANALYZER OFF (CLICK TO ENABLE)"
            tw, th = dc.GetTextExtent(msg)
            dc.DrawText(msg, max(4, (w - tw) // 2), max(2, (h - th) // 2))
            return

        if self.mode == "spectrum":
            pad_x = 4
            usable_w = max(16, w - 2 * pad_x)
            bar_slot = usable_w / NUM_BANDS
            bar_w = max(4, int(bar_slot) - 2)
            max_h = max(8, h - 6)

            for i in range(NUM_BANDS):
                target = self._bands[i] if i < len(self._bands) else 0.0
                if target >= self._bar_levels[i]:
                    self._bar_levels[i] = target
                else:
                    self._bar_levels[i] = max(0.0, self._bar_levels[i] - 0.085)

                if self._bar_levels[i] >= self._peak_levels[i]:
                    self._peak_levels[i] = self._bar_levels[i]
                    self._peak_hold[i] = 10
                else:
                    if self._peak_hold[i] > 0:
                        self._peak_hold[i] -= 1
                    else:
                        self._peak_levels[i] = max(0.0, self._peak_levels[i] - 0.035)

                bx0 = int(pad_x + i * bar_slot)
                bar_px = int(self._bar_levels[i] * max_h)

                y = h - 3
                while y > h - 3 - bar_px:
                    seg_top = max(3, y - 2)
                    frac = (h - 3 - y) / max(1, max_h)
                    if frac < 0.55:
                        col = wx.Colour(0, 224, 56)
                    elif frac < 0.80:
                        col = wx.Colour(230, 230, 0)
                    else:
                        col = wx.Colour(255, 59, 31)
                    dc.SetBrush(wx.Brush(col))
                    dc.SetPen(wx.TRANSPARENT_PEN)
                    dc.DrawRectangle(bx0, seg_top, bar_w, max(1, y - seg_top))
                    y -= 3

                if self._peak_levels[i] > 0.02:
                    py = max(3, h - 3 - int(self._peak_levels[i] * max_h))
                    dc.SetBrush(wx.Brush(wx.Colour(182, 255, 200)))
                    dc.SetPen(wx.TRANSPARENT_PEN)
                    dc.DrawRectangle(bx0, py - 1, bar_w, 2)

        elif self.mode == "scope":
            mid = h // 2
            dc.SetPen(wx.Pen(wx.Colour(13, 40, 18), 1))
            dc.DrawLine(0, mid, w, mid)
            count = len(self._wave)
            if count >= 2:
                pts = []
                for i, val in enumerate(self._wave):
                    x = int(4 + (i / (count - 1)) * max(1, w - 8))
                    y = int(mid - val * (h * 0.42))
                    pts.append(wx.Point(x, y))
                dc.SetPen(wx.Pen(COL_LCD_GREEN, 2))
                dc.DrawLines(pts)


class SoundTubeFrame(wx.Frame):
    """SoundPlayer 2.0: Accessible Music Player, YouTube Downloader, Thai Online Radio, Recorder, PDF-to-Word & AI Vocal Separator."""

    def __init__(self, base_dir: Path) -> None:
        super().__init__(
            None,
            title="SoundPlayer 2.0 (Accessible)",
            size=(860, 940),
            style=wx.DEFAULT_FRAME_STYLE,
        )
        self.base_dir = base_dir
        self.downloads_dir = base_dir / "downloads"
        self.separated_dir = self.downloads_dir / "separated"
        self.recordings_dir = self.downloads_dir / "recordings"
        self.docs_dir = self.downloads_dir / "documents"
        self.cache_dir = self.downloads_dir / ".audio_cache"
        self.state_file = base_dir / "state.json"

        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.separated_dir.mkdir(parents=True, exist_ok=True)
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.engine = AudioEngine(cache_dir=self.cache_dir)
        self.downloader = YouTubeDownloader()
        self.dl_queue: queue.Queue[DownloadEvent] = queue.Queue()
        self.yt_search_results: list[YouTubeSearchResult] = []
        self.yt_search_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.radio_stations: list[RadioStation] = list(BUILTIN_THAI_STATIONS)
        self.filtered_radio_stations: list[RadioStation] = list(BUILTIN_THAI_STATIONS)
        self.deleted_radio_urls: set[str] = set()
        self.radio_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.tv_channels: list[TvChannel] = list(BUILTIN_THAI_TV)
        self.filtered_tv_channels: list[TvChannel] = list(BUILTIN_THAI_TV)
        self.deleted_tv_urls: set[str] = set()
        self.tv_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.tv_ad_queue: queue.Queue[tuple[str, object, bool]] = queue.Queue()
        self.tv_video_frame: Optional[TvVideoFrame] = None
        self.current_tv_channel: Optional[TvChannel] = None
        self._tv_ad_busy: bool = False
        self._tv_ad_prev_gray = None
        self._tv_ad_last_text: str = ""
        self._tv_ad_last_time: float = 0.0
        self.gemini_api_key: str = ""
        self.tts_speaker = GoogleTtsSpeaker()
        self.separator = VocalSeparator()
        self.sep_queue: queue.Queue[SeparationEvent] = queue.Queue()
        self.recorder = VoiceRecorder()
        self._input_devices: list[InputDeviceInfo] = []
        self.pdf_queue: queue.Queue[ConversionEvent] = queue.Queue()
        self.pdf_worker = PdfToWordWorker(on_event=self.pdf_queue.put)
        self._ocr_languages: list[tuple[str, str]] = []
        self._last_pdf_output: Optional[Path] = None
        self.stt_queue: queue.Queue[TranscriptionEvent] = queue.Queue()
        self.stt_worker = AudioTranscriberWorker(on_event=self.stt_queue.put)
        self._stt_plain_text: str = ""
        self._stt_ts_text: str = ""
        self._stt_srt_text: str = ""
        self._last_stt_output: Optional[Path] = None
        self.announcer = ScreenReaderAnnouncer(self)

        self.playlist: list[TrackInfo] = []
        self.current_index: int = -1
        self.shuffle_enabled: bool = False
        self.repeat_mode: str = "all"  # "off", "all", "one"
        self.time_remaining_mode: bool = False
        self.yt_visible: bool = True
        self.radio_visible: bool = True
        self.tv_visible: bool = True
        self.sep_visible: bool = True
        self.rec_visible: bool = True
        self.pdf_visible: bool = True
        self.stt_visible: bool = True
        self.pl_visible: bool = True
        self.always_on_top: bool = False
        self.vocal_mix_mode: str = "normal"  # "normal", "instrumental", "vocals"

        self._load_generation: int = 0
        self._is_loading_track: bool = False
        self._marquee_text: str = "SOUNDPLAYER 2.0 - READY   ***   "
        self._marquee_offset: int = 0
        self._marquee_tick: int = 0
        self._seek_dragging: bool = False
        self._last_dl_milestone: int = -1
        self._last_sep_milestone: int = -1
        self._last_pdf_milestone: int = -1
        self._last_stt_milestone: int = -1
        self._last_seek_announce: float = 0.0

        self.SetBackgroundColour(COL_BG_DARK)
        self.SetMinSize((640, 360))
        self._load_app_icon()

        self._build_ui()
        self._load_state()
        self._refresh_playlist_ui()
        self._filter_radio_stations()
        self._filter_tv_channels()
        self._update_toggle_labels()
        self._update_deck_visibility()

        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_tick, self._timer)
        self._timer.Start(50)

        self.Centre()

    # ==================== UI CONSTRUCTION ====================

    def _load_app_icon(self) -> None:
        candidates = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "app.ico")
        candidates.append(self.base_dir / "app.ico")
        candidates.append(Path(__file__).resolve().parent / "app.ico")
        for ico in candidates:
            if ico.exists():
                try:
                    self.SetIcon(wx.Icon(str(ico), wx.BITMAP_TYPE_ICO))
                    return
                except Exception:
                    pass

    def _style_button(
        self,
        btn: wx.Button,
        fg: wx.Colour = COL_BTN_TEXT,
        bg: wx.Colour = COL_BTN_BG,
        font_size: int = 8,
    ) -> wx.Button:
        btn.SetBackgroundColour(bg)
        btn.SetForegroundColour(fg)
        btn.SetFont(wx.Font(font_size, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        return btn

    def _build_ui(self) -> None:
        self.root_panel = scrolled.ScrolledPanel(self)
        self.root_panel.SetBackgroundColour(COL_BG_DARK)
        self.root_panel.SetupScrolling(scroll_x=False, scroll_y=True)
        root_sizer = wx.BoxSizer(wx.VERTICAL)

        # ==================== DECK 1: MAIN PLAYER ====================
        self.main_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.main_deck.SetBackgroundColour(COL_FRAME)
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        main_sizer.Add(PlayerTitleBar(self.main_deck, "SOUNDPLAYER 2.0"), 0, wx.EXPAND | wx.ALL, 3)

        # LCD Row
        lcd_row = wx.BoxSizer(wx.HORIZONTAL)

        # Left LCD (Timer + Tech info)
        lcd_left = wx.Panel(self.main_deck, size=(215, 92), style=wx.BORDER_SIMPLE)
        lcd_left.SetBackgroundColour(COL_LCD_BG)
        lcd_left_sizer = wx.BoxSizer(wx.VERTICAL)

        timer_row = wx.BoxSizer(wx.HORIZONTAL)
        self.state_glyph = wx.StaticText(lcd_left, label="■", size=(26, -1))
        self.state_glyph.SetForegroundColour(COL_LCD_RED)
        self.state_glyph.SetFont(wx.Font(14, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))

        self.time_label = wx.StaticText(lcd_left, label="00:00", style=wx.ALIGN_RIGHT)
        self.time_label.SetForegroundColour(COL_LCD_GREEN)
        self.time_label.SetFont(wx.Font(22, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Consolas"))
        self.time_label.SetToolTip("Click or press Alt+I to read elapsed/remaining time")
        self.time_label.Bind(wx.EVT_LEFT_DOWN, lambda _e: self._toggle_time_mode())

        timer_row.Add(self.state_glyph, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        timer_row.AddStretchSpacer(1)
        timer_row.Add(self.time_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        lcd_left_sizer.Add(timer_row, 1, wx.EXPAND | wx.TOP, 4)

        badge_row = wx.BoxSizer(wx.HORIZONTAL)
        self.kbps_lbl = wx.StaticText(lcd_left, label="--- kbps")
        self.khz_lbl = wx.StaticText(lcd_left, label="-- kHz")
        self.ch_lbl = wx.StaticText(lcd_left, label="STEREO")
        badge_font = wx.Font(8, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Consolas")
        for lbl in (self.kbps_lbl, self.khz_lbl, self.ch_lbl):
            lbl.SetForegroundColour(COL_LCD_GREEN_DIM)
            lbl.SetFont(badge_font)
        badge_row.Add(self.kbps_lbl, 0, wx.LEFT, 8)
        badge_row.Add(self.khz_lbl, 0, wx.LEFT, 10)
        badge_row.AddStretchSpacer(1)
        badge_row.Add(self.ch_lbl, 0, wx.RIGHT, 8)
        lcd_left_sizer.Add(badge_row, 0, wx.EXPAND | wx.BOTTOM, 6)

        lcd_left.SetSizer(lcd_left_sizer)
        lcd_row.Add(lcd_left, 0, wx.EXPAND | wx.RIGHT, 6)

        # Right LCD (Marquee + Spectrum)
        lcd_right = wx.Panel(self.main_deck, size=(-1, 92), style=wx.BORDER_SIMPLE)
        lcd_right.SetBackgroundColour(COL_LCD_BG)
        lcd_right_sizer = wx.BoxSizer(wx.VERTICAL)

        self.marquee_lbl = wx.StaticText(lcd_right, label=self._marquee_text, style=wx.ST_NO_AUTORESIZE)
        self.marquee_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.marquee_lbl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        lcd_right_sizer.Add(self.marquee_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.viz_panel = SpectrumCanvas(lcd_right, self._cycle_viz_mode)
        lcd_right_sizer.Add(self.viz_panel, 1, wx.EXPAND | wx.ALL, 5)
        lcd_right.SetSizer(lcd_right_sizer)
        lcd_row.Add(lcd_right, 1, wx.EXPAND)

        main_sizer.Add(lcd_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        # Seek Slider (Accessible!)
        seek_row = wx.BoxSizer(wx.HORIZONTAL)
        seek_lbl = wx.StaticText(self.main_deck, label="Seek:")
        seek_lbl.SetForegroundColour(COL_LABEL_TEXT)
        seek_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.seek_slider = wx.Slider(
            self.main_deck,
            value=0,
            minValue=0,
            maxValue=1000,
            style=wx.SL_HORIZONTAL,
            name="Playback Seek Position",
        )
        self.seek_slider.SetBackgroundColour(COL_FRAME)
        self.seek_slider.SetAccessible(
            CustomValueAccessible(
                self.seek_slider,
                name_fn=lambda: "Seek Position",
                value_fn=self._get_seek_accessible_value,
            )
        )
        self.seek_slider.Bind(wx.EVT_SCROLL_THUMBTRACK, self._on_seek_thumb_track)
        self.seek_slider.Bind(wx.EVT_SCROLL_THUMBRELEASE, self._on_seek_thumb_release)
        self.seek_slider.Bind(wx.EVT_SCROLL_CHANGED, self._on_seek_changed)

        seek_row.Add(seek_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        seek_row.Add(self.seek_slider, 1, wx.EXPAND)
        main_sizer.Add(seek_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        # Transport Buttons + Volume Row
        ctrl_row = wx.BoxSizer(wx.HORIZONTAL)

        self.prev_btn = self._style_button(wx.Button(self.main_deck, label="|< P&rev", size=(60, 28)), font_size=8)
        self.play_btn = self._style_button(wx.Button(self.main_deck, label="▶ Pla&y", size=(60, 28)), fg=COL_LCD_GREEN)
        self.pause_btn = self._style_button(wx.Button(self.main_deck, label="❚❚ &Pause", size=(66, 28)), fg=COL_LCD_AMBER)
        self.stop_btn = self._style_button(wx.Button(self.main_deck, label="■ &Stop", size=(58, 28)), fg=COL_LCD_RED)
        self.next_btn = self._style_button(wx.Button(self.main_deck, label="&Next >|", size=(58, 28)))
        self.open_btn = self._style_button(wx.Button(self.main_deck, label="⏏ &Open", size=(58, 28)))

        self.prev_btn.Bind(wx.EVT_BUTTON, lambda _e: self.prev_track())
        self.play_btn.Bind(wx.EVT_BUTTON, lambda _e: self.play_selected_or_resume())
        self.pause_btn.Bind(wx.EVT_BUTTON, lambda _e: self.toggle_pause())
        self.stop_btn.Bind(wx.EVT_BUTTON, lambda _e: self.stop_playback())
        self.next_btn.Bind(wx.EVT_BUTTON, lambda _e: self.next_track())
        self.open_btn.Bind(wx.EVT_BUTTON, lambda _e: self.add_files_dialog())

        for b in (self.prev_btn, self.play_btn, self.pause_btn, self.stop_btn, self.next_btn, self.open_btn):
            ctrl_row.Add(b, 0, wx.RIGHT, 2)

        vol_lbl = wx.StaticText(self.main_deck, label="Vol:")
        vol_lbl.SetForegroundColour(COL_LABEL_TEXT)
        vol_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        ctrl_row.Add(vol_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 6)

        self.vol_slider = wx.Slider(
            self.main_deck,
            value=80,
            minValue=0,
            maxValue=100,
            size=(110, -1),
            style=wx.SL_HORIZONTAL,
            name="Volume",
        )
        self.vol_slider.SetBackgroundColour(COL_FRAME)
        self.vol_slider.SetAccessible(
            CustomValueAccessible(
                self.vol_slider,
                name_fn=lambda: "Volume",
                value_fn=lambda: f"{self.vol_slider.GetValue()} percent",
            )
        )
        self.vol_slider.Bind(wx.EVT_SLIDER, self._on_volume_slider)
        ctrl_row.Add(self.vol_slider, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)

        self.vol_pct_lbl = wx.StaticText(self.main_deck, label="80%", size=(36, -1))
        self.vol_pct_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.vol_pct_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Consolas"))
        ctrl_row.Add(self.vol_pct_lbl, 0, wx.ALIGN_CENTER_VERTICAL)

        main_sizer.Add(ctrl_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        # Mode & Deck Toggle Rows
        deck_row = wx.BoxSizer(wx.HORIZONTAL)
        self.yt_btn = self._style_button(wx.Button(self.main_deck, label="YT: On", size=(62, 24)), font_size=8)
        self.radio_btn = self._style_button(wx.Button(self.main_deck, label="Radio: On", size=(76, 24)), font_size=8)
        self.tv_btn = self._style_button(wx.Button(self.main_deck, label="TV: On", size=(60, 24)), font_size=8)
        self.ai_btn = self._style_button(wx.Button(self.main_deck, label="AI: On", size=(60, 24)), font_size=8)
        self.rec_btn = self._style_button(wx.Button(self.main_deck, label="REC: On", size=(66, 24)), font_size=8)
        self.pdf_btn = self._style_button(wx.Button(self.main_deck, label="PDF: On", size=(66, 24)), font_size=8)
        self.stt_btn = self._style_button(wx.Button(self.main_deck, label="STT: On", size=(64, 24)), font_size=8)
        self.pl_btn = self._style_button(wx.Button(self.main_deck, label="PL: On", size=(60, 24)), font_size=8)

        self.yt_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_yt_deck())
        self.radio_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_radio_deck())
        self.tv_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_tv_deck())
        self.ai_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_sep_deck())
        self.rec_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_rec_deck())
        self.pdf_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_pdf_deck())
        self.stt_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_stt_deck())
        self.pl_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_pl_deck())

        for b in (self.yt_btn, self.radio_btn, self.tv_btn, self.ai_btn, self.rec_btn, self.pdf_btn, self.stt_btn, self.pl_btn):
            deck_row.Add(b, 0, wx.RIGHT, 4)
        main_sizer.Add(deck_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        mode_row = wx.BoxSizer(wx.HORIZONTAL)
        self.shf_btn = self._style_button(wx.Button(self.main_deck, label="SHF: Off", size=(68, 24)), font_size=8)
        self.rep_btn = self._style_button(wx.Button(self.main_deck, label="REP: All", size=(70, 24)), font_size=8)
        self.speech_btn = self._style_button(wx.Button(self.main_deck, label="Speech: On", size=(84, 24)), font_size=8)
        self.status_btn = self._style_button(wx.Button(self.main_deck, label="Status (Alt+I)", size=(88, 24)), font_size=8)
        self.pin_btn = self._style_button(wx.Button(self.main_deck, label="Pin: Off", size=(62, 24)), font_size=8)
        self.donate_btn = self._style_button(wx.Button(self.main_deck, label="Donate (QR)", size=(80, 24)), fg=COL_GOLD, font_size=8)
        self.help_btn = self._style_button(wx.Button(self.main_deck, label="Help (F1)", size=(64, 24)), font_size=8)

        self.shf_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_shuffle())
        self.rep_btn.Bind(wx.EVT_BUTTON, lambda _e: self._cycle_repeat())
        self.speech_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_speech())
        self.status_btn.Bind(wx.EVT_BUTTON, lambda _e: self.announce_full_status())
        self.pin_btn.Bind(wx.EVT_BUTTON, lambda _e: self._toggle_on_top())
        self.donate_btn.Bind(wx.EVT_BUTTON, lambda _e: self.open_donate_dialog())
        self.help_btn.Bind(wx.EVT_BUTTON, lambda _e: self._show_shortcuts())

        for b in (
            self.shf_btn,
            self.rep_btn,
            self.speech_btn,
            self.status_btn,
            self.pin_btn,
            self.donate_btn,
            self.help_btn,
        ):
            mode_row.Add(b, 0, wx.RIGHT, 4)

        main_sizer.Add(mode_row, 0, wx.EXPAND | wx.ALL, 6)
        self.main_deck.SetSizer(main_sizer)
        root_sizer.Add(self.main_deck, 0, wx.EXPAND | wx.ALL, 4)

        # ==================== DECK 2: YOUTUBE DOWNLOADER ====================
        self.yt_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.yt_deck.SetBackgroundColour(COL_FRAME)
        yt_sizer = wx.BoxSizer(wx.VERTICAL)

        yt_sizer.Add(PlayerTitleBar(self.yt_deck, "YOUTUBE DOWNLOADER"), 0, wx.EXPAND | wx.ALL, 3)

        yt_search_row = wx.BoxSizer(wx.HORIZONTAL)
        yt_search_lbl = wx.StaticText(self.yt_deck, label="Search YT:")
        yt_search_lbl.SetForegroundColour(COL_LABEL_TEXT)
        yt_search_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.yt_search_ctrl = wx.TextCtrl(
            self.yt_deck,
            value="",
            style=wx.TE_PROCESS_ENTER,
            name="Search YouTube Video",
        )
        self.yt_search_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.yt_search_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.yt_search_ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.yt_search_ctrl.Bind(wx.EVT_TEXT_ENTER, lambda _e: self.start_youtube_search())

        self.yt_search_btn = self._style_button(wx.Button(self.yt_deck, label="Search", size=(64, 24)))
        self.yt_ad_btn = self._style_button(wx.Button(self.yt_deck, label="Thai AD", size=(64, 24)))
        self.yt_clear_search_btn = self._style_button(wx.Button(self.yt_deck, label="Clear", size=(50, 24)))
        self.yt_search_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_youtube_search())
        self.yt_ad_btn.Bind(wx.EVT_BUTTON, lambda _e: self._search_thai_ad_youtube())
        self.yt_clear_search_btn.Bind(wx.EVT_BUTTON, lambda _e: self.clear_youtube_search())

        yt_search_row.Add(yt_search_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        yt_search_row.Add(self.yt_search_ctrl, 1, wx.EXPAND | wx.RIGHT, 4)
        yt_search_row.Add(self.yt_search_btn, 0, wx.RIGHT, 3)
        yt_search_row.Add(self.yt_ad_btn, 0, wx.RIGHT, 3)
        yt_search_row.Add(self.yt_clear_search_btn, 0)
        yt_sizer.Add(yt_search_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.yt_search_listbox = wx.ListBox(
            self.yt_deck,
            size=(-1, 88),
            style=wx.LB_SINGLE | wx.LB_NEEDED_SB,
            name="YouTube Search Results",
        )
        self.yt_search_listbox.SetBackgroundColour(COL_LCD_BG)
        self.yt_search_listbox.SetForegroundColour(COL_LCD_GREEN)
        self.yt_search_listbox.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.yt_search_listbox.Bind(wx.EVT_LISTBOX, self._on_yt_search_select)
        self.yt_search_listbox.Bind(wx.EVT_LISTBOX_DCLICK, self._on_yt_search_activate)
        self.yt_search_listbox.Bind(wx.EVT_KEY_DOWN, self._on_yt_search_keydown)
        self.yt_search_listbox.Hide()
        yt_sizer.Add(self.yt_search_listbox, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        url_row = wx.BoxSizer(wx.HORIZONTAL)
        url_lbl = wx.StaticText(self.yt_deck, label="YouTube URL (Alt+U):")
        url_lbl.SetForegroundColour(COL_LABEL_TEXT)
        url_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.url_ctrl = wx.TextCtrl(
            self.yt_deck,
            value="",
            style=wx.TE_PROCESS_ENTER,
            name="YouTube URL",
        )
        self.url_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.url_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.url_ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.url_ctrl.Bind(wx.EVT_TEXT_ENTER, lambda _e: self.start_download())

        self.paste_btn = self._style_button(wx.Button(self.yt_deck, label="Paste", size=(54, 24)))
        self.dl_btn = self._style_button(wx.Button(self.yt_deck, label="Do&wnload", size=(82, 24)), fg=COL_LCD_GREEN)
        self.cancel_btn = self._style_button(wx.Button(self.yt_deck, label="Cancel", size=(58, 24)), fg=COL_LCD_RED)
        self.cancel_btn.Disable()

        self.paste_btn.Bind(wx.EVT_BUTTON, lambda _e: self._paste_url())
        self.dl_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_download())
        self.cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self.cancel_download())

        url_row.Add(url_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        url_row.Add(self.url_ctrl, 1, wx.EXPAND | wx.RIGHT, 4)
        url_row.Add(self.paste_btn, 0, wx.RIGHT, 3)
        url_row.Add(self.dl_btn, 0, wx.RIGHT, 3)
        url_row.Add(self.cancel_btn, 0)
        yt_sizer.Add(url_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        opt_row = wx.BoxSizer(wx.HORIZONTAL)
        self.rb_mp3 = wx.RadioButton(self.yt_deck, label="MP3 Audio", style=wx.RB_GROUP)
        self.rb_mp4 = wx.RadioButton(self.yt_deck, label="MP4 Video")
        self.rb_both = wx.RadioButton(self.yt_deck, label="MP3 + MP4")
        self.rb_mp3.SetValue(True)
        for rb in (self.rb_mp3, self.rb_mp4, self.rb_both):
            rb.SetForegroundColour(COL_LABEL_TEXT)
            rb.SetBackgroundColour(COL_FRAME)
            rb.Bind(wx.EVT_RADIOBUTTON, self._on_dl_mode_changed)
            opt_row.Add(rb, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

        q_lbl = wx.StaticText(self.yt_deck, label="Quality:")
        q_lbl.SetForegroundColour(COL_LABEL_TEXT)
        self.quality_choice = wx.Choice(self.yt_deck, choices=["320 kbps", "192 kbps", "128 kbps"], name="Download Quality")
        self.quality_choice.SetSelection(1)

        self.chk_playlist = wx.CheckBox(self.yt_deck, label="Playlist")
        self.chk_auto_add = wx.CheckBox(self.yt_deck, label="Auto-Add")
        self.chk_auto_add.SetValue(True)
        for chk in (self.chk_playlist, self.chk_auto_add):
            chk.SetForegroundColour(COL_LABEL_TEXT)
            chk.SetBackgroundColour(COL_FRAME)

        opt_row.Add(q_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        opt_row.Add(self.quality_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        opt_row.Add(self.chk_playlist, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        opt_row.Add(self.chk_auto_add, 0, wx.ALIGN_CENTER_VERTICAL)
        yt_sizer.Add(opt_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        prog_row = wx.BoxSizer(wx.HORIZONTAL)
        self.dl_gauge = wx.Gauge(self.yt_deck, range=100, size=(-1, 18), style=wx.GA_HORIZONTAL, name="Download Progress")
        self.folder_btn = self._style_button(wx.Button(self.yt_deck, label="Open Folder", size=(86, 22)))
        self.folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_downloads_folder())

        prog_row.Add(self.dl_gauge, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        prog_row.Add(self.folder_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        yt_sizer.Add(prog_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.dl_status_txt = wx.TextCtrl(
            self.yt_deck,
            value="Ready - Paste a YouTube link to download MP3 or MP4 (Alt+D to read progress)",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="Download Status",
        )
        self.dl_status_txt.SetBackgroundColour(COL_FRAME)
        self.dl_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.dl_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        yt_sizer.Add(self.dl_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.yt_deck.SetSizer(yt_sizer)
        root_sizer.Add(self.yt_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.2: THAI ONLINE RADIO ====================
        self.radio_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.radio_deck.SetBackgroundColour(COL_FRAME)
        radio_sizer = wx.BoxSizer(wx.VERTICAL)

        radio_sizer.Add(PlayerTitleBar(self.radio_deck, "THAI ONLINE RADIO (สถานีวิทยุออนไลน์ไทย)"), 0, wx.EXPAND | wx.ALL, 3)

        radio_top_row = wx.BoxSizer(wx.HORIZONTAL)
        cat_lbl = wx.StaticText(self.radio_deck, label="Category:")
        cat_lbl.SetForegroundColour(COL_LABEL_TEXT)
        cat_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.radio_cat_choice = wx.Choice(self.radio_deck, choices=RADIO_CATEGORIES, name="Radio Category")
        self.radio_cat_choice.SetSelection(0)
        self.radio_cat_choice.Bind(wx.EVT_CHOICE, lambda _e: self._filter_radio_stations())

        search_lbl = wx.StaticText(self.radio_deck, label="Search:")
        search_lbl.SetForegroundColour(COL_LABEL_TEXT)
        search_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.radio_search_ctrl = wx.TextCtrl(self.radio_deck, value="", name="Search Radio Station")
        self.radio_search_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.radio_search_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.radio_search_ctrl.Bind(wx.EVT_TEXT, lambda _e: self._filter_radio_stations())

        self.radio_play_btn = self._style_button(wx.Button(self.radio_deck, label="▶ Play Radio", size=(88, 24)), fg=COL_LCD_GREEN)
        self.radio_stop_btn = self._style_button(wx.Button(self.radio_deck, label="■ Stop", size=(56, 24)), fg=COL_LCD_RED)
        self.radio_refresh_btn = self._style_button(wx.Button(self.radio_deck, label="Refresh Online", size=(92, 24)))
        self.radio_add_btn = self._style_button(wx.Button(self.radio_deck, label="+ Add URL", size=(74, 24)))
        self.radio_del_btn = self._style_button(wx.Button(self.radio_deck, label="Delete", size=(60, 24)), fg=COL_LCD_RED)

        self.radio_play_btn.Bind(wx.EVT_BUTTON, lambda _e: self.play_selected_radio())
        self.radio_stop_btn.Bind(wx.EVT_BUTTON, lambda _e: self.stop_playback())
        self.radio_refresh_btn.Bind(wx.EVT_BUTTON, lambda _e: self.refresh_online_radio())
        self.radio_add_btn.Bind(wx.EVT_BUTTON, lambda _e: self.add_custom_radio_dialog())
        self.radio_del_btn.Bind(wx.EVT_BUTTON, lambda _e: self.delete_selected_radio())

        radio_top_row.Add(cat_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        radio_top_row.Add(self.radio_cat_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        radio_top_row.Add(search_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        radio_top_row.Add(self.radio_search_ctrl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        radio_top_row.Add(self.radio_play_btn, 0, wx.RIGHT, 3)
        radio_top_row.Add(self.radio_stop_btn, 0, wx.RIGHT, 3)
        radio_top_row.Add(self.radio_refresh_btn, 0, wx.RIGHT, 3)
        radio_top_row.Add(self.radio_add_btn, 0, wx.RIGHT, 3)
        radio_top_row.Add(self.radio_del_btn, 0)
        radio_sizer.Add(radio_top_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.radio_listbox = wx.ListBox(
            self.radio_deck,
            size=(-1, 120),
            style=wx.LB_SINGLE | wx.LB_NEEDED_SB,
            name="Thai Online Radio Stations",
        )
        self.radio_listbox.SetBackgroundColour(COL_LCD_BG)
        self.radio_listbox.SetForegroundColour(COL_LCD_GREEN)
        self.radio_listbox.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.radio_listbox.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self.play_selected_radio())
        self.radio_listbox.Bind(wx.EVT_KEY_DOWN, self._on_radio_keydown)
        radio_sizer.Add(self.radio_listbox, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.radio_status_txt = wx.TextCtrl(
            self.radio_deck,
            value=f"Ready - {len(BUILTIN_THAI_STATIONS)} Thai radio stations loaded (Alt+J to focus)",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="Radio Status",
        )
        self.radio_status_txt.SetBackgroundColour(COL_FRAME)
        self.radio_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.radio_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        radio_sizer.Add(self.radio_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.radio_deck.SetSizer(radio_sizer)
        root_sizer.Add(self.radio_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.3: THAI ONLINE TV ====================
        self.tv_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.tv_deck.SetBackgroundColour(COL_FRAME)
        tv_sizer = wx.BoxSizer(wx.VERTICAL)

        tv_sizer.Add(PlayerTitleBar(self.tv_deck, "THAI ONLINE TV (ทีวีออนไลน์ไทย)"), 0, wx.EXPAND | wx.ALL, 3)

        tv_top_row = wx.BoxSizer(wx.HORIZONTAL)
        tv_cat_lbl = wx.StaticText(self.tv_deck, label="Category:")
        tv_cat_lbl.SetForegroundColour(COL_LABEL_TEXT)
        tv_cat_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.tv_cat_choice = wx.Choice(self.tv_deck, choices=TV_CATEGORIES, name="TV Category")
        self.tv_cat_choice.SetSelection(0)
        self.tv_cat_choice.Bind(wx.EVT_CHOICE, lambda _e: self._filter_tv_channels())

        tv_search_lbl = wx.StaticText(self.tv_deck, label="Search:")
        tv_search_lbl.SetForegroundColour(COL_LABEL_TEXT)
        tv_search_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.tv_search_ctrl = wx.TextCtrl(self.tv_deck, value="", name="Search TV Channel")
        self.tv_search_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.tv_search_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.tv_search_ctrl.Bind(wx.EVT_TEXT, lambda _e: self._filter_tv_channels())

        self.tv_play_btn = self._style_button(wx.Button(self.tv_deck, label="▶ Watch TV", size=(86, 24)), fg=COL_LCD_GREEN)
        self.tv_stop_btn = self._style_button(wx.Button(self.tv_deck, label="■ Stop", size=(56, 24)), fg=COL_LCD_RED)
        self.tv_refresh_btn = self._style_button(wx.Button(self.tv_deck, label="Refresh Online", size=(92, 24)))
        self.tv_add_btn = self._style_button(wx.Button(self.tv_deck, label="+ Add URL", size=(74, 24)))
        self.tv_del_btn = self._style_button(wx.Button(self.tv_deck, label="Delete", size=(60, 24)), fg=COL_LCD_RED)
        self.chk_tv_video = wx.CheckBox(self.tv_deck, label="Video")
        self.chk_tv_video.SetValue(True)
        self.chk_tv_video.SetForegroundColour(COL_LABEL_TEXT)
        self.chk_tv_video.SetBackgroundColour(COL_FRAME)

        self.tv_play_btn.Bind(wx.EVT_BUTTON, lambda _e: self.play_selected_tv())
        self.tv_stop_btn.Bind(wx.EVT_BUTTON, lambda _e: self.stop_playback())
        self.tv_refresh_btn.Bind(wx.EVT_BUTTON, lambda _e: self.refresh_online_tv())
        self.tv_add_btn.Bind(wx.EVT_BUTTON, lambda _e: self.add_custom_tv_dialog())
        self.tv_del_btn.Bind(wx.EVT_BUTTON, lambda _e: self.delete_selected_tv())

        tv_top_row.Add(tv_cat_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        tv_top_row.Add(self.tv_cat_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        tv_top_row.Add(tv_search_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        tv_top_row.Add(self.tv_search_ctrl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        tv_top_row.Add(self.chk_tv_video, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        tv_top_row.Add(self.tv_play_btn, 0, wx.RIGHT, 3)
        tv_top_row.Add(self.tv_stop_btn, 0, wx.RIGHT, 3)
        tv_top_row.Add(self.tv_refresh_btn, 0, wx.RIGHT, 3)
        tv_top_row.Add(self.tv_add_btn, 0, wx.RIGHT, 3)
        tv_top_row.Add(self.tv_del_btn, 0)
        tv_sizer.Add(tv_top_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.tv_listbox = wx.ListBox(
            self.tv_deck,
            size=(-1, 100),
            style=wx.LB_SINGLE | wx.LB_NEEDED_SB,
            name="Thai Online TV Channels",
        )
        self.tv_listbox.SetBackgroundColour(COL_LCD_BG)
        self.tv_listbox.SetForegroundColour(COL_LCD_GREEN)
        self.tv_listbox.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.tv_listbox.Bind(wx.EVT_LISTBOX_DCLICK, lambda _e: self.play_selected_tv())
        self.tv_listbox.Bind(wx.EVT_KEY_DOWN, self._on_tv_keydown)
        tv_sizer.Add(self.tv_listbox, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        tv_ad_row = wx.BoxSizer(wx.HORIZONTAL)
        tv_audio_lbl = wx.StaticText(self.tv_deck, label="Audio Track (AD):")
        tv_audio_lbl.SetForegroundColour(COL_LABEL_TEXT)
        tv_audio_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.tv_audio_choice = wx.Choice(
            self.tv_deck,
            choices=["Main (Track 1)", "AD (Track 2)", "Track 3", "Mix Main + AD"],
            name="TV Audio Description Track",
        )
        self.tv_audio_choice.SetSelection(0)
        self.tv_audio_choice.Bind(wx.EVT_CHOICE, self._on_tv_audio_changed)

        self.chk_tv_auto_ad = wx.CheckBox(self.tv_deck, label="Auto AD (AI/OCR)")
        self.chk_tv_auto_ad.SetValue(False)
        self.chk_tv_auto_ad.SetForegroundColour(COL_LABEL_TEXT)
        self.chk_tv_auto_ad.SetBackgroundColour(COL_FRAME)

        self.tv_describe_btn = self._style_button(
            wx.Button(self.tv_deck, label="Describe Scene (AD)", size=(136, 24)),
            fg=COL_LCD_GREEN,
        )
        self.tv_describe_btn.Bind(wx.EVT_BUTTON, lambda _e: self.describe_current_tv_scene(manual=True))

        self.tv_ai_key_btn = self._style_button(
            wx.Button(self.tv_deck, label="Gemini Key", size=(84, 24)),
        )
        self.tv_ai_key_btn.Bind(wx.EVT_BUTTON, lambda _e: self.set_gemini_api_key_dialog())

        self.tv_ad_catalog_btn = self._style_button(
            wx.Button(self.tv_deck, label="Thai AD DB", size=(86, 24)),
        )
        self.tv_ad_catalog_btn.Bind(wx.EVT_BUTTON, lambda _e: self.load_thai_ad_catalog())

        tv_ad_row.Add(tv_audio_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        tv_ad_row.Add(self.tv_audio_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        tv_ad_row.Add(self.chk_tv_auto_ad, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        tv_ad_row.Add(self.tv_describe_btn, 0, wx.RIGHT, 4)
        tv_ad_row.Add(self.tv_ai_key_btn, 0, wx.RIGHT, 4)
        tv_ad_row.Add(self.tv_ad_catalog_btn, 0)
        tv_sizer.Add(tv_ad_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.tv_status_txt = wx.TextCtrl(
            self.tv_deck,
            value=f"Ready - {len(BUILTIN_THAI_TV)} Thai TV channels loaded (click Refresh Online for full IPTV list)",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="TV Status",
        )
        self.tv_status_txt.SetBackgroundColour(COL_FRAME)
        self.tv_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.tv_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        tv_sizer.Add(self.tv_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.tv_deck.SetSizer(tv_sizer)
        root_sizer.Add(self.tv_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.5: AI VOCAL SEPARATOR ====================
        self.sep_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.sep_deck.SetBackgroundColour(COL_FRAME)
        sep_sizer = wx.BoxSizer(wx.VERTICAL)

        sep_sizer.Add(PlayerTitleBar(self.sep_deck, "AI VOCAL SEPARATOR (DEMUCS)"), 0, wx.EXPAND | wx.ALL, 3)

        sep_ctrl_row = wx.BoxSizer(wx.HORIZONTAL)
        self.sep_btn = self._style_button(
            wx.Button(self.sep_deck, label="Separate &Vocals (Alt+V)", size=(162, 26)),
            fg=COL_LCD_GREEN,
        )
        self.sep_cancel_btn = self._style_button(
            wx.Button(self.sep_deck, label="Cancel", size=(58, 26)),
            fg=COL_LCD_RED,
        )
        self.sep_cancel_btn.Disable()
        self.mix_btn = self._style_button(
            wx.Button(self.sep_deck, label="Mix: Normal (Alt+K)", size=(148, 26)),
        )

        sep_fmt_lbl = wx.StaticText(self.sep_deck, label="Out:")
        sep_fmt_lbl.SetForegroundColour(COL_LABEL_TEXT)
        sep_fmt_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.sep_fmt_choice = wx.Choice(
            self.sep_deck,
            choices=["MP3 320k", "WAV 16-bit"],
            name="Separation Output Format",
        )
        self.sep_fmt_choice.SetSelection(0)

        self.chk_sep_auto_add = wx.CheckBox(self.sep_deck, label="Auto-Add Stems")
        self.chk_sep_auto_add.SetValue(False)
        self.chk_sep_auto_add.SetForegroundColour(COL_LABEL_TEXT)
        self.chk_sep_auto_add.SetBackgroundColour(COL_FRAME)

        self.sep_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_vocal_separation())
        self.sep_cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self.cancel_vocal_separation())
        self.mix_btn.Bind(wx.EVT_BUTTON, lambda _e: self._cycle_vocal_mix())

        sep_ctrl_row.Add(self.sep_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        sep_ctrl_row.Add(self.sep_cancel_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sep_ctrl_row.Add(self.mix_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        sep_ctrl_row.Add(sep_fmt_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        sep_ctrl_row.Add(self.sep_fmt_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        sep_ctrl_row.Add(self.chk_sep_auto_add, 0, wx.ALIGN_CENTER_VERTICAL)
        sep_sizer.Add(sep_ctrl_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        sep_prog_row = wx.BoxSizer(wx.HORIZONTAL)
        self.sep_gauge = wx.Gauge(
            self.sep_deck,
            range=100,
            size=(-1, 18),
            style=wx.GA_HORIZONTAL,
            name="Vocal Separation Progress",
        )
        self.add_stems_btn = self._style_button(
            wx.Button(self.sep_deck, label="+ Add Stems", size=(86, 22)),
        )
        self.sep_folder_btn = self._style_button(
            wx.Button(self.sep_deck, label="Open Folder", size=(86, 22)),
        )
        self.add_stems_btn.Bind(wx.EVT_BUTTON, lambda _e: self.add_current_stems_to_playlist())
        self.sep_folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_separated_folder())

        sep_prog_row.Add(self.sep_gauge, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sep_prog_row.Add(self.add_stems_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        sep_prog_row.Add(self.sep_folder_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        sep_sizer.Add(sep_prog_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.sep_status_txt = wx.TextCtrl(
            self.sep_deck,
            value="Ready - Select or play a track, then press Alt+V to separate Vocals & Instrumental with AI (Alt+G for status)",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="Vocal Separation Status",
        )
        self.sep_status_txt.SetBackgroundColour(COL_FRAME)
        self.sep_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.sep_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        sep_sizer.Add(self.sep_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.sep_deck.SetSizer(sep_sizer)
        root_sizer.Add(self.sep_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.6: VOICE RECORDER ====================
        self.rec_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.rec_deck.SetBackgroundColour(COL_FRAME)
        rec_sizer = wx.BoxSizer(wx.VERTICAL)

        rec_sizer.Add(PlayerTitleBar(self.rec_deck, "VOICE RECORDER"), 0, wx.EXPAND | wx.ALL, 3)

        rec_row1 = wx.BoxSizer(wx.HORIZONTAL)
        mic_lbl = wx.StaticText(self.rec_deck, label="Mic:")
        mic_lbl.SetForegroundColour(COL_LABEL_TEXT)
        mic_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self._input_devices = list_input_devices()
        mic_choices = [d.name for d in self._input_devices] or ["Default Microphone"]
        self.rec_device_choice = wx.Choice(self.rec_deck, choices=mic_choices, name="Microphone Input")
        self.rec_device_choice.SetSelection(0)

        rec_fmt_lbl = wx.StaticText(self.rec_deck, label="Format:")
        rec_fmt_lbl.SetForegroundColour(COL_LABEL_TEXT)
        rec_fmt_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.rec_fmt_choice = wx.Choice(
            self.rec_deck,
            choices=["WAV 16-bit", "MP3 192k"],
            name="Recording Format",
        )
        self.rec_fmt_choice.SetSelection(0)

        self.chk_rec_auto_add = wx.CheckBox(self.rec_deck, label="Auto-Add")
        self.chk_rec_auto_add.SetValue(True)
        self.chk_rec_auto_add.SetForegroundColour(COL_LABEL_TEXT)
        self.chk_rec_auto_add.SetBackgroundColour(COL_FRAME)

        rec_row1.Add(mic_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        rec_row1.Add(self.rec_device_choice, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        rec_row1.Add(rec_fmt_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        rec_row1.Add(self.rec_fmt_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        rec_row1.Add(self.chk_rec_auto_add, 0, wx.ALIGN_CENTER_VERTICAL)
        rec_sizer.Add(rec_row1, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        rec_row2 = wx.BoxSizer(wx.HORIZONTAL)
        self.rec_start_btn = self._style_button(
            wx.Button(self.rec_deck, label="● Record (Alt+M)", size=(122, 24)),
            fg=COL_LCD_RED,
        )
        self.rec_pause_btn = self._style_button(
            wx.Button(self.rec_deck, label="❚❚ Pause", size=(72, 24)),
            fg=COL_LCD_AMBER,
        )
        self.rec_stop_btn = self._style_button(
            wx.Button(self.rec_deck, label="■ Save", size=(66, 24)),
            fg=COL_LCD_GREEN,
        )
        self.rec_pause_btn.Disable()
        self.rec_stop_btn.Disable()

        self.rec_timer_lbl = wx.StaticText(self.rec_deck, label="00:00", size=(52, -1), style=wx.ALIGN_CENTER)
        self.rec_timer_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.rec_timer_lbl.SetFont(wx.Font(10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Consolas"))

        self.rec_level_gauge = wx.Gauge(
            self.rec_deck,
            range=100,
            size=(-1, 16),
            style=wx.GA_HORIZONTAL,
            name="Microphone Level",
        )
        self.rec_folder_btn = self._style_button(
            wx.Button(self.rec_deck, label="Open Folder", size=(86, 24)),
        )

        self.rec_start_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_recording())
        self.rec_pause_btn.Bind(wx.EVT_BUTTON, lambda _e: self.toggle_recording_pause())
        self.rec_stop_btn.Bind(wx.EVT_BUTTON, lambda _e: self.stop_recording())
        self.rec_folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_recordings_folder())

        rec_row2.Add(self.rec_start_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        rec_row2.Add(self.rec_pause_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        rec_row2.Add(self.rec_stop_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        rec_row2.Add(self.rec_timer_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        rec_row2.Add(self.rec_level_gauge, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        rec_row2.Add(self.rec_folder_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        rec_sizer.Add(rec_row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.rec_status_txt = wx.TextCtrl(
            self.rec_deck,
            value="Ready - Select microphone & format, then press Alt+M to record",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="Voice Recorder Status",
        )
        self.rec_status_txt.SetBackgroundColour(COL_FRAME)
        self.rec_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.rec_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        rec_sizer.Add(self.rec_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.rec_deck.SetSizer(rec_sizer)
        root_sizer.Add(self.rec_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.7: PDF TO WORD CONVERTER ====================
        self.pdf_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.pdf_deck.SetBackgroundColour(COL_FRAME)
        pdf_sizer = wx.BoxSizer(wx.VERTICAL)

        pdf_sizer.Add(PlayerTitleBar(self.pdf_deck, "PDF TO WORD CONVERTER (OCR)"), 0, wx.EXPAND | wx.ALL, 3)

        pdf_row1 = wx.BoxSizer(wx.HORIZONTAL)
        pdf_lbl = wx.StaticText(self.pdf_deck, label="PDF File:")
        pdf_lbl.SetForegroundColour(COL_LABEL_TEXT)
        pdf_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.pdf_path_ctrl = wx.TextCtrl(
            self.pdf_deck,
            value="",
            style=wx.TE_PROCESS_ENTER,
            name="PDF File Path",
        )
        self.pdf_path_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.pdf_path_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.pdf_path_ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.pdf_path_ctrl.Bind(wx.EVT_TEXT_ENTER, lambda _e: self.start_pdf_conversion())

        self.pdf_browse_btn = self._style_button(wx.Button(self.pdf_deck, label="Browse...", size=(72, 24)))
        self.pdf_convert_btn = self._style_button(
            wx.Button(self.pdf_deck, label="Convert (Alt+T)", size=(106, 24)),
            fg=COL_LCD_GREEN,
        )
        self.pdf_cancel_btn = self._style_button(
            wx.Button(self.pdf_deck, label="Cancel", size=(58, 24)),
            fg=COL_LCD_RED,
        )
        self.pdf_cancel_btn.Disable()

        self.pdf_browse_btn.Bind(wx.EVT_BUTTON, lambda _e: self.browse_pdf_dialog())
        self.pdf_convert_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_pdf_conversion())
        self.pdf_cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self.cancel_pdf_conversion())

        pdf_row1.Add(pdf_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        pdf_row1.Add(self.pdf_path_ctrl, 1, wx.EXPAND | wx.RIGHT, 4)
        pdf_row1.Add(self.pdf_browse_btn, 0, wx.RIGHT, 3)
        pdf_row1.Add(self.pdf_convert_btn, 0, wx.RIGHT, 3)
        pdf_row1.Add(self.pdf_cancel_btn, 0)
        pdf_sizer.Add(pdf_row1, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        pdf_row2 = wx.BoxSizer(wx.HORIZONTAL)
        mode_lbl = wx.StaticText(self.pdf_deck, label="Mode:")
        mode_lbl.SetForegroundColour(COL_LABEL_TEXT)
        mode_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.pdf_mode_choice = wx.Choice(
            self.pdf_deck,
            choices=["Auto (Text / OCR)", "Standard (pdf2docx)", "Force OCR (Scanned PDF)"],
            name="PDF Conversion Mode",
        )
        self.pdf_mode_choice.SetSelection(0)

        lang_lbl = wx.StaticText(self.pdf_deck, label="OCR Lang:")
        lang_lbl.SetForegroundColour(COL_LABEL_TEXT)
        lang_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self._ocr_languages = list_ocr_languages()
        lang_choices = [name for _tag, name in self._ocr_languages]
        self.pdf_lang_choice = wx.Choice(self.pdf_deck, choices=lang_choices, name="OCR Language")
        self.pdf_lang_choice.SetSelection(0)

        pdf_row2.Add(mode_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        pdf_row2.Add(self.pdf_mode_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        pdf_row2.Add(lang_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        pdf_row2.Add(self.pdf_lang_choice, 1, wx.ALIGN_CENTER_VERTICAL)
        pdf_sizer.Add(pdf_row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        pdf_row3 = wx.BoxSizer(wx.HORIZONTAL)
        self.pdf_gauge = wx.Gauge(
            self.pdf_deck,
            range=100,
            size=(-1, 18),
            style=wx.GA_HORIZONTAL,
            name="PDF Conversion Progress",
        )
        self.pdf_open_out_btn = self._style_button(
            wx.Button(self.pdf_deck, label="Open Output", size=(92, 22)),
        )
        self.pdf_open_out_btn.Bind(wx.EVT_BUTTON, lambda _e: self._open_docs_folder())

        pdf_row3.Add(self.pdf_gauge, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        pdf_row3.Add(self.pdf_open_out_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        pdf_sizer.Add(pdf_row3, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.pdf_status_txt = wx.TextCtrl(
            self.pdf_deck,
            value="Ready - Browse a PDF file and press Alt+T to convert to Word (.docx)",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="PDF Conversion Status",
        )
        self.pdf_status_txt.SetBackgroundColour(COL_FRAME)
        self.pdf_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.pdf_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        pdf_sizer.Add(self.pdf_status_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.pdf_deck.SetSizer(pdf_sizer)
        root_sizer.Add(self.pdf_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 2.8: AI SPEECH TO TEXT (WHISPER) ====================
        self.stt_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.stt_deck.SetBackgroundColour(COL_FRAME)
        stt_sizer = wx.BoxSizer(wx.VERTICAL)

        stt_sizer.Add(PlayerTitleBar(self.stt_deck, "AI SPEECH TO TEXT (WHISPER)"), 0, wx.EXPAND | wx.ALL, 3)

        stt_row1 = wx.BoxSizer(wx.HORIZONTAL)
        stt_lbl = wx.StaticText(self.stt_deck, label="Audio File:")
        stt_lbl.SetForegroundColour(COL_LABEL_TEXT)
        stt_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.stt_path_ctrl = wx.TextCtrl(
            self.stt_deck,
            value="",
            style=wx.TE_PROCESS_ENTER,
            name="Audio File Path for Transcription",
        )
        self.stt_path_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.stt_path_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.stt_path_ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        self.stt_path_ctrl.Bind(wx.EVT_TEXT_ENTER, lambda _e: self.start_transcription())

        self.stt_browse_btn = self._style_button(wx.Button(self.stt_deck, label="Browse...", size=(72, 24)))
        self.stt_use_track_btn = self._style_button(wx.Button(self.stt_deck, label="Use Track", size=(76, 24)))
        self.stt_start_btn = self._style_button(
            wx.Button(self.stt_deck, label="Transcribe (Alt+E)", size=(116, 24)),
            fg=COL_LCD_GREEN,
        )
        self.stt_cancel_btn = self._style_button(
            wx.Button(self.stt_deck, label="Cancel", size=(58, 24)),
            fg=COL_LCD_RED,
        )
        self.stt_cancel_btn.Disable()

        self.stt_browse_btn.Bind(wx.EVT_BUTTON, lambda _e: self.browse_stt_dialog())
        self.stt_use_track_btn.Bind(wx.EVT_BUTTON, lambda _e: self.use_current_track_for_stt())
        self.stt_start_btn.Bind(wx.EVT_BUTTON, lambda _e: self.start_transcription())
        self.stt_cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self.cancel_transcription())

        stt_row1.Add(stt_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        stt_row1.Add(self.stt_path_ctrl, 1, wx.EXPAND | wx.RIGHT, 4)
        stt_row1.Add(self.stt_browse_btn, 0, wx.RIGHT, 3)
        stt_row1.Add(self.stt_use_track_btn, 0, wx.RIGHT, 3)
        stt_row1.Add(self.stt_start_btn, 0, wx.RIGHT, 3)
        stt_row1.Add(self.stt_cancel_btn, 0)
        stt_sizer.Add(stt_row1, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        stt_row2 = wx.BoxSizer(wx.HORIZONTAL)
        stt_model_lbl = wx.StaticText(self.stt_deck, label="Model:")
        stt_model_lbl.SetForegroundColour(COL_LABEL_TEXT)
        stt_model_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.stt_model_choice = wx.Choice(
            self.stt_deck,
            choices=[label for _key, label in WHISPER_MODELS],
            name="Whisper Model Size",
        )
        self.stt_model_choice.SetSelection(2)  # "small (Recommended)"

        stt_lang_lbl = wx.StaticText(self.stt_deck, label="Lang:")
        stt_lang_lbl.SetForegroundColour(COL_LABEL_TEXT)
        stt_lang_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        self.stt_lang_choice = wx.Choice(
            self.stt_deck,
            choices=[label for _code, label in WHISPER_LANGUAGES],
            name="Transcription Language",
        )
        self.stt_lang_choice.SetSelection(0)  # Auto Detect

        self.stt_ts_chk = wx.CheckBox(
            self.stt_deck,
            label="Show Timestamps",
            name="Show Timestamps in Transcript",
        )
        self.stt_ts_chk.SetForegroundColour(COL_LABEL_TEXT)
        self.stt_ts_chk.Bind(wx.EVT_CHECKBOX, lambda _e: self._on_stt_ts_toggle())

        stt_row2.Add(stt_model_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        stt_row2.Add(self.stt_model_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        stt_row2.Add(stt_lang_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        stt_row2.Add(self.stt_lang_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        stt_row2.Add(self.stt_ts_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        stt_sizer.Add(stt_row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        stt_row3 = wx.BoxSizer(wx.HORIZONTAL)
        self.stt_gauge = wx.Gauge(
            self.stt_deck,
            range=100,
            size=(-1, 18),
            style=wx.GA_HORIZONTAL,
            name="Transcription Progress",
        )
        self.stt_copy_btn = self._style_button(wx.Button(self.stt_deck, label="Copy Text", size=(76, 22)))
        self.stt_save_txt_btn = self._style_button(wx.Button(self.stt_deck, label="Save .TXT", size=(76, 22)))
        self.stt_save_srt_btn = self._style_button(wx.Button(self.stt_deck, label="Save .SRT", size=(76, 22)))

        self.stt_copy_btn.Bind(wx.EVT_BUTTON, lambda _e: self._copy_stt_text())
        self.stt_save_txt_btn.Bind(wx.EVT_BUTTON, lambda _e: self._save_stt_file("txt"))
        self.stt_save_srt_btn.Bind(wx.EVT_BUTTON, lambda _e: self._save_stt_file("srt"))

        stt_row3.Add(self.stt_gauge, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        stt_row3.Add(self.stt_copy_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
        stt_row3.Add(self.stt_save_txt_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
        stt_row3.Add(self.stt_save_srt_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        stt_sizer.Add(stt_row3, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.stt_status_txt = wx.TextCtrl(
            self.stt_deck,
            value="Ready - Browse an audio file or click 'Use Track', then press Alt+E to transcribe",
            style=wx.TE_READONLY | wx.BORDER_NONE,
            name="Transcription Status",
        )
        self.stt_status_txt.SetBackgroundColour(COL_FRAME)
        self.stt_status_txt.SetForegroundColour(COL_LCD_GREEN)
        self.stt_status_txt.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        stt_sizer.Add(self.stt_status_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.stt_output_txt = wx.TextCtrl(
            self.stt_deck,
            value="",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP,
            size=(-1, 120),
            name="Transcription Output",
        )
        self.stt_output_txt.SetBackgroundColour(COL_LCD_BG)
        self.stt_output_txt.SetForegroundColour(COL_LCD_GREEN)
        self.stt_output_txt.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        stt_sizer.Add(self.stt_output_txt, 0, wx.EXPAND | wx.ALL, 6)

        self.stt_deck.SetSizer(stt_sizer)
        root_sizer.Add(self.stt_deck, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # ==================== DECK 3: PLAYLIST EDITOR ====================
        self.pl_deck = wx.Panel(self.root_panel, style=wx.BORDER_SIMPLE)
        self.pl_deck.SetBackgroundColour(COL_FRAME)
        pl_sizer = wx.BoxSizer(wx.VERTICAL)

        pl_sizer.Add(PlayerTitleBar(self.pl_deck, "PLAYLIST EDITOR"), 0, wx.EXPAND | wx.ALL, 3)

        pl_info_row = wx.BoxSizer(wx.HORIZONTAL)
        pl_hint = wx.StaticText(self.pl_deck, label="Playlist Tracks (Alt+L | Enter: Play, Del: Remove, Alt+Up/Dn: Move):")
        pl_hint.SetForegroundColour(COL_LABEL_TEXT)
        pl_hint.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))

        self.pl_summary_lbl = wx.StaticText(self.pl_deck, label="0 tracks | 00:00", style=wx.ALIGN_RIGHT)
        self.pl_summary_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.pl_summary_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Consolas"))

        pl_info_row.Add(pl_hint, 1, wx.ALIGN_CENTER_VERTICAL)
        pl_info_row.Add(self.pl_summary_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 6)
        pl_sizer.Add(pl_info_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        self.pl_listbox = wx.ListBox(
            self.pl_deck,
            style=wx.LB_EXTENDED | wx.LB_NEEDED_SB,
            name="Playlist Tracks",
        )
        self.pl_listbox.SetBackgroundColour(COL_LCD_BG)
        self.pl_listbox.SetForegroundColour(COL_PL_TEXT)
        self.pl_listbox.SetFont(wx.Font(9, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Consolas"))
        self.pl_listbox.Bind(wx.EVT_LISTBOX_DCLICK, self._on_playlist_activate)
        self.pl_listbox.Bind(wx.EVT_KEY_DOWN, self._on_playlist_keydown)
        pl_sizer.Add(self.pl_listbox, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        pl_bar = wx.BoxSizer(wx.HORIZONTAL)
        btn_specs = [
            ("+ File", self.add_files_dialog, 54),
            ("+ Dir", self.add_folder_dialog, 50),
            ("- Del", self.remove_selected_tracks, 50),
            ("Clear", self.clear_playlist, 48),
            ("Move Up", lambda: self._move_selected(-1), 62),
            ("Move Dn", lambda: self._move_selected(1), 64),
            ("Sort", self.sort_playlist, 46),
            ("Shuffle", self.shuffle_playlist_order, 56),
            ("Save M3U", self.save_m3u_dialog, 66),
            ("Load M3U", self.load_m3u_dialog, 68),
        ]
        for label, handler, width in btn_specs:
            b = self._style_button(wx.Button(self.pl_deck, label=label, size=(width, 24)), font_size=8)
            b.Bind(wx.EVT_BUTTON, lambda _e, fn=handler: fn())
            pl_bar.Add(b, 0, wx.RIGHT, 2)

        pl_sizer.Add(pl_bar, 0, wx.EXPAND | wx.ALL, 6)
        self.pl_deck.SetSizer(pl_sizer)
        root_sizer.Add(self.pl_deck, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        self.root_panel.SetSizer(root_sizer)

    # ==================== KEYBOARD & SCREEN READER SHORTCUTS ====================

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        key = event.GetKeyCode()
        ctrl = event.ControlDown()
        alt = event.AltDown()
        focus = wx.Window.FindFocus()
        is_text_edit = isinstance(focus, wx.TextCtrl) and not focus.HasFlag(wx.TE_READONLY)

        # Global accessible shortcuts (work from anywhere)
        if key == wx.WXK_F1:
            self._show_shortcuts()
            return
        if key == wx.WXK_F9:
            if event.ShiftDown():
                new_val = not self.chk_tv_auto_ad.GetValue()
                self.chk_tv_auto_ad.SetValue(new_val)
                self._save_state()
                state_msg = "Auto Audio Description enabled" if new_val else "Auto Audio Description disabled"
                self.tv_status_txt.SetValue(state_msg)
                self.announcer.announce(state_msg, interrupt=True)
            else:
                self.describe_current_tv_scene(manual=True)
            return
        if (alt or ctrl) and key in (ord("I"), ord("i")):
            self.announce_full_status()
            return
        if alt and key in (ord("U"), ord("u")):
            if not self.yt_visible:
                self._toggle_yt_deck()
            self.url_ctrl.SetFocus()
            self.announcer.announce("YouTube URL input", interrupt=True)
            return
        if alt and key in (ord("D"), ord("d")):
            self.announcer.announce(self.dl_status_txt.GetValue(), interrupt=True)
            return
        if alt and key in (ord("J"), ord("j")):
            if not self.radio_visible:
                self._toggle_radio_deck()
            self.radio_listbox.SetFocus()
            self.announcer.announce(
                f"Thai Online Radio, {len(self.filtered_radio_stations)} stations",
                interrupt=True,
            )
            return
        if alt and key in (ord("G"), ord("g")):
            self.announcer.announce(self.sep_status_txt.GetValue(), interrupt=True)
            return
        if alt and key in (ord("V"), ord("v")):
            self.start_vocal_separation()
            return
        if alt and key in (ord("K"), ord("k")):
            self._cycle_vocal_mix()
            return
        if alt and key in (ord("A"), ord("a")):
            self._toggle_sep_deck()
            return
        if alt and key in (ord("M"), ord("m")):
            if self.recorder.is_recording:
                self.stop_recording()
            else:
                self.start_recording()
            return
        if alt and key in (ord("T"), ord("t")):
            self.start_pdf_conversion()
            return
        if alt and key in (ord("E"), ord("e")):
            self.start_transcription()
            return
        if alt and key in (ord("Q"), ord("q")):
            self.open_donate_dialog()
            return
        if alt and key in (ord("L"), ord("l")):
            if not self.pl_visible:
                self._toggle_pl_deck()
            self.pl_listbox.SetFocus()
            count = len(self.playlist)
            self.announcer.announce(f"Playlist, {count} tracks", interrupt=True)
            return
        if ctrl and key == wx.WXK_LEFT:
            self._seek_relative(-5.0)
            return
        if ctrl and key == wx.WXK_RIGHT:
            self._seek_relative(5.0)
            return
        if ctrl and key == wx.WXK_UP:
            self._adjust_volume(5)
            return
        if ctrl and key == wx.WXK_DOWN:
            self._adjust_volume(-5)
            return

        if is_text_edit or ctrl or alt:
            event.Skip()
            return

        # Single-key player shortcuts when not typing in URL box
        if key in (ord("Z"), ord("z")):
            self.prev_track()
            return
        if key in (ord("X"), ord("x")):
            self.play_selected_or_resume()
            return
        if key in (ord("C"), ord("c")):
            self.toggle_pause()
            return
        if key in (ord("V"), ord("v")):
            self.stop_playback()
            return
        if key in (ord("B"), ord("b")):
            self.next_track()
            return
        if key in (ord("S"), ord("s")):
            self._toggle_shuffle()
            return
        if key in (ord("R"), ord("r")):
            self._cycle_repeat()
            return
        if key in (ord("K"), ord("k")):
            self._cycle_vocal_mix()
            return

        if key == wx.WXK_SPACE:
            # Let native buttons, checkboxes, and radio buttons handle Space normally!
            if isinstance(focus, (wx.Button, wx.CheckBox, wx.RadioButton)):
                event.Skip()
                return
            self._space_play_pause()
            return

        event.Skip()

    def _on_playlist_keydown(self, event: wx.KeyEvent) -> None:
        key = event.GetKeyCode()
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            sels = self.pl_listbox.GetSelections()
            if sels:
                self.play_index(sels[0])
            return
        if key == wx.WXK_DELETE:
            self.remove_selected_tracks()
            return
        if event.AltDown() and key == wx.WXK_UP:
            self._move_selected(-1)
            return
        if event.AltDown() and key == wx.WXK_DOWN:
            self._move_selected(1)
            return
        event.Skip()

    # ==================== ACCESSIBLE STATUS & TOGGLES ====================

    def _get_seek_accessible_value(self) -> str:
        info = self.engine.current_info
        pos = self.engine.get_position()
        if info and info.duration > 0:
            pct = int(round((pos / info.duration) * 100))
            return f"{format_time(pos)} of {format_time(info.duration)}, {pct} percent"
        return "00:00"

    def announce_full_status(self) -> None:
        info = self.engine.current_info
        pos = self.engine.get_position()
        vol = int(round(self.engine.volume * 100))
        shf = "On" if self.shuffle_enabled else "Off"
        rep = self.repeat_mode.capitalize()
        mix_names = {"normal": "Normal", "instrumental": "Karaoke", "vocals": "Vocals Only"}
        mix_str = mix_names.get(self.vocal_mix_mode, "Normal")
        if info is None:
            msg = f"Stopped, no track loaded. Volume {vol} percent. Mix {mix_str}. Shuffle {shf}. Repeat {rep}."
        else:
            state = self.engine.state.capitalize()
            dur = format_time(info.duration) if info.duration > 0 else "unknown"
            idx_str = f"Track {self.current_index + 1} of {len(self.playlist)}: " if self.current_index >= 0 else ""
            msg = (
                f"{state}. {idx_str}{info.title}. "
                f"Time {format_time(pos)} of {dur}. "
                f"Volume {vol} percent. Mix {mix_str}. Shuffle {shf}. Repeat {rep}."
            )
        self.announcer.announce(msg, interrupt=True)

    def _update_toggle_labels(self) -> None:
        self.shf_btn.SetLabel(f"SHF: {'On' if self.shuffle_enabled else 'Off'}")
        self.shf_btn.SetForegroundColour(COL_LCD_GREEN if self.shuffle_enabled else COL_BTN_TEXT)

        rep_map = {"all": "REP: All", "one": "REP: One", "off": "REP: Off"}
        self.rep_btn.SetLabel(rep_map[self.repeat_mode])
        self.rep_btn.SetForegroundColour(COL_LCD_GREEN if self.repeat_mode != "off" else COL_BTN_TEXT)

        self.yt_btn.SetLabel(f"YT: {'On' if self.yt_visible else 'Off'}")
        self.yt_btn.SetForegroundColour(COL_LCD_GREEN if self.yt_visible else COL_BTN_TEXT)

        self.radio_btn.SetLabel(f"Radio: {'On' if self.radio_visible else 'Off'}")
        self.radio_btn.SetForegroundColour(COL_LCD_GREEN if self.radio_visible else COL_BTN_TEXT)

        self.tv_btn.SetLabel(f"TV: {'On' if self.tv_visible else 'Off'}")
        self.tv_btn.SetForegroundColour(COL_LCD_GREEN if self.tv_visible else COL_BTN_TEXT)

        self.ai_btn.SetLabel(f"AI: {'On' if self.sep_visible else 'Off'}")
        self.ai_btn.SetForegroundColour(COL_LCD_GREEN if self.sep_visible else COL_BTN_TEXT)

        self.rec_btn.SetLabel(f"REC: {'On' if self.rec_visible else 'Off'}")
        self.rec_btn.SetForegroundColour(COL_LCD_GREEN if self.rec_visible else COL_BTN_TEXT)

        self.pdf_btn.SetLabel(f"PDF: {'On' if self.pdf_visible else 'Off'}")
        self.pdf_btn.SetForegroundColour(COL_LCD_GREEN if self.pdf_visible else COL_BTN_TEXT)

        self.stt_btn.SetLabel(f"STT: {'On' if self.stt_visible else 'Off'}")
        self.stt_btn.SetForegroundColour(COL_LCD_GREEN if self.stt_visible else COL_BTN_TEXT)

        self.pl_btn.SetLabel(f"PL: {'On' if self.pl_visible else 'Off'}")
        self.pl_btn.SetForegroundColour(COL_LCD_GREEN if self.pl_visible else COL_BTN_TEXT)

        mix_ui = {
            "normal": ("Mix: Normal (Alt+K)", COL_BTN_TEXT),
            "instrumental": ("Mix: Karaoke (Alt+K)", COL_LCD_GREEN),
            "vocals": ("Mix: Vocals (Alt+K)", COL_LCD_AMBER),
        }
        mix_lbl, mix_col = mix_ui.get(self.vocal_mix_mode, mix_ui["normal"])
        self.mix_btn.SetLabel(mix_lbl)
        self.mix_btn.SetForegroundColour(mix_col)

        self.speech_btn.SetLabel(f"Speech: {'On' if self.announcer.enabled else 'Off'}")
        self.speech_btn.SetForegroundColour(COL_LCD_GREEN if self.announcer.enabled else COL_BTN_TEXT)

        self.pin_btn.SetLabel(f"Pin: {'On' if self.always_on_top else 'Off'}")
        self.pin_btn.SetForegroundColour(COL_LCD_GREEN if self.always_on_top else COL_BTN_TEXT)

    def _update_deck_visibility(self) -> None:
        self.yt_deck.Show(self.yt_visible)
        self.radio_deck.Show(self.radio_visible)
        self.tv_deck.Show(self.tv_visible)
        self.sep_deck.Show(self.sep_visible)
        self.rec_deck.Show(self.rec_visible)
        self.pdf_deck.Show(self.pdf_visible)
        self.stt_deck.Show(self.stt_visible)
        self.pl_deck.Show(self.pl_visible)
        self.root_panel.Layout()
        self.root_panel.SetupScrolling(scroll_x=False, scroll_y=True)
        self._update_toggle_labels()

    def _toggle_yt_deck(self) -> None:
        self.yt_visible = not self.yt_visible
        self._update_deck_visibility()
        self.announcer.announce(f"YouTube Downloader {'shown' if self.yt_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_radio_deck(self) -> None:
        self.radio_visible = not self.radio_visible
        self._update_deck_visibility()
        self.announcer.announce(f"Thai Online Radio {'shown' if self.radio_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_tv_deck(self) -> None:
        self.tv_visible = not self.tv_visible
        self._update_deck_visibility()
        self.announcer.announce(f"Thai Online TV {'shown' if self.tv_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_sep_deck(self) -> None:
        self.sep_visible = not self.sep_visible
        self._update_deck_visibility()
        self.announcer.announce(f"AI Vocal Separator {'shown' if self.sep_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_rec_deck(self) -> None:
        self.rec_visible = not self.rec_visible
        self._update_deck_visibility()
        self.announcer.announce(f"Voice Recorder {'shown' if self.rec_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_pdf_deck(self) -> None:
        self.pdf_visible = not self.pdf_visible
        self._update_deck_visibility()
        self.announcer.announce(f"PDF to Word Converter {'shown' if self.pdf_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_stt_deck(self) -> None:
        self.stt_visible = not self.stt_visible
        self._update_deck_visibility()
        self.announcer.announce(f"AI Speech to Text {'shown' if self.stt_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_pl_deck(self) -> None:
        self.pl_visible = not self.pl_visible
        self._update_deck_visibility()
        self.announcer.announce(f"Playlist Editor {'shown' if self.pl_visible else 'hidden'}", interrupt=True)
        self._save_state()

    def _toggle_speech(self) -> None:
        if self.announcer.enabled:
            self.announcer.announce("Speech alerts disabled", interrupt=True)
            self.announcer.enabled = False
        else:
            self.announcer.enabled = True
            self.announcer.announce("Speech alerts enabled", interrupt=True)
        self._update_toggle_labels()
        self._save_state()

    def _toggle_on_top(self) -> None:
        self.always_on_top = not self.always_on_top
        style = self.GetWindowStyleFlag()
        if self.always_on_top:
            self.SetWindowStyleFlag(style | wx.STAY_ON_TOP)
        else:
            self.SetWindowStyleFlag(style & ~wx.STAY_ON_TOP)
        self._update_toggle_labels()
        self.announcer.announce(f"Always on top {'on' if self.always_on_top else 'off'}", interrupt=True)

    def _toggle_time_mode(self) -> None:
        self.time_remaining_mode = not self.time_remaining_mode
        self.announcer.announce(
            "Time display: remaining" if self.time_remaining_mode else "Time display: elapsed",
            interrupt=True,
        )

    def _cycle_viz_mode(self) -> None:
        order = ("spectrum", "scope", "off")
        idx = (order.index(self.viz_panel.mode) + 1) % len(order)
        self.viz_panel.mode = order[idx]
        self.viz_panel.Refresh(False)
        self.announcer.announce(f"Visualizer: {self.viz_panel.mode}", interrupt=True)
        self._save_state()

    def _toggle_shuffle(self) -> None:
        self.shuffle_enabled = not self.shuffle_enabled
        self._update_toggle_labels()
        self.announcer.announce(f"Shuffle {'on' if self.shuffle_enabled else 'off'}", interrupt=True)
        self._save_state()

    def _cycle_repeat(self) -> None:
        order = ("all", "one", "off")
        idx = (order.index(self.repeat_mode) + 1) % len(order)
        self.repeat_mode = order[idx]
        self._update_toggle_labels()
        self.announcer.announce(f"Repeat {self.repeat_mode}", interrupt=True)
        self._save_state()

    def _show_shortcuts(self) -> None:
        help_text = (
            "SoundPlayer 2.0 - Accessible Shortcuts (NVDA & JAWS)\r\n"
            "=========================================================\r\n\r\n"
            "Screen Reader & Navigation:\r\n"
            "  Tab / Shift+Tab : Move between all controls\r\n"
            "  Alt+I or Ctrl+I : Speak current track, time, volume & mode\r\n"
            "  Alt+U           : Jump to YouTube URL box\r\n"
            "  Alt+D           : Speak YouTube download progress/status\r\n"
            "  Alt+W           : Start YouTube Download\r\n"
            "  Alt+J           : Jump to Thai Online Radio stations\r\n"
            "  Alt+G           : Speak AI vocal separation progress/status\r\n"
            "  Alt+L           : Jump to Playlist track list\r\n"
            "  Alt+A           : Show/Hide AI Vocal Separator panel\r\n"
            "  F9              : Describe current TV or Video scene (Gemini AI / OCR)\r\n"
            "  Shift+F9        : Toggle Auto Audio Description (AD) on/off\r\n"
            "  F1              : Open this keyboard shortcuts dialog\r\n\r\n"
            "AI Vocal Separation (Demucs):\r\n"
            "  Alt+V           : Separate Vocals & Instrumental on current/selected track\r\n"
            "  K / Alt+K       : Cycle Mix Mode (Normal / Karaoke Instrumental / Vocals Only)\r\n\r\n"
            "Voice Recorder & PDF to Word:\r\n"
            "  Alt+M           : Start or Stop & Save microphone recording\r\n"
            "  Alt+T           : Convert selected PDF to Word (.docx)\r\n"
            "  Alt+E           : Transcribe audio file to text (Whisper)\r\n"
            "  Alt+Q           : Open Donate (QR) window\r\n\r\n"
            "Playback Controls (when not typing in URL box):\r\n"
            "  Z / Alt+R       : Previous track\r\n"
            "  X / Alt+Y       : Play\r\n"
            "  C / Alt+P       : Pause or Resume\r\n"
            "  Space           : Pause or Resume (outside buttons/inputs)\r\n"
            "  V / Alt+S       : Stop\r\n"
            "  B / Alt+N       : Next track\r\n"
            "  Alt+O           : Open local file(s)\r\n"
            "  Ctrl+Left/Right : Seek -5s / +5s (works anywhere)\r\n"
            "  Ctrl+Up/Down    : Volume +5% / -5% (works anywhere)\r\n"
            "  S               : Toggle Shuffle\r\n"
            "  R               : Cycle Repeat (All / One / Off)\r\n\r\n"
            "Playlist Controls (inside Playlist):\r\n"
            "  Up / Down       : Browse tracks (announced by NVDA/JAWS)\r\n"
            "  Enter           : Play selected track\r\n"
            "  Delete          : Remove selected track(s)\r\n"
            "  Alt+Up / Down   : Move track up or down in playlist\r\n"
        )
        dlg = wx.Dialog(self, title="Keyboard Shortcuts - SoundPlayer", size=(560, 480))
        sizer = wx.BoxSizer(wx.VERTICAL)
        txt = wx.TextCtrl(
            dlg,
            value=help_text,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP,
            name="Shortcuts Reference",
        )
        txt.SetFont(wx.Font(10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Consolas"))
        ok_btn = wx.Button(dlg, wx.ID_OK, label="&Close")
        ok_btn.SetDefault()
        sizer.Add(txt, 1, wx.EXPAND | wx.ALL, 8)
        sizer.Add(ok_btn, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 8)
        dlg.SetSizer(sizer)
        txt.SetFocus()
        txt.SetInsertionPoint(0)
        dlg.ShowModal()
        dlg.Destroy()

    # ==================== PLAYBACK CONTROLS ====================

    def _space_play_pause(self) -> None:
        if self.engine.state in ("playing", "paused"):
            self.toggle_pause()
        else:
            self.play_selected_or_resume()

    def play_selected_or_resume(self) -> None:
        if self.engine.state == "paused":
            self.engine.play()
            info = self.engine.current_info
            self.announcer.announce(f"Resumed: {info.title}" if info else "Playing", interrupt=True)
            return
        sels = self.pl_listbox.GetSelections()
        if sels:
            self.play_index(sels[0])
        elif 0 <= self.current_index < len(self.playlist):
            self.play_index(self.current_index)
        elif self.playlist:
            self.play_index(0)
        else:
            self.announcer.announce("Playlist is empty. Opening file dialog.", interrupt=True)
            self.add_files_dialog()

    def toggle_pause(self) -> None:
        if self.engine.state == "playing":
            self.engine.pause()
            self.announcer.announce("Paused", interrupt=True)
        elif self.engine.state == "paused":
            self.engine.pause()
            self.announcer.announce("Resumed", interrupt=True)

    def stop_playback(self) -> None:
        self._load_generation += 1
        self.current_tv_channel = None
        self.engine.stop()
        if self.tv_video_frame is not None:
            self.tv_video_frame.stop_stream()
        self.seek_slider.SetValue(0)
        self.announcer.announce("Stopped", interrupt=True)

    def next_track(self) -> None:
        if not self.playlist:
            return
        if self.shuffle_enabled and len(self.playlist) > 1:
            choices = [i for i in range(len(self.playlist)) if i != self.current_index]
            nxt = random.choice(choices)
        else:
            nxt = self.current_index + 1
            if nxt >= len(self.playlist):
                if self.repeat_mode == "all":
                    nxt = 0
                else:
                    self.stop_playback()
                    return
        self.play_index(nxt)

    def prev_track(self) -> None:
        if not self.playlist:
            return
        if self.engine.get_position() > 3.0 and self.current_index >= 0:
            self.engine.seek(0.0)
            self.announcer.announce("Restarted track", interrupt=True)
            return
        if self.shuffle_enabled and len(self.playlist) > 1:
            choices = [i for i in range(len(self.playlist)) if i != self.current_index]
            prv = random.choice(choices)
        else:
            prv = self.current_index - 1
            if prv < 0:
                prv = len(self.playlist) - 1 if self.repeat_mode == "all" else 0
        self.play_index(prv)

    def _resolve_stem_override(self, track: TrackInfo) -> tuple[Optional[Path], str]:
        """Return (override_path, active_mix_label) for the given track and vocal_mix_mode."""
        if self.vocal_mix_mode == "normal":
            return None, "normal"
        stems = find_existing_stems(track.path, self.separated_dir)
        if stems is None:
            return None, "normal"
        inst_path, voc_path = stems
        if self.vocal_mix_mode == "instrumental":
            return inst_path, "instrumental"
        if self.vocal_mix_mode == "vocals":
            return voc_path, "vocals"
        return None, "normal"

    def play_index(
        self,
        index: int,
        start_pos: float = 0.0,
        preserve_pause: bool = False,
        announce_play: bool = True,
    ) -> None:
        if not (0 <= index < len(self.playlist)):
            return
        track = self.playlist[index]
        if not track.path.exists():
            msg = f"File missing: {track.path.name}"
            self._set_marquee(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        self.current_index = index
        self._tv_ad_prev_gray = None
        self._tv_ad_last_text = ""
        self._tv_ad_last_time = time.monotonic()
        self._refresh_playlist_ui()
        self._save_state()

        override_path, active_mix = self._resolve_stem_override(track)

        self._load_generation += 1
        gen = self._load_generation
        self._is_loading_track = True
        self._set_marquee(f"LOADING: {track.title} ...")
        if announce_play and track.is_video and override_path is None:
            self.announcer.announce(f"Preparing audio from video: {track.title}", interrupt=True)

        def worker() -> None:
            try:
                loaded = self.engine.load_and_play(
                    track,
                    start_pos=start_pos,
                    audio_override_path=override_path,
                )
                if preserve_pause:
                    self.engine.pause()
                wx.CallAfter(self._on_track_loaded, gen, index, loaded, active_mix, announce_play, None)
            except Exception as exc:
                wx.CallAfter(self._on_track_loaded, gen, index, track, active_mix, announce_play, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_track_loaded(
        self,
        gen: int,
        index: int,
        track: TrackInfo,
        active_mix: str,
        announce_play: bool,
        err: Optional[str],
    ) -> None:
        if gen != self._load_generation:
            return
        self._is_loading_track = False
        if err:
            self._set_marquee(f"ERROR: {err}")
            self.announcer.announce(f"Playback error: {err}", interrupt=True)
            return

        dur_str = format_time(track.duration)
        mix_tag = ""
        if active_mix == "instrumental":
            mix_tag = "[KARAOKE] "
        elif active_mix == "vocals":
            mix_tag = "[VOCALS] "
        tag = "[VIDEO] " if track.is_video else ""
        self._set_marquee(f"{index + 1}. {mix_tag}{tag}{track.title} ({dur_str})   ***   ")
        self.kbps_lbl.SetLabel(f"{track.bitrate_kbps:3d} kbps")
        self.kbps_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.khz_lbl.SetLabel(f"{track.sample_rate_khz:2d} kHz")
        self.khz_lbl.SetForegroundColour(COL_LCD_GREEN)
        self.ch_lbl.SetLabel("STEREO" if track.channels >= 2 else "MONO")
        self.ch_lbl.SetForegroundColour(COL_LCD_GREEN)
        self._refresh_playlist_ui()
        if announce_play:
            self.announcer.announce(
                f"Playing {index + 1} of {len(self.playlist)}: {track.title}, {dur_str}",
                interrupt=True,
            )

    def _on_seek_thumb_track(self, _event: wx.ScrollEvent) -> None:
        self._seek_dragging = True

    def _on_seek_thumb_release(self, _event: wx.ScrollEvent) -> None:
        self._seek_dragging = False
        self._apply_slider_seek(announce=True)

    def _on_seek_changed(self, _event: wx.ScrollEvent) -> None:
        if self._seek_dragging:
            return
        self._apply_slider_seek(announce=True)

    def _apply_slider_seek(self, announce: bool = False) -> None:
        info = self.engine.current_info
        if info and info.duration > 0:
            target = (self.seek_slider.GetValue() / 1000.0) * info.duration
            self.engine.seek(target)
            if announce:
                self.announcer.announce(
                    f"Seek {format_time(target)} of {format_time(info.duration)}",
                    interrupt=True,
                )

    def _seek_relative(self, delta: float) -> None:
        info = self.engine.current_info
        if info and info.duration > 0:
            target = max(0.0, min(info.duration - 0.25, self.engine.get_position() + delta))
            self.engine.seek(target)
            self.announcer.announce(f"Seek {format_time(target)}", interrupt=True)

    def _on_volume_slider(self, _event: wx.CommandEvent) -> None:
        pct = self.vol_slider.GetValue()
        self.engine.set_volume(pct / 100.0)
        self.vol_pct_lbl.SetLabel(f"{pct}%")

    def _adjust_volume(self, delta_pct: int) -> None:
        pct = max(0, min(100, int(round(self.engine.volume * 100)) + delta_pct))
        self.vol_slider.SetValue(pct)
        self.engine.set_volume(pct / 100.0)
        self.vol_pct_lbl.SetLabel(f"{pct}%")
        self.announcer.announce(f"Volume {pct} percent", interrupt=True)

    def _set_marquee(self, text: str) -> None:
        self._marquee_text = text
        self._marquee_offset = 0
        self.marquee_lbl.SetLabel(text)

    # ==================== AI VOCAL SEPARATOR ====================

    def _set_sep_status(self, text: str) -> None:
        self.sep_status_txt.SetValue(text)

    def _get_target_track_for_separation(self) -> Optional[TrackInfo]:
        sels = self.pl_listbox.GetSelections()
        if sels and (self.pl_listbox.HasFocus() or sels[0] != self.current_index):
            idx = sels[0]
            if 0 <= idx < len(self.playlist):
                return self.playlist[idx]
        if 0 <= self.current_index < len(self.playlist):
            return self.playlist[self.current_index]
        if sels and 0 <= sels[0] < len(self.playlist):
            return self.playlist[sels[0]]
        return None

    def _selected_sep_format(self) -> str:
        return "wav" if self.sep_fmt_choice.GetSelection() == 1 else "mp3"

    def start_vocal_separation(self) -> None:
        track = self._get_target_track_for_separation()
        if track is None:
            msg = "No track selected or playing. Add or select a track first."
            self._set_sep_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        if not track.path.exists():
            msg = f"File missing: {track.path.name}"
            self._set_sep_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        out_fmt = self._selected_sep_format()
        existing = find_existing_stems(track.path, self.separated_dir)
        if existing is not None:
            inst_p, _voc_p = existing
            if inst_p.suffix.lower().lstrip(".") == out_fmt:
                res = wx.MessageBox(
                    f"Separated stems already exist for:\n{track.title}\n\nRe-run AI separation?",
                    "Stems Already Exist",
                    wx.YES_NO | wx.ICON_QUESTION,
                    self,
                )
                if res != wx.YES:
                    msg = f"Stems ready for {track.title}. Press K or Alt+K to switch Mix Mode."
                    self._set_sep_status(msg)
                    self.sep_gauge.SetValue(100)
                    self.announcer.announce(msg, interrupt=True)
                    return

        req = SeparationRequest(
            source_path=track.path,
            output_dir=self.separated_dir,
            output_format=out_fmt,
            model_name="htdemucs",
        )
        started = self.separator.start(req, lambda ev: self.sep_queue.put(ev))
        if not started:
            msg = "AI vocal separation is already running."
            self._set_sep_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        self._last_sep_milestone = -1
        self._sep_target_track = track.path
        self.sep_btn.Disable()
        self.sep_cancel_btn.Enable()
        self.sep_gauge.SetValue(0)
        msg = f"Starting AI vocal separation for {track.title}..."
        self._set_sep_status(msg)
        self.announcer.announce(msg, interrupt=True)

    def cancel_vocal_separation(self) -> None:
        self.separator.cancel()
        msg = "Cancelling AI vocal separation..."
        self._set_sep_status(msg)
        self.announcer.announce(msg, interrupt=True)

    def _poll_separation_queue(self) -> None:
        try:
            while True:
                ev = self.sep_queue.get_nowait()
                if ev.kind == "progress":
                    pct = int(round(ev.percent))
                    self.sep_gauge.SetValue(max(0, min(100, pct)))
                    self._set_sep_status(ev.message)
                    for milestone in (25, 50, 75):
                        if pct >= milestone > self._last_sep_milestone:
                            self._last_sep_milestone = milestone
                            self.announcer.announce(f"Vocal separation {milestone} percent", interrupt=False)
                elif ev.kind == "status":
                    self.sep_gauge.SetValue(max(0, min(100, int(round(ev.percent)))))
                    self._set_sep_status(ev.message)
                elif ev.kind in ("finished", "cancelled", "error"):
                    self.sep_btn.Enable()
                    self.sep_cancel_btn.Disable()
                    self.sep_gauge.SetValue(100 if ev.kind == "finished" else 0)
                    self._set_sep_status(ev.message)
                    if ev.kind == "finished":
                        if self.chk_sep_auto_add.GetValue():
                            for p in (ev.instrumental_path, ev.vocals_path):
                                if p and p.exists():
                                    self._add_track_path(p)
                        self._save_state()
                        self.announcer.announce(
                            f"{ev.message}. Press K or Alt+K to switch between Original, Karaoke, and Vocals.",
                            interrupt=True,
                        )
                    else:
                        self.announcer.announce(ev.message, interrupt=True)
        except queue.Empty:
            pass

    def _cycle_vocal_mix(self) -> None:
        order = ("normal", "instrumental", "vocals")
        idx = (order.index(self.vocal_mix_mode) + 1) % len(order) if self.vocal_mix_mode in order else 0
        next_mode = order[idx]

        cur_track = self.playlist[self.current_index] if 0 <= self.current_index < len(self.playlist) else None
        if next_mode != "normal" and cur_track is not None:
            if find_existing_stems(cur_track.path, self.separated_dir) is None:
                self.vocal_mix_mode = "normal"
                self._update_toggle_labels()
                msg = f"No separated stems yet for {cur_track.title}. Press Alt+V to separate vocals with AI."
                self._set_sep_status(msg)
                self.announcer.announce(msg, interrupt=True)
                return

        self.vocal_mix_mode = next_mode
        self._update_toggle_labels()
        self._save_state()

        mode_spoken = {
            "normal": "Mix mode: Original",
            "instrumental": "Mix mode: Karaoke instrumental",
            "vocals": "Mix mode: Vocals only",
        }[self.vocal_mix_mode]
        self.announcer.announce(mode_spoken, interrupt=True)

        if cur_track is not None and self.engine.state in ("playing", "paused"):
            pos = self.engine.get_position()
            was_paused = self.engine.state == "paused"
            self.play_index(
                self.current_index,
                start_pos=pos,
                preserve_pause=was_paused,
                announce_play=False,
            )

    def add_current_stems_to_playlist(self) -> None:
        track = self._get_target_track_for_separation()
        if track is None:
            msg = "No track selected or playing."
            self._set_sep_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        stems = find_existing_stems(track.path, self.separated_dir)
        if stems is None:
            msg = f"No separated stems found for {track.title}. Press Alt+V first."
            self._set_sep_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        inst_p, voc_p = stems
        self._add_track_path(inst_p)
        self._add_track_path(voc_p)
        self._save_state()
        msg = f"Added Instrumental and Vocals stems for {track.title} to playlist."
        self._set_sep_status(msg)
        self.announcer.announce(msg, interrupt=True)

    def _open_separated_folder(self) -> None:
        self.separated_dir.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(self.separated_dir))
                self.announcer.announce("Opened separated stems folder", interrupt=True)
        except Exception as exc:
            wx.MessageBox(str(exc), "Error", wx.OK | wx.ICON_ERROR, self)

    # ==================== PLAYLIST MANAGEMENT ====================

    def _add_track_path(self, path: Path) -> Optional[int]:
        resolved = path.resolve()
        for idx, existing in enumerate(self.playlist):
            if existing.path.resolve() == resolved:
                return idx
        info = probe_track_info(path)
        self.playlist.append(info)
        self._refresh_playlist_ui()
        return len(self.playlist) - 1

    def add_files_dialog(self) -> None:
        exts = ";".join(f"*{e}" for e in sorted(SUPPORTED_MEDIA_EXTS))
        with wx.FileDialog(
            self,
            message="Add Audio / Video Files to SoundTube Playlist",
            defaultDir=str(self.downloads_dir),
            wildcard=f"Media Files ({exts})|{exts}|All Files (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            paths = dlg.GetPaths()

        first_added = None
        for p in paths:
            idx = self._add_track_path(Path(p))
            if first_added is None:
                first_added = idx
        self._save_state()
        self.announcer.announce(f"Added {len(paths)} file{'s' if len(paths) != 1 else ''}", interrupt=True)
        if self.engine.state == "stopped" and first_added is not None and len(self.playlist) == len(paths):
            self.play_index(first_added)

    def add_folder_dialog(self) -> None:
        with wx.DirDialog(
            self,
            message="Scan Folder for Media Files",
            defaultPath=str(self.downloads_dir),
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            folder = Path(dlg.GetPath())

        added = 0
        for p in sorted(folder.rglob("*")):
            if ".audio_cache" in p.parts:
                continue
            if p.is_file() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                self._add_track_path(p)
                added += 1
        if added > 0:
            self._save_state()
        self.announcer.announce(f"Added {added} track{'s' if added != 1 else ''} from folder", interrupt=True)

    def remove_selected_tracks(self) -> None:
        sels = list(self.pl_listbox.GetSelections())
        if not sels:
            return
        sel_set = set(sels)
        cur_path = self.playlist[self.current_index].path if 0 <= self.current_index < len(self.playlist) else None
        self.playlist = [t for i, t in enumerate(self.playlist) if i not in sel_set]
        if cur_path is not None:
            self.current_index = next((i for i, t in enumerate(self.playlist) if t.path == cur_path), -1)
        self._refresh_playlist_ui()
        if self.playlist:
            next_sel = min(sels[0], len(self.playlist) - 1)
            self.pl_listbox.SetSelection(next_sel)
        self._save_state()
        self.announcer.announce(f"Removed {len(sels)} track{'s' if len(sels) != 1 else ''}", interrupt=True)

    def clear_playlist(self) -> None:
        self.stop_playback()
        self.playlist.clear()
        self.current_index = -1
        self._refresh_playlist_ui()
        self._save_state()
        self.announcer.announce("Playlist cleared", interrupt=True)

    def _move_selected(self, direction: int) -> None:
        sels = self.pl_listbox.GetSelections()
        if len(sels) != 1:
            return
        idx = sels[0]
        target = idx + direction
        if not (0 <= target < len(self.playlist)):
            return
        cur_track = self.playlist[self.current_index] if 0 <= self.current_index < len(self.playlist) else None
        self.playlist[idx], self.playlist[target] = self.playlist[target], self.playlist[idx]
        if cur_track is not None:
            self.current_index = self.playlist.index(cur_track)
        self._refresh_playlist_ui()
        for s in list(self.pl_listbox.GetSelections()):
            self.pl_listbox.Deselect(s)
        self.pl_listbox.SetSelection(target)
        self.pl_listbox.EnsureVisible(target)
        self._save_state()
        self.announcer.announce(f"Moved to position {target + 1}: {self.playlist[target].title}", interrupt=True)

    def sort_playlist(self) -> None:
        if not self.playlist:
            return
        cur_track = self.playlist[self.current_index] if 0 <= self.current_index < len(self.playlist) else None
        self.playlist.sort(key=lambda t: t.title.lower())
        if cur_track is not None:
            self.current_index = self.playlist.index(cur_track)
        self._refresh_playlist_ui()
        self._save_state()
        self.announcer.announce("Playlist sorted alphabetically", interrupt=True)

    def shuffle_playlist_order(self) -> None:
        if len(self.playlist) < 2:
            return
        cur_track = self.playlist[self.current_index] if 0 <= self.current_index < len(self.playlist) else None
        random.shuffle(self.playlist)
        if cur_track is not None:
            self.current_index = self.playlist.index(cur_track)
        self._refresh_playlist_ui()
        self._save_state()
        self.announcer.announce("Playlist order shuffled", interrupt=True)

    def save_m3u_dialog(self) -> None:
        if not self.playlist:
            return
        with wx.FileDialog(
            self,
            message="Save Playlist (.m3u)",
            defaultDir=str(self.downloads_dir),
            wildcard="M3U Playlist (*.m3u)|*.m3u",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            target = Path(dlg.GetPath())

        lines = ["#EXTM3U"]
        for t in self.playlist:
            lines.append(f"#EXTINF:{int(t.duration)},{t.title}")
            lines.append(str(t.path))
        target.write_text("\n".join(lines), encoding="utf-8")
        self.announcer.announce(f"Saved playlist to {target.name}", interrupt=True)

    def load_m3u_dialog(self) -> None:
        with wx.FileDialog(
            self,
            message="Load Playlist (.m3u)",
            defaultDir=str(self.downloads_dir),
            wildcard="M3U Playlist (*.m3u;*.m3u8)|*.m3u;*.m3u8|All Files (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            src_path = Path(dlg.GetPath())

        base = src_path.parent
        added = 0
        for raw in src_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            p = Path(line)
            if not p.is_absolute():
                p = base / p
            if p.exists() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                self._add_track_path(p)
                added += 1
        self._save_state()
        self.announcer.announce(f"Loaded {added} tracks from {src_path.name}", interrupt=True)

    def _on_playlist_activate(self, _event: wx.CommandEvent) -> None:
        sels = self.pl_listbox.GetSelections()
        if sels:
            self.play_index(sels[0])

    def _refresh_playlist_ui(self) -> None:
        sels = list(self.pl_listbox.GetSelections())
        items: list[str] = []
        total_dur = 0.0
        for i, track in enumerate(self.playlist):
            total_dur += track.duration
            prefix = "Playing: " if i == self.current_index else ""
            tag = "[Video] " if track.is_video else ""
            dur = format_time(track.duration) if track.duration > 0 else "--:--"
            items.append(f"{i + 1}. {prefix}{tag}{track.title} ({dur})")

        self.pl_listbox.Set(items)
        for s in sels:
            if s < len(self.playlist):
                self.pl_listbox.SetSelection(s)

        count = len(self.playlist)
        self.pl_summary_lbl.SetLabel(f"{count} track{'s' if count != 1 else ''} | {format_time(total_dur)}")

    # ==================== PERSISTENCE ====================

    def _save_state(self) -> None:
        data = {
            "playlist": [str(t.path) for t in self.playlist],
            "current_index": self.current_index,
            "volume": self.engine.volume,
            "shuffle": self.shuffle_enabled,
            "repeat": self.repeat_mode,
            "viz_mode": self.viz_panel.mode,
            "yt_visible": self.yt_visible,
            "radio_visible": self.radio_visible,
            "tv_visible": self.tv_visible,
            "sep_visible": self.sep_visible,
            "rec_visible": self.rec_visible,
            "pdf_visible": self.pdf_visible,
            "stt_visible": self.stt_visible,
            "pl_visible": self.pl_visible,
            "vocal_mix_mode": self.vocal_mix_mode,
            "speech_enabled": self.announcer.enabled,
            "custom_radio_stations": [s.to_dict() for s in self.radio_stations if s.is_custom],
            "deleted_radio_urls": sorted(self.deleted_radio_urls),
            "custom_tv_channels": [c.to_dict() for c in self.tv_channels if c.is_custom],
            "deleted_tv_urls": sorted(self.deleted_tv_urls),
            "tv_audio_idx": self.tv_audio_choice.GetSelection(),
            "tv_auto_ad": self.chk_tv_auto_ad.GetValue(),
            "gemini_api_key": self.gemini_api_key,
        }
        try:
            self.state_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _load_state(self) -> None:
        if self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                vol = float(data.get("volume", 0.8))
                self.engine.set_volume(vol)
                pct = int(round(self.engine.volume * 100))
                self.vol_slider.SetValue(pct)
                self.vol_pct_lbl.SetLabel(f"{pct}%")
                self.shuffle_enabled = bool(data.get("shuffle", False))
                if data.get("repeat") in ("off", "all", "one"):
                    self.repeat_mode = data["repeat"]
                if data.get("viz_mode") in ("spectrum", "scope", "off"):
                    self.viz_panel.mode = data["viz_mode"]
                self.yt_visible = bool(data.get("yt_visible", True))
                self.radio_visible = bool(data.get("radio_visible", True))
                self.tv_visible = bool(data.get("tv_visible", True))
                self.sep_visible = bool(data.get("sep_visible", True))
                self.rec_visible = bool(data.get("rec_visible", True))
                self.pdf_visible = bool(data.get("pdf_visible", True))
                self.stt_visible = bool(data.get("stt_visible", True))
                self.pl_visible = bool(data.get("pl_visible", True))
                if data.get("vocal_mix_mode") in ("normal", "instrumental", "vocals"):
                    self.vocal_mix_mode = data["vocal_mix_mode"]
                self.announcer.enabled = bool(data.get("speech_enabled", True))

                self.deleted_radio_urls = {
                    str(u).strip()
                    for u in data.get("deleted_radio_urls", [])
                    if str(u).strip()
                }
                if self.deleted_radio_urls:
                    self.radio_stations = [
                        s for s in self.radio_stations if s.url not in self.deleted_radio_urls
                    ]

                existing_urls = {s.url for s in self.radio_stations}
                custom_loaded: list[RadioStation] = []
                for item in data.get("custom_radio_stations", []):
                    try:
                        st = RadioStation.from_dict(item)
                        st.is_custom = True
                        if st.url and st.url not in existing_urls and st.url not in self.deleted_radio_urls:
                            custom_loaded.append(st)
                            existing_urls.add(st.url)
                    except Exception:
                        pass
                if custom_loaded:
                    self.radio_stations = custom_loaded + self.radio_stations

                self.deleted_tv_urls = {
                    str(u).strip()
                    for u in data.get("deleted_tv_urls", [])
                    if str(u).strip()
                }
                if self.deleted_tv_urls:
                    self.tv_channels = [
                        c for c in self.tv_channels if c.url not in self.deleted_tv_urls
                    ]

                existing_tv_urls = {c.url for c in self.tv_channels}
                custom_tv_loaded: list[TvChannel] = []
                for item in data.get("custom_tv_channels", []):
                    try:
                        ch = TvChannel.from_dict(item)
                        ch.is_custom = True
                        if ch.url and ch.url not in existing_tv_urls and ch.url not in self.deleted_tv_urls:
                            custom_tv_loaded.append(ch)
                            existing_tv_urls.add(ch.url)
                    except Exception:
                        pass
                if custom_tv_loaded:
                    self.tv_channels = custom_tv_loaded + self.tv_channels

                tv_audio_idx = int(data.get("tv_audio_idx", 0))
                if 0 <= tv_audio_idx < self.tv_audio_choice.GetCount():
                    self.tv_audio_choice.SetSelection(tv_audio_idx)
                self.chk_tv_auto_ad.SetValue(bool(data.get("tv_auto_ad", False)))
                self.gemini_api_key = str(data.get("gemini_api_key", "")).strip()

                for p_str in data.get("playlist", []):
                    p = Path(p_str)
                    if p.exists() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                        self.playlist.append(probe_track_info(p))

                idx = int(data.get("current_index", -1))
                if 0 <= idx < len(self.playlist):
                    self.current_index = idx
                return
            except Exception:
                pass

        for sub in ("audio", "video"):
            d = self.downloads_dir / sub
            if d.exists():
                for p in sorted(d.iterdir()):
                    if p.is_file() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                        self.playlist.append(probe_track_info(p))

    def open_donate_dialog(self) -> None:
        self.announcer.announce("Opening Donate QR window", interrupt=True)
        with DonateDialog(self, base_dir=self.base_dir, announcer=self.announcer) as dlg:
            dlg.ShowModal()

    # ==================== VOICE RECORDER & PDF TO WORD ====================

    def start_recording(self) -> None:
        if self.recorder.is_recording:
            self.announcer.announce("Recording is already active", interrupt=True)
            return
        if not self.rec_visible:
            self.rec_visible = True
            self._update_deck_visibility()

        sel_idx = self.rec_device_choice.GetSelection()
        device_index: Optional[int] = None
        if 0 <= sel_idx < len(self._input_devices):
            device_index = self._input_devices[sel_idx].index

        fmt = "mp3" if self.rec_fmt_choice.GetSelection() == 1 else "wav"
        try:
            target = self.recorder.start(
                output_dir=self.recordings_dir,
                device_index=device_index,
                output_format=fmt,
            )
        except Exception as exc:
            self.rec_status_txt.SetValue(f"Error: {exc}")
            self.announcer.announce(f"Recording failed: {exc}", interrupt=True)
            return

        self.rec_start_btn.Disable()
        self.rec_pause_btn.Enable()
        self.rec_pause_btn.SetLabel("❚❚ Pause")
        self.rec_stop_btn.Enable()
        self.rec_device_choice.Disable()
        self.rec_fmt_choice.Disable()
        self.rec_status_txt.SetValue(f"Recording ({fmt.upper()}) -> {target.name}")
        self.announcer.announce(f"Recording started in {fmt.upper()}", interrupt=True)

    def toggle_recording_pause(self) -> None:
        if not self.recorder.is_recording:
            return
        paused = self.recorder.toggle_pause()
        self.rec_pause_btn.SetLabel("▶ Resume" if paused else "❚❚ Pause")
        self.rec_status_txt.SetValue("Recording paused" if paused else "Recording resumed")
        self.announcer.announce("Recording paused" if paused else "Recording resumed", interrupt=True)

    def stop_recording(self) -> None:
        if not self.recorder.is_recording:
            return
        self.rec_status_txt.SetValue("Finalizing recording...")
        try:
            saved_path = self.recorder.stop()
        except Exception as exc:
            self.rec_status_txt.SetValue(f"Save error: {exc}")
            self.announcer.announce(f"Failed to save recording: {exc}", interrupt=True)
            saved_path = None

        self.rec_start_btn.Enable()
        self.rec_pause_btn.Disable()
        self.rec_pause_btn.SetLabel("❚❚ Pause")
        self.rec_stop_btn.Disable()
        self.rec_device_choice.Enable()
        self.rec_fmt_choice.Enable()
        self.rec_level_gauge.SetValue(0)
        self.rec_timer_lbl.SetLabel("00:00")

        if saved_path and saved_path.exists():
            self.rec_status_txt.SetValue(f"Saved: {saved_path.name}")
            self.announcer.announce(f"Saved recording {saved_path.name}", interrupt=True)
            if self.chk_rec_auto_add.GetValue():
                self._append_track(saved_path)
                self._refresh_playlist_ui()
                self._save_state()

    def _open_recordings_folder(self) -> None:
        try:
            os.startfile(str(self.recordings_dir))
        except Exception as exc:
            self.rec_status_txt.SetValue(f"Cannot open folder: {exc}")

    def browse_pdf_dialog(self) -> None:
        with wx.FileDialog(
            self,
            "Select PDF File to Convert",
            wildcard="PDF files (*.pdf)|*.pdf|All files (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.pdf_path_ctrl.SetValue(dlg.GetPath())
                self.pdf_status_txt.SetValue(f"Selected: {Path(dlg.GetPath()).name}")
                self.announcer.announce(f"Selected {Path(dlg.GetPath()).name}", interrupt=True)

    def start_pdf_conversion(self) -> None:
        if self.pdf_worker.is_running:
            self.announcer.announce("PDF conversion is already running", interrupt=True)
            return
        if not self.pdf_visible:
            self.pdf_visible = True
            self._update_deck_visibility()

        raw_path = self.pdf_path_ctrl.GetValue().strip().strip('"')
        if not raw_path:
            self.browse_pdf_dialog()
            raw_path = self.pdf_path_ctrl.GetValue().strip().strip('"')
            if not raw_path:
                return

        pdf_path = Path(raw_path)
        if not pdf_path.exists():
            self.pdf_status_txt.SetValue("Error: PDF file not found.")
            self.announcer.announce("PDF file not found", interrupt=True)
            return

        default_out = self.docs_dir / f"{pdf_path.stem}.docx"
        with wx.FileDialog(
            self,
            "Save Word Document As",
            defaultDir=str(self.docs_dir),
            defaultFile=default_out.name,
            wildcard="Word Document (*.docx)|*.docx",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            output_path = Path(dlg.GetPath())

        mode_map = {0: "auto", 1: "standard", 2: "ocr"}
        mode = mode_map.get(self.pdf_mode_choice.GetSelection(), "auto")
        lang_idx = self.pdf_lang_choice.GetSelection()
        ocr_lang = self._ocr_languages[lang_idx][0] if 0 <= lang_idx < len(self._ocr_languages) else "auto"

        self._last_pdf_output = output_path
        self._last_pdf_milestone = -1
        self.pdf_gauge.SetValue(0)
        self.pdf_convert_btn.Disable()
        self.pdf_browse_btn.Disable()
        self.pdf_cancel_btn.Enable()
        self.pdf_status_txt.SetValue(f"Starting conversion for {pdf_path.name}...")
        self.announcer.announce(f"Converting {pdf_path.name} to Word", interrupt=True)

        req = ConversionRequest(
            pdf_path=pdf_path,
            output_path=output_path,
            mode=mode,
            ocr_lang=ocr_lang,
        )
        self.pdf_worker.start(req)

    def cancel_pdf_conversion(self) -> None:
        if self.pdf_worker.is_running:
            self.pdf_worker.cancel()
            self.pdf_status_txt.SetValue("Cancelling PDF conversion...")
            self.announcer.announce("Cancelling PDF conversion", interrupt=True)

    def _poll_pdf_queue(self) -> None:
        while True:
            try:
                ev = self.pdf_queue.get_nowait()
            except queue.Empty:
                break

            if ev.kind in ("status", "progress"):
                pct = max(0, min(100, int(round(ev.percent))))
                self.pdf_gauge.SetValue(pct)
                self.pdf_status_txt.SetValue(ev.message)
                milestone = (pct // 25) * 25
                if milestone > self._last_pdf_milestone and milestone in (25, 50, 75):
                    self._last_pdf_milestone = milestone
                    self.announcer.announce(f"PDF conversion {milestone} percent")
            elif ev.kind == "finished":
                self.pdf_gauge.SetValue(100)
                self.pdf_status_txt.SetValue(ev.message)
                self.pdf_convert_btn.Enable()
                self.pdf_browse_btn.Enable()
                self.pdf_cancel_btn.Disable()
                self._last_pdf_output = ev.output_path
                self.announcer.announce(ev.message, interrupt=True)
            elif ev.kind in ("error", "cancelled"):
                self.pdf_gauge.SetValue(0)
                self.pdf_status_txt.SetValue(ev.message)
                self.pdf_convert_btn.Enable()
                self.pdf_browse_btn.Enable()
                self.pdf_cancel_btn.Disable()
                self.announcer.announce(ev.message, interrupt=True)

    def _open_docs_folder(self) -> None:
        target = self._last_pdf_output.parent if self._last_pdf_output and self._last_pdf_output.exists() else self.docs_dir
        try:
            os.startfile(str(target))
        except Exception as exc:
            self.pdf_status_txt.SetValue(f"Cannot open folder: {exc}")

    # ==================== AI SPEECH TO TEXT (WHISPER) ====================

    def browse_stt_dialog(self) -> None:
        wildcard = (
            "Audio/Video files (*.mp3;*.wav;*.m4a;*.flac;*.ogg;*.aac;*.wma;*.mp4;*.mkv;*.webm)|"
            "*.mp3;*.wav;*.m4a;*.flac;*.ogg;*.aac;*.wma;*.mp4;*.mkv;*.webm|"
            "All files (*.*)|*.*"
        )
        with wx.FileDialog(
            self,
            "Select Audio File to Transcribe",
            wildcard=wildcard,
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.stt_path_ctrl.SetValue(dlg.GetPath())
                self.stt_status_txt.SetValue(f"Selected: {Path(dlg.GetPath()).name}")
                self.announcer.announce(f"Selected {Path(dlg.GetPath()).name}", interrupt=True)

    def use_current_track_for_stt(self) -> None:
        target = self._get_target_track_path()
        if target is None or not target.exists():
            self.stt_status_txt.SetValue("No track selected or playing in playlist.")
            self.announcer.announce("No track selected in playlist", interrupt=True)
            return
        self.stt_path_ctrl.SetValue(str(target))
        self.stt_status_txt.SetValue(f"Loaded track: {target.name}")
        self.announcer.announce(f"Loaded {target.name} for transcription", interrupt=True)

    def _refresh_stt_output_display(self) -> None:
        show_ts = self.stt_ts_chk.GetValue()
        text = self._stt_ts_text if show_ts else self._stt_plain_text
        self.stt_output_txt.SetValue(text)

    def _on_stt_ts_toggle(self) -> None:
        self._refresh_stt_output_display()
        mode = "with timestamps" if self.stt_ts_chk.GetValue() else "plain text"
        self.announcer.announce(f"Showing transcript {mode}", interrupt=True)

    def start_transcription(self) -> None:
        if self.stt_worker.is_running:
            self.announcer.announce("Transcription is already running", interrupt=True)
            return
        if not self.stt_visible:
            self.stt_visible = True
            self._update_deck_visibility()

        raw_path = self.stt_path_ctrl.GetValue().strip().strip('"')
        if not raw_path:
            target = self._get_target_track_path()
            if target is not None and target.exists():
                raw_path = str(target)
                self.stt_path_ctrl.SetValue(raw_path)
            else:
                self.browse_stt_dialog()
                raw_path = self.stt_path_ctrl.GetValue().strip().strip('"')
                if not raw_path:
                    return

        audio_path = Path(raw_path)
        if not audio_path.exists():
            self.stt_status_txt.SetValue("Error: Audio file not found.")
            self.announcer.announce("Audio file not found", interrupt=True)
            return

        model_idx = self.stt_model_choice.GetSelection()
        model_size = WHISPER_MODELS[model_idx][0] if 0 <= model_idx < len(WHISPER_MODELS) else "small"
        lang_idx = self.stt_lang_choice.GetSelection()
        language = WHISPER_LANGUAGES[lang_idx][0] if 0 <= lang_idx < len(WHISPER_LANGUAGES) else "auto"

        self._stt_plain_text = ""
        self._stt_ts_text = ""
        self._stt_srt_text = ""
        self._last_stt_milestone = -1
        self.stt_output_txt.SetValue("")
        self.stt_gauge.SetValue(0)
        self.stt_start_btn.Disable()
        self.stt_browse_btn.Disable()
        self.stt_use_track_btn.Disable()
        self.stt_cancel_btn.Enable()
        self.stt_status_txt.SetValue(f"Starting Whisper ({model_size}) for {audio_path.name}...")
        self.announcer.announce(f"Transcribing {audio_path.name} with Whisper {model_size}", interrupt=True)

        req = TranscriptionRequest(
            audio_path=audio_path,
            model_size=model_size,
            language=language,
        )
        self.stt_worker.start(req)

    def cancel_transcription(self) -> None:
        if self.stt_worker.is_running:
            self.stt_worker.cancel()
            self.stt_status_txt.SetValue("Cancelling transcription...")
            self.announcer.announce("Cancelling transcription", interrupt=True)

    def _copy_stt_text(self) -> None:
        text = self.stt_output_txt.GetValue().strip()
        if not text:
            self.announcer.announce("No transcript text to copy", interrupt=True)
            return
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
                self.stt_status_txt.SetValue("Transcript copied to clipboard.")
                self.announcer.announce("Transcript copied to clipboard", interrupt=True)
            finally:
                wx.TheClipboard.Close()

    def _save_stt_file(self, ext: str) -> None:
        if ext == "srt":
            content = self._stt_srt_text.strip()
            wildcard = "SubRip Subtitle (*.srt)|*.srt"
        else:
            content = (
                self._stt_ts_text if self.stt_ts_chk.GetValue() else self._stt_plain_text
            ).strip()
            wildcard = "Text Document (*.txt)|*.txt"

        if not content:
            self.announcer.announce("No transcript to save yet", interrupt=True)
            return

        src_raw = self.stt_path_ctrl.GetValue().strip().strip('"')
        stem = Path(src_raw).stem if src_raw else "transcript"
        default_name = f"{stem}.{ext}"

        with wx.FileDialog(
            self,
            f"Save Transcript (.{ext.upper()})",
            defaultDir=str(self.docs_dir),
            defaultFile=default_name,
            wildcard=wildcard,
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            out_path = Path(dlg.GetPath())

        try:
            out_path.write_text(content, encoding="utf-8")
            self._last_stt_output = out_path
            self.stt_status_txt.SetValue(f"Saved: {out_path.name}")
            self.announcer.announce(f"Saved transcript to {out_path.name}", interrupt=True)
        except Exception as exc:
            self.stt_status_txt.SetValue(f"Save failed: {exc}")
            self.announcer.announce(f"Save failed: {exc}", interrupt=True)

    def _poll_stt_queue(self) -> None:
        while True:
            try:
                ev = self.stt_queue.get_nowait()
            except queue.Empty:
                break

            if ev.kind in ("status", "progress", "segment"):
                pct = max(0, min(100, int(round(ev.percent))))
                self.stt_gauge.SetValue(pct)
                self.stt_status_txt.SetValue(ev.message)
                if ev.kind == "segment":
                    self._stt_plain_text = ev.text
                    self._stt_ts_text = ev.timestamped_text
                    self._stt_srt_text = ev.srt_text
                    self._refresh_stt_output_display()
                milestone = (pct // 25) * 25
                if milestone > self._last_stt_milestone and milestone in (25, 50, 75):
                    self._last_stt_milestone = milestone
                    self.announcer.announce(f"Transcription {milestone} percent")
            elif ev.kind == "finished":
                self.stt_gauge.SetValue(100)
                self.stt_status_txt.SetValue(ev.message)
                self._stt_plain_text = ev.text
                self._stt_ts_text = ev.timestamped_text
                self._stt_srt_text = ev.srt_text
                self._refresh_stt_output_display()
                self.stt_start_btn.Enable()
                self.stt_browse_btn.Enable()
                self.stt_use_track_btn.Enable()
                self.stt_cancel_btn.Disable()
                self.announcer.announce(ev.message, interrupt=True)
            elif ev.kind in ("error", "cancelled"):
                self.stt_gauge.SetValue(0)
                self.stt_status_txt.SetValue(ev.message)
                self.stt_start_btn.Enable()
                self.stt_browse_btn.Enable()
                self.stt_use_track_btn.Enable()
                self.stt_cancel_btn.Disable()
                self.announcer.announce(ev.message, interrupt=True)

    # ==================== YOUTUBE DOWNLOADER ====================

    def _paste_url(self) -> None:
        if wx.TheClipboard.Open():
            try:
                data = wx.TextDataObject()
                if wx.TheClipboard.GetData(data):
                    clip = data.GetText().strip()
                    if clip:
                        self.url_ctrl.SetValue(clip)
                        self.url_ctrl.SetInsertionPointEnd()
                        self.announcer.announce("URL pasted", interrupt=True)
            finally:
                wx.TheClipboard.Close()

    def _get_dl_mode(self) -> str:
        if self.rb_mp4.GetValue():
            return "mp4"
        if self.rb_both.GetValue():
            return "both"
        return "mp3"

    def _on_dl_mode_changed(self, _event: wx.CommandEvent) -> None:
        mode = self._get_dl_mode()
        if mode == "mp4":
            self.quality_choice.SetItems(["Best", "1080p", "720p", "480p"])
            self.quality_choice.SetSelection(2)
        else:
            self.quality_choice.SetItems(["320 kbps", "192 kbps", "128 kbps"])
            self.quality_choice.SetSelection(1)

    def _parse_quality(self) -> str:
        q = self.quality_choice.GetStringSelection().lower()
        for token in ("320", "192", "128", "1080", "720", "480"):
            if token in q:
                return token
        return "best"

    def _search_thai_ad_youtube(self) -> None:
        self.yt_search_ctrl.SetValue("เสียงบรรยายภาพ")
        self.start_youtube_search()

    def start_youtube_search(self) -> None:
        query = self.yt_search_ctrl.GetValue().strip()
        if not query:
            msg = "Please enter a keyword to search YouTube."
            self._set_dl_status(msg)
            self.announcer.announce(msg, interrupt=True)
            self.yt_search_ctrl.SetFocus()
            return

        self.yt_search_btn.Disable()
        msg = f"Searching YouTube for: {query}..."
        self._set_dl_status(msg)
        self.announcer.announce(msg, interrupt=True)

        def worker() -> None:
            try:
                results = search_youtube(query, max_results=15)
                self.yt_search_queue.put(("ok", results))
            except Exception as exc:
                self.yt_search_queue.put(("err", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def clear_youtube_search(self) -> None:
        self.yt_search_ctrl.SetValue("")
        self.yt_search_results = []
        self.yt_search_listbox.Clear()
        if self.yt_search_listbox.IsShown():
            self.yt_search_listbox.Hide()
            self.yt_deck.Layout()
            self.root_panel.Layout()
            self.root_panel.SetupScrolling(scroll_x=False, scroll_y=True)
        self._set_dl_status("YouTube search cleared.")

    def _poll_yt_search_queue(self) -> None:
        try:
            while True:
                kind, payload = self.yt_search_queue.get_nowait()
                self.yt_search_btn.Enable()
                if kind == "ok":
                    results: list[YouTubeSearchResult] = payload  # type: ignore[assignment]
                    self.yt_search_results = results
                    self.yt_search_listbox.Set([r.display_label() for r in results])
                    if results:
                        self.yt_search_listbox.SetSelection(0)
                        self.url_ctrl.SetValue(results[0].url)
                        if not self.yt_search_listbox.IsShown():
                            self.yt_search_listbox.Show()
                            self.yt_deck.Layout()
                            self.root_panel.Layout()
                            self.root_panel.SetupScrolling(scroll_x=False, scroll_y=True)
                        msg = f"Found {len(results)} YouTube videos (double-click or Enter to download)"
                    else:
                        msg = "No YouTube videos found."
                    self._set_dl_status(msg)
                    self.announcer.announce(msg, interrupt=True)
                else:
                    msg = f"YouTube search failed: {payload}"
                    self._set_dl_status(msg)
                    self.announcer.announce(msg, interrupt=True)
        except queue.Empty:
            pass

    def _on_yt_search_select(self, _event: wx.CommandEvent) -> None:
        sel = self.yt_search_listbox.GetSelection()
        if 0 <= sel < len(self.yt_search_results):
            item = self.yt_search_results[sel]
            self.url_ctrl.SetValue(item.url)
            self._set_dl_status(f"Selected: {item.title}")

    def _on_yt_search_activate(self, _event: wx.CommandEvent) -> None:
        sel = self.yt_search_listbox.GetSelection()
        if 0 <= sel < len(self.yt_search_results):
            item = self.yt_search_results[sel]
            self.url_ctrl.SetValue(item.url)
            self.start_download()

    def _on_yt_search_keydown(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            sel = self.yt_search_listbox.GetSelection()
            if 0 <= sel < len(self.yt_search_results):
                self.url_ctrl.SetValue(self.yt_search_results[sel].url)
                self.start_download()
            return
        event.Skip()

    def _set_dl_status(self, text: str) -> None:
        self.dl_status_txt.SetValue(text)

    def start_download(self) -> None:
        url = self.url_ctrl.GetValue().strip()
        if not url:
            msg = "Please enter or paste a YouTube URL first."
            self._set_dl_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        if not (url.startswith("http://") or url.startswith("https://")):
            msg = "Invalid URL: must start with http:// or https://"
            self._set_dl_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        req = DownloadRequest(
            url=url,
            mode=self._get_dl_mode(),
            quality=self._parse_quality(),
            allow_playlist=self.chk_playlist.GetValue(),
            output_dir=self.downloads_dir,
        )
        started = self.downloader.start(req, lambda ev: self.dl_queue.put(ev))
        if not started:
            msg = "A download is already running."
            self._set_dl_status(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        self._last_dl_milestone = -1
        self.dl_btn.Disable()
        self.cancel_btn.Enable()
        self.dl_gauge.SetValue(0)
        msg = "Starting YouTube download..."
        self._set_dl_status(msg)
        self.announcer.announce(msg, interrupt=True)

    def cancel_download(self) -> None:
        self.downloader.cancel()
        msg = "Cancelling download..."
        self._set_dl_status(msg)
        self.announcer.announce(msg, interrupt=True)

    def _poll_download_queue(self) -> None:
        try:
            while True:
                ev = self.dl_queue.get_nowait()
                if ev.kind == "progress":
                    pct = int(round(ev.percent))
                    self.dl_gauge.SetValue(max(0, min(100, pct)))
                    title_part = f" [{ev.title[:30]}...]" if ev.title and len(ev.title) > 30 else (f" [{ev.title}]" if ev.title else "")
                    self._set_dl_status(f"{ev.message}{title_part}")
                    for milestone in (25, 50, 75):
                        if pct >= milestone > self._last_dl_milestone:
                            self._last_dl_milestone = milestone
                            self.announcer.announce(f"Download {milestone} percent", interrupt=False)
                elif ev.kind == "status":
                    self.dl_gauge.SetValue(max(0, min(100, int(round(ev.percent)))))
                    self._set_dl_status(ev.message)
                elif ev.kind == "item_done":
                    if ev.filepath and ev.filepath.exists() and self.chk_auto_add.GetValue():
                        added_idx = self._add_track_path(ev.filepath)
                        if added_idx is not None and self.engine.state == "stopped" and len(self.playlist) == 1:
                            self.play_index(added_idx)
                elif ev.kind in ("finished", "cancelled", "error"):
                    self.dl_btn.Enable()
                    self.cancel_btn.Disable()
                    self.dl_gauge.SetValue(100 if ev.kind == "finished" else 0)
                    self._set_dl_status(ev.message)
                    self.announcer.announce(ev.message, interrupt=True)
                    if ev.kind == "finished":
                        self._save_state()
        except queue.Empty:
            pass

    def _open_downloads_folder(self) -> None:
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(self.downloads_dir))
                self.announcer.announce("Opened downloads folder", interrupt=True)
        except Exception as exc:
            wx.MessageBox(str(exc), "Error", wx.OK | wx.ICON_ERROR, self)

    # ==================== THAI ONLINE RADIO ====================

    def _on_radio_keydown(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.play_selected_radio()
            return
        if code in (wx.WXK_DELETE, wx.WXK_NUMPAD_DELETE):
            self.delete_selected_radio()
            return
        event.Skip()

    def _filter_radio_stations(self) -> None:
        cat = self.radio_cat_choice.GetStringSelection()
        query = self.radio_search_ctrl.GetValue().strip().lower()
        filtered: list[RadioStation] = []
        for st in self.radio_stations:
            if cat and cat != "All" and st.category != cat:
                continue
            if query and query not in st.name.lower() and query not in st.frequency.lower() and query not in st.category.lower():
                continue
            filtered.append(st)
        self.filtered_radio_stations = filtered
        self._refresh_radio_listbox()

    def _refresh_radio_listbox(self) -> None:
        sel = self.radio_listbox.GetSelection()
        self.radio_listbox.Set([st.display_label() for st in self.filtered_radio_stations])
        if 0 <= sel < len(self.filtered_radio_stations):
            self.radio_listbox.SetSelection(sel)
        elif self.filtered_radio_stations:
            self.radio_listbox.SetSelection(0)

    def play_selected_radio(self) -> None:
        sel = self.radio_listbox.GetSelection()
        if sel < 0 or sel >= len(self.filtered_radio_stations):
            msg = "Please select a Thai radio station first."
            self.radio_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        station = self.filtered_radio_stations[sel]
        self._is_loading_track = True
        try:
            info = self.engine.play_stream(station.url, station.name, bitrate_kbps=station.bitrate)
            self.kbps_lbl.SetLabel(f"{info.bitrate_kbps} kbps")
            self.khz_lbl.SetLabel("44 kHz")
            self.ch_lbl.SetLabel("LIVE")
            self._set_marquee(f"RADIO LIVE: {station.name}")
            msg = f"Streaming: {station.name}"
            self.radio_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
        finally:
            self._is_loading_track = False

    def refresh_online_radio(self) -> None:
        self.radio_refresh_btn.Disable()
        msg = "Fetching online Thai radio stations..."
        self.radio_status_txt.SetValue(msg)
        self.announcer.announce(msg, interrupt=True)

        def worker() -> None:
            try:
                online = fetch_online_thai_stations(limit=80)
                self.radio_queue.put(("ok", online))
            except Exception as exc:
                self.radio_queue.put(("err", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_radio_queue(self) -> None:
        try:
            while True:
                kind, payload = self.radio_queue.get_nowait()
                self.radio_refresh_btn.Enable()
                if kind == "ok":
                    online: list[RadioStation] = payload  # type: ignore[assignment]
                    existing_urls = {s.url for s in self.radio_stations}
                    added = 0
                    for st in online:
                        if st.url not in existing_urls and st.url not in self.deleted_radio_urls:
                            self.radio_stations.append(st)
                            existing_urls.add(st.url)
                            added += 1
                    self._filter_radio_stations()
                    msg = f"Loaded {len(self.radio_stations)} Thai stations (+{added} new online)"
                    self.radio_status_txt.SetValue(msg)
                    self.announcer.announce(msg, interrupt=True)
                else:
                    msg = f"Online refresh failed: {payload}"
                    self.radio_status_txt.SetValue(msg)
                    self.announcer.announce(msg, interrupt=True)
        except queue.Empty:
            pass

    def add_custom_radio_dialog(self) -> None:
        dlg = wx.Dialog(self, title="Add Custom Radio Station", size=(480, 210))
        sizer = wx.BoxSizer(wx.VERTICAL)

        name_lbl = wx.StaticText(dlg, label="Station Name:")
        name_txt = wx.TextCtrl(dlg, value="")
        url_lbl = wx.StaticText(
            dlg,
            label="Stream URL (http/https/rtsp/rtmp/mms/pls/m3u/m3u8/YouTube):",
        )
        url_txt = wx.TextCtrl(dlg, value="https://")

        btn_row = dlg.CreateButtonSizer(wx.OK | wx.CANCEL)
        sizer.Add(name_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(name_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(url_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(url_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(btn_row, 0, wx.EXPAND | wx.ALL, 10)
        dlg.SetSizer(sizer)
        name_txt.SetFocus()

        if dlg.ShowModal() == wx.ID_OK:
            name = name_txt.GetValue().strip() or "Custom Thai Radio"
            url = normalize_radio_url(url_txt.GetValue().strip())
            if is_valid_radio_url(url):
                self.deleted_radio_urls.discard(url)
                st = RadioStation(name=name, url=url, category="Custom", is_custom=True)
                self.radio_stations.insert(0, st)
                self._filter_radio_stations()
                self._save_state()
                msg = f"Added custom station: {name}"
                self.radio_status_txt.SetValue(msg)
                self.announcer.announce(msg, interrupt=True)
            else:
                wx.MessageBox(
                    "Stream URL must start with http://, https://, rtsp://, rtmp://, rtp://, mms://, mmsh://, icyx://, or udp://",
                    "Invalid URL",
                    wx.OK | wx.ICON_WARNING,
                    self,
                )
        dlg.Destroy()

    def delete_selected_radio(self) -> None:
        sel = self.radio_listbox.GetSelection()
        if sel < 0 or sel >= len(self.filtered_radio_stations):
            msg = "Please select a radio station to delete."
            self.radio_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        station = self.filtered_radio_stations[sel]
        confirm = wx.MessageBox(
            f"Delete station '{station.name}'?",
            "Delete Radio Station",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
            self,
        )
        if confirm != wx.YES:
            return

        self.radio_stations = [s for s in self.radio_stations if s is not station and s.url != station.url]
        if not station.is_custom:
            self.deleted_radio_urls.add(station.url)
        self._filter_radio_stations()
        self._save_state()
        msg = f"Deleted station: {station.name}"
        self.radio_status_txt.SetValue(msg)
        self.announcer.announce(msg, interrupt=True)

    # ==================== THAI ONLINE TV ====================

    def _on_tv_keydown(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.play_selected_tv()
            return
        if code in (wx.WXK_DELETE, wx.WXK_NUMPAD_DELETE):
            self.delete_selected_tv()
            return
        event.Skip()

    def _filter_tv_channels(self) -> None:
        cat = self.tv_cat_choice.GetStringSelection()
        query = self.tv_search_ctrl.GetValue().strip().lower()
        filtered: list[TvChannel] = []
        for ch in self.tv_channels:
            if cat and cat != "All" and ch.category != cat:
                continue
            if query and query not in ch.name.lower() and query not in ch.category.lower():
                continue
            filtered.append(ch)
        self.filtered_tv_channels = filtered
        self._refresh_tv_listbox()

    def _refresh_tv_listbox(self) -> None:
        sel = self.tv_listbox.GetSelection()
        self.tv_listbox.Set([ch.display_label() for ch in self.filtered_tv_channels])
        if 0 <= sel < len(self.filtered_tv_channels):
            self.tv_listbox.SetSelection(sel)
        elif self.filtered_tv_channels:
            self.tv_listbox.SetSelection(0)

    def _get_tv_audio_track_mode(self) -> str:
        idx = self.tv_audio_choice.GetSelection()
        return ("default", "track2", "track3", "mix_ad")[idx] if 0 <= idx < 4 else "default"

    def _on_tv_audio_changed(self, _event: wx.CommandEvent) -> None:
        self._save_state()
        if self.current_tv_channel is not None and self.engine.is_stream and self.engine.state == "playing":
            self.play_selected_tv()
        else:
            sel_label = self.tv_audio_choice.GetStringSelection()
            self.announcer.announce(f"TV audio mode: {sel_label}", interrupt=True)

    def play_selected_tv(self) -> None:
        sel = self.tv_listbox.GetSelection()
        if sel < 0 or sel >= len(self.filtered_tv_channels):
            msg = "Please select a Thai TV channel first."
            self.tv_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
            return
        channel = self.filtered_tv_channels[sel]
        self.current_tv_channel = channel
        self._tv_ad_prev_gray = None
        self._tv_ad_last_text = ""
        self._tv_ad_last_time = time.monotonic()
        track_mode = self._get_tv_audio_track_mode()
        self._is_loading_track = True
        try:
            self.engine.play_stream(channel.url, channel.name, bitrate_kbps=192, audio_track_mode=track_mode)
            if self.chk_tv_video.GetValue():
                if self.tv_video_frame is None:
                    self.tv_video_frame = TvVideoFrame(self)
                self.tv_video_frame.start_stream(channel.url, channel.name)
            elif self.tv_video_frame is not None:
                self.tv_video_frame.stop_stream()
                self.tv_video_frame.Hide()
            self.kbps_lbl.SetLabel("TV")
            self.khz_lbl.SetLabel("44 kHz")
            self.ch_lbl.SetLabel("LIVE")
            self._set_marquee(f"TV LIVE: {channel.name}")
            mode_label = self.tv_audio_choice.GetStringSelection()
            msg = f"Watching TV: {channel.name} ({mode_label})"
            self.tv_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
        finally:
            self._is_loading_track = False

    def _speak_ad(self, text: str, interrupt: bool = True) -> None:
        self.announcer.announce(text, interrupt=interrupt)
        if self.announcer.enabled and self.announcer.detect_active_reader() == "UIA":
            self.tts_speaker.speak(text, interrupt=interrupt)

    def set_gemini_api_key_dialog(self) -> None:
        dlg = wx.Dialog(self, title="Gemini API Key (AI Audio Description)", size=(460, 210))
        dlg.SetBackgroundColour(COL_PANEL)
        sizer = wx.BoxSizer(wx.VERTICAL)

        info_lbl = wx.StaticText(
            dlg,
            label=(
                "Enter your Gemini API Key for real-time Thai AI Audio Description\n"
                "(works for both Online TV and local Video files; leave blank to use OCR fallback)."
            ),
        )
        info_lbl.SetForegroundColour(COL_LABEL_TEXT)
        sizer.Add(info_lbl, 0, wx.ALL, 12)

        key_ctrl = wx.TextCtrl(
            dlg,
            value=self.gemini_api_key,
            style=wx.TE_PASSWORD,
            name="Gemini API Key",
        )
        sizer.Add(key_ctrl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        save_btn = wx.Button(dlg, wx.ID_OK, label="Save")
        clear_btn = wx.Button(dlg, label="Clear")
        cancel_btn = wx.Button(dlg, wx.ID_CANCEL, label="Cancel")

        def on_clear(_e: wx.CommandEvent) -> None:
            key_ctrl.SetValue("")

        clear_btn.Bind(wx.EVT_BUTTON, on_clear)
        btn_row.Add(save_btn, 0, wx.RIGHT, 8)
        btn_row.Add(clear_btn, 0, wx.RIGHT, 8)
        btn_row.Add(cancel_btn, 0)
        sizer.Add(btn_row, 0, wx.ALIGN_RIGHT | wx.ALL, 12)

        dlg.SetSizer(sizer)
        key_ctrl.SetFocus()
        if dlg.ShowModal() == wx.ID_OK:
            self.gemini_api_key = key_ctrl.GetValue().strip()
            if self.gemini_api_key:
                self.chk_tv_auto_ad.SetValue(True)
            self._save_state()
            if self.gemini_api_key:
                active_track = self.engine.current_info
                has_video = (
                    active_track is not None
                    and active_track.is_video
                    and not self.engine.is_stream
                    and self.engine.state in ("playing", "paused")
                )
                has_tv = (
                    self.current_tv_channel is not None
                    and self.engine.is_stream
                    and self.engine.state == "playing"
                )
                if has_video or has_tv:
                    msg = "Gemini API key saved. Auto AD enabled, describing current scene..."
                    self.tv_status_txt.SetValue(msg)
                    self._speak_ad(msg, interrupt=True)
                    self.describe_current_tv_scene(manual=True)
                else:
                    msg = "Gemini API key saved & Auto AD enabled. Play a video or TV channel, or press F9."
                    self.tv_status_txt.SetValue(msg)
                    self._speak_ad(msg, interrupt=True)
            else:
                msg = "Gemini API key cleared. Using OCR/Scene fallback."
                self.tv_status_txt.SetValue(msg)
                self._speak_ad(msg, interrupt=True)
        dlg.Destroy()

    def describe_current_tv_scene(self, manual: bool = True) -> None:
        if self._tv_ad_busy:
            return

        # 1. Check if a local video file is currently loaded/playing
        active_track = self.engine.current_info
        is_local_video = (
            active_track is not None
            and active_track.is_video
            and not self.engine.is_stream
            and self.engine.state in ("playing", "paused")
        )

        channel: Optional[TvChannel] = None
        if not is_local_video:
            channel = self.current_tv_channel
            if channel is None and 0 <= self.tv_listbox.GetSelection() < len(self.filtered_tv_channels):
                channel = self.filtered_tv_channels[self.tv_listbox.GetSelection()]
            if channel is None:
                if manual:
                    msg = "Please play a video file or select/play a TV channel first."
                    self.tv_status_txt.SetValue(msg)
                    self.announcer.announce(msg, interrupt=True)
                return

        rgb_bytes: Optional[bytes] = None
        width, height = 640, 360
        if not is_local_video and self.tv_video_frame is not None and self.tv_video_frame.IsShown():
            rgb_bytes, width, height = self.tv_video_frame.get_latest_frame()

        self._tv_ad_busy = True
        if manual:
            src_name = active_track.title if is_local_video and active_track else (channel.name if channel else "Video")
            self.tv_status_txt.SetValue(f"Analyzing scene for Audio Description ({src_name})...")

        prev_gray = self._tv_ad_prev_gray
        prev_desc = self._tv_ad_last_text
        api_key = get_gemini_api_key(self.gemini_api_key)
        video_path = active_track.path if is_local_video and active_track else None
        video_pos = self.engine.get_position() if is_local_video else 0.0
        context_label = (
            f"วิดีโอ: {active_track.title}"
            if is_local_video and active_track
            else (f"ทีวีช่อง: {channel.name}" if channel else "")
        )
        stream_url = channel.url if channel else ""

        def worker() -> None:
            try:
                frame_bytes = rgb_bytes
                if is_local_video and video_path is not None:
                    frame_bytes = capture_video_file_frame(video_path, video_pos, width=width, height=height)
                elif frame_bytes is None:
                    frame_bytes = capture_stream_snapshot(stream_url)

                if frame_bytes is None:
                    err_msg = (
                        "ไม่สามารถดึงภาพจากไฟล์วิดีโอได้"
                        if is_local_video
                        else "ยังไม่มีภาพจากสตรีมสำหรับบรรยายภาพ"
                    )
                    self.tv_ad_queue.put(("err", err_msg, manual))
                    return

                changed, new_gray = frames_differ(frame_bytes, width, height, prev_gray, threshold=14.0)
                if not manual and not changed:
                    self.tv_ad_queue.put(("skip", new_gray, manual))
                    return

                if api_key:
                    desc = describe_frame_with_gemini(
                        frame_bytes,
                        width=width,
                        height=height,
                        api_key=api_key,
                        previous_description=prev_desc,
                        context_label=context_label,
                    )
                    self.tv_ad_queue.put(("ok", (desc, new_gray, True), manual))
                else:
                    desc, new_gray = describe_video_frame(frame_bytes, width, height, prev_gray=prev_gray)
                    self.tv_ad_queue.put(("ok", (desc, new_gray, False), manual))
            except Exception as exc:
                self.tv_ad_queue.put(("err", str(exc), manual))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_tv_ad_queue(self) -> None:
        try:
            while True:
                kind, payload, manual = self.tv_ad_queue.get_nowait()
                self._tv_ad_busy = False
                if kind == "skip":
                    self._tv_ad_prev_gray = payload
                elif kind == "ok":
                    desc, new_gray, is_ai = payload  # type: ignore[misc]
                    self._tv_ad_prev_gray = new_gray
                    should_speak = (
                        manual
                        or is_ai
                        or (desc != self._tv_ad_last_text and "ข้อความบนจอ:" in desc)
                        or "เปลี่ยนฉาก" in desc
                    )
                    if should_speak and desc != self._tv_ad_last_text or manual:
                        self._tv_ad_last_text = desc
                        self.tv_status_txt.SetValue(f"AD: {desc}")
                        if not self.tv_visible or (self.engine.current_info is not None and self.engine.current_info.is_video):
                            self._set_marquee(f"AD: {desc}")
                        self._speak_ad(desc, interrupt=manual)
                else:
                    msg = f"AD error: {payload}"
                    self.tv_status_txt.SetValue(msg)
                    if not self.tv_visible or (self.engine.current_info is not None and self.engine.current_info.is_video):
                        self._set_marquee(msg)
                    err_low = msg.lower()
                    is_key_err = "invalid" in err_low or "unauthorized" in err_low
                    if manual or (is_key_err and msg != getattr(self, "_tv_ad_last_err", "")):
                        self._tv_ad_last_err = msg
                        self._speak_ad(msg, interrupt=True)
        except queue.Empty:
            pass

    def refresh_online_tv(self) -> None:
        self.tv_refresh_btn.Disable()
        msg = "Fetching online Thai TV channels..."
        self.tv_status_txt.SetValue(msg)
        self.announcer.announce(msg, interrupt=True)

        def worker() -> None:
            try:
                online = fetch_online_thai_tv()
                self.tv_queue.put(("ok", online))
            except Exception as exc:
                self.tv_queue.put(("err", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def load_thai_ad_catalog(self) -> None:
        self.tv_ad_catalog_btn.Disable()
        msg = "Fetching Thai Audio Description (AD) catalog..."
        self.tv_status_txt.SetValue(msg)
        self.announcer.announce(msg, interrupt=True)

        def worker() -> None:
            try:
                items = fetch_thai_ad_catalog(max_results=45)
                self.tv_queue.put(("ok_ad", items))
            except Exception as exc:
                self.tv_queue.put(("err", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_tv_queue(self) -> None:
        try:
            while True:
                kind, payload = self.tv_queue.get_nowait()
                self.tv_refresh_btn.Enable()
                self.tv_ad_catalog_btn.Enable()
                if kind in ("ok", "ok_ad"):
                    online: list[TvChannel] = payload  # type: ignore[assignment]
                    existing_urls = {c.url for c in self.tv_channels}
                    added = 0
                    for ch in online:
                        if ch.url not in existing_urls and ch.url not in self.deleted_tv_urls:
                            self.tv_channels.append(ch)
                            existing_urls.add(ch.url)
                            added += 1
                    if kind == "ok_ad":
                        ad_idx = self.tv_cat_choice.FindString("Audio Description (AD)")
                        if ad_idx != wx.NOT_FOUND:
                            self.tv_cat_choice.SetSelection(ad_idx)
                    self._filter_tv_channels()
                    label = "Thai AD items" if kind == "ok_ad" else "Thai TV channels"
                    msg = f"Loaded {len(self.filtered_tv_channels)} {label} (+{added} new)"
                    self.tv_status_txt.SetValue(msg)
                    self.announcer.announce(msg, interrupt=True)
                else:
                    msg = f"Online TV refresh failed: {payload}"
                    self.tv_status_txt.SetValue(msg)
                    self.announcer.announce(msg, interrupt=True)
        except queue.Empty:
            pass

    def add_custom_tv_dialog(self) -> None:
        dlg = wx.Dialog(self, title="Add Custom TV Channel", size=(480, 210))
        sizer = wx.BoxSizer(wx.VERTICAL)

        name_lbl = wx.StaticText(dlg, label="Channel Name:")
        name_txt = wx.TextCtrl(dlg, value="")
        url_lbl = wx.StaticText(
            dlg,
            label="Stream URL (http/https/m3u8/rtsp/rtmp/mms/YouTube):",
        )
        url_txt = wx.TextCtrl(dlg, value="https://")

        btn_row = dlg.CreateButtonSizer(wx.OK | wx.CANCEL)
        sizer.Add(name_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(name_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(url_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(url_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(btn_row, 0, wx.EXPAND | wx.ALL, 10)
        dlg.SetSizer(sizer)
        name_txt.SetFocus()

        if dlg.ShowModal() == wx.ID_OK:
            name = name_txt.GetValue().strip() or "Custom Thai TV"
            url = normalize_radio_url(url_txt.GetValue().strip())
            if is_valid_radio_url(url):
                self.deleted_tv_urls.discard(url)
                ch = TvChannel(name=name, url=url, category="Custom", is_custom=True)
                self.tv_channels.insert(0, ch)
                self._filter_tv_channels()
                self._save_state()
                msg = f"Added custom TV channel: {name}"
                self.tv_status_txt.SetValue(msg)
                self.announcer.announce(msg, interrupt=True)
            else:
                wx.MessageBox(
                    "Stream URL must start with http://, https://, rtsp://, rtmp://, rtp://, mms://, mmsh://, icyx://, or udp://",
                    "Invalid URL",
                    wx.OK | wx.ICON_WARNING,
                    self,
                )
        dlg.Destroy()

    def delete_selected_tv(self) -> None:
        sel = self.tv_listbox.GetSelection()
        if sel < 0 or sel >= len(self.filtered_tv_channels):
            msg = "Please select a TV channel to delete."
            self.tv_status_txt.SetValue(msg)
            self.announcer.announce(msg, interrupt=True)
            return

        channel = self.filtered_tv_channels[sel]
        confirm = wx.MessageBox(
            f"Delete TV channel '{channel.name}'?",
            "Delete TV Channel",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
            self,
        )
        if confirm != wx.YES:
            return

        self.tv_channels = [c for c in self.tv_channels if c is not channel and c.url != channel.url]
        if not channel.is_custom:
            self.deleted_tv_urls.add(channel.url)
        self._filter_tv_channels()
        self._save_state()
        msg = f"Deleted TV channel: {channel.name}"
        self.tv_status_txt.SetValue(msg)
        self.announcer.announce(msg, interrupt=True)

    # ==================== TIMER TICK & CLEANUP ====================

    def _on_tick(self, _event: wx.TimerEvent) -> None:
        self._poll_download_queue()
        self._poll_yt_search_queue()
        self._poll_radio_queue()
        self._poll_tv_queue()
        self._poll_tv_ad_queue()
        is_tv_playing = (
            self.current_tv_channel is not None
            and self.engine.is_stream
            and self.engine.state == "playing"
        )
        is_video_playing = (
            self.engine.current_info is not None
            and self.engine.current_info.is_video
            and not self.engine.is_stream
            and self.engine.state == "playing"
        )
        if (
            self.chk_tv_auto_ad.GetValue()
            and (is_tv_playing or is_video_playing)
            and not self._tv_ad_busy
            and (time.monotonic() - self._tv_ad_last_time) >= 6.0
        ):
            self._tv_ad_last_time = time.monotonic()
            self.describe_current_tv_scene(manual=False)
        self._poll_separation_queue()
        self._poll_pdf_queue()
        self._poll_stt_queue()

        stream_notice = self.engine.pop_stream_notice()
        if stream_notice:
            if self.current_tv_channel is not None:
                self.tv_status_txt.SetValue(stream_notice)
            else:
                self.radio_status_txt.SetValue(stream_notice)
            self.announcer.announce(stream_notice, interrupt=False)

        stream_err = self.engine.pop_stream_error()
        if stream_err:
            if self.current_tv_channel is not None:
                self.tv_status_txt.SetValue(stream_err)
            else:
                self.radio_status_txt.SetValue(stream_err)
            self._set_marquee("SOUNDPLAYER 2.0 - READY   ***   ")
            self.announcer.announce(stream_err, interrupt=True)

        if self.recorder.is_recording:
            self.rec_timer_lbl.SetLabel(format_time(self.recorder.elapsed_seconds))
            self.rec_level_gauge.SetValue(int(round(self.recorder.current_level * 100)))

        if not self._is_loading_track and self.engine.has_finished():
            if self.repeat_mode == "one" and 0 <= self.current_index < len(self.playlist):
                self.play_index(self.current_index)
            else:
                self.next_track()

        state = self.engine.state
        info = self.engine.current_info
        pos = self.engine.get_position()

        if state == "playing":
            self.state_glyph.SetLabel("▶")
            self.state_glyph.SetForegroundColour(COL_LCD_GREEN)
        elif state == "paused":
            self.state_glyph.SetLabel("❚❚")
            self.state_glyph.SetForegroundColour(COL_LCD_AMBER)
        else:
            self.state_glyph.SetLabel("■")
            self.state_glyph.SetForegroundColour(COL_LCD_RED)

        if info and info.duration > 0 and self.time_remaining_mode and state != "stopped":
            rem = max(0.0, info.duration - pos)
            self.time_label.SetLabel(f"-{format_time(rem)}")
        else:
            self.time_label.SetLabel(format_time(pos))

        if not self._seek_dragging:
            if info and info.duration > 0 and state != "stopped":
                val = int(round((pos / info.duration) * 1000))
                self.seek_slider.SetValue(max(0, min(1000, val)))
            else:
                self.seek_slider.SetValue(0)

        self._marquee_tick += 1
        if len(self._marquee_text) > 34 and self._marquee_tick % 4 == 0:
            self._marquee_offset = (self._marquee_offset + 1) % len(self._marquee_text)
            rotated = self._marquee_text[self._marquee_offset:] + self._marquee_text[:self._marquee_offset]
            self.marquee_lbl.SetLabel(rotated)

        bands, wave = self.engine.get_visual_frame()
        self.viz_panel.update_data(bands, wave)

    def _on_close(self, event: wx.CloseEvent) -> None:
        self._timer.Stop()
        self._save_state()
        self.downloader.cancel()
        self.separator.cancel()
        self.recorder.abort()
        self.pdf_worker.cancel()
        self.stt_worker.cancel()
        self.tts_speaker.close()
        self.engine.shutdown()
        if self.tv_video_frame is not None:
            self.tv_video_frame.stop_stream()
            self.tv_video_frame.Destroy()
            self.tv_video_frame = None
        event.Skip()


class SoundTubeApp(wx.App):
    """wxPython application wrapper."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        super().__init__(False)

    def OnInit(self) -> bool:
        self.frame = SoundTubeFrame(self.base_dir)
        self.frame.Show()
        self.SetTopWindow(self.frame)
        return True
