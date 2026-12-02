# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

tmp_ret = collect_all('yt_dlp')
ctk_ret = collect_all('customtkinter')
datas = [('ffmpeg', 'ffmpeg')] + tmp_ret[0] + ctk_ret[0]
binaries = tmp_ret[1] + ctk_ret[1]
hiddenimports = tmp_ret[2] + ctk_ret[2]

a = Analysis(
    ['youtube_downloader_window.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='DownloaderHerickao',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # 🔥 mais seguro
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)