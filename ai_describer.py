"""Real-time Gemini Vision Audio Description (AD) and video frame capture helpers."""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from media_utils import get_ffmpeg_exe

try:
    import certifi
    _SSL_CTX: Optional[ssl.SSLContext] = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = None

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
VIDEO_WIDTH = 640
VIDEO_HEIGHT = 360
FRAME_BYTES = VIDEO_WIDTH * VIDEO_HEIGHT * 3


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def get_gemini_api_key(configured_key: str = "") -> str:
    """Return configured Gemini API key or fallback to GEMINI_API_KEY env var."""
    key = (configured_key or "").strip()
    if key:
        return key
    return os.environ.get("GEMINI_API_KEY", "").strip()


def frames_differ(
    rgb_bytes: bytes,
    width: int,
    height: int,
    prev_gray: Optional[np.ndarray],
    threshold: float = 14.0,
) -> tuple[bool, Optional[np.ndarray]]:
    """Return (changed, current_gray) by comparing mean grayscale difference."""
    expected = width * height * 3
    if not rgb_bytes or len(rgb_bytes) < expected:
        return False, prev_gray

    arr = np.frombuffer(rgb_bytes[:expected], dtype=np.uint8).reshape((height, width, 3))
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    if prev_gray is None or prev_gray.shape != gray.shape:
        return True, gray

    diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
    return diff >= threshold, gray


def capture_video_file_frame(
    video_path: Path,
    position_sec: float,
    width: int = VIDEO_WIDTH,
    height: int = VIDEO_HEIGHT,
    timeout: int = 8,
) -> Optional[bytes]:
    """Capture a single RGB24 frame from a local video file at position_sec via FFmpeg."""
    if not video_path.exists():
        return None
    ffmpeg = get_ffmpeg_exe()
    seek_sec = max(0.0, float(position_sec))
    cmd = [
        ffmpeg,
        "-v", "error",
        "-ss", f"{seek_sec:.3f}",
        "-i", str(video_path),
        "-an",
        "-vframes", "1",
        "-vf", f"scale={width}:{height}",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "pipe:1",
    ]
    expected = width * height * 3
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        if proc.returncode == 0 and len(proc.stdout) >= expected:
            return proc.stdout[:expected]
    except Exception:
        pass
    return None


def rgb_bytes_to_jpeg_bytes(
    rgb_bytes: bytes,
    width: int = VIDEO_WIDTH,
    height: int = VIDEO_HEIGHT,
    quality: int = 80,
) -> bytes:
    """Encode raw RGB24 bytes into JPEG bytes for Gemini Vision API."""
    expected = width * height * 3
    if not rgb_bytes or len(rgb_bytes) < expected:
        raise ValueError("Invalid or incomplete video frame data.")

    arr = np.frombuffer(rgb_bytes[:expected], dtype=np.uint8).reshape((height, width, 3))
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("Failed to encode video frame as JPEG.")
    return encoded.tobytes()


