"""Turn-based phone audio, recognition, approved replies and voice output."""
import base64
import os
import queue
import subprocess
import threading
import time
from array import array
from collections import deque
from pathlib import Path

from backend.integrations.ai_service import _complete, _mono_wav, _settings
from backend.integrations.local_asr import load_recognizer


FRAME_MS = 40
ASR_RATE = 16000

# The program is constant. Text is supplied as UTF-8 data on standard input;
# Speak(string) consumes plain text rather than SSML or PowerShell commands.
SPEECH_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
$stream = New-Object IO.MemoryStream
try {
    $voices = @($speaker.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'zh' })
    if ($voices.Count -eq 0) { [Console]::Error.Write('NO_ZH_VOICE'); exit 2 }
    $voice = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'zh-CN' } | Select-Object -First 1
    if ($null -eq $voice) { $voice = $voices[0] }
    $speaker.SelectVoice($voice.VoiceInfo.Name)
    $rate = [int][Console]::In.ReadLine()
    $text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadToEnd()))
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo($rate,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
    $speaker.SetOutputToAudioStream($stream,$format)
    $speaker.Speak($text)
    [Console]::Write([Convert]::ToBase64String($stream.ToArray()))
} finally {
    $speaker.Dispose()
    $stream.Dispose()
}
'''


def synthesize(text, rate):
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise ValueError('标准答复应包含 1 至 2000 个字符，请拆分过长话术。')
    shell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    request = str(rate).encode('ascii') + b'\n' + base64.b64encode(text.encode('utf-8'))
    result = subprocess.run(
        [str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-STA', '-Command', SPEECH_SCRIPT],
        input=request, capture_output=True, timeout=28,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if result.returncode:
        if b'NO_ZH_VOICE' in result.stderr:
            raise RuntimeError('本机没有可用的中文桌面语音。请配置 Windows 中文语音后重试。')
        raise RuntimeError('Windows 中文语音合成失败。请检查本机语音包及输出采样率。')
    pcm = base64.b64decode(result.stdout, validate=True)
    if not pcm or len(pcm) % 2:
        raise RuntimeError('Windows 语音引擎没有生成有效的 PCM 音频。')
    return pcm


def _recognize(pcm, settings):
    url = 'data:audio/wav;base64,' + base64.b64encode(_mono_wav(pcm, ASR_RATE)).decode('ascii')
    return _complete({
        'model': 'qwen3-asr-flash', 'stream': False,
        'asr_options': {'enable_itn': False},
        'messages': [{'role': 'user', 'content': [
            {'type': 'input_audio', 'input_audio': {'data': url}}
        ]}]
    }, settings)


def _sound():
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise RuntimeError('需要可用的 sounddevice / PortAudio 和 Windows 音频设备。') from exc
    return sounddevice


def _rate(sd, device, direction):
    check = sd.check_input_settings if direction == 'input' else sd.check_output_settings
    default = int(round(sd.query_devices(device)['default_samplerate']))
    for rate in dict.fromkeys((ASR_RATE, default, 48000, 44100)):
        if not 8000 <= rate <= 96000:
            continue
        try:
            check(device=device, channels=1, dtype='int16', samplerate=rate)
            return rate
        except sd.PortAudioError:
            continue
    raise ValueError('选定音频设备不支持单声道 PCM，请检查虚拟音频设备配置。')


def _asr_frame(data, rate):
    if rate == ASR_RATE:
        return bytes(data)
    # Each capture block spans precisely 40ms at all ordinary endpoint rates.
    samples = array('h', data)
    count = round(len(samples) * ASR_RATE / rate)
    converted = array('h')
    for i in range(count):
        index, fraction = divmod(i * rate, ASR_RATE)
        index = min(index, len(samples) - 1)
        nxt = min(index + 1, len(samples) - 1)
        converted.append((samples[index] * (ASR_RATE - fraction) + samples[nxt] * fraction) // ASR_RATE)
    return converted.tobytes()


class TurnDetector:
    """Small local gate on the remote-only feed; no input is saved to disk."""

    def __init__(self):
        self.history = deque(maxlen=6)
        self.speech = None
        self.voiced = 0
        self.quiet = 0
        self.generation = 0

    def feed(self, frame):
        values = array('h', frame)
        voiced = bool(values) and sum(abs(v) for v in values) / len(values) >= 180
        if self.speech is None:
            self.history.append(frame)
            self.voiced = self.voiced + 1 if voiced else 0
            if self.voiced >= 2:
                self.generation += 1
                self.speech = bytearray(b''.join(self.history))
                self.history.clear()
                self.quiet = 0
            return None
        self.speech.extend(frame)
        self.quiet = 0 if voiced else self.quiet + 1
        if len(self.speech) > ASR_RATE * 2 * 35:
            self.speech = None
            self.history.clear()
            self.voiced = self.quiet = 0
            raise RuntimeError('单次讲话超过 35 秒，或来话音轨持续有噪声。')
        if self.quiet < 15:
            return None
        completed = bytes(self.speech)
        self.speech = None
        self.voiced = 0
        return self.generation, completed

    def finish(self):
        """Run only after the audio source closes, never pad a cut-off turn as silence."""
        if self.speech is None:
            return None
        tail = bytes(self.speech)
        self.speech = None
        return tail


class GuidedAgent:
    """All worker callbacks must be thread-safe. The caller owns consent/evidence in its database.

    A plan contains text, row, and optional end / declined flags. authorize(plan)
    is invoked ONCE immediately before each eligible playback. still_current(plan)
    is read-only, for in-flight revision/assignment checks. can_process() must also
    verify the call is active and has consent for AI and cloud processing.
    """

    def __init__(self, caller_input_id, reply_output_id, on_status, key=None, workspace_id=None,
                 *, get_initial, get_reply, authorize, can_process, on_decline=None,
                 still_current=None, on_handoff=None, on_phase=None, on_played=None, render_voice=None,
                 asr_provider='dashscope', rtc=None, on_interrupted=None,
                 on_captured_request=None, disconnected=None, on_review=None):
        self.source = caller_input_id
        self.sink = reply_output_id
        self.on_status = on_status
        self.key = key
        self.workspace = workspace_id
        self.asr_provider = asr_provider
        self.rtc = rtc
        self.get_initial = get_initial
        self.get_reply = get_reply
        self.authorize = authorize
        self.can_process = can_process
        self.still_current = still_current or (lambda plan: True)
        self.on_decline = on_decline
        self.on_handoff = on_handoff
        self.on_phase = on_phase or (lambda phase: None)
        self.on_played = on_played
        self.on_interrupted = on_interrupted
        self.on_captured_request = on_captured_request
        self.on_review = on_review
        self.review_failed = threading.Event()
        self.recognizing = None
        self.local_vad = TurnDetector() if rtc else None
        self.local_last = None
        self.disconnected = disconnected or (lambda: False)
        self.render_voice = render_voice
        self.ended = threading.Event()
        self.thread = None
        self.turns = queue.Queue(maxsize=3)
        self.vad = TurnDetector()
        self.audio_error = ''

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive() and not self.ended.is_set()

    def start(self):
        if self.thread is not None or self.ended.is_set():
            raise RuntimeError('本次语音会话已使用。')
        if not self.can_process():
            raise ValueError('当前通话或客户授权已失效。')
        if any(type(id_) is not int or id_ < 0 for id_ in (self.source, self.sink)):
            raise ValueError('请分别选择客户音轨输入与坐席回放输出。')
        sd = _sound()
        self.input_rate = _rate(sd, self.source, 'input')
        self.output_rate = _rate(sd, self.sink, 'output')
        if self.asr_provider == 'local':
            recognize = load_recognizer()
        elif self.asr_provider == 'dashscope':
            settings = _settings(self.key, self.workspace)

            def recognize(pcm):
                return _recognize(pcm, settings)
        else:
            raise ValueError('请选择有效的来话识别方式。')
        self.key = None
        self.thread = threading.Thread(target=self._run, args=(sd, recognize), daemon=True)
        self.thread.start()

    def stop(self):
        self.ended.set()
        if self.rtc:self.rtc.close()

    def _capture(self, data, frames, timing, status):
        if self.ended.is_set():
            return
        try:
            if status and status.input_overflow:
                raise RuntimeError('客户输入发生丢音。')
            pcm=_asr_frame(data,self.input_rate)
            if self.rtc:
                # The phone can hang up before RTC echoes its final input frames.
                local_turn = self.local_vad.feed(pcm)
                if local_turn:self.local_last = local_turn[1]
                if self.rtc.ready.is_set():self.rtc.publish_customer(pcm)
            else:self._customer_frame(pcm)
        except (queue.Full, RuntimeError) as exc:
            self.audio_error = str(exc) or '多段客户讲话尚未处理。'
            self.stop()

    def _customer_frame(self,pcm):
        if self.ended.is_set():return
        item=self.vad.feed(pcm)
        if item is not None:self.turns.put_nowait(item)

    def _check_active(self):
        if self.ended.is_set():
            return False
        if self.rtc:self.rtc.check()
        if not self.can_process():
            raise RuntimeError('通话或当次授权已结束。')
        return True

    def _wait_for_result(self, function, *args, captured=False):
        """Release local audio promptly on stop even when a dispatched provider request is slow."""
        result = queue.Queue(maxsize=1)

        def work():
            if self.ended.is_set() and not captured:
                return
            try:
                value = function(*args)
            except Exception as exc:
                if captured:self.review_failed.set()
                result.put((False, exc))
            else:
                if captured and not value:self.review_failed.set()
                result.put((True, value))

        worker = threading.Thread(target=work, daemon=True)
        if captured:self.recognizing = worker
        worker.start()
        while not self.ended.is_set():
            if self.rtc:self.rtc.check()
            try:
                succeeded, value = result.get(timeout=.08)
            except queue.Empty:
                continue
            if self.ended.is_set():
                return None
            if not succeeded:
                raise value
            return value
        return None

    def _recognize_turn(self, recognize, pcm):
        if self.ended.is_set() or not self.can_process():
            if not self.on_captured_request:
                return None
            # Only local ASR may start after hangup.
            if self.asr_provider != 'local':
                recognize = load_recognizer()
        text = recognize(pcm)
        if text and self.on_captured_request and self.on_captured_request(text):
            raise RuntimeError('客户要求停止联系或撤回处理同意。')
        return text

    def _review_last_turns(self, recognize):
        """Close the post-call gate only after the in-flight and buffered turns settle."""
        if self.recognizing:
            self.recognizing.join(timeout=2)
            if self.recognizing.is_alive():self.review_failed.set()
        buffered = []
        while not self.turns.empty():
            buffered.append(self.turns.get_nowait()[1])
        # Keep a cut-off turn blocked even if the recognizer returns ordinary
        # words. Its missing ending might have changed the customer's intent.
        tail = self.vad.finish()
        if self.local_vad:
            if self.local_last:buffered.append(self.local_last)
            tail = self.local_vad.finish() or tail
        if tail:
            self.review_failed.set()
            buffered.append(tail)
        for pcm in buffered:
            try:
                if not self._recognize_turn(recognize, pcm):
                    self.review_failed.set()
            except Exception:
                self.review_failed.set()
        if self.on_review:
            self.on_review(not (self.review_failed.is_set() or self.audio_error))

    def _speak(self, output, plan, generation):
        if not self._check_active():
            return
        if not plan:
            raise RuntimeError('目前没有可播报的已批准答复。')
        if plan.get('declined'):
            if self.on_decline:
                self.on_decline()
            raise RuntimeError('已收到明确拒绝营销联系的答复，请人工核对并结束通话。')
        if generation != self.vad.generation:
            if plan.get('end'):
                raise RuntimeError('请核对客户的新问题。')
            self.on_phase('interrupted')
            return
        self.on_phase('synthesizing')
        rate=ASR_RATE if self.rtc else self.output_rate
        pcm = self._wait_for_result(self.render_voice, plan, rate) if self.render_voice else self._wait_for_result(synthesize, plan['text'], rate)
        if not self._check_active() or generation != self.vad.generation:
            if plan.get('end') and not self.ended.is_set():
                raise RuntimeError('请核对客户的新问题。')
            if not self.ended.is_set():
                self.on_phase('interrupted')
            return
        if not self.authorize(plan):
            raise RuntimeError('播报前复核未通过，可能有调价、停用或客户分配变化。')
        block_bytes = self.output_rate * 2 * FRAME_MS // 1000
        if self.rtc:
            def cancelled():
                if not self._check_active() or generation!=self.vad.generation:return True
                if not self.still_current(plan):raise RuntimeError('播报依据已变化，已停止 RTC 回话。')
                return False
            blocks=self.rtc.reply_blocks(pcm,self.output_rate,cancelled)
        else:
            blocks=(pcm[i:i+block_bytes] for i in range(0,len(pcm),block_bytes))
        next_check = 0
        completed = False
        try:
            for index,block in enumerate(blocks):
                if self.ended.is_set() or generation != self.vad.generation:
                    if plan.get('end') and not self.ended.is_set():
                        raise RuntimeError('客户已打断结束提示。')
                    if not self.ended.is_set():
                        self.on_phase('interrupted')
                    return
                if time.monotonic() >= next_check:
                    if not self._check_active():
                        return
                    if not self.still_current(plan):
                        raise RuntimeError('播报中的产品资料或分配已更新，已截断这段语音。')
                    next_check = time.monotonic() + .2
                if index==0:output.start()
                output.write(block)
                if index == 0:
                    self.on_phase('speaking')
            if self.ended.is_set() or generation!=self.vad.generation:
                if not self.ended.is_set():self.on_phase('interrupted')
                return
            output.stop()  # Drain the phone return device, including audio received through RTC.
            if (self.on_played and self._check_active() and generation == self.vad.generation
                    and self.still_current(plan)):
                self.on_played(plan)
                completed = True
        finally:
            try:
                if self.on_interrupted and not completed:self.on_interrupted(plan)
            finally:
                try:blocks.close()
                finally:
                    if output.active:output.abort()
        if plan.get('end'):
            raise RuntimeError('本轮标准答复已完成。')

    def _run(self, sd, recognize):
        message = '标准答复语音已停止。'
        try:
            if not self._check_active():
                return
            with sd.RawInputStream(device=self.source, channels=1, dtype='int16',
                                   samplerate=self.input_rate, blocksize=self.input_rate * FRAME_MS // 1000,
                                   callback=self._capture):
                output = sd.RawOutputStream(device=self.sink, channels=1, dtype='int16',
                                            samplerate=self.output_rate, latency='low')
                try:
                    if self.rtc:
                        self.on_status('已打开手机音频端点，正在连接火山 RTC 纯音频房间。')
                        self.rtc.open(self._customer_frame,self.can_process)
                        self.on_status('电话端和 AI 端均已开始接收 RTC 音频。')
                    self._speak(output, self.get_initial(), 0)
                    if not self.ended.is_set(): self.on_phase('listening')
                    self.on_status('正在听取客户问题，匹配本客户已批准的答复。')
                    while self._check_active():
                        try:
                            generation, pcm = self.turns.get(timeout=.4)
                        except queue.Empty:
                            continue
                        self.on_phase('recognizing')
                        text = self._wait_for_result(self._recognize_turn, recognize, pcm, captured=True)
                        if not self._check_active():
                            break
                        if not text:
                            raise RuntimeError('本轮没有识别出可核对的问题。')
                        self._speak(output, self.get_reply(text), generation)
                        if not self.ended.is_set(): self.on_phase('listening')
                finally:
                    output.close()
        except Exception as exc:
            if not self.ended.is_set():
                reason = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__
                message = f'请人工接手。{reason}'
        finally:
            self.stop()
            notice = '请人工接手。' + self.audio_error if self.audio_error else message
            if self.on_handoff and notice.startswith('请人工接手。'):
                self.on_handoff(notice)
            self.on_status(notice)
            if self.on_captured_request or self.on_review:
                self._review_last_turns(recognize)
