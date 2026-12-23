# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['turbopy.py'],
    pathex=[],
    binaries=[],
    datas=[('plugins', 'plugins'), ('turbopy_icon.xbm', '.')],
    # Los plugins se distribuyen como datos y sus imports no se detectan al
    # analizar turbopy.py. Incluir los módulos usados por los plugins incluidos.
    hiddenimports=[
        'ast',
        'fnmatch',
        'json',
        'os',
        'pathlib',
        'stat',
        'subprocess',
        'symtable',
        'tempfile',
        'threading',
        'tkinter',
        'tkinter.ttk',
        'urllib.request',
        'uuid',
        'webbrowser',
    ],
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
    [],
    exclude_binaries=True,
    name='turbopy',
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
    icon=['turbopy.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='turbopy',
)
