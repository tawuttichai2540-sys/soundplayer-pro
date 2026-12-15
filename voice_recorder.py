"""Microphone Voice Recorder with WAV and MP3 output via sounddevice, soundfile, and ffmpeg."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import sounddevice as sd
import soundfile as sf

from media_utils import get_ffmpeg_exe


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass
class InputDeviceInfo:
    index: int
    name: str
    default_samplerate: int
    max_channels: int


def list_input_devices() -> list[InputDeviceInfo]:
    """Return available audio input devices, with the system default first."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device

    seen_names: set[str] = set()
    result: list[InputDeviceInfo] = []

    def _add(idx: int, dev: dict) -> None:
        if int(dev.get("max_input_channels", 0)) <= 0:
            return
        api_idx = int(dev.get("hostapi", 0))
        api_name = hostapis[api_idx]["name"] if 0 <= api_idx < len(hostapis) else ""
        base_name = str(dev.get("name", f"Input {idx}")).strip()
        # Deduplicate identical device names across legacy host APIs, preferring MME/WASAPI
        key = base_name.lower()
        if key in seen_names:
            return
        seen_names.add(key)
        label = f"{base_name} ({api_name})" if api_name else base_name
        result.append(
            InputDeviceInfo(
                index=idx,
                name=label,
                default_samplerate=int(dev.get("default_samplerate", 44100) or 44100),
                max_channels=int(dev.get("max_input_channels", 1)),
            )
        )

    if isinstance(default_in, int) and 0 <= default_in < len(devices):
        _add(default_in, devices[default_in])

    for idx, dev in enumerate(devices):
        _add(idx, dev)

    return result


class VoiceRecorder:
    """Streams microphone input to disk as WAV, optionally encoding to MP3 on stop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stream: Optional[sd.InputStream] = None
        self._sf_file: Optional[sf.SoundFile] = None
        self._temp_wav_path: Optional[Path] = None
        self._final_path: Optional[Path] = None
        self._output_format: str = "wav"
        self._recording: bool = False
        self._paused: bool = False
        self._frames_written: int = 0
        self._samplerate: int = 44100
        self._level: float = 0.0
        self._on_tick: Optional[Callable[[float, float], None]] = None

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def elapsed_seconds(self) -> float:
        if self._samplerate <= 0:
            return 0.0
        return self._frames_written / float(self._samplerate)

    @property
    def current_level(self) -> float:
        return self._level

    def start(
        self,
        output_dir: Path,
        device_index: Optional[int] = None,
        output_format: str = "wav",
        channels: int = 1,
        on_tick: Optional[Callable[[float, float], None]] = None,
    ) -> Path:
        """Start recording from the selected microphone."""
        with self._lock:
            if self._recording:
                raise RuntimeError("Recording is already in progress.")

            output_dir.mkdir(parents=True, exist_ok=True)
            fmt = "mp3" if output_format.lower() == "mp3" else "wav"
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            final_path = output_dir / f"Recording_{stamp}.{fmt}"
            temp_wav = final_path if fmt == "wav" else output_dir / f".tmp_rec_{stamp}.wav"

            samplerate = 44100
            if device_index is not None:
                dev_info = sd.query_devices(device_index)
                sr = int(dev_info.get("default_samplerate", 44100) or 44100)
                if sr >= 16000:
                    samplerate = sr
                max_ch = int(dev_info.get("max_input_channels", 1))
                channels = max(1, min(channels, max_ch))

            self._samplerate = samplerate
            self._output_format = fmt
            self._final_path = final_path
            self._temp_wav_path = temp_wav
            self._frames_written = 0
            self._paused = False
            self._level = 0.0
            self._on_tick = on_tick

            self._sf_file = sf.SoundFile(
                str(temp_wav),
                mode="w",
                samplerate=samplerate,
                channels=channels,
                subtype="PCM_16",
            )

            def _audio_callback(indata: np.ndarray, frames: int, _time_info, _status) -> None:
                if not self._recording or self._paused:
                    self._level = 0.0
                    return
                if self._sf_file is not None:
                    self._sf_file.write(indata)
                    self._frames_written += frames
                rms = float(np.sqrt(np.mean(np.square(indata)))) if indata.size else 0.0
                self._level = min(1.0, rms * 4.5)
                if self._on_tick is not None:
                    try:
                        self._on_tick(self.elapsed_seconds, self._level)
                    except Exception:
                        pass

            self._stream = sd.InputStream(
                samplerate=samplerate,
                device=device_index,
                channels=channels,
                dtype="float32",
                callback=_audio_callback,
            )
            self._recording = True
            self._stream.start()
            return final_path

    def toggle_pause(self) -> bool:
        """Toggle pause state and return the new paused boolean."""
        with self._lock:
            if not self._recording:
                return False
            self._paused = not self._paused
            if self._paused:
                self._level = 0.0
            return self._paused

    def stop(self) -> Optional[Path]:
        """Stop recording, flush WAV, and encode to MP3 if requested."""
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            self._paused = False
            self._level = 0.0

            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                finally:
                    self._stream = None

            if self._sf_file is not None:
                try:
                    self._sf_file.flush()
                    self._sf_file.close()
                finally:
                    self._sf_file = None

            temp_wav = self._temp_wav_path
            final_path = self._final_path
            fmt = self._output_format
            self._temp_wav_path = None
            self._final_path = None

        if temp_wav is None or final_path is None or not temp_wav.exists():
            return None

        if fmt == "mp3":
            ffmpeg_exe = get_ffmpeg_exe()
            cmd = [
                ffmpeg_exe,
                "-y",
                "-i",
                str(temp_wav),
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(final_path),
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                creationflags=_creation_flags(),
            )
            try:
                temp_wav.unlink(missing_ok=True)
            except Exception:
                pass
            if proc.returncode != 0:
                raise RuntimeError(f"FFmpeg MP3 encoding failed: {proc.stderr.strip()}")

        return final_path

    def abort(self) -> None:
        """Stop and discard any active recording."""
        try:
            path = self.stop()
            if path and path.exists():
                path.unlink(missing_ok=True)
        except Exception:
            pass
