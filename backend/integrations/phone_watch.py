"""Observe one ADB-initiated cellular call through the live Android Telecom roster."""
import re
import threading
import time
from dataclasses import dataclass

from backend.integrations import android_phone
from backend.storage.store import normalize_phone


@dataclass(frozen=True)
class Observation:
    state: str
    detail: str
    can_hang_up: bool = False
    binding: str = ''


@dataclass(frozen=True)
class _Call:
    ident: str
    state: str
    handle: str
    cellular: bool
    conference: bool


def _calls(text):
    """AOSP CallsManager.dump prints mCalls then mCallAudioManager; no history is consulted."""
    lines = text.expandtabs().splitlines()
    managers = [i for i,line in enumerate(lines) if line.strip() == 'CallsManager:']
    if len(managers) != 1:
        raise ValueError('无法读取可识别的 Telecom 当前通话列表。')
    start = managers[0]+1
    while start<len(lines) and not lines[start].strip(): start+=1
    if start>=len(lines) or lines[start].strip()!='mCalls:':
        raise ValueError('手机未提供 Telecom 当前通话列表。')
    indent = len(lines[start])-len(lines[start].lstrip())
    calls, pending = [], False
    for line in lines[start+1:]:
        value = line.strip()
        if not value: continue
        depth = len(line)-len(line.lstrip())
        if depth==indent and value=='mCallAudioManager:':
            if len({c.ident for c in calls})!=len(calls):
                raise ValueError('手机返回了重复的通话标识。')
            return calls,pending
        if depth==indent and value.startswith(('mPendingCall:', 'mPendingRedirectedOutgoingCallInfo:',
                                               'mPendingUnredirectedOutgoingCallInfo:')):
            pending=True
            continue
        if depth<=indent or pending or not value.startswith('[Call '):
            raise ValueError('手机返回了未知的当前通话结构。')
        ident=re.match(r'\[Call id=(TC@[\w.-]+),\s*state=([A-Z_]+),',value)
        handle=re.search(r',\s*handle=([^,]*),',value)
        children=re.search(r'\bchilds\((\d+)\)',value)
        parent=re.search(r'\bhas_parent\((true|false)\)',value)
        if not all((ident,handle,children,parent)):
            raise ValueError('手机未提供足够的本通识别字段。')
        target=value.partition('tpac=')[2].partition(', cmgr=')[0]
        cellular=bool(re.search(r'\bcom\.android\.phone/[^,}\s]*TelephonyConnectionService\b',target))
        calls.append(_Call(ident[1],ident[2],handle[1].strip(),cellular,
                           children[1]!='0' or parent[1]=='true'))
    raise ValueError('手机状态快照不完整。')


def _address(handle,number):
    if not handle.startswith('tel:'):return 'unknown'
    value=handle[4:]
    if normalize_phone(value)==number:return 'match'
    masked=re.sub(r'[\s()\-]','',value)
    if any(c in masked for c in '*xX•') and re.fullmatch(r'[\d+xX*•]+',masked):
        # Some devices preserve a suffix or country code; reject a visible mismatch.
        mask=r'\d*'.join(re.escape(p) for p in re.split(r'[*xX•]+',masked))
        return 'masked' if any(re.fullmatch(mask,n) for n in (number,'86'+number,'+86'+number,'0086'+number)) else 'different'
    return 'different'


