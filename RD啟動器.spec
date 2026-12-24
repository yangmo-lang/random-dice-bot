# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包設定：把 RD 啟動器與所有腳本、牌組、模板打包成單一執行檔 RD啟動器.exe。

重新打包指令：
    pyinstaller --clean -y RD啟動器.spec
"""
import glob
import os

ROOT = os.path.abspath(SPECPATH)

datas = []
for p in sorted(glob.glob(os.path.join(ROOT, "decks", "*.json"))):
    datas.append((p, "decks"))
for p in sorted(glob.glob(os.path.join(ROOT, "templates", "*.npy"))):
    datas.append((p, "templates"))
for p in sorted(glob.glob(os.path.join(ROOT, "templates_boss", "*"))):
    if os.path.isfile(p):
        datas.append((p, "templates_boss"))

a = Analysis(
    ["launcher.py"],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "bot",
        "juniu",
        "daozhuan",
        "blackbox",
        "trial",
        "setup_layout",
        "restart_practice",
        "core",
        "vision",
        "pips",
        "spread",
        "recover",
        "ld_disk",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "scipy",
        "cv2",
        "torch",
        "pandas",
        "pytest",
        "IPython",
        "jupyter",
        "notebook",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "wx",
    ],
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
    name="RD啟動器",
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
)
