"""Audio playback engine with pygame-ce, mutagen metadata, and real-time FFT spectrum."""

from __future__ import annotations

import array
import math
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import mutagen
import pygame

from media_utils import extract_audio_cache, get_ffmpeg_exe
from radio_stations import resolve_radio_stream_url

NATIVE_AUDIO_EXTS = {".mp3", ".ogg", ".wav", ".flac", ".mod", ".xm", ".it", ".s3m"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov"}
SUPPORTED_MEDIA_EXTS = NATIVE_AUDIO_EXTS | VIDEO_EXTS | {".m4a", ".aac", ".opus", ".wma"}

PCM_SAMPLE_RATE = 11025
FFT_WINDOW_SIZE = 128
NUM_BANDS = 16
WAVE_POINTS = 48


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _build_dft_tables() -> tuple[list[float], list[list[float]], list[list[float]]]:
    """Precompute Hann window and 16 logarithmic-frequency DFT basis tables."""
    hann = [
        0.5 * (1.0 - math.cos(2.0 * math.pi * n / (FFT_WINDOW_SIZE - 1)))
        for n in range(FFT_WINDOW_SIZE)
    ]
    # Logarithmic frequencies from 75 Hz to 4600 Hz
    f_min, f_max = 75.0, 4600.0
    cos_table: list[list[float]] = []
    sin_table: list[list[float]] = []
    for b in range(NUM_BANDS):
        freq = f_min * ((f_max / f_min) ** (b / (NUM_BANDS - 1)))
        omega = 2.0 * math.pi * freq / PCM_SAMPLE_RATE
        cos_table.append([math.cos(omega * n) for n in range(FFT_WINDOW_SIZE)])
        sin_table.append([math.sin(omega * n) for n in range(FFT_WINDOW_SIZE)])
    return hann, cos_table, sin_table


_HANN_WIN, _COS_TBL, _SIN_TBL = _build_dft_tables()


@dataclass
class TrackInfo:
    path: Path
    title: str
    duration: float = 0.0
    bitrate_kbps: int = 192
    sample_rate_khz: int = 44
    channels: int = 2
    is_video: bool = False


def clean_display_title(path: Path) -> str:
    """Strip yt-dlp [video_id] suffix for cleaner player display when no tag exists."""
    stem = path.stem
    if stem.endswith("]") and " [" in stem:
        base, tag = stem.rsplit(" [", 1)
        vid_id = tag[:-1]
        if len(vid_id) in (11,) and base.strip():
            return base.strip()
    return stem


def probe_track_info(path: Path) -> TrackInfo:
    """Read duration, title, bitrate, and sample rate via mutagen."""
    title = clean_display_title(path)
    duration = 0.0
    bitrate_kbps = 192
    sample_rate_khz = 44
    channels = 2
    is_video = path.suffix.lower() in VIDEO_EXTS

    try:
        mf = mutagen.File(str(path), easy=True)
        if mf is not None:
            if mf.info is not None:
                duration = float(getattr(mf.info, "length", 0.0) or 0.0)
                br = getattr(mf.info, "bitrate", 0) or 0
                if br > 0:
                    bitrate_kbps = max(32, int(round(br / 1000)))
                sr = getattr(mf.info, "sample_rate", 0) or 0
                if sr > 0:
                    sample_rate_khz = int(round(sr / 1000))
                ch = getattr(mf.info, "channels", 2) or 2
                channels = int(ch)
            tags = getattr(mf, "tags", None)
            if tags:
                artist = tags.get("artist", [None])[0] if "artist" in tags else None
                song = tags.get("title", [None])[0] if "title" in tags else None
                if artist and song:
                    title = f"{artist} - {song}"
                elif song:
                    title = str(song)
    except Exception:
        pass

    return TrackInfo(
        path=path,
        title=title,
        duration=duration,
        bitrate_kbps=bitrate_kbps,
        sample_rate_khz=sample_rate_khz,
        channels=channels,
        is_video=is_video,
    )


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


class AudioEngine:
    """Classic-style audio playback controller with real-time PCM visualization."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        if not pygame.mixer.get_init():
            pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=1024)

        self.state: str = "stopped"  # "stopped", "playing", "paused"
        self.volume: float = 0.8
        pygame.mixer.music.set_volume(self.volume)

        self.current_info: Optional[TrackInfo] = None
        self._playable_path: Optional[Path] = None
        self._seek_offset: float = 0.0
        self._paused_position: float = 0.0

        self._pcm_lock = threading.Lock()
        self._pcm_samples: Optional[array.array] = None
        self._pcm_generation: int = 0

        self.is_stream: bool = False
        self._stream_generation: int = 0
        self._stream_stop = threading.Event()
        self._stream_proc: Optional[subprocess.Popen] = None
        self._stream_thread: Optional[threading.Thread] = None
        self._stream_channel: Optional[pygame.mixer.Channel] = None
        self._stream_start_time: float = 0.0
        self._stream_paused_elapsed: float = 0.0
        self._stream_error: Optional[str] = None
        self._stream_notice: Optional[str] = None
        self._stream_pcm: array.array = array.array("h")

    def load_and_play(
        self,
        track: TrackInfo,
        start_pos: float = 0.0,
        audio_override_path: Optional[Path] = None,
    ) -> TrackInfo:
        """Load track (or separated stem override) and start playing."""
        self._stop_stream()
        self.is_stream = False
        src = audio_override_path if audio_override_path is not None else track.path
        if not src.exists():
            raise FileNotFoundError(f"File not found: {src}")

        ext = src.suffix.lower()
        if ext in NATIVE_AUDIO_EXTS:
            playable = src
        else:
            playable = extract_audio_cache(src, self.cache_dir)

        # Refresh duration from playable if probe missed it
        if track.duration <= 0.0:
            refreshed = probe_track_info(playable)
            track.duration = refreshed.duration
            track.bitrate_kbps = refreshed.bitrate_kbps
            track.sample_rate_khz = refreshed.sample_rate_khz

        pygame.mixer.music.load(str(playable))
        pygame.mixer.music.set_volume(self.volume)
        self._playable_path = playable
        self.current_info = track

        start_pos = max(0.0, min(start_pos, max(0.0, track.duration - 0.25)))
        self._play_from(start_pos)
        self._start_pcm_decode(playable)
        return track

    def _play_from(self, pos: float) -> None:
        self._seek_offset = pos
        self._paused_position = pos
        try:
            pygame.mixer.music.play(loops=0, start=pos)
        except Exception:
            self._seek_offset = 0.0
            self._paused_position = 0.0
            pygame.mixer.music.play(loops=0)
        self.state = "playing"

    def play_stream(
        self,
        url: str,
        title: str,
        bitrate_kbps: int = 128,
        audio_track_mode: str = "default",
    ) -> TrackInfo:
        """Stream an online radio/TV URL via bundled FFmpeg into pygame mixer channel."""
        self.stop()
        self.is_stream = True
        self._stream_error = None
        self._stream_notice = None
        self._stream_stop.clear()
        self._stream_generation += 1
        gen = self._stream_generation

        with self._pcm_lock:
            self._pcm_generation += 1
            self._pcm_samples = None
            self._stream_pcm = array.array("h")

        track = TrackInfo(
            path=Path("radio://live"),
            title=title,
            duration=0.0,
            bitrate_kbps=bitrate_kbps,
            sample_rate_khz=44,
            channels=2,
            is_video=False,
        )
        self.current_info = track
        self._playable_path = None
        self._stream_start_time = time.monotonic()
        self._stream_paused_elapsed = 0.0
        self.state = "playing"

        channel = pygame.mixer.Channel(0)
        channel.set_volume(self.volume)
        self._stream_channel = channel

        def build_ffmpeg_cmd(ffmpeg_exe: str, target_url: str, track_mode: str) -> list[str]:
            cmd = [ffmpeg_exe]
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
                "-vn",
            ])
            if track_mode == "track1":
                cmd.extend(["-map", "0:a:0"])
            elif track_mode == "track2":
                cmd.extend(["-map", "0:a:1"])
            elif track_mode == "track3":
                cmd.extend(["-map", "0:a:2"])
            elif track_mode == "mix_ad":
                cmd.extend(["-filter_complex", "[0:a:0][0:a:1]amix=inputs=2:duration=longest:normalize=0"])
            cmd.extend([
                "-ac", "2",
                "-ar", "44100",
                "-f", "s16le",
                "pipe:1",
            ])
            return cmd

        def worker() -> None:
            ffmpeg = get_ffmpeg_exe()
            target_url = resolve_radio_stream_url(url)
            active_track_mode = audio_track_mode
            proc: Optional[subprocess.Popen] = None
            got_audio = False
            chunk_bytes = 17640  # 100 ms of 44100 Hz stereo s16le
            retried_probe = False
            retried_default_track = False
            notified_track_ok = False
            try:
                while not self._stream_stop.is_set() and gen == self._stream_generation:
                    cmd = build_ffmpeg_cmd(ffmpeg, target_url, active_track_mode)
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        creationflags=_creation_flags(),
                    )
                    self._stream_proc = proc
                    assert proc.stdout is not None
                    while not self._stream_stop.is_set() and gen == self._stream_generation:
                        if self.state == "paused":
                            time.sleep(0.05)
                            continue
                        data = proc.stdout.read(chunk_bytes)
                        if not data:
                            break
                        usable = len(data) - (len(data) % 4)
                        if usable <= 0:
                            continue
                        if not got_audio and active_track_mode != "default" and not notified_track_ok:
                            notified_track_ok = True
                            self._stream_notice = f"AD track active ({active_track_mode})"
                        got_audio = True
                        pcm_chunk = data[:usable]
                        snd = pygame.mixer.Sound(buffer=pcm_chunk)
                        while not self._stream_stop.is_set() and gen == self._stream_generation:
                            if self.state == "paused":
                                time.sleep(0.05)
                                break
                            if not channel.get_busy():
                                channel.play(snd)
                                break
                            if channel.get_queue() is None:
                                channel.queue(snd)
                                break
                            time.sleep(0.025)

                        # Downsample 44.1k stereo -> 11.025k mono for live visualizer
                        raw_arr = array.array("h")
                        raw_arr.frombytes(pcm_chunk)
                        mono = array.array("h", (
                            (raw_arr[i] + raw_arr[i + 1]) >> 1
                            for i in range(0, len(raw_arr) - 1, 8)
                        ))
                        with self._pcm_lock:
                            if gen == self._stream_generation:
                                self._stream_pcm.extend(mono)
                                max_keep = FFT_WINDOW_SIZE * 4
                                if len(self._stream_pcm) > max_keep:
                                    del self._stream_pcm[: len(self._stream_pcm) - max_keep]

                    if (
                        not got_audio
                        and active_track_mode != "default"
                        and not retried_default_track
                        and not self._stream_stop.is_set()
                        and gen == self._stream_generation
                    ):
                        retried_default_track = True
                        active_track_mode = "default"
                        self._stream_notice = (
                            f"ไม่พบแทร็กเสียง {audio_track_mode} ในสตรีมนี้ — สลับกลับไปใช้เสียงหลัก (Track 1) แล้ว"
                        )
                        try:
                            proc.kill()
                            proc.wait(timeout=1.5)
                        except Exception:
                            pass
                        continue
                    if (
                        not got_audio
                        and not retried_probe
                        and not self._stream_stop.is_set()
                        and gen == self._stream_generation
                        and target_url.lower().startswith(("http://", "https://"))
                    ):
                        retried_probe = True
                        probed = resolve_radio_stream_url(url, force_probe=True)
                        if probed and probed != target_url:
                            try:
                                proc.kill()
                                proc.wait(timeout=1.5)
                            except Exception:
                                pass
                            target_url = probed
                            continue
                    break

                if not self._stream_stop.is_set() and gen == self._stream_generation:
                    err_msg = ""
                    if proc and proc.stderr:
                        try:
                            err_msg = proc.stderr.read().decode("utf-8", errors="replace").strip()
                        except Exception:
                            pass
                    if not got_audio:
                        self._stream_error = err_msg or f"Cannot connect to stream: {title}"
                    else:
                        self._stream_error = f"Stream ended: {title}"
                    self.state = "stopped"
            except Exception as exc:
                if not self._stream_stop.is_set() and gen == self._stream_generation:
                    self._stream_error = str(exc) or f"Stream error: {title}"
                    self.state = "stopped"
            finally:
                if proc is not None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass
                if self._stream_proc is proc:
                    self._stream_proc = None

        self._stream_thread = threading.Thread(target=worker, daemon=True)
        self._stream_thread.start()
        return track

    def pop_stream_error(self) -> Optional[str]:
        err = self._stream_error
        self._stream_error = None
        return err

    def pop_stream_notice(self) -> Optional[str]:
        notice = self._stream_notice
        self._stream_notice = None
        return notice

    def _stop_stream(self) -> None:
        self._stream_generation += 1
        self._stream_stop.set()
        if self._stream_channel is not None:
            try:
                self._stream_channel.stop()
            except Exception:
                pass
        proc = self._stream_proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            self._stream_proc = None
        with self._pcm_lock:
            self._stream_pcm = array.array("h")

    def play(self) -> None:
        if self.is_stream:
            if self.state == "paused":
                if self._stream_channel is not None:
                    self._stream_channel.unpause()
                self._stream_start_time = time.monotonic() - self._stream_paused_elapsed
                self.state = "playing"
            return
        if self.state == "paused":
            pygame.mixer.music.unpause()
            self.state = "playing"
        elif self.state == "stopped" and self._playable_path is not None:
            self._play_from(0.0)

    def pause(self) -> None:
        if self.is_stream:
            if self.state == "playing":
                self._stream_paused_elapsed = self.get_position()
                if self._stream_channel is not None:
                    self._stream_channel.pause()
                self.state = "paused"
            elif self.state == "paused":
                if self._stream_channel is not None:
                    self._stream_channel.unpause()
                self._stream_start_time = time.monotonic() - self._stream_paused_elapsed
                self.state = "playing"
            return
        if self.state == "playing":
            self._paused_position = self.get_position()
            pygame.mixer.music.pause()
            self.state = "paused"
        elif self.state == "paused":
            pygame.mixer.music.unpause()
            self.state = "playing"

    def stop(self) -> None:
        self._stop_stream()
        self.is_stream = False
        pygame.mixer.music.stop()
        if hasattr(pygame.mixer.music, "unload"):
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass
        self.state = "stopped"
        self._seek_offset = 0.0
        self._paused_position = 0.0

    def seek(self, seconds: float) -> None:
        if self.is_stream:
            return
        if self._playable_path is None or self.current_info is None:
            return
        max_dur = max(0.0, self.current_info.duration - 0.25) if self.current_info.duration > 0 else seconds
        target = max(0.0, min(seconds, max_dur))
        was_paused = self.state == "paused"
        self._play_from(target)
        if was_paused:
            self._paused_position = target
            pygame.mixer.music.pause()
            self.state = "paused"

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        pygame.mixer.music.set_volume(self.volume)
        if self._stream_channel is not None:
            try:
                self._stream_channel.set_volume(self.volume)
            except Exception:
                pass

    def get_position(self) -> float:
        if self.state == "stopped":
            return 0.0
        if self.is_stream:
            if self.state == "paused":
                return self._stream_paused_elapsed
            return max(0.0, time.monotonic() - self._stream_start_time)
        if self.state == "paused":
            return self._paused_position
        pos_ms = pygame.mixer.music.get_pos()
        if pos_ms < 0:
            return self._seek_offset
        pos = self._seek_offset + (pos_ms / 1000.0)
        if self.current_info and self.current_info.duration > 0:
            return min(pos, self.current_info.duration)
        return pos

    def has_finished(self) -> bool:
        """Return True if the current track reached natural playback end."""
        if self.is_stream or self.state != "playing":
            return False
        return not pygame.mixer.music.get_busy()

    def _start_pcm_decode(self, playable_path: Path) -> None:
        with self._pcm_lock:
            self._pcm_generation += 1
            gen = self._pcm_generation
            self._pcm_samples = None

        def worker() -> None:
            try:
                ffmpeg = get_ffmpeg_exe()
                cmd = [
                    ffmpeg,
                    "-v", "error",
                    "-i", str(playable_path),
                    "-ac", "1",
                    "-ar", str(PCM_SAMPLE_RATE),
                    "-f", "s16le",
                    "pipe:1",
                ]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    creationflags=_creation_flags(),
                )
                if proc.returncode != 0 or not proc.stdout:
                    return
                samples = array.array("h")
                usable_bytes = len(proc.stdout) - (len(proc.stdout) % 2)
                samples.frombytes(proc.stdout[:usable_bytes])
                with self._pcm_lock:
                    if gen == self._pcm_generation:
                        self._pcm_samples = samples
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def get_visual_frame(self) -> tuple[list[float], list[float]]:
        """Compute 16-band spectrum [0..1] and 48-point waveform [-1..1] at current position."""
        if self.state != "playing":
            return [0.0] * NUM_BANDS, [0.0] * WAVE_POINTS

        if self.is_stream:
            with self._pcm_lock:
                if len(self._stream_pcm) < FFT_WINDOW_SIZE:
                    return [0.0] * NUM_BANDS, [0.0] * WAVE_POINTS
                samples = self._stream_pcm
                idx = len(samples) - FFT_WINDOW_SIZE
        else:
            with self._pcm_lock:
                samples = self._pcm_samples

            if samples is None or len(samples) < FFT_WINDOW_SIZE:
                return [0.0] * NUM_BANDS, [0.0] * WAVE_POINTS

            pos = self.get_position()
            idx = int(pos * PCM_SAMPLE_RATE)
            if idx + FFT_WINDOW_SIZE >= len(samples):
                idx = max(0, len(samples) - FFT_WINDOW_SIZE - 1)

        inv_scale = (1.0 / 32768.0) * max(0.25, self.volume)
        windowed = [
            samples[idx + n] * inv_scale * _HANN_WIN[n]
            for n in range(FFT_WINDOW_SIZE)
        ]

        # 16-band logarithmic spectrum magnitude
        bands: list[float] = []
        norm = 2.0 / FFT_WINDOW_SIZE
        for b in range(NUM_BANDS):
            ct = _COS_TBL[b]
            st = _SIN_TBL[b]
            re = 0.0
            im = 0.0
            for n in range(FFT_WINDOW_SIZE):
                v = windowed[n]
                re += v * ct[n]
                im -= v * st[n]
            mag = math.hypot(re, im) * norm
            # Slight high-frequency tilt + log compression for classic Winamp look
            tilted = mag * (1.0 + 0.14 * b)
            level = math.log1p(tilted * 14.0) / math.log1p(6.5)
            bands.append(min(1.0, max(0.0, level)))

        # 48-point oscilloscope slice
        step = max(1, FFT_WINDOW_SIZE // WAVE_POINTS)
        wave = [
            max(-1.0, min(1.0, samples[idx + i * step] * inv_scale * 1.4))
            for i in range(WAVE_POINTS)
        ]
        return bands, wave

    def shutdown(self) -> None:
        self._stop_stream()
        with self._pcm_lock:
            self._pcm_generation += 1
            self._pcm_samples = None
        try:
            pygame.mixer.music.stop()
            if hasattr(pygame.mixer.music, "unload"):
                pygame.mixer.music.unload()
            pygame.mixer.quit()
        except Exception:
            pass
