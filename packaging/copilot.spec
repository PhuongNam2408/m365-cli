# PyInstaller spec: onedir console app -> dist\copilot\copilot.exe
# Build: packaging\build_exe.bat (runs from the repo root).
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))   # SPECPATH = this file's folder

pw_datas, pw_binaries, pw_hidden = collect_all('playwright')

a = Analysis(
    [os.path.join(ROOT, 'copilot_cli', '__main__.py')],
    pathex=[ROOT],
    binaries=pw_binaries,
    datas=[
        (os.path.join(ROOT, 'skills'), 'skills'),
        (os.path.join(ROOT, 'selectors.json'), '.'),
        (os.path.join(ROOT, 'config.example.json'), '.'),
    ] + pw_datas,
    hiddenimports=pw_hidden + ['copilot_cli.backends.edge', 'copilot_cli.backends.fake'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='copilot',
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, name='copilot')
