"""In-app simulated call for testing: voice in, voice out, no phone line.

The session reuses the article dialogue and playback receipts. With an explicitly
provided Live session it can send simulated utterances for remote processing.
The greeting and fallback speech are then synthesised locally.

Nothing here writes customer data: turns stay in memory and only the workbench
log records that a simulation ran.
"""
import base64
import binascii
from array import array
import sys
import threading
import time
import uuid

from backend.integrations import voices
from backend.dialogue.article_dialogue import ArticleDialogue

RATE = 16000          # Capture and recognition rate.
PLAYBACK_RATE = 24000  # Replies are played back wider than the capture rate so the voice is not muffled.
MAX_SECONDS = 20
MAX_PCM = RATE * 2 * MAX_SECONDS  # 16 kHz mono int16
MAX_TEXT = 500
PHASES = ('ringing', 'listening', 'thinking', 'speaking', 'ended')
REASONS = {
    'agent_hangup': '坐席挂断',
    'customer_hangup': '客户挂断',
    'completed': '本通任务已完成',
    'handoff': '已转人工接手',
    'stopped': '客户表示不需要继续',
    'declined': '客户要求停止后续联系',
    'withdrawn': '客户撤回本次处理同意',
    'error': '模拟通话异常结束',
}


class SimCall:
    """One repeatable simulated call driven by the workbench."""

    def __init__(self, article, params, *, customer_name='', voice_id=voices.DEFAULT, voice_provider='local',
                 voice_key='', lookup=None, recognize=None, synthesize=None, live_session=None, is_current=lambda: True,
                 log=lambda *args, **kwargs: None, notify=lambda *args, **kwargs: None):
        self.article = dict(article)
        self.customer_name = customer_name
        self._live_session = live_session
        self.voice_id = voice_id
        self.voice_provider, self.voice_key = ('local', '') if live_session is not None else (voice_provider, voice_key)
        self._recognize = recognize
        self._synthesize = synthesize or voices.synthesize
        self._is_current = is_current
        self._log = log
        self._notify = notify
        self._lock = threading.RLock()
        self.session_id = uuid.uuid4().hex
        self.started = time.time()
        self.state = 'ringing'
        self.phase = 'ringing'
        self.ended_reason = ''
        self.turns = []
        self.clip = None
        self._clips = set()  # Every token this session issued, so stale receipts are told apart from unknown ones.
        self.dialogue = ArticleDialogue(article, params, customer_name=customer_name,
                                        is_current=self._alive, lookup=None if live_session is not None else lookup)

    # ---- state -------------------------------------------------------
    def _alive(self):
        return self.state != 'ended' and bool(self._is_current())

    def _require(self, *states):
        if self.state == 'ended':
            raise ValueError('模拟通话已结束，请重新发起。')
        if states and self.state not in states:
            raise ValueError('当前模拟通话状态不支持该操作。')

    def snapshot(self):
        with self._lock:
            return dict(
                session_id=self.session_id, state=self.state, phase=self.phase,
                ended_reason=self.ended_reason, ended_label=REASONS.get(self.ended_reason, ''),
                customer_name=self.customer_name, voice_id=self.voice_id, gemini_live=self._live_session is not None,
                article=dict(id=self.article['id'], title=self.article['title'], version=self.article['version'],
                             purpose=self.article['purpose']),
                turns=[dict(turn_id=t['turn_id'], question=t['question'], text=t['text'], kind=t['kind'],
                            citations=t['citations'], at=t['at'], heard=t.get('heard', ''),
                            spoken=t.get('spoken', True)) for t in self.turns],
                clip=dict(token=self.clip['token'], duration=self.clip['duration']) if self.clip else None,
                can_answer=self.state == 'ringing', can_speak=self.state == 'connected' and self.phase != 'thinking',
            )

    # ---- call control ------------------------------------------------
    def answer(self):
        with self._lock:
            self._require('ringing')
            try:
                plan = self.dialogue.initial()
            except Exception:
                self._end('error')
                raise
            if not self.dialogue.authorize(plan, 'voice'):
                self._end('error')
                raise ValueError('文章或授权已变化，模拟通话未能开始。')
            self.state = 'connected'
            self._log('call', f'模拟通话已接通：{self.article["title"]}')
            return self._speak(plan, '')

    def hangup(self, side='agent'):
        if side not in ('agent', 'customer'):
            raise ValueError('请选择挂断方。')
        with self._lock:
            self._require()
            self._interrupt()
            self._end('agent_hangup' if side == 'agent' else 'customer_hangup')
            return self.snapshot()

    def _end(self, reason):
        if self.state == 'ended':
            return
        self.state = 'ended'
        self.phase = 'ended'
        self.ended_reason = reason
        self.clip = None
        if self._live_session is not None:
            try:
                self._live_session.close()
            except Exception:
                # Transport exceptions can contain the handshake URL or customer data.
                pass
        self._log('call', f'模拟通话结束：{REASONS.get(reason, reason)}')
        self._notify('changed', f'模拟通话结束：{REASONS.get(reason, reason)}')

    def _interrupt(self):
        if self.clip:
            self.dialogue.interrupted(self.clip['plan'])
            self.clip = None

    # ---- conversation ------------------------------------------------
    def utter(self, text, heard=''):
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise ValueError('请输入不超过 500 字的模拟客户发言。')
        if self._live_session is not None:
            return self._live_turn(text=text.strip())
        with self._lock:
            self._require('connected')
            self._interrupt()  # A customer speaking over the reply interrupts it, as on a real call.
            self.phase = 'thinking'
            try:
                plan = self.dialogue.reply(text.strip())
            except Exception:
                # The article, the customer record or the consent changed mid-call: stop instead of answering.
                self._end('error')
                raise
            return self._commit(plan, text.strip(), heard)

    def utter_audio(self, pcm, rate=RATE):
        """Recognise one captured utterance, then answer it."""
        samples = self._decode(pcm, rate)
        if self._live_session is not None:
            return self._live_turn(pcm=samples)
        with self._lock:
            self._require('connected')
            self._interrupt()
            self.phase = 'listening'
            if self._recognize is None:
                raise ValueError('本机普通话识别模型不可用，请改用文字输入。')
            try:
                text = (self._recognize(samples) or '').strip()
            except Exception as exc:
                raise ValueError(f'语音识别失败：{exc}') from None
            if not text:
                raise ValueError('未识别到语音，请靠近麦克风重试。')
            return self.utter(text, heard=text)

    def _live_turn(self, **utterance):
        with self._lock:
            self._require('connected')
            if self.phase == 'thinking':
                raise ValueError('请等待上一轮模拟答复完成。')
            self._interrupt()
            if not self._alive():
                self._end('error')
                raise ValueError('文章已变化，模拟通话已结束。')
            self.phase = 'thinking'
        # The workbench can still read state or hang up and close the socket.
        try:
            plan, native_pcm = self._live_session.turn(self.dialogue, **utterance)
            question = plan['question']
            if native_pcm is not None and (
                    not isinstance(native_pcm, (bytes, bytearray)) or not native_pcm or len(native_pcm) % 2):
                raise ValueError
        except Exception:
            with self._lock:
                if self.state == 'ended':
                    raise ValueError('模拟通话已结束，请重新发起。') from None
                self._end('error')
            raise ValueError('Gemini 实时语音未能完成本轮答复，模拟通话已结束。') from None
        with self._lock:
            self._require('connected')
            return self._commit(plan, question, question, native_pcm)

    def _decode(self, pcm, rate):
        if not isinstance(pcm, str) or not pcm:
            raise ValueError('没有收到录音数据。')
        if not isinstance(rate, int) or not 8000 <= rate <= 48000:
            raise ValueError('录音采样率无效。')
        max_bytes = rate * 2 * MAX_SECONDS
        if len(pcm) > 4 * ((max_bytes + 2) // 3):
            raise ValueError(f'录音时长需在 0.1 到 {MAX_SECONDS} 秒之间。')
        try:
            raw = base64.b64decode(pcm, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError('录音数据格式无效。') from None
        if len(raw) * 10 < rate * 2 or len(raw) > max_bytes or len(raw) % 2:
            raise ValueError(f'录音时长需在 0.1 到 {MAX_SECONDS} 秒之间。')
        if rate != RATE:
            raw = _resample(raw, rate, RATE)
        if len(raw) > MAX_PCM:
            raise ValueError(f'录音不能超过 {MAX_SECONDS} 秒。')
        return raw

    def _commit(self, plan, question, heard, native_pcm=None):
        # A withdrawn consent or an explicit opt-out ends the call at once, exactly as a live call does:
        # nothing further is synthesised or played back.
        if plan.get('withdraw') or plan.get('declined'):
            self._end('withdrawn' if plan.get('withdraw') else 'declined')
            return self._finish(plan, question, heard)
        if not self.dialogue.still_current(plan) or not self.dialogue.authorize(plan, 'voice'):
            self._end('error')
            raise ValueError('文章或授权已变化，本轮答复未播报。')
        return self._speak(plan, question, heard, native_pcm)

    def _finish(self, plan, question, heard):
        self.turns.append(dict(turn_id=plan['turn_id'], question=question, text=plan['text'], kind=plan['kind'],
                               citations=[c['paragraph'] for c in plan.get('citations', [])], at=time.time(),
                               heard=heard, spoken=False))
        return self.snapshot()

    def _speak(self, plan, question, heard='', native_pcm=None):
        try:
            pcm = native_pcm if native_pcm is not None else self._synthesize(
                plan['text'], PLAYBACK_RATE, self.voice_id, self.voice_provider, self.voice_key)
        except Exception:
            self.dialogue.interrupted(plan)
            self.phase = 'listening'
            raise
        token = uuid.uuid4().hex
        self.clip = dict(token=token, plan=plan, duration=len(pcm) / (2 * PLAYBACK_RATE), started=None)
        self._clips.add(token)
        self.phase = 'speaking'
        self.turns.append(dict(turn_id=plan['turn_id'], question=question, text=plan['text'], kind=plan['kind'],
                               citations=[c['paragraph'] for c in plan.get('citations', [])], at=time.time(),
                               heard=heard, spoken=True))
        self._notify('activity', '模拟通话正在播报答复。')
        result = self.snapshot()
        result['audio'] = dict(token=token, rate=PLAYBACK_RATE, pcm=base64.b64encode(pcm).decode('ascii'),
                               duration=self.clip['duration'])
        return result

    # ---- playback receipts -------------------------------------------
    def playback(self, token, event):
        if event not in ('check', 'start', 'finish', 'cancel'):
            raise ValueError('播报进度事件无效。')
        with self._lock:
            clip = self.clip
            if not clip or clip['token'] != token:
                # An interrupted, superseded or already finished clip simply reports that it is over.
                if event in ('check', 'cancel') or token in self._clips:
                    return False
                raise ValueError('本次播报已结束。')
            if event == 'check':
                return self._alive()
            if event == 'start':
                if clip['started'] is not None:
                    raise ValueError('播报状态与本次播放进度不符。')
                clip['started'] = time.monotonic()
                self.phase = 'speaking'
                return True
            if event == 'cancel':
                self._interrupt()
                self.phase = 'listening'
                return True
            if clip['started'] is None:
                raise ValueError('播报状态与本次播放进度不符。')
            plan, self.clip = clip['plan'], None
            if not self.dialogue.completed(plan):
                self._end('error')
                raise ValueError('文章或授权已变化，本轮播报未确认。')
            kind = plan['kind']
            if plan.get('declined'):
                self._end('declined')
            elif kind == 'handoff':
                self._end('handoff')
            elif kind == 'stop':
                self._end('stopped')
            elif plan.get('end'):
                self._end('completed')
            else:
                self.phase = 'listening'
            return True


def _resample(raw, source, target):
    """Linear resampling keeps a browser capture usable without extra dependencies."""
    samples = array('h')
    samples.frombytes(raw)
    if sys.byteorder != 'little':
        samples.byteswap()
    count = len(samples) * target // source
    last = len(samples) - 1
    output = array('h')
    for i in range(count):
        left, remainder = divmod(i * last, count - 1)
        start = samples[left]
        end = samples[min(left + 1, last)]
        output.append(int(start + (end - start) * remainder / (count - 1)))
    if sys.byteorder != 'little':
        output.byteswap()
    return output.tobytes()
