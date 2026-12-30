import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs, copy_metadata

project = Path(SPECPATH).resolve().parent
datas, binaries, hidden = [(os.environ['CFZL_RELEASE_ID'], '.')], [], ['openpyxl']
for package in ('sounddevice', '_sounddevice_data'):
    package_data, package_binaries, package_hidden = collect_all(package)
    datas.extend(package_data)
    binaries.extend(package_binaries)
    hidden.extend(package_hidden)

binaries.extend(collect_dynamic_libs('sherpa_onnx'))
# Keep the document parsers' packaged copyright and third-party notices with the engine.
for package in ('pdfplumber', 'pdfminer.six', 'cryptography', 'charset-normalizer', 'Pillow', 'defusedxml'):
    datas.extend(copy_metadata(package))

analysis = Analysis(
    [str(project / 'backend' / '__main__.py')], pathex=[str(project)],
    datas=datas, binaries=binaries, hiddenimports=hidden, hookspath=[],
    hooksconfig={}, runtime_hooks=[], excludes=['tkinter', '_tkinter', 'pdfplumber.display', 'pypdfium2', 'pypdfium2_raw'],
    noarchive=False, optimize=0,
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas, [],
    name='call-engine', console=True, strip=False, upx=False,
)
