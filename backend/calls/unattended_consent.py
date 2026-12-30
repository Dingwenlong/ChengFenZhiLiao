"""Local disclosure and short, explicit opt-in on the connected phone's A/B audio devices."""
import queue
import re
import threading
import time
import unicodedata
from array import array

from backend.integrations import voices
from backend.dialogue.answer_rules import _decline_kind, _explicit_withdrawal, _utterance, needs_consent_review
from backend.integrations.guided_voice import FRAME_MS, TurnDetector, _asr_frame, _rate, _sound
from backend.integrations.local_asr import load_recognizer


_YES = frozenset(('我同意', '我接受', '同意本次通话', '我同意本次通话', '我同意这次通话', '我同意本次通话的安排',
                  '我同意上述安排', '我接受上述安排'))
_NO = frozenset(('不', '不用', '不要', '不同意', '我不同意', '拒绝', '我拒绝', '不愿意', '不接受'))
_REPEAT = '刚才我没能确认您的意思。您是否接受前面说明的安排？请用完整短句表达您的决定。'
_RESPONSE_SECONDS = 12
_LOCAL_TIMEOUT = 12


class _LocalTimeout(Exception):
    pass


class _Cancelled(Exception):
    pass


def _check(is_current):
    if not is_current():
        raise _Cancelled


def _decision(quote):
    phrase = unicodedata.normalize('NFKC',quote).strip().strip('。.!！').strip()
    phrase = re.sub(r'\s+', '', phrase)
    if phrase in _YES:
        return 'yes'
    normalized = _utterance(phrase)
    decline = _decline_kind(normalized)
    if decline == 'opt_out':
        return 'opt_out'
    if needs_consent_review(normalized):
        return 'review'
    if (decline or normalized in _NO or _explicit_withdrawal(normalized)
            or any(s in phrase for s in ('不同意','不愿意','不接受'))
            or re.search(r'(?:如果|除非).*(?:不要|不用|不)(?:录音|转写|云处理).*同意',normalized)):
        return 'no'
    return 'unclear'


def _local_result(fn, is_current, *args):
    """Cancellation can return while a native model finishes its in-memory computation."""
    _check(is_current)
    result = queue.Queue(1)

    def compute():
        try:
            result.put((True,fn(*args)))
        except Exception as exc:
            result.put((False,exc))

    deadline = time.monotonic() + _LOCAL_TIMEOUT
    threading.Thread(target=compute,daemon=True).start()
    while True:
        _check(is_current)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _LocalTimeout
        try:
            ok,value=result.get(timeout=min(.08,remaining))
        except queue.Empty:
            continue
        _check(is_current)
        if time.monotonic() >= deadline:
            raise _LocalTimeout
        if not ok:
            raise value
        return value


def _play(sd, device, rate, pcm, is_current):
    if not pcm:
        raise RuntimeError('本机授权提示音合成失败。')
    frame_bytes = rate * FRAME_MS // 1000 * 2
    _check(is_current)
    out = sd.RawOutputStream(device=device,samplerate=rate,channels=1,dtype='int16',latency='low')
    try:
        _check(is_current)
        out.start()
        for start in range(0,len(pcm),frame_bytes):
            _check(is_current)
            if out.write(pcm[start:start+frame_bytes]):
                raise RuntimeError('授权提示音输出丢帧，请由坐席核实。')
        _check(is_current)
        out.stop()  # A positive reply is only eligible after the output has drained.
    finally:
        try:
            if out.active:
                out.abort()
        finally:
            out.close()


