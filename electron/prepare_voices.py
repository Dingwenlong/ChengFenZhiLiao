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
SHA256 = 'e58351ed7149f290a54534538badd4077cdbe6fddc964b24d0bee870415d1514'
FILES = ('model.onnx','tokens.txt','lexicon.txt','phone.fst','date.fst','number.fst','new_heteronym.fst')
ASR_MODEL = 'sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01'
ASR_URL = f'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{ASR_MODEL}.tar.bz2'
ASR_SHA256 = 'b3b309f7ce4a737195fcc6963ea19b0653a7d3401580af5ae0d3e284cbb71f0b'


def extract(work, archive, url, digest, prefix, names, output):
    if archive is None:
        archive = work / (output.name+'.tar.bz2')
        urllib.request.urlretrieve(url,archive)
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


def prepare(destination, source=None, asr_source=None):
    with tempfile.TemporaryDirectory() as temp:
        work=Path(temp)
        staged=work/'voices'
        extract(work,source,URL,SHA256,MODEL,FILES,staged)
        extract(work,asr_source,ASR_URL,ASR_SHA256,'./'+ASR_MODEL,('model.int8.onnx','tokens.txt'),staged/'asr')
        for name in ('LICENSE.txt','NOTICE.txt','THIRD-PARTY.txt'):
            shutil.copyfile(Path(__file__).parent/'voice-licenses'/name,staged/name)
        shutil.copytree(staged,destination,dirs_exist_ok=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,help='Use a previously downloaded official archive')
    parser.add_argument('--asr-archive',type=Path,help='Use a previously downloaded recognition archive')
    parser.add_argument('--output',type=Path,default=Path(__file__).parent/'.voice-model')
    args=parser.parse_args()
    prepare(args.output,args.archive,args.asr_archive)
