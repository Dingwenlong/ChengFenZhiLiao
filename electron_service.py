"""Private JSON-lines service owned by one Electron main process (no HTTP listener)."""
import base64
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from ai_service import analyze, transcribe
from catalog import Catalog, _now
from customer_needs import CustomerNeeds
from guided_voice import GuidedAgent
import voices
from media import Recorder, devices
from product_dialogue import ProductDialogue, SdkDialogue
from sdk_client import AgentWorker
from sdk_sessions import SdkReceipts, demo_mode, seed_demo
from notices import NoticeBook, NoticeDialogue, RECIPIENT_HEADERS, public_receipt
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
        fresh = not (self.folder/'calls.sqlite3').exists()
        self.demo_model = demo_mode(self.folder)
        self.db = Store(self.folder)
        self.notices = NoticeBook(self.db)
        self.sdk_receipts = SdkReceipts(self.db)
        self.catalog = Catalog(self.folder)
        self.profiles = CustomerNeeds(self.folder)
        self.record_dir = self.folder / 'recordings'
        self.record_dir.mkdir(exist_ok=True)
        self.recovered = self.db.recover_interrupted()
        self.notify = notify
        self.config = dict(key=os.getenv('DASHSCOPE_API_KEY', ''), workspace_id=os.getenv('DASHSCOPE_WORKSPACE_ID', ''),
                           caller_device='', agent_device='', input_id=None, output_id=None, auto_analyze=False,
                           openai_key=os.getenv('OPENAI_API_KEY',''),
                           fish_key='' if self.demo_model else (os.getenv('FISH_API_KEY') or os.getenv('FISH_AUDIO_API_KEY','')))
        with self.db._db() as db:
            saved=db.execute('SELECT voice_id,provider FROM voice_defaults WHERE id=1').fetchone()
        self.voice_id=saved['voice_id'] if saved and saved['voice_id'] in voices.BY_ID else voices.DEFAULT
        self.voice_provider=saved['provider'] if saved and not self.demo_model and saved['provider'] in voices.PROVIDERS else 'local'
        self.active = self.serial = self.rec = self.bot = None
        self.voice_phase = None
        self.voice_token = None
        self.sdk_worker = self.sdk_dialogue = None
        self.sdk_mode = 'off'
        self.demo_pending = False
        self.demo_clip = None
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
        if fresh and self.demo_model and os.getenv('CALL_DESK_SEED_DEMO')=='1': seed_demo(self)

    def call(self, op, args):
        if not isinstance(op, str) or not op.isidentifier() or not isinstance(args, dict):
            raise ValueError('请求格式错误。')
        handler = getattr(self, 'op_' + op, None)
        if handler is None:
            raise ValueError('不支持的操作。')
        if op in ('sdk_demo_turn','prepare_notice_audio','voice_sample'):return handler(**args)
        with self.lock:
            if self.closed:
                raise ValueError('工作台已关闭。')
            return handler(**args)

    def _current(self):
        if self.active is None:
            raise ValueError('请先开始一通联系。')
        call=self.db.get_call(self.active)
        call['sdk_authorized']=bool(call.get('sdk_consent_at'))
        if call['purpose']=='notice':
            with self.db._db() as db:call['notice']=public_receipt(db,call['id'])
        return call

    def _private_settings(self):
        return {**{k:v for k,v in self.config.items() if k not in ('key','openai_key','fish_key')},
                'has_key':bool(self.config['key']),'has_openai_key':bool(self.config['openai_key']),
                'voice_provider':self.voice_provider,'has_fish_key':bool(self.config['fish_key'])}

    def _set_voice(self, ident, provider):
        if ident not in voices.BY_ID or provider not in voices.PROVIDERS:
            raise ValueError('请选择有效的数字人和语音服务。')
        if self.demo_model and provider!='local':
            raise ValueError('独立模拟工作台使用本机音色。')
        if self.active and (ident,provider)!=(self.voice_id,self.voice_provider):
            raise ValueError('本通已固定数字人，请结束通话后切换。')
        with self.db._db(write=True) as db:
            db.execute('''INSERT INTO voice_defaults VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET
                voice_id=excluded.voice_id,provider=excluded.provider''',(ident,provider))
        self.voice_id,self.voice_provider=ident,provider

    def op_select_voice(self, voice_id):
        self._set_voice(voice_id,self.voice_provider)
        return True

    def op_voice_sample(self, voice_id):
        with self.lock:
            if self.closed or self.active or voice_id not in voices.BY_ID:
                raise ValueError('请在空闲时选择数字人试听。')
            provider,key=self.voice_provider,self.config['fish_key']
        line='您好，我是'+voices.BY_ID[voice_id].name+'。现在为您核对预约的时间和地点。'
        rate=24000
        pcm=voices.synthesize(line,rate,voice_id,provider,key)
        with self.lock:
            if self.closed or self.active or self.voice_provider!=provider:
                raise ValueError('工作台状态已变化，试听已取消。')
        return {'rate':rate,'pcm':base64.b64encode(pcm).decode('ascii')}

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
                (a.analysis<>'{}') AS has_analysis,c.name,c.phone,a.purpose,n.name AS notice_name,n.played_at,n.confirmed_at,n.follow_up,q.case_ref
                FROM calls a JOIN contacts c ON a.contact_id=c.id JOIN daily_queue q ON a.queue_id=q.id
                LEFT JOIN notice_receipts n ON n.call_id=a.id ORDER BY a.id DESC''')]
            products = [dict(r) for r in db.execute('''SELECT e.*, (SELECT count(*) FROM product_faq f WHERE f.product_id=e.product_id AND f.version=e.version) AS questions,
                CASE WHEN starts>? THEN '待生效' WHEN EXISTS(SELECT 1 FROM product_editions n WHERE n.product_id=e.product_id AND n.version>e.version AND n.starts<=?) THEN '已替代'
                WHEN e.status='停用' THEN '已停用' WHEN ends IS NOT NULL AND ends<=? THEN '已过期' ELSE '有效' END AS effective_status
                FROM product_editions e ORDER BY product_id,version DESC''', (_now(),)*3)]
        for product in products:
            product['needs'] = json.loads(product.pop('needs_json'))
        return {**activity,
                'sdk_demo_enabled':bool(self.demo_model),'sdk_demo_model':self.demo_model,
                'notices':self.notices.list(),'voices':voices.public_roster(),'voice_id':self.voice_id,
                'single_auto':{'mode':self.sdk_mode, 'active':bool((self.sdk_worker or self.sdk_mode=='notice') and self.voice_phase!='handoff')},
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

    def op_search_contacts(self, keyword='', day='', permission='', status=''):
        return self.db.search_contacts(keyword, day, permission, status)

    def op_publish_notice(self,record):
        return self.notices.save_version(record)

    def op_notice_headers(self,code,version):
        for item in self.notices.list():
            if (item['code'],item['version'])==(code,version):
                return [*RECIPIENT_HEADERS,*item['fields']]
        raise ValueError('通知版本不存在。')

    def op_notice_file(self,kind,path,code=None):
        return self.notices.prepare_file(kind,path,code)

    def op_notice_commit(self,token):
        return self.notices.confirm_file(token)

    def op_schedule_notice(self,contact_id,code,day,params,case_ref='',queue_id=None):
        return self.notices.manual(positive(contact_id),code,day,case_ref,params,queue_id)

    def op_preview_notice(self,queue_id,question=None):
        return self.notices.preview(positive(queue_id),question)

    def op_review_notice(self,call_id,action,quote=''):
        self.db.review_notice(positive(call_id),{'action':action,'quote':quote})
        return True

    def op_make_queue(self):
        added=self.db.make_queue(300)
        self.db.log('queue',f'已生成今日名单，本次新增 {added} 位客户。')
        return added

    def op_start_call(self, queue_id, mode='manual',scope_checked=False,revision=None):
        if self.demo_model and mode!='manual': raise ValueError('模拟工作台仅接受本地手动模拟，已禁止真实拨号。')
        if mode not in ('manual','tel','adb'): raise ValueError('请选择拨号方式。')
        voice=voices.BY_ID[self.voice_id]
        self.active = self.db.start_call(positive(queue_id),scope_checked=scope_checked,revision=revision,
                    voice=(voice.id,self.voice_provider,voices.reference(voice,self.voice_provider)))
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

    def op_consent(self,sdk_authorized=False,fish_authorized=False):
        call=self._current()
        if type(sdk_authorized) is not bool or type(fish_authorized) is not bool:raise ValueError('请明确确认本次授权。')
        self.db.set_recording_consent(call['id'],sdk_authorized=sdk_authorized,fish_authorized=fish_authorized)
        if fish_authorized and call['voice_provider']=='fish' and not call['fish_consent_at']:
            self.db.log('permission','坐席已登记本通播报文字交由 Fish Audio 合成的授权。',call['id'],call['contact_id'])
        if sdk_authorized and not call['sdk_authorized']:
            self.db.log('permission','坐席已登记本通必要问句与目录信息的 SDK 模型处理授权。',call['id'],call['contact_id'])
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
        if self.demo_model: raise ValueError('演示库使用模拟文本，录音保持关闭。')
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

    def op_bot_start(self,mode='rules'):
        call=self._current(); cid=call['contact_id']; ident=call['id']
        notice=call['purpose']=='notice'
        if mode not in ('rules','sdk','notice') or notice != (mode=='notice'):
            raise ValueError('通话模式与本次任务用途不符。')
        if notice and not call['seat_confirmed_connection_at']:raise ValueError('请先确认本次通知电话已接通。')
        if self.demo_model and mode=='rules':raise ValueError('模拟窗口请使用单通自动。')
        if mode=='sdk' and (not call['connected_at'] or not call['sdk_authorized']):
            raise ValueError('请先确认本次已经接通，并登记本通 SDK 云处理授权。')
        if not self.db.can_stream(ident,cid): raise ValueError('请先核对营销许可并登记本次 AI 与云处理同意。')
        if call['voice_provider']=='fish':
            if not call['fish_consent_at']:raise ValueError('请先登记本通使用 Fish Audio 合成播报文字的授权。')
            if not self.config['fish_key']:raise ValueError('请在设备设置中填写 Fish Audio API Key。')
        if (self.bot and self.bot.running) or self.sdk_dialogue: raise ValueError('当前 AI 已启动。')
        if not notice and not self.catalog.options(cid): raise ValueError('没有已生效、适用于本客户的产品答复，请核实资料。')
        dialogue=NoticeDialogue(self.db,call) if notice else ProductDialogue(self.db,self.catalog,self.profiles,cid,ident)
        token=object()
        if notice:
            self.sdk_dialogue=dialogue;self.sdk_mode='notice'
            if self.demo_model:
                self.voice_token=token
                plan=dialogue.initial()
                if not dialogue.authorize(plan,'preview'):
                    self.op_bot_stop();raise ValueError('通知或授权已失效。')
                self.voice_phase='listening'
                return {'mode':'notice','phase':'listening','plan':plan}
        if mode=='sdk':
            self.sdk_worker=AgentWorker(self.demo_model or 'live',self.config['openai_key'])
            dialogue=SdkDialogue(self.db,self.catalog,self.profiles,cid,ident,self.sdk_worker)
            self.sdk_dialogue=dialogue
            self.sdk_mode='sdk' if not self.demo_model else ('live-demo' if self.demo_model=='live' else 'fixture')
            if self.demo_model:
                self.voice_token=token
                try:
                    plan=dialogue.initial()
                    if not dialogue.still_current(plan) or not self.sdk_receipts.add(ident,self.sdk_mode,plan):raise ValueError('资料或授权已失效。')
                except Exception:
                    self.op_bot_stop();raise
                self.voice_phase='listening';self.db.log('voice','SDK 单通文本演示已开启，已准备审核开场。',ident,cid)
                return {'mode':self.sdk_mode,'phase':self.voice_phase,'plan':plan}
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
                self._end_sdk()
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
            if notice and result['kind']=='ack':self.notify('changed','客户给出收悉答复，请坐席核实。')
            if result.get('withdraw'):
                with self.lock:
                    if self.active==ident and self.voice_token is token:
                        self.op_revoke();self.notify('changed','客户撤回处理同意，已停止采集。')
                raise RuntimeError('客户撤回处理同意。')
            return result
        def status(message):
            with self.lock:
                if self.active==ident and self.voice_token is token:self.notify('status',message)
        def authorize(plan):
            if not dialogue.authorize(plan):return False
            return mode!='sdk' or self.sdk_receipts.add(ident,'sdk',plan)
        def notice_played(plan):
            with self.lock:
                if self.active==ident and self.voice_token is token and dialogue.completed(plan):
                    self.notify('changed','通知正文已完整播报，等待客户确认。')
        def render_voice(plan,rate):
            with self.lock:
                if self.active!=ident or self.voice_token is not token or not dialogue.still_current(plan):
                    raise ValueError('通话、授权或审核话术已变化，合成已停止。')
                current=self._current()
                if current['voice_provider']=='fish' and not current['fish_consent_at']:
                    raise ValueError('本通 Fish Audio 授权已撤回。')
                key=self.config['fish_key']
            return voices.synthesize(plan['text'],rate,call['voice_id'],call['voice_provider'],key)

        bot=GuidedAgent(self.config['input_id'],self.config['output_id'],status,key=self.config['key'],
                        workspace_id=self.config['workspace_id'],get_initial=dialogue.initial,get_reply=reply,
                        can_process=dialogue.can_process,authorize=authorize,still_current=dialogue.still_current,
                        on_decline=declined,on_handoff=handoff,on_phase=phase_change,
                        on_played=notice_played if notice else None,render_voice=render_voice)
        self.voice_token=token
        try: bot.start()
        except Exception:
            self.voice_token=None
            self._end_sdk()
            self.db.log('error','AI 会话未能启动，请核对设备与配置。',ident,cid)
            raise
        self.bot=bot
        self.voice_phase='thinking'
        self.db.log('voice','AI 会话已启动，正在准备开场。',ident,cid)
        return True

    def _end_sdk(self):
        self.demo_clip=None
        worker,self.sdk_worker=self.sdk_worker,None
        self.sdk_mode='off';self.sdk_dialogue=None
        if worker:worker.stop()

    def op_handoff(self):
        call=self._current()
        self.op_bot_stop();self.voice_phase='handoff'
        self.db.log('handoff','已转给本机坐席，原客户通话保持进行中，请人工接管音频。',call['id'],call['contact_id'])
        self.notify('handoff','请接管原通话。独立电话会商需另一路服务。')
        return True

    def _audition_dialogue(self,call_id):
        if (not self.demo_model or self.closed or self.active!=call_id or self.sdk_mode!='notice'
                or not isinstance(self.sdk_dialogue,NoticeDialogue) or not self.sdk_dialogue.can_process()):
            raise ValueError('请在已接通并授权的模拟通知中试听。')
        return self.sdk_dialogue

    def op_prepare_notice_audio(self,call_id):
        with self.lock:
            dialogue=self._audition_dialogue(positive(call_id))
            plan=dialogue.initial()
            self.demo_clip=None
            ident=self._current()['voice_id']
        rate=16000
        pcm=voices.synthesize(plan['text'],rate,ident,'local')
        with self.lock:
            if self._audition_dialogue(call_id) is not dialogue or not dialogue.still_current(plan):
                raise ValueError('通知内容或授权已变化，试听已取消。')
            token=uuid.uuid4().hex
            self.demo_clip=dict(token=token,call_id=call_id,duration=len(pcm)/(2*rate),started=None)
            return dict(token=token,rate=rate,pcm=base64.b64encode(pcm).decode('ascii'))

    def op_notice_audio_event(self,call_id,token,event):
        clip=self.demo_clip
        if not clip or clip['token']!=token or clip['call_id']!=call_id:
            if event in ('check','cancel'):return False
            raise ValueError('本次试听已结束。')
        if event=='cancel':
            self.demo_clip=None;self.voice_phase='listening';self.notify('activity','本机试听已停止。');return True
        dialogue=self._audition_dialogue(call_id)
        if event=='check':return True
        if event=='start' and clip['started'] is None:
            clip['started']=time.monotonic();self.voice_phase='speaking';self.notify('activity','本机正在试听预约通知。');return True
        if event=='finish' and clip['started'] is not None and time.monotonic()-clip['started']+.05>=clip['duration']:
            if not dialogue.audition_completed():raise ValueError('通知已变化，请重新试听。')
            self.demo_clip=None;self.voice_phase='listening';self.notify('changed','本机试听完成，等待模拟客户答复。');return True
        raise ValueError('试听状态与本次播放进度不符。')

    def op_sdk_demo_turn(self,text):
        with self.lock:
            if not self.demo_model or not self.sdk_dialogue or self.demo_pending:raise ValueError('请在模拟工作台先开启单通自动，并等待上一轮完成。')
            if not isinstance(text,str) or not text.strip() or len(text)>500:raise ValueError('请填写简短的虚构客户问题。')
            self.demo_clip=None
            dialogue=self.sdk_dialogue; ident=self._current()['id'];mode=self.sdk_mode
            self.demo_pending=True;self.voice_phase='thinking';self.notify('activity','正在核对本轮通知问题。' if mode=='notice' else '正在运行 SDK 模型工具。')
        try:
            plan=dialogue.reply(text)
            with self.lock:
                if dialogue is not self.sdk_dialogue or not dialogue.can_process():raise ValueError('单通自动已停止。')
                if plan.get('withdraw'):
                    self.op_revoke();self.voice_phase='handoff'
                elif not dialogue.still_current(plan):
                    raise ValueError('目录或授权已变更，请重新核实。')
                else:
                    ok=dialogue.authorize(plan,'preview') if mode=='notice' else self.sdk_receipts.add(ident,mode,plan)
                    if not ok:raise ValueError('本通授权已结束。')
                    self.db.log('voice','已记录本轮文本演示结果。',ident,self._current()['contact_id'])
                    if plan.get('declined'):
                        self.db.set_permission(self._current()['contact_id'],'blocked','模拟客户要求停止联系');self.disposition='declined'
                    if plan.get('end'):self.op_handoff()
                    else:self.voice_phase='listening'
                self.notify('changed','本轮文本演示已结束。')
                return {'mode':mode,'phase':self.voice_phase,'plan':plan}
        except Exception:
            with self.lock:
                if self.sdk_dialogue is dialogue:self.op_handoff()
            raise
        finally:
            with self.lock:self.demo_pending=False

    def op_bot_stop(self):
        self.voice_token=self.voice_phase=None
        self._end_sdk()
        if self.bot:
            self.bot.stop();self.bot=None
            self.db.log('voice','已停止本通 AI。',self.active)
        return True

    def op_finish(self,outcome,auto_analyze=None,hangup_adb=False,converted=False,connected=None,notice_result=None):
        call=self._current();ident=call['id']
        outcome=self.disposition or outcome
        answered=self.db.check_result(call,outcome,converted,connected)
        self.db.check_notice_result(call,notice_result,answered)
        if hangup_adb and self.serial: adb_command(['input','keyevent','KEYCODE_ENDCALL'],self.serial)
        self.op_bot_stop(); self.op_record_stop();self.db.finish_call(ident,outcome,converted,connected,notice_result)
        self.active=self.serial=self.disposition=None
        call=self.db.get_call(ident)
        if (self.config['auto_analyze'] if auto_analyze is None else auto_analyze) and call['recording'] and call['recording_consent']:
            try: self.op_process(ident,'both')
            except (RuntimeError, ValueError) as exc: self.notify('status',f'通话已保存，云端处理未开始。{exc}')
        return True

    def op_call_detail(self,call_id):
        ident=positive(call_id)
        with self.db._db() as db:
            notice=public_receipt(db,ident)
            turns=[dict(r) for r in db.execute('SELECT * FROM notice_turns WHERE call_id=? ORDER BY id',(ident,))] if notice else []
        return {'call':self.db.get_call(ident),'audit':self.catalog.history(ident),'sdk_turns':self.sdk_receipts.for_call(ident),'notice':notice,'notice_turns':turns}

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
        provider=values.pop('voice_provider',self.voice_provider)
        if any(k not in self.config for k in values): raise ValueError('不支持的设置项。')
        for k,v in values.items():
            if k in ('input_id','output_id'):
                if v is not None and (type(v) is not int or v<0): raise ValueError('请选择有效音频端点。')
            elif k=='auto_analyze':
                if type(v) is not bool: raise ValueError('自动处理开关无效。')
            elif not isinstance(v,str): raise ValueError('设置值无效。')
        if 'fish_key' in values and (self.demo_model or any(ch.isspace() for ch in values['fish_key'])):
            raise ValueError('请在正式工作台输入有效的 Fish Audio 密钥。')
        if provider=='fish' and not (values.get('fish_key') or self.config['fish_key']):
            raise ValueError('请先填写 Fish Audio API Key 再启用在线音色。')
        if provider!=self.voice_provider:self._set_voice(self.voice_id,provider)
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
                if kind in ('facts','both'):
                    facts = analyze(text,key,space,purpose='notice') if call['purpose']=='notice' else analyze(text,key,space)
                    self.db.save_analysis(ident,facts)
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
    # On Windows, first loading the native audio runtimes from a background thread
    # can wait on the CRT stdin lock while the command loop blocks in readline.
    import numpy
    import sherpa_onnx
    # Some desktop/PyInstaller hosts select a legacy console encoding for pipes.
    for stream in (sys.stdin,sys.stdout):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    output_lock=threading.Lock()
    def send(payload):
        with output_lock:
            sys.stdout.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+'\n');sys.stdout.flush()
    def event(name,message):send({'event':name,'message':message})
    folder=data_dir()
    # Resolve the workspace before choosing the sidecar's private working directory.
    model_path=voices.model_dir().resolve()
    if os.name=='nt' and model_path.is_dir():
        os.chdir(model_path)
    try:
        with exclusive_data(folder):
            svc=Service(folder,event)
            turn_slot=threading.BoundedSemaphore(1)
            sample_slots=threading.BoundedSemaphore(2)
            def run_turn(req,slot):
                try:
                    result=svc.call(req['op'],req.get('args',{}))
                    send({'id':req['id'],'ok':True,'result':result})
                except Exception as exc:
                    send({'id':req.get('id'),'ok':False,'error':safe_error(exc)})
                finally: slot.release()
            try:
                for line in sys.stdin:
                    ident=None
                    try:
                        request=json.loads(line);ident=request.get('id')
                        if request.get('op')=='voice_sample' or (request.get('op') in ('sdk_demo_turn','prepare_notice_audio') and svc.demo_model):
                            slot=sample_slots if request.get('op')=='voice_sample' else turn_slot
                            if not slot.acquire(blocking=False):raise ValueError('请等待上一次语音或文字处理完成。')
                            threading.Thread(target=run_turn,args=(request,slot),daemon=True).start()
                            continue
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
