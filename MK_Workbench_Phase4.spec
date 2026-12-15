# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('resources', 'resources'),
        ('release/package_expiry.json', '.'),
        ('release_keys/release_public_key.pem', '.'),
    ],
    # cryptography uses cffi's top-level compiled extension; force PyInstaller to collect it.
    hiddenimports=['_cffi_backend'],
    hookspath=['build_hooks'],
    hooksconfig={},
    runtime_hooks=['runtime_hooks/package_expiry.py'],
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
    name='MK_Product_Workbench_Phase6',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['resources/millerknoll.ico'],
)
