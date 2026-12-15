# SoundPlayer 2.0

Accessible media player, voice recorder, PDF-to-Word converter, AI vocal separator, and media utility for Windows.

## Features

- **Accessible UI (`wxPython` + UIA)**: Designed with screen-reader and keyboard accessibility support (`accessibility.py`).
- **Audio & Media Playback**: Playback engine (`audio_engine.py`) with support for local media, online radio stations (`radio_stations.py`), and TV channels (`tv_channels.py`).
- **Media Downloader**: Download audio/video using `yt-dlp` (`downloader.py`).
- **Voice Recorder**: Record audio directly from microphone (`voice_recorder.py`).
- **AI Vocal Separator**: Separate vocals and instrumentals using `demucs` (`vocal_separator.py`).
- **Speech Transcription & AI Description**: Audio transcription with `openai-whisper` (`transcriber.py`) and AI description (`ai_describer.py`).
- **PDF to Word Converter**: Convert PDFs to `.docx` with `pdf2docx`, `pymupdf`, and Windows OCR (`pdf_converter.py`).

## Download (Windows Installer)

Download `SoundPlayer_2.0_Setup.exe` from the [Releases](../../releases) page and run the installer (Windows x64).

## Run from Source

Requires Python 3.10+ on Windows:

```powershell
pip install -r requirements.txt
python main.py
```

## Build Installer

1. Build executable with PyInstaller:
   ```powershell
   pyinstaller SoundPlayer.spec
   ```
2. Compile `installer.iss` with Inno Setup 6 to generate `installer_output/SoundPlayer_2.0_Setup.exe`.
