"""Audio-only Volcengine RTC between the SIM phone gateway and the voice worker."""
import base64
import hashlib
import hmac
import queue
import secrets
import struct
import threading
import time
from datetime import datetime, timedelta, timezone


RATE = 16000
FRAME = 640  # 40 ms of mono PCM
FREE_MINUTES = 10000
CHINA = timezone(timedelta(hours=8))


def billing_month(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, CHINA).strftime('%Y-%m')


def usage(store, app_id):
    with store._db() as db:
        row=db.execute('SELECT minutes FROM rtc_usage WHERE app_id=? AND month=?',(app_id,billing_month())).fetchone()
    return row[0] if row else 0


def reserve_minute(store, app_id, month, limit):
    # Both the phone participant and the agent participant consume room time.
    # Reserve before joining/continuing; a restart cannot reset the counter.
    if not 2<=limit<=FREE_MINUTES or month!=billing_month():
        raise ValueError('本月 RTC 预算不可用，请核对分配额度。')
    with store._db(write=True) as db:
        db.execute('INSERT OR IGNORE INTO rtc_usage VALUES(?,?,0)',(app_id,month))
        updated=db.execute('UPDATE rtc_usage SET minutes=minutes+2 WHERE app_id=? AND month=? AND minutes+2<=?',
                           (app_id,month,limit)).rowcount
        if not updated:
            raise ValueError('本机分配的 RTC 免费分钟已用尽。')
        return db.execute('SELECT minutes FROM rtc_usage WHERE app_id=? AND month=?',(app_id,month)).fetchone()[0]


def room_token(app_id, key, room, uid, issued, expiry):
    # Volcengine RTC AccessToken v001: little-endian, sorted privilege map, HMAC-SHA256.
    def field(data):
        return struct.pack('<H',len(data))+data
    message=struct.pack('<III',secrets.randbelow(99999999)+1,issued,expiry)+field(room.encode())+field(uid.encode())
    # PrivPublishStream expands into audio/video/data sub-privileges in the official generator.
    # The clients themselves publish and subscribe AUDIO only.
    message+=struct.pack('<H',5)+b''.join(struct.pack('<HI',p,expiry) for p in range(5))
    signature=hmac.new(key.encode(),message,hashlib.sha256).digest()
    return '001'+app_id+base64.b64encode(field(message)+field(signature)).decode('ascii')


