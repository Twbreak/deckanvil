# -*- mode: python ; coding: utf-8 -*-
# 打包成單一執行檔：uv run pyinstaller --noconfirm --clean DeckAnvil.spec
# 平常由 .github/workflows/release.yml 在 Windows 上執行；執行檔只能在同一種系統上打包。

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

a = Analysis(
    ['src/deckanvil/__main__.py'],
    pathex=['src'],
    binaries=[],
    # 跟安裝檔一樣的檔案：網頁、執行時才編譯的 Java、範例牌組
    datas=[
        ('src/deckanvil/viewer/static', 'deckanvil/viewer/static'),
        ('src/deckanvil/java', 'deckanvil/java'),
        ('src/deckanvil/examples', 'deckanvil/examples'),
        *copy_metadata('deckanvil'),  # 版本號（environment.py）
    ],
    hiddenimports=collect_submodules('deckanvil') + collect_submodules('uvicorn'),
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
    name='DeckAnvil',
    icon='src/deckanvil/viewer/static/icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX 壓縮過的 exe 容易被防毒誤判
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,  # 加參數時跟指令一樣，要看得到輸出
    hide_console='hide-early',  # 雙擊時先把終端機藏起來（Windows Terminal 只會縮小，接著由 __main__.py 重開）
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
