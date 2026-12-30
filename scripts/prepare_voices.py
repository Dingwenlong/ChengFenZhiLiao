"""Prepare the pinned offline Mandarin synthesis and recognition models."""
import argparse
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path


MODEL = 'vits-melo-tts-zh_en'
URL = f'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{MODEL}.tar.bz2'
SHA256 = '826530766943389dad1512371db97997f51676922039268178105d79b5db8217'
FILES = ('model.onnx','tokens.txt','lexicon.txt','phone.fst','date.fst','number.fst','new_heteronym.fst')
ASR_MODEL = 'sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01'
ASR_URL = f'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{ASR_MODEL}.tar.bz2'
ASR_SHA256 = 'b3b309f7ce4a737195fcc6963ea19b0653a7d3401580af5ae0d3e284cbb71f0b'
ASR_FILES = ('model.int8.onnx','tokens.txt')
LICENSES = ('LICENSE.txt','NOTICE.txt','THIRD-PARTY.txt')


def extract(work, archive, url, digest, prefix, names, output):
    if archive is None:
        archive = work / (output.name+'.tar.bz2')
        with urllib.request.urlopen(url, timeout=60) as response, archive.open('wb') as out:
            shutil.copyfileobj(response, out)
    with Path(archive).open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=digest:
            raise ValueError('语音模型下载不完整或摘要与发行版不符。')
    output.mkdir()
    with tarfile.open(archive,'r:bz2') as bundle:
        for name in names:
            member=bundle.getmember(f'{prefix}/{name}')
            if not member.isfile():
                raise ValueError('压缩包中的模型文件无效。')
            with bundle.extractfile(member) as src, (output/name).open('wb') as out:
                shutil.copyfileobj(src,out)


def _check_destination(destination):
    if destination.is_symlink() or destination.is_junction():
        raise ValueError('请选择本地语音模型目录。')
    if destination.exists():
        if not destination.is_dir():
            raise ValueError('请指定专用模型目录。')
        if destination.name != '.voice-model':
            # A custom --output may point at an existing user directory. Check
            # expected entry types too, including files inside the ASR directory.
            for part in destination.iterdir():
                if part.name == 'asr' and part.is_dir() and not (part.is_symlink() or part.is_junction()):
                    if all(p.name in ASR_FILES and p.is_file() for p in part.iterdir()):
                        continue
                if part.name in (*FILES, *LICENSES, 'speakers.txt') and part.is_file():
                    continue
                raise ValueError('输出目录含有其他文件，请指定专用模型目录。')


def prepare(destination, source=None, asr_source=None):
    destination = Path(destination).absolute()
    _check_destination(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=destination.parent))
    previous = work / 'previous'
    installed = False
    try:
        staged=work/'voices'
        extract(work,source,URL,SHA256,MODEL,FILES,staged)
        extract(work,asr_source,ASR_URL,ASR_SHA256,'./'+ASR_MODEL,ASR_FILES,staged/'asr')
        for name in LICENSES:
            shutil.copyfile(Path(__file__).resolve().parents[1]/'electron'/'voice-licenses'/name,staged/name)
        # Replace a dedicated model directory only after both archives and licences are ready.
        _check_destination(destination)
        if destination.exists():
            destination.rename(previous)
        try:
            staged.rename(destination)
            installed = True
        except OSError:
            if previous.exists():
                try:
                    previous.rename(destination)
                except OSError as exc:
                    raise OSError(f'无法还原模型目录，原文件已保存在 {previous}') from exc
            raise
    finally:
        if installed or not previous.exists():
            shutil.rmtree(work)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,help='Use a previously downloaded official archive')
    parser.add_argument('--asr-archive',type=Path,help='Use a previously downloaded recognition archive')
    parser.add_argument('--output',type=Path,default=Path(__file__).resolve().parents[1]/'electron'/'.voice-model')
    args=parser.parse_args()
    prepare(args.output,args.archive,args.asr_archive)
