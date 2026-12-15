"""Accessible QR Code Donation Dialog for SoundPlayer."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Optional

import wx
from PIL import Image

from accessibility import ScreenReaderAnnouncer

COL_BG_DARK = wx.Colour(25, 26, 34)
COL_FRAME = wx.Colour(40, 42, 54)
COL_GOLD = wx.Colour(212, 168, 67)
COL_LCD_BG = wx.Colour(0, 0, 0)
COL_LCD_GREEN = wx.Colour(0, 255, 65)
COL_LCD_RED = wx.Colour(255, 59, 48)
COL_BTN_BG = wx.Colour(62, 66, 84)
COL_BTN_TEXT = wx.Colour(236, 238, 244)
COL_LABEL_TEXT = wx.Colour(205, 210, 226)

SUPPORTED_QR_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
QR_BOX_SIZE = 280


def find_saved_qr_image(base_dir: Path) -> Optional[Path]:
    """Return an existing donate_qr.<ext> in base_dir, bundled _MEIPASS, or module dir."""
    search_dirs = [base_dir]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        search_dirs.append(Path(meipass))
    search_dirs.append(Path(__file__).resolve().parent)

    for folder in search_dirs:
        for ext in SUPPORTED_QR_EXTS:
            candidate = folder / f"donate_qr{ext}"
            if candidate.exists() and candidate.is_file():
                return candidate
    return None


class DonateDialog(wx.Dialog):
    """Modal dialog displaying a user-supplied QR code image for donations."""

    def __init__(
        self,
        parent: wx.Window,
        base_dir: Path,
        announcer: Optional[ScreenReaderAnnouncer] = None,
    ) -> None:
        super().__init__(
            parent,
            title="Donate / Support SoundPlayer (QR)",
            size=(420, 540),
            style=wx.DEFAULT_DIALOG_STYLE,
        )
        self.base_dir = base_dir
        self.announcer = announcer
        self.config_file = base_dir / "donate_config.json"
        self.qr_path: Optional[Path] = None
        self.note_text: str = "Scan this QR code to support SoundPlayer development. Thank you!"

        self.SetBackgroundColour(COL_BG_DARK)
        self._load_config()
        self._build_ui()
        self._refresh_qr_preview()
        self.CentreOnParent()

    def _style_btn(
        self,
        btn: wx.Button,
        fg: wx.Colour = COL_BTN_TEXT,
        bg: wx.Colour = COL_BTN_BG,
    ) -> wx.Button:
        btn.SetBackgroundColour(bg)
        btn.SetForegroundColour(fg)
        btn.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        return btn

    def _build_ui(self) -> None:
        root = wx.Panel(self)
        root.SetBackgroundColour(COL_FRAME)
        sizer = wx.BoxSizer(wx.VERTICAL)

        header = wx.StaticText(root, label="SUPPORT SOUNDPLAYER (QR DONATION)", style=wx.ALIGN_CENTER)
        header.SetForegroundColour(COL_GOLD)
        header.SetFont(wx.Font(10, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        sizer.Add(header, 0, wx.EXPAND | wx.TOP | wx.LEFT | wx.RIGHT, 12)

        # QR Preview Container
        self.qr_container = wx.Panel(root, size=(QR_BOX_SIZE + 16, QR_BOX_SIZE + 16), style=wx.BORDER_SIMPLE)
        self.qr_container.SetBackgroundColour(COL_LCD_BG)
        qr_box = wx.BoxSizer(wx.VERTICAL)

        self.qr_bitmap = wx.StaticBitmap(
            self.qr_container,
            bitmap=wx.Bitmap(QR_BOX_SIZE, QR_BOX_SIZE),
            size=(QR_BOX_SIZE, QR_BOX_SIZE),
            name="Donation QR Code Image",
        )
        self.qr_placeholder = wx.StaticText(
            self.qr_container,
            label="No QR image selected.\n\nClick 'Select QR Image...' below\nor place 'donate_qr.png'\nnext to SoundPlayer.exe",
            style=wx.ALIGN_CENTER,
        )
        self.qr_placeholder.SetForegroundColour(COL_LCD_GREEN)
        self.qr_placeholder.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))

        qr_box.AddStretchSpacer(1)
        qr_box.Add(self.qr_bitmap, 0, wx.ALIGN_CENTER)
        qr_box.Add(self.qr_placeholder, 0, wx.ALIGN_CENTER | wx.ALL, 12)
        qr_box.AddStretchSpacer(1)
        self.qr_container.SetSizer(qr_box)

        sizer.Add(self.qr_container, 0, wx.ALIGN_CENTER | wx.TOP, 12)

        # Donation Note
        note_lbl = wx.StaticText(root, label="Donation Note / Account Info:")
        note_lbl.SetForegroundColour(COL_LABEL_TEXT)
        note_lbl.SetFont(wx.Font(8, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Tahoma"))
        sizer.Add(note_lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)

        self.note_ctrl = wx.TextCtrl(
            root,
            value=self.note_text,
            style=wx.TE_MULTILINE,
            size=(-1, 56),
            name="Donation Note",
        )
        self.note_ctrl.SetBackgroundColour(COL_LCD_BG)
        self.note_ctrl.SetForegroundColour(COL_LCD_GREEN)
        self.note_ctrl.SetFont(wx.Font(9, wx.FONTFAMILY_SWISS, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Tahoma"))
        sizer.Add(self.note_ctrl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        # Action Buttons
        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self.select_btn = self._style_btn(
            wx.Button(root, label="Select QR Image...", size=(126, 28)),
            fg=COL_LCD_GREEN,
        )
        self.save_note_btn = self._style_btn(
            wx.Button(root, label="Save Note", size=(86, 28)),
            fg=COL_GOLD,
        )
        self.clear_btn = self._style_btn(
            wx.Button(root, label="Clear QR", size=(76, 28)),
            fg=COL_LCD_RED,
        )
        self.close_btn = self._style_btn(
            wx.Button(root, id=wx.ID_CLOSE, label="Close", size=(70, 28)),
        )

        self.select_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_select_qr())
        self.save_note_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_save_note())
        self.clear_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_clear_qr())
        self.close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE))

        btn_row.Add(self.select_btn, 0, wx.RIGHT, 4)
        btn_row.Add(self.save_note_btn, 0, wx.RIGHT, 4)
        btn_row.Add(self.clear_btn, 0, wx.RIGHT, 4)
        btn_row.AddStretchSpacer(1)
        btn_row.Add(self.close_btn, 0)

        sizer.Add(btn_row, 0, wx.EXPAND | wx.ALL, 12)

        root.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(root, 1, wx.EXPAND | wx.ALL, 6)
        self.SetSizer(outer)
        self.SetEscapeId(wx.ID_CLOSE)

    def _load_config(self) -> None:
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text(encoding="utf-8"))
                saved_note = str(data.get("note", "")).strip()
                if saved_note:
                    self.note_text = saved_note
                raw_qr = data.get("qr_path")
                if raw_qr and Path(raw_qr).exists():
                    self.qr_path = Path(raw_qr)
            except Exception:
                pass
        if self.qr_path is None:
            self.qr_path = find_saved_qr_image(self.base_dir)

    def _save_config(self) -> None:
        data = {
            "note": self.note_ctrl.GetValue().strip(),
            "qr_path": str(self.qr_path) if self.qr_path else "",
        }
        try:
            self.config_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _refresh_qr_preview(self) -> None:
        if self.qr_path and self.qr_path.exists():
            try:
                with Image.open(self.qr_path) as img:
                    rgb = img.convert("RGB")
                    rgb.thumbnail((QR_BOX_SIZE, QR_BOX_SIZE), Image.Resampling.LANCZOS)
                    canvas = Image.new("RGB", (QR_BOX_SIZE, QR_BOX_SIZE), (255, 255, 255))
                    ox = (QR_BOX_SIZE - rgb.width) // 2
                    oy = (QR_BOX_SIZE - rgb.height) // 2
                    canvas.paste(rgb, (ox, oy))
                    wx_img = wx.Image(QR_BOX_SIZE, QR_BOX_SIZE, canvas.tobytes())
                    self.qr_bitmap.SetBitmap(wx.Bitmap(wx_img))
                self.qr_placeholder.Hide()
                self.qr_bitmap.Show()
                self.clear_btn.Enable()
                self.qr_container.Layout()
                return
            except Exception:
                pass

        self.qr_bitmap.Hide()
        self.qr_placeholder.Show()
        self.clear_btn.Disable()
        self.qr_container.Layout()

    def _on_select_qr(self) -> None:
        wildcard = "Image files (*.png;*.jpg;*.jpeg;*.webp;*.bmp)|*.png;*.jpg;*.jpeg;*.webp;*.bmp"
        with wx.FileDialog(
            self,
            "Select QR Code Image",
            wildcard=wildcard,
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            src = Path(dlg.GetPath())

        ext = src.suffix.lower()
        if ext not in SUPPORTED_QR_EXTS:
            ext = ".png"
        # Remove any old donate_qr.* before copying the new one
        for old_ext in SUPPORTED_QR_EXTS:
            old_file = self.base_dir / f"donate_qr{old_ext}"
            if old_file.exists():
                try:
                    old_file.unlink()
                except Exception:
                    pass

        dest = self.base_dir / f"donate_qr{ext}"
        try:
            shutil.copy2(src, dest)
            self.qr_path = dest
        except Exception:
            self.qr_path = src

        self._save_config()
        self._refresh_qr_preview()
        if self.announcer:
            self.announcer.announce(f"QR image loaded from {src.name}", interrupt=True)

    def _on_save_note(self) -> None:
        self._save_config()
        if self.announcer:
            self.announcer.announce("Donation note saved", interrupt=True)

    def _on_clear_qr(self) -> None:
        for old_ext in SUPPORTED_QR_EXTS:
            old_file = self.base_dir / f"donate_qr{old_ext}"
            if old_file.exists():
                try:
                    old_file.unlink()
                except Exception:
                    pass
        self.qr_path = None
        self._save_config()
        self._refresh_qr_preview()
        if self.announcer:
            self.announcer.announce("QR image cleared", interrupt=True)
