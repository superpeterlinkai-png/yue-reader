# -*- mode: python ; coding: utf-8 -*-
"""Release files are explicitly allowlisted: never add the source root as data."""
from pathlib import Path
import re
import sys
from importlib.metadata import distributions
from PyInstaller.utils.hooks import collect_all, collect_data_files

root = Path(SPECPATH)
datas = [(str(root / 'static'), 'static')]
# pywebview's own hook collects the platform interop DLLs and browser scripts.
datas += collect_data_files('webview', subdir='js')
datas += collect_data_files('rapidocr', includes=['config.yaml', 'default_models.yaml', 'models/*.onnx'])
opencc_datas, opencc_binaries, opencc_hiddenimports = collect_all('opencc', include_py_files=False)
datas += opencc_datas
# License texts only: never copy RECORD/direct_url metadata or the environment.
for distribution in distributions():
    package = re.sub(r'[^A-Za-z0-9_.-]', '_', distribution.metadata.get('Name', 'package'))
    for relative in distribution.files or []:
        name = Path(relative).name
        if 'licenses' in str(relative).lower().split('/') or re.match(r'(?i)^(licen[cs]e|copying|notice|third.?party.?notices?|copyright)', name):
            source = Path(distribution.locate_file(relative))
            if source.is_file() and source.suffix.lower() not in ('.py', '.pyc'):
                datas.append((str(source), 'THIRD_PARTY_LICENSES/' + package))
python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if python_license.is_file():
    datas.append((str(python_license), 'THIRD_PARTY_LICENSES/Python'))
for legal_name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
    if (root / legal_name).is_file():
        datas.append((str(root / legal_name), '.'))

analysis = Analysis(
    [str(root / 'desktop.py')], pathex=[str(root)], binaries=opencc_binaries, datas=datas,
    hiddenimports=['webview.platforms.winforms', 'webview.platforms.edgechromium',
                   'clr', 'pythonnet', 'clr_loader', 'waitress', 'readerconfig',
                   'rapidocr.main', 'rapidocr.inference_engine.onnxruntime.main'] + opencc_hiddenimports,
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'qtpy', 'gi', 'cairo',
              'cefpython3', 'tkinter', 'pymupdf.layout', 'pymupdf4llm',
              'onnx', 'torch', 'transformers', 'pytest'],
    noarchive=False,
)

# PyMuPDF >=2's generic hook includes optional layout models and development
# headers. The reader uses the core PDF engine only; keep its native binaries.
def needed(entry):
    name = entry[0].replace('\\', '/').lower()
    return not (name.startswith(('pymupdf/layout/', 'pymupdf/mupdf-devel/', 'pymupdf4llm/'))
                or name.endswith(('.pdf', '.docx'))
                or Path(name).name.startswith('opencv_videoio_ffmpeg')
                or (name.endswith('.onnx') and not name.startswith('rapidocr/models/')))

analysis.datas = [entry for entry in analysis.datas if needed(entry)]
analysis.binaries = [entry for entry in analysis.binaries if needed(entry)]
archive = PYZ(analysis.pure)
icon_path = root / 'assets' / 'yue.ico'
executable = EXE(
    archive, analysis.scripts, [], exclude_binaries=True, name='YueReader',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False,
    icon=str(icon_path) if icon_path.is_file() else None,
)
bundle = COLLECT(executable, analysis.binaries, analysis.datas,
                 strip=False, upx=False, name='YueReader')