def _fingerprint(pcm):
    import numpy as np
    signal=np.frombuffer(pcm,dtype='<i2').astype(np.float32)
    frames=signal[:len(signal)//160*160].reshape(-1,160)
    # Compare syllable timing and voice-band spectra of the decoded phone leg, not RTP send timing.
    energy=np.sqrt(np.mean(frames*frames,axis=1))
    bands=np.abs(np.fft.rfft(frames*np.hanning(160),axis=1))
    levels=[np.linalg.norm(bands[:,lo:hi],axis=1) for lo,hi in ((1,4),(4,8),(8,14),(14,22),(22,34),(34,56))]
    return np.column_stack((energy,*levels))


def returned_in_full(reference, returned):
    """Fail closed on silence, missing ends, or a substantially different received utterance."""
    import numpy as np
    if len(reference)<5 or len(returned)<len(reference):return False
    energy=float(reference[:,0].max())
    if energy<12:return False
    a=reference[:,0] / energy
    b=returned[:,0] / max(12,float(returned[:,0].max()))
    # The physical gateway might have received some initial jitter-buffer silence.
    best=-1.0
    for lag in range(min(len(b)-len(a),400)+1):
        candidate=b[lag:lag+len(a)]
        sim=float(np.dot(a,candidate)/(np.linalg.norm(a)*np.linalg.norm(candidate)+1e-8))
        if sim>best:best,offset=sim,lag
    if best<.85:return False
    aligned=b[offset:offset+len(a)]
    voiced=np.flatnonzero(a>.08)
    for edge in (voiced[0],voiced[-1]):
        window=aligned[max(0,edge-3):edge+4]
        if float(window.max())<.18*a[edge]:return False
    holes=(a>.12)&(aligned<.12*a)
    if len(holes)>=8 and np.any(np.convolve(holes.astype('int8'),np.ones(8,dtype='int8'),'valid')==8):return False
    decoded=returned[offset:offset+len(a),1:]
    for i in range(0,len(a),25):
        x,y=a[i:i+25],aligned[i:i+25]
        if float(x.max())>.09:
            if float(y.max())<.035 or np.dot(x,y)<.65*np.linalg.norm(x)*np.linalg.norm(y):return False
            expected=reference[i:i+25,1:].sum(axis=0)
            actual=decoded[i:i+25].sum(axis=0)
            if np.dot(expected,actual)<.83*np.linalg.norm(expected)*np.linalg.norm(actual):return False
    return True


class RtcMedia:
    def __init__(self,store,app_id,key,limit,transmit):
        if len(app_id)!=24 or not app_id.isascii() or not app_id.isalnum() or not key:
            raise ValueError('请在设备设置填写 RTC AppID（24 位）和 AppKey。')
        self.store,self.app_id,self.key,self.limit=store,app_id,key,limit
        self.month=billing_month()
        self.ready=threading.Event()
        self.closed=threading.Event()
        self.mutex=threading.RLock()
        self.outgoing=queue.Queue(maxsize=40)
        self.failure=''
        self.transmit=transmit
        self.session_id=secrets.token_hex(16)
        self.joined=False
        self.turn=None
        self.receive_customer=None
        self.last_frame=0.

    def check(self):
        if self.failure:raise RuntimeError(self.failure)
        if self.closed.is_set():raise RuntimeError('RTC 音频已结束。')
        if self.last_frame and time.monotonic()-self.last_frame>7:
            self._fail('RTC 来话通道失去音频，请坐席接手。')
            raise RuntimeError(self.failure)

    def _fail(self,why):
        with self.mutex:
            if self.closed.is_set():return
            self.failure=why
            self.close()

    def open(self,receive_customer,permitted):
        with self.mutex:
            self.check()
            if not permitted():raise ValueError('本通 RTC 授权已失效。')
            used=reserve_minute(self.store,self.app_id,self.month,self.limit)
            now=int(time.time())
            # Tokens cannot live beyond this workstation's remaining assigned room time.
            today=datetime.fromtimestamp(now,CHINA)
            month_end=(today.replace(day=28,hour=0,minute=0,second=0,microsecond=0)+timedelta(days=4)).replace(day=1)
            expires=min(now+86400,now+((self.limit-used)//2+1)*60,int(month_end.timestamp()))
            self.expiry=time.monotonic()+expires-now
            room='c'+secrets.token_hex(16)
            token={role:room_token(self.app_id,self.key,room,role,now,expires) for role in ('phone','agent')}
            self.key=None
            self.receive_customer=receive_customer
            self.joined=True
            self.transmit(dict(type='join',sessionId=self.session_id,appId=self.app_id,room=room,tokens=token))
            threading.Thread(target=self._write,daemon=True).start()
            threading.Thread(target=self._meter,args=(permitted,),daemon=True).start()
        if not self.ready.wait(20):self._fail('RTC 入房超时，请核对 AppID、AppKey 与网络。')
        self.check()

    def _meter(self,permitted):
        next_reservation=time.monotonic()+58
        while not self.closed.wait(.4):
            if time.monotonic()>=self.expiry-1:
                self._fail('本次 RTC 免费额度或令牌有效期已到，请坐席接手。');return
            try:
                if not permitted():
                    self._fail('本通授权已结束，RTC 已退房。');return
                if time.monotonic()>=next_reservation:
                    reserve_minute(self.store,self.app_id,self.month,self.limit)
                    next_reservation+=58
            except Exception:
                self._fail('RTC 预算不足、账期已变或用量登记失败，请坐席接手。')
                return

    def _send(self,msg):
        self.check()
        try:self.outgoing.put_nowait(msg)
        except queue.Full:
            self._fail('RTC 音频发送延迟过大，请坐席接手。')
            raise RuntimeError(self.failure) from None

    def _write(self):
        try:
            while not self.closed.is_set():
                try:msg=self.outgoing.get(timeout=.08)
                except queue.Empty:continue
                if not self.closed.is_set():self.transmit(dict(sessionId=self.session_id,**msg))
        except (OSError,ValueError,RuntimeError):
            self._fail('RTC 媒体通道已断开。')

    def accept(self,msg):
        if self.closed.is_set():return
        try:
            kind=msg['type']
            if kind=='ready':
                self.last_frame=time.monotonic();self.ready.set()
            elif kind=='error':
                self._fail('RTC 入房、订阅或传输失败，请核对凭证与网络。')
            elif kind=='audio' and self.ready.is_set():
                if len(msg['pcm'])!=1708:raise ValueError('frame length')
                pcm=base64.b64decode(msg['pcm'],validate=True)
                if len(pcm)!=FRAME*2:raise ValueError('frame')
                if msg['to']=='agent':
                    self.last_frame=time.monotonic();self.receive_customer(pcm)
                elif msg['to']=='phone':
                    turn=self.turn
                    if turn and turn[0]==msg.get('turn'):turn[1].put_nowait(pcm)
            elif kind=='sent':
                turn=self.turn
                if turn and turn[0]==msg.get('turn'):turn[2].set()
        except (KeyError,TypeError,ValueError,OSError,queue.Full):
            self._fail('RTC 媒体中断或缓冲区溢出。')

    def publish_customer(self,pcm):
        self._send(dict(type='input',pcm=base64.b64encode(pcm).decode('ascii')))

    def reply_blocks(self,pcm,output_rate,cancelled):
        import numpy as np
        key=secrets.token_hex(8)
        received=queue.Queue(maxsize=60)
        sent=threading.Event()
        self.turn=(key,received,sent)
        reference=_fingerprint(pcm)
        observed=[]
        timeout=time.monotonic()+len(pcm)/(2*RATE)+8
        try:
            self._send(dict(type='reply',turn=key,pcm=base64.b64encode(pcm).decode('ascii')))
            while time.monotonic()<timeout:
                self.check()
                if cancelled():return
                try:frame=received.get(timeout=.08)
                except queue.Empty:continue
                observed.extend(_fingerprint(frame))
                if output_rate!=RATE:
                    x=np.frombuffer(frame,'<i2')
                    frame=np.interp(np.arange(output_rate//25)*RATE/output_rate,np.arange(len(x)),x).round().astype('<i2').tobytes()
                yield frame
                if sent.is_set() and len(observed)>=len(reference) and returned_in_full(reference,np.asarray(observed)):
                    return
            raise RuntimeError('电话端未收到可核实的完整 RTC 语音，请人工确认。')
        finally:
            self.turn=None
            if not self.closed.is_set():self._send(dict(type='abort',turn=key))

    def close(self):
        with self.mutex:
            if self.closed.is_set():return
            self.closed.set();self.ready.set();self.turn=None;self.key=None
            if self.joined:self.transmit(dict(type='stop',sessionId=self.session_id))
