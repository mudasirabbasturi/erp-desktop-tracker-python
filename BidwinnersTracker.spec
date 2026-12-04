# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [
    ('src', 'src'),
    ('assets', 'assets'),
]
binaries = []
hiddenimports = [
    'PIL._tkinter_finder',
    'pynput.keyboard._win32',
    'pynput.mouse._win32',
    'mss',
    'mss.windows',
    'websocket',
    'psutil',
    'requests',
    'winreg',
    'winsound',
    'cryptography',
    'OpenSSL',
    'aioice',
    'pylibsrtp',
    'google_crc32c',
    'pyee',
    'dns',
    'ifaddr',
]

for pkg in ('sounddevice', '_sounddevice_data', 'aiortc', 'av'):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

block_cipher = None

a = Analysis(
    ['main.pyw'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['customtkinter', 'cv2', 'matplotlib'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='BidwinnersTrackerV2',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    onefile=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)
