# -*- mode: python ; coding: utf-8 -*-
"""onedir 打包配置：产出「目录 + exe」而不是单文件 exe。

为什么要 onedir（对齐 ok-manager 的发布方式）：
    单文件 exe 每次更新都得让用户重下 50-110 MB；
    onedir 下每个 DLL/资源都是独立文件，可以做**文件级 diff**，
    更新包通常只有几百 KB 到几 MB。

产物：
    dist/game-launcher-hub/
        game-launcher-hub.exe      入口
        _internal/ ...             依赖、资源

调用：pyinstaller game-launcher-hub-onedir.spec --noconfirm
"""
from PyInstaller.utils.hooks import collect_all

datas = [
    ('assets', 'assets'),
    ('config.example.json', '.'),
    ('config.reserved.json', '.'),
]
binaries = []
hiddenimports = ['dulwich', 'dulwich.porcelain', 'dulwich.client', 'dulwich.repo']
tmp_ret = collect_all('qfluentwidgets')
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# 运行报告模块（launcher_reports/）要一起进包
datas += [('launcher_reports', 'launcher_reports')]

a = Analysis(
    ['launcher.py'],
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
    [],
    exclude_binaries=True,          # 关键：依赖不进 exe，交给 COLLECT
    name='game-launcher-hub',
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
    icon=['assets/launcher-icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='game-launcher-hub',
)