def describe_frame_with_gemini(
    rgb_bytes: bytes,
    width: int,
    height: int,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    previous_description: str = "",
    context_label: str = "",
    timeout: int = 12,
) -> str:
    """Send a video frame to Gemini Vision API and return a concise Thai Audio Description."""
    key = get_gemini_api_key(api_key)
    if not key:
        raise ValueError("Gemini API key is not configured.")

    jpeg_bytes = rgb_bytes_to_jpeg_bytes(rgb_bytes, width=width, height=height, quality=80)
    b64_img = base64.b64encode(jpeg_bytes).decode("ascii")

    prompt_lines = [
        "คุณคือผู้บรรยายภาพ (Audio Description) สำหรับผู้พิการทางสายตา",
        "จงบรรยายภาพจากวิดีโอนี้เป็นภาษาไทยให้กระชับ ชัดเจน และเป็นธรรมชาติ ความยาว 1-2 ประโยคสั้นๆ",
        "เน้นบอกว่าใครกำลังทำอะไร อยู่ที่ไหน อารมณ์หรือเหตุการณ์สำคัญ และข้อความสำคัญบนหน้าจอ (ถ้ามี)",
        "ไม่ต้องเกริ่นนำ เช่น 'ในภาพนี้' หรือ 'ฉันเห็น' ให้บรรยายตรงๆ เป็นประโยคเดียวจบ",
    ]
    if context_label:
        prompt_lines.append(f"บริบทของวิดีโอ: {context_label}")
    if previous_description:
        prompt_lines.append(
            f"คำบรรยายก่อนหน้า: {previous_description}\n"
            "หลีกเลี่ยงการพูดซ้ำรายละเอียดเดิมที่ไม่เปลี่ยน ให้เน้นสิ่งที่เปลี่ยนหรือเกิดขึ้นใหม่"
        )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": "\n".join(prompt_lines)},
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": b64_img,
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 256,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
            detail = err_body.get("error", {}).get("message", "")
        except Exception:
            detail = exc.reason or ""
        if exc.code in (400, 401, 403):
            raise RuntimeError(f"Gemini API key invalid or unauthorized ({exc.code}): {detail}") from exc
        if exc.code == 429:
            raise RuntimeError("Gemini API rate limit reached (429). Please wait a moment.") from exc
        raise RuntimeError(f"Gemini API error ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error contacting Gemini API: {exc.reason}") from exc

    data = json.loads(raw)
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini API returned no description.")

    parts = candidates[0].get("content", {}).get("parts") or []
    texts = [str(p.get("text", "")).strip() for p in parts if p.get("text")]
    result = " ".join(" ".join(texts).split()).strip()
    if not result:
        raise RuntimeError("Gemini API returned empty text.")
    return result


