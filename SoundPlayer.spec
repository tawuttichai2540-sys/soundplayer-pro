# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [('app.ico', '.'), ('donate_qr.jpg', '.')]
binaries = []
hiddenimports = []

for pkg in ('mutagen', 'winrt', 'docx', 'pdf2docx'):
    hiddenimports += collect_submodules(pkg)

for pkg in (
    'yt_dlp',
    'certifi',
    'imageio_ffmpeg',
    'sounddevice',
    'soundfile',
    'pymupdf',
    'cv2',
    'PIL',
    'demucs',
    'dora',
    'einops',
    'julius',
    'openunmix',
    'whisper',
    'tiktoken',
    'numba',
    'llvmlite',
):
    tmp_ret = collect_all(pkg)
    datas += tmp_ret[0]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SoundPlayer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='SoundPlayer',
)
