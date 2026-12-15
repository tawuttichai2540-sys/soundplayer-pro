"""AI Vocal & Instrumental Separator powered by Demucs (htdemucs) and bundled ffmpeg."""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from audio_engine import clean_display_title
from media_utils import get_ffmpeg_exe


@dataclass
class SeparationRequest:
    source_path: Path
    output_dir: Path
    output_format: str = "mp3"   # "mp3" (320 kbps) or "wav" (16-bit PCM)
    model_name: str = "htdemucs"


@dataclass
class SeparationEvent:
    kind: str                    # "status", "progress", "finished", "error", "cancelled"
    message: str = ""
    percent: float = 0.0
    source_path: Optional[Path] = None
    instrumental_path: Optional[Path] = None
    vocals_path: Optional[Path] = None


class SeparationCancelled(Exception):
    """Raised internally when the user cancels an active vocal separation."""


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def sanitize_track_stem(source_path: Path) -> str:
    """Return a filesystem-safe display stem for separated output files."""
    name = clean_display_title(source_path).strip()
    if not name:
        name = source_path.stem
    safe = "".join("_" if c in '<>:"/\\|?*' else c for c in name).strip(" .")
    return safe or "track"


def stem_output_paths(
    source_path: Path,
    output_dir: Path,
    output_format: str = "mp3",
) -> tuple[Path, Path]:
    """Return (instrumental_path, vocals_path) for a given source track."""
    ext = "wav" if output_format.lower() == "wav" else "mp3"
    base = sanitize_track_stem(source_path)
    return (
        output_dir / f"{base} [Instrumental].{ext}",
        output_dir / f"{base} [Vocals].{ext}",
    )


def find_existing_stems(source_path: Path, output_dir: Path) -> Optional[tuple[Path, Path]]:
    """Return existing (instrumental_path, vocals_path) if both files exist on disk."""
    if not output_dir.exists():
        return None
    for fmt in ("mp3", "wav"):
        inst, voc = stem_output_paths(source_path, output_dir, fmt)
        if inst.exists() and voc.exists() and inst.stat().st_size > 0 and voc.stat().st_size > 0:
            return inst, voc
    return None


class _ImmediateFuture:
    """Minimal Future-like object returned by _ProgressPool.submit."""

    def __init__(self, value) -> None:
        self._value = value

    def result(self):
        return self._value


class _ProgressPool:
    """Drop-in executor for demucs.apply_model supporting progress & cancellation."""

    def __init__(
        self,
        total_chunks: int,
        cancel_check: Callable[[], None],
        on_chunk_done: Callable[[int, int], None],
    ) -> None:
        self._total = max(1, total_chunks)
        self._done = 0
        self._cancel_check = cancel_check
        self._on_chunk_done = on_chunk_done

    def submit(self, fn, *args, **kwargs):
        self._cancel_check()
        res = fn(*args, **kwargs)
        self._cancel_check()
        self._done += 1
        self._on_chunk_done(self._done, self._total)
        return _ImmediateFuture(res)


def _decode_audio_f32(source_path: Path, sample_rate: int, channels: int) -> np.ndarray:
    """Decode any audio/video file via ffmpeg into float32 array of shape (channels, samples)."""
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-v", "error",
        "-i", str(source_path),
        "-vn",
        "-ac", str(channels),
        "-ar", str(sample_rate),
        "-f", "f32le",
        "pipe:1",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", errors="ignore").strip() if proc.stderr else ""
        raise RuntimeError(err or f"FFmpeg could not decode {source_path.name}")

    frame_bytes = 4 * channels
    usable = len(proc.stdout) - (len(proc.stdout) % frame_bytes)
    if usable <= 0:
        raise RuntimeError(f"Decoded audio is empty: {source_path.name}")

    pcm = np.frombuffer(proc.stdout[:usable], dtype=np.float32)
    return pcm.reshape(-1, channels).T.copy()


