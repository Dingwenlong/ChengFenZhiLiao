"""Offline recognition of a single Mandarin utterance from the customer's phone audio."""
from pathlib import Path

from backend.integrations.voices import model_dir


def load_recognizer():
    folder = (model_dir() / 'asr').resolve()
    # The packaged service runs from the voice directory. Relative paths also
    # work with Windows native runtimes installed under a non-ASCII path.
    if folder.is_relative_to(Path.cwd()):
        folder = folder.relative_to(Path.cwd())
    model, tokens = folder / 'model.int8.onnx', folder / 'tokens.txt'
    if not model.is_file() or not tokens.is_file():
        raise ValueError('本机普通话识别模型缺失，请使用完整发行目录，或在设备设置中选择北京百炼。')
    try:
        import numpy as np
        import sherpa_onnx
    except ImportError as exc:
        raise ValueError('本机普通话识别组件缺失，请使用完整发行目录，或在设备设置中选择北京百炼。') from exc
    recognizer = sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(
        tokens=str(tokens), model=str(model), num_threads=2, sample_rate=16000,
        enable_endpoint_detection=False, decoding_method='greedy_search')

    def recognize(pcm):
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, np.zeros(2400, dtype=np.float32))
        stream.accept_waveform(16000, samples)
        # Flush the model's right context. Utterance boundaries are supplied by the call's VAD.
        stream.accept_waveform(16000, np.zeros(16000, dtype=np.float32))
        stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        return recognizer.get_result(stream).strip()

    return recognize
