"""Private JSON-lines service owned by one Electron main process (no HTTP listener)."""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from ai_service import analyze, transcribe
from catalog import Catalog, _now
from customer_needs import CustomerNeeds
from guided_voice import GuidedAgent
from media import Recorder, devices
from product_dialogue import ProductDialogue
from store import Store

PHASE_LABELS = {
    'idle':'待命', 'preparing':'准备联系', 'dialing':'已拨出，等待接通',
    'connected':'已接通', 'listening':'聆听中', 'thinking':'处理客户问题',
    'speaking':'正在回答', 'handoff':'等待人工接手', 'processing':'处理通话档案',
}
VOICE_EVENTS = {
    'listening':('listening','正在监听本次已授权的客户音轨。'),
    'recognizing':('thinking','收到客户语音，正在识别。'),
    'synthesizing':('thinking','已选定答复，正在合成声音。'),
    'speaking':('speaking','已开始向配置的回话设备播放答复。'),
    'interrupted':('listening','客户插话，本轮答复已中止。'),
}

def data_dir():
    return Path(os.environ.get('CALL_DESK_DATA') or (Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'CustomerCallDesk')).resolve()


@contextmanager
def exclusive_data(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'desktop.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError('此数据目录已有工作台在运行。请关闭另一个工作台后再试。') from None
        yield


def adb_command(args, expected_serial=None):
    adb = shutil.which('adb')
    if not adb:
        raise ValueError('未找到 Android 平台工具 adb，请使用手动拨号或 Windows 电话应用。')
    def run(parts):
        result = subprocess.run([adb, *parts], capture_output=True, text=True, timeout=12,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode or re.search(r'Exception|Error:|Permission Denial', result.stdout + result.stderr, re.I):
            raise RuntimeError('安卓设备拒绝操作。请在手机上核对连接和通话状态。')
        return result.stdout
    connected = [r.split()[0] for r in run(['devices']).splitlines()[1:] if len(r.split()) == 2 and r.split()[1] == 'device']
    if len(connected) != 1 or (expected_serial and expected_serial != connected[0]):
        raise ValueError('请连接唯一一部已授权调试的目标安卓手机。')
    run(['-s', connected[0], 'shell', *args])
    return connected[0]


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('请选择有效的记录。')
    return value


class Service:
    def __init__(self, folder, notify=lambda *args: None):
        self.folder = Path(folder).resolve()
        self.db = Store(self.folder)
        self.catalog = Catalog(self.folder)
        self.profiles = CustomerNeeds(self.folder)
        self.record_dir = self.folder / 'recordings'
        self.record_dir.mkdir(exist_ok=True)
        self.recovered = self.db.recover_interrupted()
        self.notify = notify
        self.config = dict(key=os.getenv('DASHSCOPE_API_KEY', ''), workspace_id=os.getenv('DASHSCOPE_WORKSPACE_ID', ''),
                           caller_device='', agent_device='', input_id=None, output_id=None, auto_analyze=False)
        self.active = self.serial = self.rec = self.bot = None
        self.voice_phase = None
        self.voice_token = None
        self.previews = {}
        self.disposition = None
        self.lock = threading.RLock()
        self.jobs = queue.Queue(maxsize=10)
        self.processing = set()
        self.closed = False
        threading.Thread(target=self._work, daemon=True).start()
        self.db.log('system','工作台已启动。')
        if self.recovered:
            self.db.log('system',f'已将上次未结束的 {self.recovered} 通联系标记为中断。')

    def call(self, op, args):
        if not isinstance(op, str) or not op.isidentifier() or not isinstance(args, dict):
            raise ValueError('请求格式错误。')
        handler = getattr(self, 'op_' + op, None)
        if handler is None:
            raise ValueError('不支持的操作。')
        with self.lock:
            if self.closed:
                raise ValueError('工作台已关闭。')
            return handler(**args)

    def _current(self):
        if self.active is None:
            raise ValueError('请先开始一通联系。')
        return self.db.get_call(self.active)

    def _private_settings(self):
        return {**{k: v for k, v in self.config.items() if k != 'key'}, 'has_key': bool(self.config['key'])}

    def _wav(self, raw, *, must_exist=True):
        if not raw:
            raise ValueError('没有可用的录音。')
        path = Path(raw).resolve()
        if path.parent != self.record_dir or path.suffix.lower() != '.wav' or (must_exist and not path.is_file()):
            raise ValueError('录音不可用或不在本工作台录音目录中。')
        return path

    def op_activity(self):
        day=date.today().isoformat()
        stats,logs=self.db.today_activity(day)
        active=self._current() if self.active else None
        phase = self.voice_phase
        if not phase:
            if active:
                phase='connected' if active['connected_at'] else 'dialing' if active['dialed_at'] else 'preparing'
            else:
                phase='processing' if self.processing else 'idle'
        return {'date':day,'stats':stats,'logs':logs,
                'runtime':{'phase':phase,'label':PHASE_LABELS[phase],'call_id':self.active}}

    def op_snapshot(self):
        activity=self.op_activity()
        with self.db._db() as db:
            calls = [dict(r) for r in db.execute('''SELECT a.id,a.contact_id,a.started_at,a.ended_at,a.outcome,
                a.dialed_at,a.connected_at,a.converted,
                a.recording_consent,(a.recording<>'') AS recording,(a.transcript<>'') AS has_transcript,
                (a.analysis<>'{}') AS has_analysis,c.name,c.phone FROM calls a JOIN contacts c ON a.contact_id=c.id ORDER BY a.id DESC''')]
            products = [dict(r) for r in db.execute('''SELECT e.*, (SELECT count(*) FROM product_faq f WHERE f.product_id=e.product_id AND f.version=e.version) AS questions,
                CASE WHEN starts>? THEN '待生效' WHEN EXISTS(SELECT 1 FROM product_editions n WHERE n.product_id=e.product_id AND n.version>e.version AND n.starts<=?) THEN '已替代'
                WHEN e.status='停用' THEN '已停用' WHEN ends IS NOT NULL AND ends<=? THEN '已过期' ELSE '有效' END AS effective_status
                FROM product_editions e ORDER BY product_id,version DESC''', (_now(),)*3)]
        for product in products:
            product['needs'] = json.loads(product.pop('needs_json'))
        return {**activity,
                'contacts': self.db.contacts(), 'queue': self.db.queue(),
                'calls': calls, 'products': products, 'catalog': self.catalog.counts(),
                'active': self._current() if self.active else None, 'recording': bool(self.rec),
                'bot': bool(self.bot and self.bot.running), 'busy': bool(self.processing), 'processing': sorted(self.processing),
                'disposition': self.disposition, 'settings': self._private_settings(), 'data_dir': str(self.folder), 'recovered': self.recovered}

    def op_import_file(self, kind, path):
        importers = {'contacts': self.db.import_file, 'products': self.catalog.import_products,
                     'profiles': self.profiles.import_file, 'assignments': self.catalog.import_assignments}
        if kind not in importers:
            raise ValueError('选择有效的导入类型。')
        path = Path(path)
        if path.suffix.lower() not in ('.csv', '.xlsx') or not path.is_file():
            raise ValueError('请选择本机 CSV 或 XLSX 文件。')
        result = importers[kind](path)
        self.previews.clear()
        if kind=='contacts':
            message=f"已导入 {result['added']} 位客户，重复 {result['duplicate']} 条，无效 {result['invalid']} 条。"
        elif kind=='products':
            message=f"产品问答导入完成，新增 {result['versions']} 个版本。"
        elif kind=='profiles':
            message=f'已更新 {result} 位客户的初配资料。'
        else:
            message=f"已更新 {result['customers']} 位客户的推荐范围。"
        self.db.log('import',message)
        return result

    def op_preview(self, contact_id, question=None):
        cid = positive(contact_id)
        tags, source, at, pref = self.profiles.get(cid)
        if question is not None and (not isinstance(question, str) or not question.strip() or len(question)>1000):
            raise ValueError('请输入简短的问题。')
        if not question or cid not in self.previews or self.previews[cid].profile != (tags,source,at,pref):
            if len(self.previews)>=64: self.previews.pop(next(iter(self.previews)))
            self.previews[cid] = ProductDialogue(self.db,self.catalog,self.profiles,cid)
            initial = self.previews[cid].initial()
        plan = self.previews[cid].reply(question) if question else initial
        if question:
            self.db.log('preview','已完成一次本地问答预演。',contact_id=cid)
        return {'profile': {'tags':tags,'source':source,'updated_at':at,'preferred':pref}, 'plan':plan}

    def op_profile(self, contact_id, tags, source, preferred=''):
        if isinstance(tags, list): tags = '|'.join(tags)
        self.profiles.set(positive(contact_id), tags, source, preferred)
        self.db.log('profile','已更新客户初配资料。',contact_id=contact_id)
        self.previews.pop(contact_id, None)
        return self.op_preview(contact_id)

    def op_permission(self, contact_id, permission, evidence=''):
        self.db.set_permission(positive(contact_id),permission,evidence)
        self.db.log('permission',{'allowed':'已登记电话营销许可。','pending':'营销许可已设为待确认。','blocked':'已登记停止营销联系。'}[permission],contact_id=contact_id)
        if self.active and permission!='allowed' and self._current()['contact_id']==contact_id:
            self.op_bot_stop()
            self.op_record_stop()
            if permission=='blocked': self.disposition='declined'
        self.previews.pop(contact_id,None)
        return True

    def op_make_queue(self):
        added=self.db.make_queue(300)
        self.db.log('queue',f'已生成今日名单，本次新增 {added} 位客户。')
        return added

    def op_start_call(self, queue_id, mode='manual'):
        if mode not in ('manual','tel','adb'): raise ValueError('请选择拨号方式。')
        self.active = self.db.start_call(positive(queue_id))
        self.serial = self.disposition = self.voice_phase = None
        call = self._current()
        try:
            if mode=='tel': os.startfile('tel:'+call['phone'])
            if mode=='adb': self.serial=adb_command(['am','start','-a','android.intent.action.CALL','-d','tel:'+call['phone']])
            if mode!='manual':
                self.db.log('call','已提交系统拨号请求，请核实手机是否已拨出。',self.active,call['contact_id'])
        except Exception:
            # The OS might have accepted the call before reporting an error. Keep active for reconciliation.
            self.notify('changed','请核对手机通话状态，再登记实际拨号结果。')
            self.db.log('error','拨号请求未获确认，请检查手机状态。',self.active,call['contact_id'])
            raise
        return {'call_id':self.active,'phone':call['phone']}

    def op_mark_dialed(self):
        self.db.mark_call(self._current()['id'])
        return True

    def op_mark_connected(self):
        self.db.mark_call(self._current()['id'],connected=True)
        return True

    def op_consent(self):
        call=self._current()
        self.db.set_recording_consent(call['id'])
        if not call['recording_consent']:
            self.db.log('permission','坐席已登记本通 AI、录音及云处理同意。',call['id'],call['contact_id'])
        return True

    def op_revoke(self):
        call=self._current(); self.op_bot_stop()
        saved=call['recording']
        try:
            if self.rec: saved=self.op_record_stop()
        finally:
            self.db.revoke_recording_consent(call['id'])
            self.db.log('permission','本次处理授权已撤回。',call['id'],call['contact_id'])
            if saved: self._wav(saved,must_exist=False).unlink(missing_ok=True)
        return True

    def op_record_start(self):
        call=self._current()
        if not self.db.can_stream(call['id'],call['contact_id']): raise ValueError('请先核对营销许可并登记本次录音及云处理同意。')
        if self.rec or call['recording']: raise ValueError('本通正在录音或已保存录音。')
        a,b=self.config['caller_device'],self.config['agent_device']
        if not a or not b or a==b: raise ValueError('请选择两条不同的来话与答复录音端点。')
        rec=Recorder(self.record_dir/f"{call['id']}-{uuid.uuid4().hex}.wav",a,b);rec.start();self.rec=rec
        self.db.log('recording','已启动双轨录音。',call['id'],call['contact_id'])
        return True

    def op_record_stop(self):
        if not self.rec: return None
        rec,self.rec=self.rec,None
        path=rec.stop(); self.db.attach_recording(self.active,path)
        self.db.log('recording','录音已结束并保存。',self.active,self._current()['contact_id'])
        return str(path)

    def op_bot_start(self):
        call=self._current(); cid=call['contact_id']; ident=call['id']
        if not self.db.can_stream(ident,cid): raise ValueError('请先核对营销许可并登记本次 AI 与云处理同意。')
        if self.bot and self.bot.running: raise ValueError('当前 AI 已启动。')
        if not self.catalog.options(cid): raise ValueError('没有已生效、适用于本客户的产品答复，请核实资料。')
        dialogue=ProductDialogue(self.db,self.catalog,self.profiles,cid,ident)
        token=object()
        def phase_change(key):
            with self.lock:
                if self.active!=ident or self.voice_token is not token: return
                phase, message=VOICE_EVENTS[key]
                self.voice_phase=phase
                self.db.log('voice',message,ident,cid)
                self.notify('activity',message)
        def handoff(reason):
            with self.lock:
                if self.active!=ident or self.voice_token is not token: return
                self.voice_phase='handoff'
                self.db.log('handoff','AI 会话已停止，请人工接手。',ident,cid)
                self.notify('handoff',reason)
        def declined():
            with self.lock:
                if self.active==ident and self.voice_token is token:
                    self.db.set_permission(cid,'blocked','当次通话明确要求停止后续营销')
                    self.disposition='declined';self.notify('changed','已记录拒绝后续营销，请核对并结束通话。')
        def reply(text):
            result=dialogue.reply(text)
            if result.get('withdraw'):
                with self.lock:
                    if self.active==ident and self.voice_token is token:
                        self.op_revoke();self.notify('changed','客户撤回处理同意，已停止采集。')
                raise RuntimeError('客户撤回处理同意。')
            return result
        def status(message):
            with self.lock:
                if self.active==ident and self.voice_token is token:self.notify('status',message)
        bot=GuidedAgent(self.config['input_id'],self.config['output_id'],status,key=self.config['key'],
                        workspace_id=self.config['workspace_id'],get_initial=dialogue.initial,get_reply=reply,
                        can_process=dialogue.can_process,authorize=dialogue.authorize,still_current=dialogue.still_current,
                        on_decline=declined,on_handoff=handoff,on_phase=phase_change)
        self.voice_token=token
        try: bot.start()
        except Exception:
            self.voice_token=None
            self.db.log('error','AI 会话未能启动，请核对设备与配置。',ident,cid)
            raise
        self.bot=bot
        self.voice_phase='thinking'
        self.db.log('voice','AI 会话已启动，正在准备开场。',ident,cid)
        return True

    def op_bot_stop(self):
        self.voice_token=self.voice_phase=None
        if self.bot:
            self.bot.stop();self.bot=None
            self.db.log('voice','已停止本通 AI。',self.active)
        return True

    def op_finish(self,outcome,auto_analyze=None,hangup_adb=False,converted=False,connected=None):
        call=self._current();ident=call['id']
        outcome=self.disposition or outcome
        self.db.check_result(call,outcome,converted,connected)
        if hangup_adb and self.serial: adb_command(['input','keyevent','KEYCODE_ENDCALL'],self.serial)
        self.op_bot_stop(); self.op_record_stop();self.db.finish_call(ident,outcome,converted,connected)
        self.active=self.serial=self.disposition=None
        call=self.db.get_call(ident)
        if (self.config['auto_analyze'] if auto_analyze is None else auto_analyze) and call['recording'] and call['recording_consent']:
            try: self.op_process(ident,'both')
            except (RuntimeError, ValueError) as exc: self.notify('status',f'通话已保存，云端处理未开始。{exc}')
        return True

    def op_call_detail(self,call_id):
        ident=positive(call_id);return {'call':self.db.get_call(ident),'audit':self.catalog.history(ident)}

    def op_product_detail(self, product_id, version):
        if not isinstance(product_id,str) or not product_id.strip():
            raise ValueError('请选择产品编号。')
        identity=(product_id,positive(version))
        with self.db._db() as db:
            row=db.execute('SELECT * FROM product_editions WHERE product_id=? AND version=?',identity).fetchone()
            if row is None:
                raise ValueError('该产品版本不存在。')
            product=dict(row)
            product['needs']=json.loads(product.pop('needs_json'))
            faqs=[dict(r) for r in db.execute("SELECT topic,answer,source FROM product_faq WHERE product_id=? AND version=? ORDER BY (topic='推荐介绍') DESC,topic",identity)]
        return {'product':product,'faqs':faqs}

    def op_playback(self,call_id):
        return str(self._wav(self.db.get_call(positive(call_id))['recording']))

    def op_delete_media(self,call_id):
        ident=positive(call_id)
        if ident==self.active or ident in self.processing: raise ValueError('通话或分析进行中。')
        saved=self.db.get_call(ident)['recording']
        if saved: self._wav(saved,must_exist=False).unlink(missing_ok=True)
        self.db.delete_call_data(ident);return True

    def op_devices(self):
        record=[];inputs=[];outputs=[];notes=[]
        try: record=devices()
        except Exception: notes.append('FFmpeg 录音设备暂不可用。')
        try:
            import sounddevice as sd
            host=sd.query_hostapis()
            for i,d in enumerate(sd.query_devices()):
                obj={'id':i,'name':f"{d['name']} · {host[d['hostapi']]['name']}"}
                if d['max_input_channels']: inputs.append(obj)
                if d['max_output_channels']: outputs.append(obj)
        except Exception: notes.append('PortAudio 设备暂不可用。')
        return dict(record=record,inputs=inputs,outputs=outputs,notes=notes)

    def op_settings(self,**values):
        if any(k not in self.config for k in values): raise ValueError('不支持的设置项。')
        for k,v in values.items():
            if k in ('input_id','output_id'):
                if v is not None and (type(v) is not int or v<0): raise ValueError('请选择有效音频端点。')
            elif k=='auto_analyze':
                if type(v) is not bool: raise ValueError('自动处理开关无效。')
            elif not isinstance(v,str): raise ValueError('设置值无效。')
        self.config.update(values);return self._private_settings()

    def op_process(self,call_id,kind):
        ident=positive(call_id);call=self.db.get_call(ident)
        if kind not in ('asr','facts','both'):raise ValueError('请选择处理方式。')
        if not call['recording_consent'] or call['outcome']=='active':raise ValueError('需要已结束且同意云处理的通话。')
        if not self.config['key']:raise ValueError('请配置北京百炼密钥。')
        if kind in ('asr','both'): self._wav(call['recording'])
        if kind=='facts' and not call['transcript']:raise ValueError('请先完成转写。')
        if ident in self.processing: raise ValueError('本通记录正在处理。')
        if self.jobs.full():raise ValueError('云端处理队列已满，请稍后重试。')
        self.processing.add(ident)
        self.db.log('analysis','通话资料已加入云处理队列。',ident,call['contact_id'])
        self.jobs.put_nowait((ident,kind,self.config['key'],self.config['workspace_id']));return True

    def _work(self):
        while True:
            job=self.jobs.get()
            if job is None: return
            ident,kind,key,space=job
            try:
                call=self.db.get_call(ident);text=call['transcript']
                if not call['recording_consent']: raise ValueError('此通话缺少云处理同意。')
                if kind in ('asr','both'):
                    text=transcribe(self._wav(call['recording']),key,space);self.db.save_transcript(ident,text)
                    self.db.log('analysis','录音转写已保存。',ident,call['contact_id'])
                if kind in ('facts','both'): self.db.save_analysis(ident,analyze(text,key,space))
                if kind in ('facts','both'): self.db.log('analysis','关键信息与引文已保存。',ident,call['contact_id'])
                message=f'第 {ident} 通的处理结果已保存。'
            except Exception as exc:
                message=f'第 {ident} 通云端处理未完成。{safe_error(exc)}'
                self.db.log('error','云处理未完成，可在通话档案中检查并重试。',ident)
            finally:
                with self.lock: self.processing.discard(ident)
                self.jobs.task_done()
            self.notify('changed',message)

    def op_shutdown(self,force=False):
        if self.processing and not force:raise ValueError('请等待云端处理结束。')
        if self.active and not force:raise ValueError('请先结束并保存当前通话。')
        self.op_bot_stop()
        if self.active:
            try:self.op_record_stop()
            finally:self.db.finish_call(self.active,self.disposition or 'interrupted');self.active=None
        self.closed=True
        if not self.jobs.full():self.jobs.put_nowait(None)
        return True


def safe_error(exc):
    if isinstance(exc,(ValueError,RuntimeError,FileNotFoundError)): return str(exc)[:700]
    if isinstance(exc,TypeError): return '请求参数不正确。'
    return '操作未完成。请检查文件、设备及其访问权限。'


def main():
    import contextlib
    # Some desktop/PyInstaller hosts select a legacy console encoding for pipes.
    for stream in (sys.stdin,sys.stdout):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    output_lock=threading.Lock()
    def send(payload):
        with output_lock:
            sys.stdout.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+'\n');sys.stdout.flush()
    def event(name,message):send({'event':name,'message':message})
    folder=data_dir()
    try:
        with exclusive_data(folder):
            svc=Service(folder,event)
            try:
                for line in sys.stdin:
                    ident=None
                    try:
                        request=json.loads(line);ident=request.get('id')
                        result=svc.call(request.get('op'),request.get('args',{}))
                        send({'id':ident,'ok':True,'result':result})
                    except Exception as exc:send({'id':ident,'ok':False,'error':safe_error(exc)})
                    if svc.closed:break
            finally:
                if not svc.closed:
                    with contextlib.suppress(Exception): svc.call('shutdown',{'force':True})
    except (RuntimeError,OSError) as exc:
        send({'event':'fatal','message':safe_error(exc)});return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
