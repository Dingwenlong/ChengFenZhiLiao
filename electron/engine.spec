from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

project = Path(SPECPATH).resolve().parent
datas, binaries, hidden = [], [], ['openpyxl']
for package in ('sounddevice', '_sounddevice_data'):
    package_data, package_binaries, package_hidden = collect_all(package)
    datas.extend(package_data)
    binaries.extend(package_binaries)
    hidden.extend(package_hidden)

binaries.extend(collect_dynamic_libs('sherpa_onnx'))

analysis = Analysis(
    [str(project / 'electron_service.py')], pathex=[str(project)],
    datas=datas, binaries=binaries, hiddenimports=hidden, hookspath=[],
    hooksconfig={}, runtime_hooks=[], excludes=[], noarchive=False, optimize=0,
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas, [],
    name='call-engine', console=True, strip=False, upx=False,
)
