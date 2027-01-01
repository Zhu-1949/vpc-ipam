# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：一次配置，macOS / Windows 通用。

产物形态（刻意不用同一种模式，两边最优解不同）：
  macOS   → onedir + BUNDLE → dist/vpc-ipam.app
            （PyInstaller 明确警告 .app 不能 onefile，onefile 会和 macOS 的
              安全机制打架，且在临时目录解压会让启动变慢、易被 Gatekeeper 拦）
  Windows → onefile → dist/vpc-ipam.exe（真正的单文件，双击即用）

数据不写进包内：运行时会落到用户数据目录（见 app.py 的 _user_data_dir）。
"""
import os
import re
import sys
from pathlib import Path

APP = "vpc-ipam"
ROOT = os.path.abspath(SPECPATH)
VERSION_FILE = Path(ROOT, "VERSION")
VERSION = VERSION_FILE.read_text(encoding="ascii").strip()
if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}", VERSION):
    raise ValueError("VERSION must be X.Y.Z")
IS_MAC = sys.platform == "darwin"

# 前端静态资源必须一起打进去，否则打开是白屏
datas = [(os.path.join(ROOT, "web", name), "web") for name in ("index.html", "export.js")]
datas.append((str(VERSION_FILE), "."))

icon = None
win_version = None
if IS_MAC:
    icon = os.path.join(ROOT, "build", "icon", "vpc-ipam.icns")
elif sys.platform == "win32":
    from PyInstaller.utils.win32 import versioninfo as vi

    icon = os.path.join(ROOT, "build", "icon", "vpc-ipam.ico")
    parts = tuple(map(int, VERSION.split("."))) + (0,)
    if max(parts) > 65535:
        raise ValueError("VERSION exceeds Windows version limits")
    win_version = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=parts, prodvers=parts),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", [
            vi.StringStruct("ProductName", APP),
            vi.StringStruct("FileVersion", VERSION),
            vi.StringStruct("ProductVersion", VERSION),
        ])]), vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])])],
    )

a = Analysis(
    ["app.py"],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 只排除确定用不到的大块；http.server 依赖 socket/select/email/html，
    # 排除它们会让打包后的程序直接起不来，所以这几个绝不能进列表。
    excludes=[
        "tkinter", "unittest", "pydoc", "doctest", "test", "distutils",
        "lib2to3", "pip", "setuptools", "pkg_resources", "wheel",
        "xmlrpc", "pdb", "multiprocessing", "asyncio", "concurrent",
        "curses", "sqlite3.test", "PIL", "numpy",
    ],
    noarchive=False,
    optimize=2,
)

pyz = PYZ(a.pure, a.zipped_data)

if IS_MAC:
    # onedir：EXE 不带 binaries，由 COLLECT 收集成目录，再包成 .app
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=APP,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=icon,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name=APP,
    )
    app = BUNDLE(
        coll,
        name=APP + ".app",
        icon=icon,
        version=VERSION,
        bundle_identifier="io.github.vpcipam.app",
        info_plist={
            "CFBundleName": "vpc-ipam",
            "CFBundleDisplayName": "vpc-ipam",
            "CFBundleExecutable": APP,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "10.15",
            "LSApplicationCategoryType": "public.app-category.developer-tools",
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name=APP,
        version=win_version,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=icon,
    )
