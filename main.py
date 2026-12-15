"""Entry point for SoundPlayer - Accessible Player, Recorder, PDF-to-Word & AI Vocal Separator."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import wx

from media_utils import get_ffmpeg_exe
from winamp_ui import SoundTubeApp


def _is_dir_writable(path: Path) -> bool:
    try:
        probe = path / ".write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def get_app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        prog_files = [
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
            os.environ.get("ProgramW6432", ""),
        ]
        in_program_files = any(
            pf and exe_dir.is_relative_to(Path(pf).resolve())
            for pf in prog_files
            if Path(pf).exists()
        )
        if in_program_files or not _is_dir_writable(exe_dir):
            local_app_data = os.environ.get("LOCALAPPDATA") or str(
                Path.home() / "AppData" / "Local"
            )
            data_dir = Path(local_app_data) / "SoundPlayer"
            data_dir.mkdir(parents=True, exist_ok=True)
            return data_dir
        return exe_dir
    return Path(__file__).resolve().parent


def main() -> None:
    base_dir = get_app_base_dir()
    smoke_mode = "--smoke-test" in sys.argv
    try:
        app = SoundTubeApp(base_dir=base_dir)
        if smoke_mode:
            wx.Yield()
            ffmpeg_path = Path(get_ffmpeg_exe())
            assert ffmpeg_path.exists(), f"Missing bundled ffmpeg: {ffmpeg_path}"
            assert app.frame.announcer._uia_ready, "UIA not initialized"
            app.frame.Close()
            wx.Yield()
            (base_dir / "smoke_test_ok.txt").write_text(
                f"OK\nffmpeg={ffmpeg_path}\n", encoding="utf-8"
            )
            return
        app.MainLoop()
    except Exception:
        (base_dir / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