class TelecomWatch:
    """A single-use watch. A masked binding requires a dedicated otherwise idle phone."""
    def __init__(self,phone,number):
        self.phone=phone
        self.number=normalize_phone(number)
        if self.number is None:raise ValueError('号码格式无效。')
        self.lock=threading.RLock()
        self.armed_at=None
        self.sent_at=None
        self.ident=None
        self.binding=''
        self.missing=0
        self.terminal=None
        self.hangup_sent=False
        self.was_active=False
        self.last_seen=None

    def _snapshot(self):
        start=time.monotonic()
        text=android_phone.current_telecom_calls(self.phone)
        if time.monotonic()-start>4:
            raise ValueError('手机状态回报延迟，无法用于自动控制。')
        return _calls(text)

    def _latch(self,state,detail):
        self.terminal=Observation(state,detail,binding=self.binding)
        return self.terminal

    def arm(self):
        """Take the quiet baseline immediately before transmitting ACTION_CALL."""
        with self.lock:
            if self.sent_at is not None or self.terminal:
                return self.terminal or Observation('ambiguous','本次拨号已经发起。')
            self.armed_at=None
            try:calls,pending=self._snapshot()
            except (ValueError,RuntimeError,OSError):
                return Observation('unavailable','无法确认手机空闲，需在手机上核对。')
            if calls or pending:return Observation('ambiguous','手机还有其他通话或待处理呼叫。')
            self.armed_at=time.monotonic()
            return Observation('ready','已确认目标手机当前空闲。')

    def dispatched(self):
        """Called once after the same serial's dial command returned successfully."""
        with self.lock:
            if self.sent_at is not None:return
            now=time.monotonic()
            self.sent_at=now
            if self.armed_at is None or now-self.armed_at>15:
                self._latch('unavailable','缺少紧邻拨号的手机空闲快照。')

    def poll(self):
        with self.lock:
            if self.terminal:return self.terminal
            if self.sent_at is None:return Observation('unavailable','尚未核实本次拨号指令。')
            if self.last_seen is not None and time.monotonic()-self.last_seen>15:
                return self._latch('unavailable','手机状态监测连续性已中断，需在手机上核对。')
            try:calls,pending=self._snapshot()
            except (ValueError,RuntimeError,OSError):
                self.missing=0
                return Observation('unavailable','手机当前状态不可读，请核对设备。',binding=self.binding)
            if len(calls)>1 or (pending and calls):
                return self._latch('ambiguous','手机出现多路或待处理呼叫，需人工核对。')
            if self.ident is None and time.monotonic()-self.sent_at>15:
                return self._latch('unavailable','未在本次拨号窗口内确认目标出局通话。')
            if not calls:
                if self.ident:
                    self.missing=0 if pending else self.missing+1
                    if self.missing>=2:return self._latch('ended','本通标识已连续两次从手机当前通话列表消失。')
                return Observation('waiting','等待手机确认本通状态。',binding=self.binding)
            if self.missing:
                return self._latch('ambiguous','手机上的通话曾经消失又重新出现，需核对是否仍是本通。')
            call=calls[0]
            if call.conference or (self.ident and self.ident!=call.ident):
                return self._latch('ambiguous','手机上的通话标识已变化或进入了多方通话。')
            address=_address(call.handle,self.number)
            if address=='different' or call.state in ('RINGING','SIMULATED_RINGING','PULLING','ANSWERED'):
                return self._latch('ambiguous','手机当前呼叫与本次拨号不符。')
            if not self.ident:
                if call.state in ('NEW','CONNECTING','SELECT_PHONE_ACCOUNT'):
                    return Observation('waiting','手机正在准备拨号或等待选卡。')
                if call.state!='DIALING' or not call.cellular or address not in ('match','masked'):
                    return self._latch('unavailable','未取得唯一新蜂窝出局呼叫的拨号证据。')
                self.ident=call.ident
                self.binding='number' if address=='match' else 'fresh_outgoing'
            self.last_seen=time.monotonic()
            if self.was_active and call.state=='DIALING':
                return self._latch('ambiguous','本通已接通后重新出现拨号状态，请核对手机。')
            if call.state in ('DISCONNECTED','ABORTED'):
                return self._latch('ended','手机已报告本通结束。')
            if not call.cellular or address=='unknown':
                return self._latch('unavailable','本通蜂窝账号或号码标识不可核对。')
            if call.state=='DISCONNECTING':
                return Observation('disconnecting','手机正在结束本通。',binding=self.binding)
            if call.state in ('ON_HOLD','HOLDING'):
                return Observation('held','本通处于保持状态。',binding=self.binding)
            if call.state not in ('ACTIVE','DIALING'):
                return self._latch('unavailable','本通状态暂不支持自动控制。')
            active=call.state=='ACTIVE'
            self.was_active |= active
            return Observation('active' if active else 'dialing','手机已报告本通接通。' if active else '手机已报告正在拨号。',
                               not self.hangup_sent,self.binding)

    def hang_up(self,expected_state=None):
        """Guard Android's global end-call key against a stale or substituted call."""
        with self.lock:
            if expected_state not in (None,'dialing'):
                raise ValueError('挂机条件无效。')
            if self.hangup_sent:raise ValueError('已提交挂机请求，请等待手机确认。')
            android_phone.connected_phone(self.phone[1])
            state=self.poll()
            if not state.can_hang_up:raise ValueError('未能重新确认本机唯一的本通呼叫，已停止自动挂机。')
            if expected_state=='dialing' and state.state=='active':
                return False
            self.hangup_sent=True  # Even a timeout can mean Android accepted the key.
            android_phone.end_current_call(self.phone)
            return True
