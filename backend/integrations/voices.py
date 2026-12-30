"""Mandarin voice identities used by the Electron workbench."""
import json
import os
import re
import sys
import threading
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    tone: str
    fish_id: str


# Every profile keeps its own Fish Audio reference. Offline synthesis depends on the
# installed model: the MeloTTS package has one speaker, the older AISHELL-3 package
# has 174, five of which were profiled.
ROSTER = (
    Voice('qinghe', '清禾', '温柔女声', '048222d36be842f199ec8ac71993dce4'),
    Voice('linlan', '林岚', '明亮女声', '8a87dbe43b2240d3b90a4b6c1557fb84'),
    Voice('zhiwei', '知微', '知性女声', '2ea283ac8da54f41ba8e1a0c3e49bf93'),
    Voice('linche', '林澈', '清朗男声', '0a86f2f473514783a93b37dad673613e'),
    Voice('wenchuan', '闻川', '沉稳男声', '81610afd328c41408f9cbfa82c593676'),
)
LOCAL_SPEAKERS = {
    'melo': {'qinghe': 0},
    'aishell3': {'qinghe': 0, 'linlan': 9, 'zhiwei': 2, 'linche': 10, 'wenchuan': 52},
}
BY_ID = {v.id: v for v in ROSTER}
DEFAULT = ROSTER[0].id
PROVIDERS = ('local', 'fish')
FISH_MODEL = 's2.1-pro'
FISH_URL = 'https://api.fish.audio/v1/tts'
# MeloTTS reads about six characters a second at 1.0, which is rushed for a phone call.
LOCAL_SPEED = 0.9
# Loudness is levelled per utterance so consecutive replies do not jump in volume.
TARGET_RMS = 3200.0   # about -20 dBFS
PEAK_CEILING = 29000  # about -1 dBFS
MAX_GAIN = 8.0
RULES = ('phone.fst','date.fst','number.fst','new_heteronym.fst')
_engine = None
_engine_key = None
_local_lock = threading.Lock()
_letters = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ',
    '诶 比 西 迪 伊 艾弗 吉 艾尺 艾 杰 开 艾勒 艾姆 恩 欧 批 丘 阿尔 艾丝 提 优 维 达布柳 艾克斯 歪 贼德'.split()))


def _spoken_mandarin(text):
    # The AISHELL-3 model has a Chinese lexicon. Spell model codes instead of dropping their letters.
    text=unicodedata.normalize('NFKC',text)
    text=re.sub(r'[A-Za-z]', lambda m:_letters[m[0].upper()], text)
    text=re.sub(r'(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)',
                lambda m:f'{int(m[1])}点'+(f'{int(m[2])}分' if int(m[2]) else '整'), text)
    text=re.sub(r'(\d+(?:\.\d+)?)%', r'百分之\1', text)
    return re.sub(r'¥\s*(\d+(?:\.\d+)?)(?![\d.])\s*元?',r'\1元',text)


def _spoken_mixed(text):
    # MeloTTS reads Latin letters, digits and clock times with its own Chinese-English frontend.
    return re.sub(r'¥\s*(\d+(?:\.\d+)?)(?![\d.])\s*元?',r'\1元',unicodedata.normalize('NFKC',text))


def public_roster():
    available = local_voices()
    return [dict(id=v.id, name=v.name, tone=v.tone, local=v.id in available) for v in ROSTER]


def reference(voice, provider):
    if provider == 'fish':
        return voice.fish_id
    engine = local_engine()
    return f'{engine}:{LOCAL_SPEAKERS.get(engine, {}).get(voice.id, "?")}'


def model_dir():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent / 'voices'
    return Path(__file__).resolve().parents[2] / (os.getenv('CALL_DESK_VOICE_MODEL') or 'electron/.voice-model')


def local_engine():
    """Name the installed offline model, or '' when no usable package is present."""
    folder = model_dir()
    if not (folder / 'model.onnx').is_file():
        return ''
    return 'melo' if (folder / 'new_heteronym.fst').is_file() else 'aishell3'


def local_voices():
    return set(LOCAL_SPEAKERS.get(local_engine(), {}))


def _config(folder, sherpa_onnx):
    rules = ','.join(str(folder/name) for name in RULES if (folder/name).is_file())
    vits = sherpa_onnx.OfflineTtsVitsModelConfig(model=str(folder/'model.onnx'), lexicon=str(folder/'lexicon.txt'),
                                                 tokens=str(folder/'tokens.txt'))
    model = sherpa_onnx.OfflineTtsModelConfig(vits=vits, num_threads=4)
    return sherpa_onnx.OfflineTtsConfig(model=model, rule_fsts=rules)