def _disclose(sd, source, sink, in_rate, out_rate, prompt, voice_id, is_current, recognize):
    """An independent local, RAM-only channel for refusals, never for opt-in."""
    detector = TurnDetector()
    turns = queue.Queue(maxsize=8)
    done = threading.Event()
    failed = threading.Event()
    refused = threading.Event()
    answers = []

    def capture(data, frames, timing, status):
        try:
            if status:
                failed.set()
                return
            turn = detector.feed(_asr_frame(data, in_rate))
            if turn:
                turns.put_nowait(turn[1])
        except Exception:
            failed.set()

    def monitor():
        while not done.is_set() or not turns.empty():
            try:
                audio = turns.get(timeout=.04)
            except queue.Empty:
                continue
            try:
                quote = recognize(audio)
                decision = _decision(quote)
                if decision in ('opt_out', 'review', 'no'):
                    answers.append((decision, quote))
                    refused.set()
            except Exception:
                failed.set()
            finally:
                del audio

    def playing():
        return not (refused.is_set() or failed.is_set()) and is_current()

    _check(is_current)
    worker = threading.Thread(target=monitor, daemon=True)
    worker.start()
    error = None
    try:
        with sd.RawInputStream(device=source,samplerate=in_rate,channels=1,dtype='int16',
                               blocksize=in_rate*FRAME_MS//1000,callback=capture):
            # A refusal may start while the local voice is still rendering.
            pcm = _local_result(voices.synthesize,playing,prompt,out_rate,voice_id,'local')
            _play(sd,sink,out_rate,pcm,playing)
            # Keep the full negative request if it started over the last word.
            deadline = time.monotonic() + _RESPONSE_SECONDS
            while detector.speech is not None and playing() and time.monotonic() < deadline:
                refused.wait(.04)
    except Exception as exc:
        error = exc
    finally:
        tail = detector.finish()
        if tail:
            try:turns.put_nowait(tail)
            except queue.Full:failed.set()
        done.set()
        worker.join(timeout=5)
    for priority in ('opt_out', 'review', 'no'):
        for answer in answers:
            if answer[0] == priority:
                return answer
    if worker.is_alive() or failed.is_set() or tail:
        return 'review',''
    if error:
        raise error
    return None


def _listen(sd, device, rate, is_current):
    detector = TurnDetector()
    response = queue.Queue(1)
    complete = threading.Event()
    silence, required, armed = 0, 3, False

    def capture(data,frames,timing,status):
        nonlocal silence,required,armed
        if complete.is_set():
            return
        try:
            if status:
                raise RuntimeError('客户来话丢帧，无法核实本次授权。')
            pcm = _asr_frame(data,rate)
            if not armed and detector.speech is None:
                # A clipped start is useful for detecting refusals only. Freeze
                # eligibility once speech starts, including during trailing silence.
                samples = array('h',pcm)
                if sum(abs(x) for x in samples) >= 120 * len(samples):
                    silence,required = 0,15
                else:
                    silence += 1
                    armed = silence >= required
            item = detector.feed(pcm)
            if item is None:
                return
            result = item[1],armed
        except Exception as exc:
            result = exc
        complete.set()
        response.put_nowait(result)

    _check(is_current)
    with sd.RawInputStream(device=device,samplerate=rate,channels=1,dtype='int16',
                           blocksize=rate*FRAME_MS//1000,callback=capture):
        end = time.monotonic() + _RESPONSE_SECONDS
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            try:
                value = response.get(timeout=min(.08,remaining))
            except queue.Empty:
                if not is_current():break
                continue
            if isinstance(value,Exception):
                raise value
            return value
    if not response.empty():
        value=response.get_nowait()
        if isinstance(value,Exception):raise value
        return value
    tail=detector.finish()
    if not tail:_check(is_current)
    return tail,False


def prepare(voice_id):
    """Load the local consent models before dialing any customer."""
    recognize = load_recognizer()
    if not voices.synthesize('您好。',16000,voice_id,'local'):
        raise ValueError('本机授权提示音无法合成，请核对本地语音模型。')
    return recognize


def ask_consent(config, voice_id, text, is_current, recognize=None):
    """Play the call-specific disclosure, then return (decision, exact local ASR quote).

    The caller checks dialed number, current call identity, purpose and contact permission.
    Only the captured response to a fully played prompt is considered. Audio lives in RAM.
    """
    try:
        _check(is_current)
        source,sink = config.get('input_id'),config.get('output_id')
        if any(type(i) is not int or i<0 for i in (source,sink)):
            raise ValueError('请先选择本机电话 A 路来话和 B 路回话设备。')
        if not isinstance(text,str) or not text.strip():
            raise ValueError('缺少本通需要播报的授权说明。')
        sd = _sound()
        in_rate,out_rate = _rate(sd,source,'input'),_rate(sd,sink,'output')
        if recognize is None:
            recognize = _local_result(load_recognizer,is_current)
        for prompt in (text,_REPEAT):
            refusal = _disclose(sd,source,sink,in_rate,out_rate,prompt,voice_id,is_current,recognize)
            if refusal:
                return refusal
            pcm,eligible = _listen(sd,source,in_rate,is_current)
            if pcm is None:
                return 'timeout',''
            # Review even a cut-off refusal locally, never accept its clipped tail.
            quote = _local_result(recognize,lambda: True,pcm)
            del pcm
            decision = _decision(quote)
            if decision in ('opt_out','no','review'):
                return decision,quote
            _check(is_current)
            if not eligible:return 'timeout',''
            if decision!='unclear':
                return decision,quote
        return 'unclear',quote
    except _LocalTimeout:
        return 'review',''
    except _Cancelled:
        return 'cancelled',''
