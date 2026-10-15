# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec file for WVM Fleet Monitor (mqtt_test_client)
# Build command: pyinstaller build_mqtt_client.spec

block_cipher = None

a = Analysis(
    ['../../src/mqtt_test_client.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('../../assets/fonts', 'fonts'),
        ('../../assets/fleet_monitoring_logo.ico', '.'),
        ('../../assets/fleet_monitoring_logo.png', '.'),
    ],
    hiddenimports=[
        'dearpygui',
        'paho.mqtt',
        'paho.mqtt.client',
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
        'scipy',
        'numpy',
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
    name='WVM_FleetMonitor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='../../assets/fleet_monitoring_logo.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='WVM_FleetMonitor',
)