class WindowsTtsSpeaker:
    """Fallback Windows SAPI TTS speaker when no screen reader (NVDA/JAWS/Narrator) is active."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None

    def _ensure_proc(self) -> Optional[subprocess.Popen]:
        if os.name != "nt":
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc

        ps_script = (
            "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$th = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'th*' } | Select-Object -First 1; "
            "if ($th) { $s.SelectVoice($th.VoiceInfo.Name) }; "
            "$s.Rate = 1; "
            "while (($line = [Console]::In.ReadLine()) -ne $null) { "
            "  if ($line -eq '__STOP__') { $s.SpeakAsyncCancelAll(); continue }; "
            "  $s.SpeakAsyncCancelAll(); "
            "  $null = $s.SpeakAsync($line); "
            "}"
        )
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_creation_flags(),
            )
            return self._proc
        except Exception:
            self._proc = None
            return None

    def speak(self, text: str, interrupt: bool = True) -> None:
        clean = " ".join((text or "").split()).strip()
        if not clean or os.name != "nt":
            return
        with self._lock:
            proc = self._ensure_proc()
            if proc is None or proc.stdin is None:
                return
            try:
                if interrupt:
                    proc.stdin.write(b"__STOP__\n")
                proc.stdin.write((clean + "\n").encode("utf-8"))
                proc.stdin.flush()
            except Exception:
                self._proc = None

    def close(self) -> None:
        with self._lock:
            if self._proc is not None:
                try:
                    self._proc.kill()
                except Exception:
                    pass
                self._proc = None


def _split_tts_chunks(text: str, max_len: int = 180) -> list[str]:
    """Split text into chunks within Google Translate TTS length limits."""
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return []
    if len(clean) <= max_len:
        return [clean]

    chunks: list[str] = []
    remaining = clean
    while len(remaining) > max_len:
        window = remaining[:max_len]
        split_at = max(
            window.rfind(" "),
            window.rfind(","),
            window.rfind("."),
            window.rfind("!"),
            window.rfind("?"),
        )
        if split_at <= 0:
            split_at = max_len
        part = remaining[:split_at].strip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _detect_tts_lang(text: str) -> str:
    """Return 'th' if text contains Thai characters, otherwise 'en'."""
    if re.search(r"[\u0E00-\u0E7F]", text or ""):
        return "th"
    return "en"


def _fetch_google_tts_mp3(text: str, lang: str, timeout: int = 8) -> bytes:
    """Fetch MP3 audio bytes from the free Google Translate TTS endpoint."""
    params = urllib.parse.urlencode(
        {
            "ie": "UTF-8",
            "client": "tw-ob",
            "tl": lang,
            "q": text,
        }
    )
    url = f"https://translate.googleapis.com/translate_tts?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://translate.google.com/",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
        data = resp.read()
    if not data:
        raise RuntimeError("Empty audio response from Google TTS.")
    return data


def _decode_mp3_bytes(mp3_bytes: bytes, output_format: str = "s16le") -> bytes:
    """Decode MP3 bytes via bundled FFmpeg into raw PCM (s16le 44.1kHz stereo) or WAV."""
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-v", "error",
        "-f", "mp3",
        "-i", "pipe:0",
        "-ar", "44100",
        "-ac", "2",
        "-f", output_format,
        "pipe:1",
    ]
    proc = subprocess.run(
        cmd,
        input=mp3_bytes,
        capture_output=True,
        timeout=10,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("FFmpeg failed to decode Google TTS audio.")
    return proc.stdout


class GoogleTtsSpeaker:
    """Free Google Translate TTS speaker with automatic Windows SAPI fallback."""

    def __init__(self, channel_index: int = 1) -> None:
        self._channel_index = channel_index
        self._fallback = WindowsTtsSpeaker()
        self._lock = threading.Lock()
        self._gen = 0
        self._closed = False
        self._queue: queue.Queue[Optional[tuple[int, str]]] = queue.Queue()
        self._worker = threading.Thread(target=self._run_worker, daemon=True)
        self._worker.start()

    def _stop_current_playback(self) -> None:
        try:
            import pygame

            if pygame.mixer.get_init() and pygame.mixer.get_num_channels() > self._channel_index:
                pygame.mixer.Channel(self._channel_index).stop()
        except Exception:
            pass
        if os.name == "nt":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

    def speak(self, text: str, interrupt: bool = True) -> None:
        clean = " ".join((text or "").split()).strip()
        if not clean or self._closed:
            return
        with self._lock:
            if interrupt:
                self._gen += 1
                self._stop_current_playback()
            gen = self._gen
        self._queue.put((gen, clean))

    def _play_mp3(self, mp3_bytes: bytes, gen: int) -> None:
        try:
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=1024)
            if pygame.mixer.get_num_channels() <= self._channel_index:
                pygame.mixer.set_num_channels(self._channel_index + 1)

            pcm = _decode_mp3_bytes(mp3_bytes, output_format="s16le")
            with self._lock:
                if self._closed or gen != self._gen:
                    return
            snd = pygame.mixer.Sound(buffer=pcm)
            ch = pygame.mixer.Channel(self._channel_index)
            ch.play(snd)
            while ch.get_busy():
                with self._lock:
                    if self._closed or gen != self._gen:
                        ch.stop()
                        return
                time.sleep(0.05)
            return
        except ImportError:
            pass

        if os.name == "nt":
            import winsound

            wav_bytes = _decode_mp3_bytes(mp3_bytes, output_format="wav")
            with self._lock:
                if self._closed or gen != self._gen:
                    return
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)

    def _run_worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            gen, text = item
            with self._lock:
                if self._closed or gen != self._gen:
                    continue

            try:
                lang = _detect_tts_lang(text)
                for chunk in _split_tts_chunks(text):
                    with self._lock:
                        if self._closed or gen != self._gen:
                            break
                    mp3_bytes = _fetch_google_tts_mp3(chunk, lang=lang)
                    self._play_mp3(mp3_bytes, gen)
            except Exception:
                with self._lock:
                    stale = self._closed or gen != self._gen
                if not stale:
                    self._fallback.speak(text, interrupt=True)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._stop_current_playback()
        self._queue.put(None)
        self._fallback.close()
