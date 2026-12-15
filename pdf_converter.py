"""PDF to Word (.docx) converter with automatic scanned-PDF detection and Windows OCR."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import pymupdf
from docx import Document
from docx.shared import Pt
from pdf2docx import Converter


@dataclass
class ConversionRequest:
    pdf_path: Path
    output_path: Path
    mode: str = "auto"        # "auto", "standard", "ocr"
    ocr_lang: str = "auto"    # "auto" or BCP-47 tag (e.g. "en-US", "th")
    dpi: int = 220


@dataclass
class ConversionEvent:
    kind: str                 # "status", "progress", "finished", "error", "cancelled"
    message: str = ""
    percent: float = 0.0
    output_path: Optional[Path] = None


class ConversionCancelled(Exception):
    """Raised when the user cancels an active PDF conversion."""


def list_ocr_languages() -> list[tuple[str, str]]:
    """Return available Windows OCR languages as (tag, display_name) pairs."""
    langs: list[tuple[str, str]] = [("auto", "Auto (Windows Default)")]
    try:
        from winrt.windows.media.ocr import OcrEngine

        for lang in OcrEngine.available_recognizer_languages:
            langs.append((str(lang.language_tag), str(lang.display_name)))
    except Exception:
        pass
    return langs


def _is_scanned_pdf(pdf_path: Path) -> tuple[bool, int]:
    """Return (is_scanned, page_count) by inspecting embedded text across pages."""
    doc = pymupdf.open(str(pdf_path))
    try:
        page_count = len(doc)
        if page_count == 0:
            return False, 0
        sample_pages = min(page_count, 5)
        text_chars = 0
        for i in range(sample_pages):
            text_chars += len(doc[i].get_text("text").strip())
        # If average extractable text is under 25 chars/page, treat as image/scanned PDF
        return (text_chars / sample_pages) < 25, page_count
    finally:
        doc.close()


async def _ocr_pixmap_bgra(
    bgra_bytes: bytes,
    width: int,
    height: int,
    ocr_lang: str,
) -> str:
    """Run Windows Media OCR on a BGRA8 image buffer."""
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import (
        BitmapAlphaMode,
        BitmapPixelFormat,
        SoftwareBitmap,
    )
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    if ocr_lang and ocr_lang != "auto":
        engine = OcrEngine.try_create_from_language(Language(ocr_lang))
    else:
        engine = OcrEngine.try_create_from_user_profile_languages()

    if engine is None:
        avail = list(OcrEngine.available_recognizer_languages)
        if not avail:
            raise RuntimeError(
                "No Windows OCR language pack is installed. "
                "Install a language pack in Windows Settings > Time & Language."
            )
        engine = OcrEngine.try_create_from_language(avail[0])

    writer = DataWriter()
    writer.write_bytes(bgra_bytes)
    ibuf = writer.detach_buffer()
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        ibuf,
        BitmapPixelFormat.BGRA8,
        width,
        height,
        BitmapAlphaMode.PREMULTIPLIED,
    )
    result = await engine.recognize_async(bitmap)
    lines = [line.text for line in result.lines if line.text.strip()]
    return "\n".join(lines)


class PdfToWordWorker:
    """Background worker that converts PDF files to .docx (standard or OCR)."""

    def __init__(self, on_event: Callable[[ConversionEvent], None]) -> None:
        self._on_event = on_event
        self._cancel_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, req: ConversionRequest) -> None:
        if self.is_running:
            raise RuntimeError("A PDF conversion is already in progress.")
        self._cancel_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            args=(req,),
            daemon=True,
            name="PdfToWordWorker",
        )
        self._thread.start()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _check_cancel(self) -> None:
        if self._cancel_event.is_set():
            raise ConversionCancelled()

    def _emit(self, event: ConversionEvent) -> None:
        self._on_event(event)

    def _run(self, req: ConversionRequest) -> None:
        try:
            if not req.pdf_path.exists():
                raise FileNotFoundError(f"PDF not found: {req.pdf_path}")

            req.output_path.parent.mkdir(parents=True, exist_ok=True)

            mode = req.mode.lower()
            is_scanned, page_count = _is_scanned_pdf(req.pdf_path)
            if page_count == 0:
                raise RuntimeError("The selected PDF has 0 pages.")

            use_ocr = mode == "ocr" or (mode == "auto" and is_scanned)

            if use_ocr:
                self._emit(
                    ConversionEvent(
                        kind="status",
                        message=f"Scanned PDF detected ({page_count} pages). Running Windows OCR...",
                        percent=2.0,
                    )
                )
                self._convert_with_ocr(req, page_count)
            else:
                self._emit(
                    ConversionEvent(
                        kind="status",
                        message=f"Converting {page_count} pages with pdf2docx...",
                        percent=5.0,
                    )
                )
                self._convert_standard(req, page_count)

            self._check_cancel()
            self._emit(
                ConversionEvent(
                    kind="finished",
                    message=f"Saved Word document: {req.output_path.name}",
                    percent=100.0,
                    output_path=req.output_path,
                )
            )
        except ConversionCancelled:
            self._emit(
                ConversionEvent(
                    kind="cancelled",
                    message="PDF to Word conversion cancelled.",
                    percent=0.0,
                )
            )
        except Exception as exc:
            self._emit(
                ConversionEvent(
                    kind="error",
                    message=f"Conversion failed: {exc}",
                    percent=0.0,
                )
            )

    def _convert_standard(self, req: ConversionRequest, page_count: int) -> None:
        cv = Converter(str(req.pdf_path))
        try:
            for page_idx in range(page_count):
                self._check_cancel()
                pct = ((page_idx + 1) / page_count) * 90.0
                self._emit(
                    ConversionEvent(
                        kind="progress",
                        message=f"Converting page {page_idx + 1}/{page_count}...",
                        percent=pct,
                    )
                )
            # pdf2docx converts whole document cleanly in one call
            cv.convert(str(req.output_path), start=0, end=None)
        finally:
            cv.close()

    def _convert_with_ocr(self, req: ConversionRequest, page_count: int) -> None:
        pdf_doc = pymupdf.open(str(req.pdf_path))
        word_doc = Document()
        style = word_doc.styles["Normal"]
        style.font.size = Pt(11)

        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            for idx in range(page_count):
                self._check_cancel()
                pct = ((idx + 1) / page_count) * 95.0
                self._emit(
                    ConversionEvent(
                        kind="progress",
                        message=f"OCR page {idx + 1}/{page_count}...",
                        percent=pct,
                    )
                )
                page = pdf_doc[idx]
                pix = page.get_pixmap(dpi=req.dpi, alpha=True)
                # PyMuPDF pixmap with alpha=True is RGBA; convert to BGRA for WinRT SoftwareBitmap
                samples = bytearray(pix.samples)
                # Swap R and B channels in-place: RGBA -> BGRA
                samples[0::4], samples[2::4] = samples[2::4], samples[0::4]

                text = loop.run_until_complete(
                    _ocr_pixmap_bgra(bytes(samples), pix.width, pix.height, req.ocr_lang)
                )

                if idx > 0:
                    word_doc.add_page_break()
                if text.strip():
                    for para in text.splitlines():
                        word_doc.add_paragraph(para)
                else:
                    word_doc.add_paragraph("[No text detected on this page]")

            self._check_cancel()
            word_doc.save(str(req.output_path))
        finally:
            loop.close()
            pdf_doc.close()