def _save_stem_audio(
    audio_ch_samples: np.ndarray,
    sample_rate: int,
    out_path: Path,
    output_format: str,
) -> None:
    """Rescale if clipping and encode stem to MP3 (320k) or WAV (16-bit PCM)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    peak = float(np.max(np.abs(audio_ch_samples))) if audio_ch_samples.size else 0.0
    if peak > 0.99:
        audio_ch_samples = audio_ch_samples * (0.99 / peak)

    # Convert to (samples, channels)
    interleaved = np.clip(audio_ch_samples.T, -1.0, 1.0).astype(np.float32, copy=False)
    channels = interleaved.shape[1]

    if output_format.lower() == "wav":
        import soundfile as sf

        tmp_path = out_path.with_suffix(".tmp.wav")
        try:
            sf.write(str(tmp_path), interleaved, sample_rate, subtype="PCM_16", format="WAV")
            tmp_path.replace(out_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return

    tmp_path = out_path.with_suffix(".tmp.mp3")
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-y",
        "-v", "error",
        "-f", "f32le",
        "-ar", str(sample_rate),
        "-ac", str(channels),
        "-i", "pipe:0",
        "-acodec", "libmp3lame",
        "-b:a", "320k",
        str(tmp_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=np.ascontiguousarray(interleaved).tobytes(),
            capture_output=True,
            creationflags=_creation_flags(),
        )
        if proc.returncode != 0 or not tmp_path.exists():
            err = proc.stderr.decode("utf-8", errors="ignore").strip() if proc.stderr else ""
            raise RuntimeError(err or f"FFmpeg failed encoding {out_path.name}")
        tmp_path.replace(out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


class VocalSeparator:
    """Runs Demucs AI vocal/instrumental separation in a background thread."""

    def __init__(self) -> None:
        self._cancel_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._model_lock = threading.Lock()
        self._cached_model_name: Optional[str] = None
        self._cached_model = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def cancel(self) -> None:
        self._cancel_event.set()

    def start(
        self,
        request: SeparationRequest,
        on_event: Callable[[SeparationEvent], None],
    ) -> bool:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return False
            self._cancel_event.clear()
            self._worker = threading.Thread(
                target=self._run,
                args=(request, on_event),
                daemon=True,
            )
            self._worker.start()
            return True

    def _check_cancel(self) -> None:
        if self._cancel_event.is_set():
            raise SeparationCancelled()

    def _get_model(self, model_name: str):
        with self._model_lock:
            if self._cached_model is not None and self._cached_model_name == model_name:
                return self._cached_model
            from demucs.pretrained import get_model

            model = get_model(model_name)
            model.eval()
            self._cached_model = model
            self._cached_model_name = model_name
            return model

    def _run(self, req: SeparationRequest, on_event: Callable[[SeparationEvent], None]) -> None:
        def emit(event: SeparationEvent) -> None:
            try:
                on_event(event)
            except Exception:
                pass

        try:
            if not req.source_path.exists():
                raise FileNotFoundError(f"Source file not found: {req.source_path.name}")

            self._check_cancel()
            emit(SeparationEvent(
                kind="status",
                message=f"Loading AI model ({req.model_name})...",
                percent=2.0,
                source_path=req.source_path,
            ))

            import torch as th
            from demucs.apply import apply_model

            model = self._get_model(req.model_name)
            self._check_cancel()

            emit(SeparationEvent(
                kind="status",
                message=f"Decoding audio: {req.source_path.name}...",
                percent=6.0,
                source_path=req.source_path,
            ))

            channels = int(getattr(model, "audio_channels", 2))
            sample_rate = int(getattr(model, "samplerate", 44100))
            wav_np = _decode_audio_f32(req.source_path, sample_rate=sample_rate, channels=channels)
            self._check_cancel()

            wav = th.from_numpy(wav_np)
            ref = wav.mean(0)
            ref_mean = ref.mean()
            ref_std = ref.std()
            if float(ref_std.item()) < 1e-8:
                ref_std = th.tensor(1.0, dtype=wav.dtype)
            wav_norm = (wav - ref_mean) / ref_std

            sub_models = list(model.models) if hasattr(model, "models") else [model]
            total_chunks = 0
            num_samples = wav.shape[-1]
            for sub in sub_models:
                seg = float(getattr(sub, "segment", 7.8) or 7.8)
                seg_len = max(1, int(sub.samplerate * seg))
                stride = max(1, int((1.0 - 0.25) * seg_len))
                total_chunks += max(1, len(range(0, num_samples, stride)))

            def on_chunk_done(done: int, total: int) -> None:
                pct = 10.0 + (done / max(1, total)) * 82.0
                emit(SeparationEvent(
                    kind="progress",
                    message=f"Separating vocals with AI ({done}/{total} segments) - {pct:4.1f}%",
                    percent=min(92.0, pct),
                    source_path=req.source_path,
                ))

            pool = _ProgressPool(
                total_chunks=total_chunks,
                cancel_check=self._check_cancel,
                on_chunk_done=on_chunk_done,
            )

            device = "cuda" if th.cuda.is_available() else "cpu"
            emit(SeparationEvent(
                kind="progress",
                message=f"Separating vocals with AI on {device.upper()}...",
                percent=10.0,
                source_path=req.source_path,
            ))

            with th.no_grad():
                sources = apply_model(
                    model,
                    wav_norm[None],
                    device=device,
                    shifts=0,
                    split=True,
                    overlap=0.25,
                    progress=False,
                    pool=pool,
                )[0]

            self._check_cancel()
            sources = sources * ref_std + ref_mean

            source_names = list(model.sources)
            if "vocals" not in source_names:
                raise RuntimeError(f"Model {req.model_name} has no 'vocals' stem")
            vocals_idx = source_names.index("vocals")
            vocals_tensor = sources[vocals_idx]
            inst_tensor = sum(
                sources[i] for i in range(len(source_names)) if i != vocals_idx
            )

            inst_path, voc_path = stem_output_paths(
                req.source_path,
                req.output_dir,
                output_format=req.output_format,
            )

            emit(SeparationEvent(
                kind="status",
                message="Saving Instrumental (Karaoke) track...",
                percent=94.0,
                source_path=req.source_path,
            ))
            _save_stem_audio(
                inst_tensor.cpu().numpy(),
                sample_rate=sample_rate,
                out_path=inst_path,
                output_format=req.output_format,
            )
            self._check_cancel()

            emit(SeparationEvent(
                kind="status",
                message="Saving Vocals track...",
                percent=97.0,
                source_path=req.source_path,
            ))
            _save_stem_audio(
                vocals_tensor.cpu().numpy(),
                sample_rate=sample_rate,
                out_path=voc_path,
                output_format=req.output_format,
            )

            emit(SeparationEvent(
                kind="finished",
                message=f"AI separation ready: {sanitize_track_stem(req.source_path)}",
                percent=100.0,
                source_path=req.source_path,
                instrumental_path=inst_path,
                vocals_path=voc_path,
            ))
        except SeparationCancelled:
            emit(SeparationEvent(
                kind="cancelled",
                message="Vocal separation cancelled",
                percent=0.0,
                source_path=req.source_path,
            ))
        except Exception as exc:
            msg = str(exc).strip() or exc.__class__.__name__
            if len(msg) > 160:
                msg = msg[:157] + "..."
            emit(SeparationEvent(
                kind="error",
                message=f"Separation error: {msg}",
                percent=0.0,
                source_path=req.source_path,
            ))
