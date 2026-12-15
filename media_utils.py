"""Shared FFmpeg utilities for audio extraction, transcoding, and playback."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import imageio_ffmpeg


def get_ffmpeg_exe() -> str:
    """Return the path to the bundled FFmpeg executable."""
    return imageio_ffmpeg.get_ffmpeg_exe()


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def extract_audio_cache(source_path: Path, cache_dir: Path) -> Path:
    """Extract/transcode a video or unsupported audio file to a cached MP3 for playback."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    stat = source_path.stat()
    key = f"{source_path.stem}_{stat.st_size}_{int(stat.st_mtime)}.mp3"
    safe_key = "".join(c if c not in '<>:"/\\|?*' else "_" for c in key)
    out_path = cache_dir / safe_key
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    tmp_path = out_path.with_suffix(".tmp.mp3")
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-y",
        "-v", "error",
        "-i", str(source_path),
        "-vn",
        "-acodec", "libmp3lame",
        "-b:a", "192k",
        str(tmp_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0 or not tmp_path.exists():
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise RuntimeError(proc.stderr.strip() or f"Failed to extract audio from {source_path.name}")

    tmp_path.replace(out_path)
    return out_path
