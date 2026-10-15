# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec file for WVM (Wireless Vibration Monitor)
# Build command: pyinstaller build_wvm.spec

block_cipher = None

a = Analysis(
    ['../../src/wvm_t.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('../../assets/fonts', 'fonts'),
        ('../../assets/vibration_streaming_logo.ico', '.'),
        ('../../assets/vibration_streaming_logo.png', '.'),
    ],
    hiddenimports=[
        'dearpygui',
        'scipy',
        'scipy.fftpack',
        'scipy.signal',
        'scipy.interpolate',
        'numpy',
        'importlib.resources',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'PyQt5',
        'PySide6',
        'PIL',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WVM',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='../../assets/vibration_streaming_logo.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='WVM',
)
