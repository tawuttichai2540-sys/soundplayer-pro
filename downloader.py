"""YouTube video & audio downloader backed by yt-dlp and bundled ffmpeg."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import yt_dlp

from media_utils import get_ffmpeg_exe


@dataclass
class DownloadRequest:
    url: str
    mode: str = "mp3"          # "mp3", "mp4", "both"
    quality: str = "192"       # audio: "320","192","128","best"; video: "best","1080","720","480"
    allow_playlist: bool = False
    output_dir: Path = Path("downloads")


@dataclass
class DownloadEvent:
    kind: str                  # "status", "progress", "item_done", "finished", "error", "cancelled"
    message: str = ""
    percent: float = 0.0
    title: str = ""
    filepath: Optional[Path] = None
    extra_video_path: Optional[Path] = None


class DownloadCancelled(Exception):
    """Raised internally when the user cancels an active download."""


class YouTubeDownloader:
    """Runs yt-dlp downloads in a background thread with progress callbacks."""

    def __init__(self) -> None:
        self._cancel_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def cancel(self) -> None:
        self._cancel_event.set()

    def start(
        self,
        request: DownloadRequest,
        on_event: Callable[[DownloadEvent], None],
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
            raise DownloadCancelled()

    def _run(self, req: DownloadRequest, on_event: Callable[[DownloadEvent], None]) -> None:
        ffmpeg_exe = get_ffmpeg_exe()
        audio_dir = req.output_dir / "audio"
        video_dir = req.output_dir / "video"
        audio_dir.mkdir(parents=True, exist_ok=True)
        video_dir.mkdir(parents=True, exist_ok=True)

        downloaded_items: list[tuple[Optional[Path], Optional[Path], str]] = []

        def emit(event: DownloadEvent) -> None:
            try:
                on_event(event)
            except Exception:
                pass

        def make_progress_hook(phase_label: str):
            def hook(d: dict) -> None:
                self._check_cancel()
                status = d.get("status")
                info = d.get("info_dict") or {}
                title = info.get("title") or Path(d.get("filename", "")).stem
                if status == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded = d.get("downloaded_bytes") or 0
                    pct = (downloaded / total * 100.0) if total > 0 else 0.0
                    speed = d.get("_speed_str", "").strip()
                    eta = d.get("_eta_str", "").strip()
                    parts = [f"{phase_label}: {pct:4.1f}%"]
                    if speed:
                        parts.append(speed)
                    if eta:
                        parts.append(f"ETA {eta}")
                    emit(DownloadEvent(
                        kind="progress",
                        message=" | ".join(parts),
                        percent=min(max(pct, 0.0), 100.0),
                        title=title,
                    ))
                elif status == "finished":
                    emit(DownloadEvent(
                        kind="status",
                        message=f"{phase_label}: Processing with ffmpeg...",
                        percent=100.0,
                        title=title,
                    ))
            return hook

        def run_yt_dlp(opts: dict) -> list[dict]:
            entries: list[dict] = []
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(req.url, download=True)
                if info is None:
                    return entries
                if "entries" in info and info["entries"] is not None:
                    for entry in info["entries"]:
                        if entry:
                            entries.append(entry)
                else:
                    entries.append(info)
            return entries

        def find_output_file(entry: dict, directory: Path, ext: str) -> Optional[Path]:
            for req_dl in entry.get("requested_downloads") or []:
                fp = req_dl.get("filepath")
                if fp:
                    p = Path(fp)
                    if p.exists():
                        return p
                    alt = p.with_suffix(f".{ext}")
                    if alt.exists():
                        return alt

            title = entry.get("title") or ""
            vid_id = entry.get("id") or ""
            if vid_id:
                matches = list(directory.glob(f"*{vid_id}*.{ext}"))
                if matches:
                    return max(matches, key=lambda p: p.stat().st_mtime)
            if title:
                candidates = list(directory.glob(f"*.{ext}"))
                if candidates:
                    return max(candidates, key=lambda p: p.stat().st_mtime)
            return None

        try:
            emit(DownloadEvent(kind="status", message="Fetching YouTube metadata...", percent=0.0))

            common_opts = {
                "ffmpeg_location": ffmpeg_exe,
                "noplaylist": not req.allow_playlist,
                "windowsfilenames": True,
                "quiet": True,
                "no_warnings": True,
                "ignoreerrors": False,
                "noprogress": True,
            }

            if req.mode in ("mp3", "both"):
                audio_quality = req.quality if req.quality in ("320", "192", "128") else "192"
                audio_opts = {
                    **common_opts,
                    "format": "bestaudio/best",
                    "outtmpl": str(audio_dir / "%(title)s [%(id)s].%(ext)s"),
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": audio_quality,
                        },
                        {"key": "FFmpegMetadata"},
                    ],
                    "progress_hooks": [make_progress_hook("Audio MP3")],
                }
                audio_entries = run_yt_dlp(audio_opts)
                for entry in audio_entries:
                    mp3_path = find_output_file(entry, audio_dir, "mp3")
                    title = entry.get("title") or (mp3_path.stem if mp3_path else "Unknown")
                    downloaded_items.append((mp3_path, None, title))

            self._check_cancel()

            if req.mode in ("mp4", "both"):
                if req.quality in ("1080", "720", "480"):
                    fmt = (
                        f"bestvideo[height<={req.quality}][ext=mp4]+bestaudio[ext=m4a]/"
                        f"bestvideo[height<={req.quality}]+bestaudio/best[height<={req.quality}]/best"
                    )
                else:
                    fmt = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"

                video_opts = {
                    **common_opts,
                    "format": fmt,
                    "merge_output_format": "mp4",
                    "outtmpl": str(video_dir / "%(title)s [%(id)s].%(ext)s"),
                    "progress_hooks": [make_progress_hook("Video MP4")],
                }
                video_entries = run_yt_dlp(video_opts)

                if req.mode == "mp4":
                    for entry in video_entries:
                        mp4_path = find_output_file(entry, video_dir, "mp4")
                        title = entry.get("title") or (mp4_path.stem if mp4_path else "Unknown")
                        downloaded_items.append((None, mp4_path, title))
                else:
                    for idx, entry in enumerate(video_entries):
                        mp4_path = find_output_file(entry, video_dir, "mp4")
                        if idx < len(downloaded_items):
                            mp3_p, _, t = downloaded_items[idx]
                            downloaded_items[idx] = (mp3_p, mp4_path, t)

            for audio_p, video_p, title in downloaded_items:
                playable = audio_p or video_p
                if playable and playable.exists():
                    emit(DownloadEvent(
                        kind="item_done",
                        message=f"Ready: {title}",
                        percent=100.0,
                        title=title,
                        filepath=playable,
                        extra_video_path=video_p,
                    ))

            count = sum(1 for a, v, _ in downloaded_items if (a and a.exists()) or (v and v.exists()))
            emit(DownloadEvent(
                kind="finished",
                message=f"Completed ({count} item{'s' if count != 1 else ''})",
                percent=100.0,
            ))

        except DownloadCancelled:
            emit(DownloadEvent(kind="cancelled", message="Download cancelled", percent=0.0))
        except Exception as exc:
            msg = str(exc).strip() or exc.__class__.__name__
            if len(msg) > 160:
                msg = msg[:157] + "..."
            emit(DownloadEvent(kind="error", message=f"Error: {msg}", percent=0.0))


@dataclass
class YouTubeSearchResult:
    video_id: str
    title: str
    url: str
    duration_sec: int = 0
    channel: str = ""

    def display_label(self) -> str:
        dur = ""
        if self.duration_sec > 0:
            mins, secs = divmod(self.duration_sec, 60)
            hours, mins = divmod(mins, 60)
            dur = f" [{hours}:{mins:02d}:{secs:02d}]" if hours > 0 else f" [{mins:02d}:{secs:02d}]"
        ch = f" - {self.channel}" if self.channel else ""
        return f"{self.title}{dur}{ch}"


def search_youtube(query: str, max_results: int = 15) -> list[YouTubeSearchResult]:
    """Search YouTube videos using yt-dlp ytsearch without downloading."""
    cleaned = query.strip()
    if not cleaned:
        return []
    limit = max(1, min(30, int(max_results)))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "ignoreerrors": True,
    }
    results: list[YouTubeSearchResult] = []
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{cleaned}", download=False)
        if not info:
            return results
        for entry in info.get("entries") or []:
            if not entry:
                continue
            vid_id = str(entry.get("id") or "").strip()
            title = str(entry.get("title") or "Untitled").strip()
            raw_url = str(entry.get("url") or entry.get("webpage_url") or "").strip()
            if raw_url.startswith("http://") or raw_url.startswith("https://"):
                url = raw_url
            elif vid_id:
                url = f"https://www.youtube.com/watch?v={vid_id}"
            else:
                continue
            dur_val = entry.get("duration")
            try:
                duration_sec = max(0, int(float(dur_val))) if dur_val is not None else 0
            except Exception:
                duration_sec = 0
            channel = str(entry.get("channel") or entry.get("uploader") or "").strip()
            results.append(
                YouTubeSearchResult(
                    video_id=vid_id,
                    title=title,
                    url=url,
                    duration_sec=duration_sec,
                    channel=channel,
                )
            )
    return results
