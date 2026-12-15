"""AI Speech-to-Text (Audio Transcription) powered by Whisper (faster-whisper)."""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from media_utils import get_ffmpeg_exe


WHISPER_MODELS: list[tuple[str, str]] = [
    ("tiny", "tiny (Fastest)"),
    ("base", "base (Balanced)"),
    ("small", "small (Recommended)"),
    ("medium", "medium (Accurate)"),
    ("large-v3", "large-v3 (Best)"),
]

WHISPER_LANGUAGES: list[tuple[str, str]] = [
    ("auto", "Auto Detect"),
    ("th", "Thai (th)"),
    ("en", "English (en)"),
    ("ja", "Japanese (ja)"),
    ("zh", "Chinese (zh)"),
    ("ko", "Korean (ko)"),
]


@dataclass
class TranscriptionRequest:
    audio_path: Path
    model_size: str = "small"
    language: str = "auto"
    task: str = "transcribe"  # "transcribe" or "translate"


@dataclass
class TranscriptionSegment:
    start: float
    end: float
    text: str


@dataclass
class TranscriptionEvent:
    kind: str  # "status", "progress", "segment", "finished", "error", "cancelled"
    message: str = ""
    percent: float = 0.0
    text: str = ""
    timestamped_text: str = ""
    srt_text: str = ""
    detected_language: str = ""


