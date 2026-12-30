"""Build, verify and publish a new Windows release without replacing a previous one."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ELECTRON = ROOT / "electron"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def verify_source(expected=None):
    commit = git("rev-parse","HEAD")
    if (expected and commit != expected) or git("status","--porcelain"):
        raise SystemExit("源码有未提交内容或提交已变化，请从干净版本构建。")
    return commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path, help="Official MeloTTS archive for offline builds")
    parser.add_argument("--asr-archive",type=Path,help="Official ASR archive for offline builds")
    parser.add_argument("--output",type=Path,default=ROOT/"发布版")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("请在 Windows 上构建。")
    commit = verify_source()
    package = json.loads((ELECTRON/"package.json").read_text("utf-8"))
    version, name = package["version"], package["productName"]
    if not re.fullmatch(r"\d+\.\d+\.\d+",version):
        parser.error("版本号格式无效。")
    if f'AssemblyVersion("{version}.0")' not in (ELECTRON/"Launcher.cs").read_text("utf-8"):
        parser.error("启动器版本与应用版本不一致。")
    parent = args.output.resolve()
    target = parent/version
    if target.exists():
        parser.error("该版本已存在，请核实版本或选择空的输出位置。")
    parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cfzl-build-") as temp, tempfile.TemporaryDirectory(
            prefix=".assembling-",dir=parent) as staging:
        work = Path(temp)
        folder = Path(staging)/version
        folder.mkdir()
        meta = work/"release-id.json"
        meta.write_text(json.dumps(dict(version=version,commit=commit)),encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   CFZL_RELEASE_ID=str(meta), CFZL_RELEASE_COMMIT=commit, CFZL_VOICES=str(work/"voices"))
        def run(*command, cwd=ROOT):
            subprocess.run(command,check=True,cwd=cwd,env=env)
        models = []
        for option,path in [("--archive",args.archive),("--asr-archive",args.asr_archive)]:
            if path:models.extend((option,path.resolve()))
        run(sys.executable,"-B",ROOT/"scripts"/"prepare_voices.py","--output",work/"voices",*models)
        run("node","node_modules/vite/bin/vite.js","build","--config","vite.config.mjs",cwd=ELECTRON)
        run(sys.executable,"-B","-m","PyInstaller","--noconfirm","--log-level","WARN",
            "--distpath",work/"dist","--workpath",work/"build",ELECTRON/"engine.spec")
        run("node","build.cjs",work/"dist"/"call-engine.exe",folder/name,cwd=ELECTRON)
        compiler = Path(os.environ["WINDIR"])/"Microsoft.NET"/"Framework"/"v4.0.30319"/"csc.exe"
        run(compiler,"/nologo","/codepage:65001","/target:winexe","/reference:System.Windows.Forms.dll",
            "/win32icon:"+str(ELECTRON/"icon.ico"),"/out:"+str(folder/(name+".exe")),ELECTRON/"Launcher.cs")
        verify_source(commit)
        folder.rename(target)
        print("发布完成",target/(name+".exe"))


if __name__ == "__main__":
    main()
