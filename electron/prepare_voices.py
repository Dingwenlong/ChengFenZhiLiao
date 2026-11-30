"""Prepare the pinned offline Mandarin model for a developer or a portable release."""
import argparse
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path


MODEL = 'vits-icefall-zh-aishell3'
URL = f'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{MODEL}.tar.bz2'
SHA256 = 'ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1'
FILES = ('model.onnx','tokens.txt','lexicon.txt','phone.fst','date.fst','number.fst','speakers.txt')


def prepare(destination, source=None):
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(source) if source else Path(temp) / 'voices.tar.bz2'
        if source is None:
            urllib.request.urlretrieve(URL, archive)
        with archive.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=SHA256:
                raise ValueError('音色模型下载不完整或摘要与发行版不符。')
        with tarfile.open(archive, 'r:bz2') as bundle:
            for name in FILES:
                with bundle.extractfile(f'{MODEL}/{name}') as src, (destination/name).open('wb') as out:
                    shutil.copyfileobj(src,out)
        for name in ('LICENSE.txt','NOTICE.txt','THIRD-PARTY.txt'):
            shutil.copyfile(Path(__file__).parent/'voice-licenses'/name, destination/name)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,help='Use a previously downloaded official archive')
    parser.add_argument('--output',type=Path,default=Path(__file__).parent/'.voice-model')
    args=parser.parse_args()
    prepare(args.output,args.archive)