class TranscriptionCancelled(Exception):
    """Raised internally when the user cancels an active transcription."""


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as SRT timestamp HH:MM:SS,mmm."""
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_short_timestamp(seconds: float) -> str:
    """Format seconds as [MM:SS] or [HH:MM:SS]."""
    total_s = max(0, int(seconds))
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_transcript_outputs(segments: list[TranscriptionSegment]) -> tuple[str, str, str]:
    """Return (plain_text, timestamped_text, srt_text) from segments."""
    plain_lines: list[str] = []
    ts_lines: list[str] = []
    srt_blocks: list[str] = []

    for idx, seg in enumerate(segments, start=1):
        clean = seg.text.strip()
        if not clean:
            continue
        plain_lines.append(clean)
        ts_lines.append(
            f"[{format_short_timestamp(seg.start)} -> {format_short_timestamp(seg.end)}] {clean}"
        )
        srt_blocks.append(
            f"{idx}\n"
            f"{format_srt_timestamp(seg.start)} --> {format_srt_timestamp(seg.end)}\n"
            f"{clean}"
        )

    return "\n".join(plain_lines), "\n".join(ts_lines), "\n\n".join(srt_blocks)


def _detect_device_and_compute() -> tuple[str, str]:
    """Pick CUDA float16 if available, otherwise CPU int8."""
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


class AudioTranscriberWorker:
    """Background worker that transcribes audio files using Whisper."""

    def __init__(self, on_event: Callable[[TranscriptionEvent], None]) -> None:
        self._on_event = on_event
        self._cancel_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cached_model_key: Optional[tuple[str, str, str]] = None
        self._cached_model = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def cancel(self) -> None:
        self._cancel_event.set()

    def start(self, req: TranscriptionRequest) -> None:
        if self.is_running:
            return
        self._cancel_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            args=(req,),
            name="whisper-transcriber",
            daemon=True,
        )
        self._thread.start()

    def _check_cancel(self) -> None:
        if self._cancel_event.is_set():
            raise TranscriptionCancelled()

    def _load_faster_whisper(self, model_size: str):
        from faster_whisper import WhisperModel

        device, compute_type = _detect_device_and_compute()
        key = (model_size, device, compute_type)
        if self._cached_model is not None and self._cached_model_key == key:
            return self._cached_model, device

        self._on_event(
            TranscriptionEvent(
                kind="status",
                message=f"Loading Whisper '{model_size}' ({device}/{compute_type})...",
                percent=5.0,
            )
        )
        model = WhisperModel(model_size, device=device, compute_type=compute_type)
        self._cached_model = model
        self._cached_model_key = key
        return model, device

    def _run_faster_whisper(self, req: TranscriptionRequest) -> TranscriptionEvent:
        model, _device = self._load_faster_whisper(req.model_size)
        self._check_cancel()

        self._on_event(
            TranscriptionEvent(
                kind="status",
                message=f"Transcribing {req.audio_path.name}...",
                percent=10.0,
            )
        )

        lang_arg = None if req.language in ("", "auto") else req.language
        segments_iter, info = model.transcribe(
            str(req.audio_path),
            language=lang_arg,
            task=req.task,
            beam_size=5,
            vad_filter=True,
        )

        total_duration = float(getattr(info, "duration", 0.0) or 0.0)
        detected_lang = str(getattr(info, "language", "") or req.language or "auto")
        collected: list[TranscriptionSegment] = []

        for seg in segments_iter:
            self._check_cancel()
            collected.append(
                TranscriptionSegment(
                    start=float(seg.start),
                    end=float(seg.end),
                    text=str(seg.text),
                )
            )
            if total_duration > 0:
                pct = min(98.0, 10.0 + (float(seg.end) / total_duration) * 88.0)
            else:
                pct = min(95.0, 10.0 + len(collected) * 2.0)

            plain, ts_text, srt_text = build_transcript_outputs(collected)
            self._on_event(
                TranscriptionEvent(
                    kind="segment",
                    message=f"Transcribing ({detected_lang})... {int(pct)}%",
                    percent=pct,
                    text=plain,
                    timestamped_text=ts_text,
                    srt_text=srt_text,
                    detected_language=detected_lang,
                )
            )

        plain, ts_text, srt_text = build_transcript_outputs(collected)
        if not plain:
            msg = f"Finished ({detected_lang}) - no speech detected in {req.audio_path.name}."
        else:
            msg = (
                f"Done ({detected_lang}): {len(collected)} segments, "
                f"{len(plain)} chars from {req.audio_path.name}"
            )
        return TranscriptionEvent(
            kind="finished",
            message=msg,
            percent=100.0,
            text=plain,
            timestamped_text=ts_text,
            srt_text=srt_text,
            detected_language=detected_lang,
        )

    def _load_audio_16k_mono(self, audio_path: Path) -> np.ndarray:
        """Decode any audio/video file to 16kHz mono float32 PCM via bundled ffmpeg."""
        ffmpeg = get_ffmpeg_exe()
        cmd = [
            ffmpeg,
            "-nostdin",
            "-threads",
            "0",
            "-i",
            str(audio_path),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-",
        ]
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=creation_flags,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"ffmpeg failed to decode audio: {err or proc.returncode}")
        return np.frombuffer(proc.stdout, np.int16).flatten().astype(np.float32) / 32768.0

    def _run_openai_whisper(self, req: TranscriptionRequest) -> TranscriptionEvent:
        import whisper

        device, _ = _detect_device_and_compute()
        key = ("openai", req.model_size, device)
        if self._cached_model is not None and self._cached_model_key == key:
            model = self._cached_model
        else:
            self._on_event(
                TranscriptionEvent(
                    kind="status",
                    message=f"Loading Whisper '{req.model_size}' ({device})...",
                    percent=10.0,
                )
            )
            model = whisper.load_model(req.model_size, device=device)
            self._cached_model = model
            self._cached_model_key = key
        self._check_cancel()

        self._on_event(
            TranscriptionEvent(
                kind="status",
                message=f"Decoding {req.audio_path.name}...",
                percent=20.0,
            )
        )
        audio_np = self._load_audio_16k_mono(req.audio_path)
        self._check_cancel()

        self._on_event(
            TranscriptionEvent(
                kind="status",
                message=f"Transcribing {req.audio_path.name}...",
                percent=35.0,
            )
        )
        lang_arg = None if req.language in ("", "auto") else req.language
        result = model.transcribe(
            audio_np,
            language=lang_arg,
            task=req.task,
            fp16=(device == "cuda"),
        )
        self._check_cancel()

        detected_lang = str(result.get("language") or req.language or "auto")
        raw_segments = result.get("segments") or []
        collected = [
            TranscriptionSegment(
                start=float(s.get("start", 0.0)),
                end=float(s.get("end", 0.0)),
                text=str(s.get("text", "")),
            )
            for s in raw_segments
        ]
        plain, ts_text, srt_text = build_transcript_outputs(collected)
        if not plain and result.get("text"):
            plain = str(result["text"]).strip()
            ts_text = plain
        if not plain:
            msg = f"Finished ({detected_lang}) - no speech detected in {req.audio_path.name}."
        else:
            msg = (
                f"Done ({detected_lang}): {len(collected)} segments, "
                f"{len(plain)} chars from {req.audio_path.name}"
            )
        return TranscriptionEvent(
            kind="finished",
            message=msg,
            percent=100.0,
            text=plain,
            timestamped_text=ts_text,
            srt_text=srt_text,
            detected_language=detected_lang,
        )

    def _run(self, req: TranscriptionRequest) -> None:
        try:
            self._check_cancel()
            if not req.audio_path.exists():
                raise FileNotFoundError(f"Audio file not found: {req.audio_path}")

            try:
                import faster_whisper  # noqa: F401
                has_faster = True
            except ImportError:
                has_faster = False

            if has_faster:
                done_ev = self._run_faster_whisper(req)
            else:
                try:
                    import whisper  # noqa: F401
                    has_openai = True
                except ImportError:
                    has_openai = False
                if not has_openai:
                    raise RuntimeError(
                        "Whisper engine is not installed. Run: pip install faster-whisper"
                    )
                done_ev = self._run_openai_whisper(req)

            self._on_event(done_ev)
        except TranscriptionCancelled:
            self._on_event(
                TranscriptionEvent(
                    kind="cancelled",
                    message="Transcription cancelled.",
                    percent=0.0,
                )
            )
        except Exception as exc:
            self._on_event(
                TranscriptionEvent(
                    kind="error",
                    message=f"Transcription failed: {exc}",
                    percent=0.0,
                )
            )