def _level(pcm):
    """Raise quiet synthesis to a steady level without clipping or amplifying noise further."""
    import numpy as np

    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
    if not len(samples):
        return pcm
    peak = float(np.abs(samples).max())
    rms = float(np.sqrt((samples**2).mean()))
    if peak <= 0 or rms <= 0:
        return pcm
    gain = min(TARGET_RMS/rms, PEAK_CEILING/peak, MAX_GAIN)
    if gain <= 1.0:
        return pcm
    return np.clip(samples*gain, -32768, 32767).round().astype('<i2').tobytes()


def _local(text, voice_id, speed=None):
    global _engine, _engine_key

    engine = local_engine()
    if not engine:
        raise ValueError('本机音色模型缺失，请使用完整发行包或运行音色准备脚本。')
    speaker = LOCAL_SPEAKERS[engine].get(voice_id)
    if speaker is None:
        raise ValueError('该音色仅支持 Fish Audio 云端合成，请切换语音服务或改用「清禾」。')
    folder = model_dir()
    # OpenFst on Windows uses narrow filenames. The service starts inside the
    # model folder so even a Unicode install path can be passed as ASCII names.
    if folder.resolve()==Path.cwd():
        folder=Path('.')
    spoken = _spoken_mixed(text) if engine=='melo' else _spoken_mandarin(text)
    with _local_lock:
        key = (engine, str(folder.resolve()))
        if _engine is None or _engine_key != key:
            if not (folder / 'model.onnx').is_file():
                raise ValueError('本机音色模型缺失，请使用完整发行包或运行音色准备脚本。')
            try:
                import sherpa_onnx
            except ImportError as exc:
                raise ValueError('本机语音合成组件缺失，请使用完整发行包。') from exc
            config = _config(folder, sherpa_onnx)
            if not config.validate():
                raise ValueError('本机音色模型不完整，请重新解压发行包。')
            try:
                _engine = sherpa_onnx.OfflineTts(config)
            except RuntimeError as exc:
                raise ValueError('本机发音规则或模型无法打开，请检查发行包的 voices 目录。') from exc
            _engine_key = key
        audio = _engine.generate(spoken, sid=speaker, speed=LOCAL_SPEED if speed is None else speed)
    import numpy as np
    pcm = np.clip(np.asarray(audio.samples)*32767, -32768, 32767).astype('<i2').tobytes()
    return _level(pcm), audio.sample_rate


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _fish(text, voice, key, rate):
    if not key:
        raise ValueError('请在设备设置中填写 Fish Audio API Key。')
    source_rate = rate if rate in (8000, 16000, 24000, 32000, 44100) else 24000
    body = dict(text=text, reference_id=voice.fish_id, format='pcm', sample_rate=source_rate)
    request = urllib.request.Request(FISH_URL, data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        headers={'Authorization':'Bearer '+key, 'Content-Type':'application/json', 'model':FISH_MODEL})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=28) as response:
            kind = response.headers.get_content_type()
            if kind != 'application/octet-stream' and not kind.startswith('audio/'):
                raise ValueError('Fish Audio 未返回音频，请检查账户与音色权限。')
            limit = source_rate * 2 * 600
            pcm = response.read(limit+1)
    except urllib.error.HTTPError as exc:
        message = {401:'密钥无效', 402:'账户额度不足', 403:'账户或音色未获准', 404:'音色不可用',
                   429:'请求过于频繁'}.get(exc.code, '服务暂不可用')
        raise ValueError(f'Fish Audio {message}（HTTP {exc.code}）。') from None
    except (OSError, TimeoutError) as exc:
        raise ValueError('连接 Fish Audio 失败，请检查网络后重试。') from exc
    if not pcm or len(pcm) % 2 or len(pcm)>limit or pcm.startswith((b'RIFF',b'OggS',b'ID3')):
        raise ValueError('Fish Audio 返回的 PCM 音频无效。')
    return pcm, source_rate


def synthesize(text, rate, voice_id, provider, key='', speed=None):
    if not isinstance(text,str) or not text.strip() or len(text)>2000:
        raise ValueError('每段播报应包含 1 至 2000 个字符。')
    if voice_id not in BY_ID or provider not in PROVIDERS or not 8000<=rate<=96000:
        raise ValueError('数字人、语音服务或设备采样率无效。')
    if speed is not None and (not isinstance(speed,(int,float)) or not 0.5<=speed<=2.0):
        raise ValueError('语速无效。')
    voice = BY_ID[voice_id]
    pcm, source_rate = _fish(text,voice,key,rate) if provider=='fish' else _local(text,voice_id,speed)
    if not pcm:
        raise ValueError('本次合成没有返回语音。')
    if rate==source_rate:
        return pcm
    import numpy as np
    samples = np.frombuffer(pcm, dtype='<i2')
    length = max(1, round(len(samples)*rate/source_rate))
    converted = np.interp(np.arange(length)*source_rate/rate, np.arange(len(samples)), samples)
    return converted.round().astype('<i2').tobytes()
