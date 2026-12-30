"""Private JSON-lines service owned by one Electron main process (no HTTP listener)."""
import base64
import json
import os
import queue
import sys
import threading
import time
import traceback
import uuid
from contextlib import contextmanager, ExitStack
from datetime import date
from pathlib import Path

import android_phone
from contact_permissions import require_scope
import assistant_profiles
import crm
import gemini_live
import portable_config
import auto_calls
import sim_call
from article_book import ArticleBook, extract_file, suggest_purpose
from article_dialogue import ArticleDialogue, create_lookup
from article_runs import ArticleRuns, current_task, digest
from outreach import TaskCenter
from phone_watch import TelecomWatch
import volc_rtc
from ai_service import analyze, transcribe
from answer_rules import _decline_kind, _explicit_withdrawal, _utterance, needs_consent_review
from article_demo import demo_mode, seed_demo
from call_archive import archive_rows, read_history
from guided_voice import GuidedAgent
import voices
from media import Recorder, RecordingPublishError, devices, _ffmpeg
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


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('请选择有效的记录。')
    return value


def local_import_path(raw):
    if not isinstance(raw, (str, Path)) or str(raw).replace('/', '\\').startswith('\\\\'):
        raise ValueError('请选择本机文件。')
    return Path(raw)


# A crash or forced shutdown must not turn unfinished local recognition into
# permission to upload a recording. Only a completed review restores the grant.
_POST_REVIEW_PENDING = -1


def post_consent_error(call,kind):
    if not call['recording_consent'] or call['outcome']=='active':
        return '需要已结束且同意云处理的通话。'
    if call['automated_post']==_POST_REVIEW_PENDING:
        return '末轮来话的授权复核未通过，已暂停本通事后云处理。'
    if call['outcome']=='dispatch_pending':
        return '请先核对上次拨号是否已结束。'
    # A NULL scope is the historical seat-confirmed grant. Automated grants
    # must include the post-call purpose and retain the customer's response.
    if call['automated_post'] is not None or call['automated_record'] is not None or call['automated_consent_quote']:
        if call['automated_post']!=1 or not call['automated_consent_quote'] or not call['automated_consent_prompt']:
            return '本通未授权事后云转写或分析。'
    if kind in ('facts','both') and not call['ark_analysis_consent_at']:
        return '本通未登记由火山方舟处理转写文字的授权。'
    return ''


class Service:
    def __init__(self, folder, notify=lambda *args: None, *, portable_path=None):
        self.folder = Path(folder).resolve()
        fresh = not (self.folder/'calls.sqlite3').exists()
        self.demo_model = demo_mode(self.folder)
        self.portable_path=Path(portable_path) if portable_path and not self.demo_model else None
        self.portable_warnings=[]
        self.portable=portable_config.load(self.portable_path,warnings=self.portable_warnings) if self.portable_path else {}
        self.db = Store(self.folder)
        self.articles = ArticleBook(self.db)
        self.article_runs = ArticleRuns(self.db,self.articles)
        self.quick_check = None
        self.article_demo_tasks = []
        self.record_dir = self.folder / 'recordings'
        self.record_dir.mkdir(exist_ok=True)
        self.recovered = self.db.recover_interrupted(demo=bool(self.demo_model))
        self.crm = crm.Crm(self.db)
        self.assistants = assistant_profiles.AssistantProfiles(self.db,self.articles)
        self.tasks = TaskCenter(self.db,self.articles,self.assistants)
        self.modules = {name: module for names,module in
                        ((crm.OPS,self.crm),(assistant_profiles.OPS,self.assistants)) for name in names}
        self.notify = notify
        self.config = dict(dialogue_provider='ark',gemini_key='' if self.demo_model else os.getenv('GEMINI_API_KEY','').strip(),
                           caller_name='',key=os.getenv('DASHSCOPE_API_KEY', ''), workspace_id=os.getenv('DASHSCOPE_WORKSPACE_ID', ''),
                           asr_provider='dashscope' if os.getenv('DASHSCOPE_API_KEY','').strip() else 'local',
                           caller_device='', agent_device='', input_id=None, output_id=None, auto_analyze=False,
                           audio_transport='rtc', rtc_budget=volc_rtc.FREE_MINUTES,
                           ark_key='' if self.demo_model else os.getenv('ARK_API_KEY',''),
                           rtc_app_id=os.getenv('VOLC_RTC_APP_ID',''),rtc_app_key='' if self.demo_model else os.getenv('VOLC_RTC_APP_KEY',''),
                           fish_key='' if self.demo_model else (os.getenv('FISH_API_KEY') or os.getenv('FISH_AUDIO_API_KEY','')))
        with self.db._db() as db:
            saved=db.execute('SELECT voice_id,provider FROM voice_defaults WHERE id=1').fetchone()
            connection=db.execute('SELECT audio_transport,rtc_app_id,rtc_budget,inference_provider FROM connection_defaults WHERE id=1').fetchone()
        if connection:
            saved_connection=dict(connection)
            previous=saved_connection.pop('inference_provider')
            self.config.update(saved_connection)
            if previous=='gemini_live' and not self.portable_path and not self.demo_model:
                self.config['dialogue_provider']=previous
        if self.config['audio_transport']=='rtc':
            self.config['asr_provider']='local'
        if self.demo_model:
            self.config.update(audio_transport='local',asr_provider='local',key='',workspace_id='',rtc_app_id='',rtc_app_key='',ark_key='')
        self.voice_id=saved['voice_id'] if saved and saved['voice_id'] in voices.BY_ID else voices.DEFAULT
        self.voice_provider=saved['provider'] if saved and not self.demo_model and saved['provider'] in voices.PROVIDERS else 'local'
        if self.portable:
            self.config.update({k:v for k,v in self.portable.items() if k in self.config})
            self.voice_id=self.portable.get('voice_id',self.voice_id)
            self.voice_provider=self.portable.get('voice_provider',self.voice_provider)
            self._refresh_portable_devices()
        if self.voice_provider=='local' and self.voice_id not in voices.local_voices():
            self.voice_id=voices.DEFAULT
        if not self.portable.get('rtc_app_key') and os.getenv('VOLC_RTC_APP_ID') and self.config['rtc_app_id']!=os.getenv('VOLC_RTC_APP_ID'):
            self.config['rtc_app_key']=''
        self.active = self.serial = self.rec = self.bot = self.rtc_session = None
        self.stopping_voice_thread = None
        self.sim = None
        self.sim_recognizer = None
        self.voice_phase = None
        self.voice_token = None
        self.dialogue = None
        self.demo_pending = False
        self.disposition = None
        self.pending_consent_review = None
        self.post_reviews = {}
        self.lock = threading.RLock()
        self.jobs = queue.Queue(maxsize=10)
        self.processing = set()
        self.closed = False
        self.handset=None
        self.batch=None
        self.batch_status=''
        threading.Thread(target=self._work, daemon=True).start()
        self.db.log('system','工作台已启动。')
        if self.recovered:
            self.db.log('system',f'上次有 {self.recovered} 通联系中断，已保留记录。')
        if fresh and self.demo_model and os.getenv('CALL_DESK_SEED_DEMO')=='1': seed_demo(self)

    def call(self, op, args):
        if not isinstance(op, str) or not op.isidentifier() or not isinstance(args, dict):
            raise ValueError('请求格式错误。')
        handler = getattr(self.modules.get(op,self), 'op_' + op, None)
        if handler is None:
            raise ValueError('不支持的操作。')
        cancel_batch=self.batch if op=='unattended_stop' else None
        if op=='task_pause' and args.keys()=={'task_id','revision'}:
            batch=self.batch
            if batch and (batch.task_id,batch.task_revision)==(positive(args['task_id']),positive(args['revision'])):
                cancel_batch=batch
        if cancel_batch:cancel_batch.cancel.set()
        if op in ('article_demo_turn','voice_sample','article_try','article_file'):return handler(**args)
        if op in ('sim_utter','sim_utter_audio'):
            with self.lock:
                self._sim_guard()
                simulation=self._sim()
            action=simulation.utter if op=='sim_utter' else simulation.utter_audio
            result=action(**args)
            with self.lock:
                if self.sim is not simulation or self.closed:
                    raise ValueError('模拟通话已切换。')
            return result
        with self.lock:
            if self.closed:
                raise ValueError('工作台已关闭。')
            if cancel_batch:
                if self.batch is not cancel_batch and self.active!=cancel_batch.call_id:return True
                return self._stop_batch(cancel_batch)
            if op in ('mark_dialed','mark_connected','consent','record_start','record_stop','bot_start','bot_stop','handoff','revoke','finish') and 'call_id' in args:
                args=dict(args)
                if positive(args.pop('call_id'))!=self.active:raise ValueError('当前通话已切换，请重新核对。')
            if self.batch and op in ('settings','select_voice','consent','bot_start','mark_connected','finish','record_start'):
                raise ValueError('无人值守批次正在处理，请先停止无人值守再手动操作。')
            if self.batch and op=='bot_stop':return self.op_handoff()
            return handler(**args)

    def _current(self):
        if self.active is None:
            raise ValueError('请先开始一通联系。')
        call=self.db.get_call(self.active)
        h=self.handset
        call.update(phone_state=h.state if h else 'unknown',phone_monitored=h is not None,
                    phone_hangup_available=bool(h and h.hangup_available),
                    phone_fresh=bool(h and h.fresh),phone_needs_review=bool(h and h.review),
                    phone_transition=bool(h and h.ending_or_waiting),phone_state_detail=h.detail if h else '',
                    phone_hangup_pending=bool(h and h.pending),
                    handoff_remaining=h.handoff_remaining if h else 0)
        call['article_authorized']=bool(call.get('article_consent_at'))
        with self.db._db() as db:
            binding=db.execute("""SELECT q.article_id,q.article_version,v.title AS article_title FROM daily_queue q
                LEFT JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version WHERE q.id=?""",(call['queue_id'],)).fetchone()
            call.update(dict(binding))
            if call['purpose']=='notice':
                receipt=db.execute('SELECT suggested_quote,played_at,manual_delivery_at,delivery_mode FROM article_receipts WHERE call_id=?',(call['id'],)).fetchone()
                call['article']=dict(receipt) if receipt else None
        return call

    def _private_settings(self):
        return {**{k:v for k,v in self.config.items() if k not in ('key','fish_key','ark_key','rtc_app_key','gemini_key')},
                'has_gemini_key':bool(self.config['gemini_key']),
                'portable_path':str(self.portable_path) if self.portable_path else '',
                'portable_error':' '.join(self.portable_warnings),
                'has_key':bool(self.config['key']),
                'has_ark_key':bool(self.config['ark_key']),'has_rtc_key':bool(self.config['rtc_app_key']),
                'rtc_used':volc_rtc.usage(self.db,self.config['rtc_app_id']),
                'voice_provider':self.voice_provider,'has_fish_key':bool(self.config['fish_key'])}

    def _refresh_portable_devices(self):
        if not any(self.portable.get(k) for k in ('input_device','output_device')):return
        bindings=portable_config.device_bindings()
        for k in ('input','output'):
            name=self.portable.get(k+'_device')
            if name:self.config[k+'_id']=portable_config.device_id(name,bindings[k+'s'])

    def _save_portable(self,new,changes,voice,provider):
        settings={k:v for k,v in new.items() if k in portable_config.KEYS-portable_config.SECRETS}
        settings.update(voice_id=voice,voice_provider=provider)
        for k in portable_config.SECRETS:
            settings[k]=changes.get(k,self.portable.get(k,''))
        for direction in ('input','output'):
            key=direction+'_id';label=direction+'_device'
            settings[label]=self.portable.get(label,'')
            if key in changes and (changes[key] is not None or self.config[key] is not None):
                rows=portable_config.device_bindings()[direction+'s']
                settings[label]=portable_config.device_name(changes[key],rows)
        portable_config.save(self.portable_path,settings)
        self.portable_warnings.clear()
        self.portable=settings

    def _set_voice(self, ident, provider, connection=None):
        if ident not in voices.BY_ID or provider not in voices.PROVIDERS:
            raise ValueError('请选择有效的数字人和语音服务。')
        if self.demo_model and provider!='local':
            raise ValueError('独立模拟工作台使用本机音色。')
        if self.active and (ident,provider)!=(self.voice_id,self.voice_provider):
            raise ValueError('本通已固定数字人，请结束通话后切换。')
        if self.portable_path:
            self._save_portable(self.config,{},ident,provider)
            self.voice_id,self.voice_provider=ident,provider
            return
        with self.db._db(write=True) as db:
            db.execute('''INSERT INTO voice_defaults VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET
                voice_id=excluded.voice_id,provider=excluded.provider''',(ident,provider))
            if connection is not None:
                db.execute('''INSERT INTO connection_defaults VALUES(1,?,?,?,?) ON CONFLICT(id)
                    DO UPDATE SET inference_provider=excluded.inference_provider,audio_transport=excluded.audio_transport,
                    rtc_app_id=excluded.rtc_app_id,rtc_budget=excluded.rtc_budget''',connection)
        self.voice_id,self.voice_provider=ident,provider

    def op_select_voice(self, voice_id):
        if self.config['dialogue_provider']=='gemini_live':
            raise ValueError('Gemini 实时语音使用独立音色。')
        self._set_voice(voice_id,self.voice_provider)
        return True

    def op_voice_sample(self, voice_id):
        with self.lock:
            if self.config['dialogue_provider']=='gemini_live':
                raise ValueError('Gemini 实时语音使用独立音色。')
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
        label=PHASE_LABELS[phase]
        if active and active['phone_monitored']:
            if active['phone_state']=='disconnected':phase,label='processing','手机已确认断开'
            elif active['phone_needs_review']:phase,label='handoff','请在手机上核对通话'
            elif active['phone_hangup_pending']:phase,label='processing','等待手机确认挂机'
            elif active['phone_transition']:phase,label='processing','等待手机回报线路状态'
        recent=[]
        if active and active['article_authorized']:
            with self.db._db() as db:
                recent=[dict(r) for r in db.execute("""SELECT t.id,t.event,t.question,t.text,t.quote
                    FROM article_turns t WHERE t.call_id=? AND t.event<>'preview'
                    AND (t.event<>'started' OR NOT EXISTS(
                      SELECT 1 FROM article_turns z WHERE z.call_id=t.call_id AND z.turn_id=t.turn_id
                      AND z.event IN ('played','interrupted')))
                    ORDER BY t.id DESC LIMIT 12""",(active['id'],))]
        return {'date':day,'stats':stats,'logs':logs,'recent_turns':recent,
                'runtime':{'phase':phase,'label':label,'call_id':self.active}}

    def op_snapshot(self):
        activity=self.op_activity()
        with self.db._db() as db:
            calls = archive_rows(db,self.db.historical_call_limit)
            dispatch_review = self.db.dispatch_review(db)
        return {**activity,'tasks':self.tasks.list(),'assistants':self.assistants.list(),'crm':self.crm.summary(),
                'dispatch_review':dispatch_review,
                'unattended':{'enabled':bool(self.batch and not self.batch.cancel.is_set()),
                              'task_id':self.batch.task_id if self.batch else None,
                              'status':self.batch.status if self.batch else self.batch_status},
                'article_demo_enabled':bool(self.demo_model),
                'articles':self.articles.list(),'article_demo_remaining':len(self.article_demo_tasks),
                'voices':voices.public_roster(),'voice_id':self.voice_id,
                'single_auto':{'active':self.dialogue is not None and self.voice_phase!='handoff'},
                'contacts': self.db.contacts(), 'queue': self.db.queue(),
                'calls': calls,
                'active': self._current() if self.active else None, 'recording': bool(self.rec),
                'bot': bool(self.bot and self.bot.running), 'busy': bool(self.processing), 'processing': sorted(self.processing),
                'disposition': self.disposition, 'settings': self._private_settings(), 'data_dir': str(self.folder), 'recovered': self.recovered,
                'sim': self.sim.snapshot() if self.sim else None}

    def op_import_file(self, kind, path):
        if kind != 'contacts':
            raise ValueError('选择有效的导入类型。')
        path = local_import_path(path)
        if path.suffix.lower() not in ('.csv', '.xlsx') or not path.is_file():
            raise ValueError('请选择本机 CSV 或 XLSX 文件。')
        result = self.db.import_file(path)
        self.db.log('import', f"已导入 {result['added']} 位客户，重复 {result['duplicate']} 条，无效 {result['invalid']} 条。")
        return result

    def op_grant_contacts(self, contact_ids, scope, evidence, verified=False):
        count=self.db.grant_contacts(contact_ids,scope,evidence,verified)
        self.db.log('permission',f'已批量核实 {count} 位客户的联系许可。')
        return count

    def op_permission(self, contact_id, permission, evidence='', scope=''):
        if self.active and permission!='blocked' and self._current()['contact_id']==contact_id:
            raise ValueError('当前正在联系该客户，请先结束本通或直接登记停止联系。')
        self.db.set_permission(positive(contact_id),permission,evidence,scope)
        self.db.log('permission',{'allowed':'已登记联系用途与依据。','pending':'联系许可已设为待确认。','blocked':'已登记停止联系。'}[permission],contact_id=contact_id)
        if self.active and permission!='allowed' and self._current()['contact_id']==contact_id:
            if permission=='blocked':
                self.disposition='declined'
                if self.batch:
                    self.batch.end_reason='客户要求停止后续联系。'
            self._quiesce_phone(self.active,True)
            if self.batch and self.handset and not self.handset.live:
                self._stop_batch(self.batch)
        return True

    def op_search_contacts(self, keyword='', day='', permission='', status=''):
        rows=self.db.search_contacts(keyword, day, permission, status)
        with self.db._db() as db:
            owners=dict(db.execute("SELECT queue_id,task_id FROM task_members WHERE queue_id IS NOT NULL"))
        for row in rows:
            row['task_id']=owners.get(row['queue_id'])
        return rows

    def op_article_file(self,path):
        return extract_file(local_import_path(path))

    def op_article_suggest(self,body):
        if not isinstance(body,str) or len(body)>60000:raise ValueError('正文过长或格式无效。')
        return {'purpose':suggest_purpose(body)}

    def op_article_get(self,article_id,version=None):
        return self.articles.get(positive(article_id),positive(version) if version is not None else None)

    def op_article_publish(self,title,body,purpose,source='',article_id=None,expected_version=None):
        return self.articles.publish(title,body,purpose,article_id=article_id,expected_version=expected_version,source=source)

    def op_article_disable(self,article_id,expected_version):
        return self.articles.disable(positive(article_id),positive(expected_version))

    def op_article_candidates(self,article_id):
        return self.article_runs.candidates(positive(article_id))

    def op_article_check(self,article_id,recipients,version=None):
        article=self.articles.get(positive(article_id))
        if version is not None and positive(version)!=article['version']:
            raise ValueError('文章版本已变化，请重新选择。')
        result = self.article_runs.check(article_id,recipients)
        self.quick_check = (result['token'],self._task_settings()) if result['token'] else None
        return result

    def op_article_demo_start(self,article_token,notice_scope_checked=False):
        if self.demo_model!='fixture' or self.active or self.batch:
            raise ValueError('请在空闲的离线模拟工作台中演示文章。')
        if self.article_runs.peek(article_token)['purpose']=='notice' and notice_scope_checked is not True:
            raise ValueError('请核实模拟名单的通知范围。')
        self.article_demo_tasks=self.article_runs.activate(article_token)
        return self.op_article_demo_next()

    def op_article_demo_next(self):
        if self.demo_model!='fixture' or self.active or not self.article_demo_tasks:
            raise ValueError('请先结束当前模拟通话，或重新检查演示名单。')
        qid,cid,number,purpose,revision=self.article_demo_tasks[0]
        try:
            result=self._start_call(qid,'manual',True,revision,expected_target=(cid,number,purpose),article_demo=True)
        except Exception:
            self.article_demo_tasks.clear()
            raise
        self.article_demo_tasks.pop(0)
        return result

    def op_article_try(self,article_id,question,history=None,params=None,version=None):
        if not isinstance(question,str) or not question.strip() or len(question)>500:
            raise ValueError('请输入不超过 500 字的试问。')
        history=[] if history is None else history
        if not isinstance(history,list) or len(history)>8 or any(not isinstance(q,str) or len(q)>500 for q in history):
            raise ValueError('试问上下文无效。')
        with self.lock:
            article=self.articles.get(positive(article_id))
            if not article['enabled'] or (version is not None and positive(version)!=article['version']):
                raise ValueError('请重新选择已启用的文章版本。')
            key=self.config['ark_key'] if not self.demo_model and self.config['dialogue_provider']=='ark' else ''
        def valid():
            if self.closed:return False
            latest=self.articles.get(article_id)
            return latest['enabled'] and latest['version']==article['version']
        if params is not None and not isinstance(params,dict):raise ValueError('文章试问字段格式无效。')
        dialogue=ArticleDialogue(article,params or {},is_current=valid,lookup=create_lookup(key) if key else None)
        dialogue.initial()
        dialogue.restore(history)
        plan=dialogue.reply(question)
        if not dialogue.still_current(plan):raise ValueError('文章已更新或停用，请重新试问。')
        return dict(text=plan['text'],kind=plan['kind'],citations=[
            {**c,'location':'第 '+str(c['paragraph'])+' 段'} for c in plan['citations']])

    def op_confirm_sale(self,call_id):
        self.db.confirm_sale(self._editable_call(call_id))
        return True

    def op_review_notice(self,call_id,action,quote='',manual_delivery=False):
        self.db.review_notice(self._editable_call(call_id),{'action':action,'quote':quote,'manual_delivery':manual_delivery})
        return True

    def _start_call(self,queue_id,mode,scope_checked,revision,expected_serial=None,expected_target=None,article_demo=False):
        if self.demo_model and not article_demo: raise ValueError('模拟工作台仅接受本地手动模拟，已禁止真实拨号。')
        if mode not in ('manual','adb'): raise ValueError('请选择拨号方式。')
        queue_id=positive(queue_id)
        if self.active is not None: raise ValueError('已有进行中的通话，请先登记结果。')
        phone=android_phone.connected_phone(expected_serial) if mode=='adb' else None
        provider=self.config['dialogue_provider']
        transport='local' if provider=='gemini_live' else self.config['audio_transport']
        if mode!='manual' and transport=='rtc':
            self._rtc_media()  # validate credentials and budget before transmitting a dial request
        voice=voices.BY_ID[self.batch.voice_id if self.batch else self.voice_id]
        handset=None
        if phone:
            with self.db._db() as db:
                target=db.execute('SELECT c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id WHERE q.id=?',(queue_id,)).fetchone()
            if not target:raise ValueError('无有效的排期任务。')
            handset=auto_calls.Handset(TelecomWatch(phone,target['phone']))
            initial=handset.watch.arm()
            if initial.state=='ambiguous' or (expected_target and initial.state!='ready'):raise ValueError(initial.detail)
            if initial.state!='ready':handset=None
        cancellation = self.batch.cancel if self.batch else None
        if cancellation is not None and cancellation.is_set():raise ValueError('无人值守已停止。')
        identity=(('gemini_live','gemini_live',gemini_live.MODEL) if provider=='gemini_live' else
                  (voice.id,self.voice_provider,voices.reference(voice,self.voice_provider)))
        self.active = self.db.start_call(queue_id,scope_checked=scope_checked,revision=revision,
                    voice=identity, inference_provider=provider, audio_transport=transport,
                    expected_number=target['phone'] if phone else None,expected_target=expected_target,
                    cancellation=cancellation,article_demo=article_demo)
        self.serial = self.disposition = self.voice_phase = None
        call = self._current()
        if cancellation is not None and cancellation.is_set():
            self.tasks.abort_before_dispatch(self.active)
            self.active=None
            raise ValueError('批次已停止，未发送拨号请求。')
        try:
            if phone:
                self.serial=phone[1]  # The OS may accept a call before ADB reports failure.
                self.serial=android_phone.dial(phone,call['phone'])
                if handset:
                    handset.watch.dispatched()
                    self.handset=handset
                    threading.Thread(target=self._watch_phone,args=(self.active,handset),daemon=True).start()
            if mode!='manual':
                self.db.log('call','已提交系统拨号请求，请核实手机是否已拨出。',self.active,call['contact_id'])
        except Exception:
            # The OS might have accepted the call before reporting an error. Keep active for reconciliation.
            self.notify('changed','请核对手机通话状态，再登记实际拨号结果。')
            self.db.log('error','拨号请求未获确认，请检查手机状态。',self.active,call['contact_id'])
            raise
        return {'call_id':self.active,'phone':call['phone']}

    def _watch_phone(self,cid,h):
        threading.Thread(target=self._watch_freshness,args=(cid,h),daemon=True).start()
        while not h.stop.is_set():
            try:
                observation=h.watch.poll()
            except Exception:
                from phone_watch import Observation
                observation=Observation('unavailable','读取手机通话状态失败。')
            received=time.monotonic()
            with self.lock:
                if self.handset is not h or self.active!=cid or self.closed:return
                try:self._phone_update(cid,h,observation,received)
                except Exception:
                    h.state='unknown';h.unsafe=True;h.can_end=False;h.automation_interrupted=True
                    h.detail='手机状态登记失败，等待重新核对。'
                    self._quiesce_phone(cid,True)
                if h.state=='disconnected':return
            h.stop.wait(.65)

    def _watch_freshness(self,cid,h):
        paused=False
        while not h.stop.wait(.25):
            with self.lock:
                if self.handset is not h or self.active!=cid or self.closed or h.state=='disconnected':return
                if h.fresh:paused=False
                elif not paused:
                    paused=True
                    h.automation_interrupted=True
                    self._quiesce_phone(cid,True)
                    self.notify('phone_state','手机状态未及时返回，已暂停本通音频。')
                h.poll_handoff(self,cid)

    def _quiesce_phone(self,cid,handoff):
        try:self.op_bot_stop()
        except Exception:self.notify('status','AI 会话停止时发生错误，请核对音频设备。')
        try:self.op_record_stop()
        except Exception:self.notify('status','本通录音停止时发生错误，请核对录音档案。')
        if handoff:self.voice_phase='handoff'

    def _phone_update(self,cid,h,observation,received=None):
        previous=(h.state,h.unsafe,h.can_end,h.detail,h.pending,h.transition)
        state=observation.state
        h.state={'ended':'disconnected','waiting':'unknown','dialing':'dialing','active':'active'}.get(state,'unknown')
        h.transition=state=='disconnecting' or (state=='waiting' and bool(observation.binding))
        h.unsafe=state not in ('ended','waiting','dialing','active','disconnecting')
        if previous[0]!=h.state or previous[-1]!=h.transition:h.changed=time.monotonic()
        h.detail=observation.detail;h.can_end=observation.can_hang_up
        h.observed=time.monotonic() if received is None else received
        h.bound|=bool(observation.binding)
        if h.unsafe or not h.fresh:h.automation_interrupted=True
        if h.state!='disconnected' and not h.fresh:
            h.state='unknown';h.unsafe=True;h.can_end=False;h.detail='手机状态已过时，等待重新核对。'
        if h.pending and h.state!='disconnected' and time.monotonic()-h.requested_at>12:
            h.pending=False;h.release_uncertain=True
            if h.handoff_releasing:
                h.handoff_releasing=False
                self.notify('handoff','未收到挂机回执，请在手机上核实本通，任务保持暂停。')
        if h.release_uncertain and h.state!='disconnected':
            h.detail='手机尚未确认上次挂机，请在手机上核对。';h.can_end=False
        if previous[0]!=h.state:
            self.db.mark_phone(cid,h.state,'local_request' if h.requested_at else 'unknown')
        if h.state=='disconnected':
            h.pending=False;h.can_end=False
            self._quiesce_phone(cid,False)
            self.db.log('call','手机已确认本通断开。',cid)
            h.finish_handoff(self,cid)
        elif not h.live and (self.bot or self.rec):
            self._quiesce_phone(cid,True)
        if h.release_on_bind and h.hangup_available:
            h.release_on_bind=False
            try:self._hangup(cid)
            except (RuntimeError,ValueError):self.notify('status','无法确认挂机，请在手机上核对。')
        if previous!=(h.state,h.unsafe,h.can_end,h.detail,h.pending,h.transition):
            self.notify('phone_state',h.detail)

    def _check_phone_live(self):
        h=self.handset
        if h and not h.live:
            raise ValueError('手机已断开、正在挂机或本通状态待核实。')

    def _hangup(self,cid,expected_state=None):
        if positive(cid)!=self.active or not self.handset:raise ValueError('请在绑定本通的安卓手机上核对并挂机。')
        h=self.handset
        if h.pending:return True
        if not h.hangup_available:raise ValueError('无法核实唯一的目标通话，请在手机上结束。')
        try:
            if h.watch.hang_up(expected_state) is False:return False
        finally:
            if h.watch.hangup_sent:
                h.pending=True;h.requested_at=time.monotonic()
                self._quiesce_phone(cid,False)
        self.notify('phone_state','已向手机请求挂机，等待断开回报。')
        return True

    def op_hangup_call(self,call_id):
        if positive(call_id)!=self.active:raise ValueError('当前通话已切换。')
        if self.batch:self.batch.cancel.set();self.batch.message('坐席已停止批次，正在结束当前电话')
        if self.handset:self.handset.handoff_deadline=0.
        return self._hangup(call_id)

    def op_unattended_start(self,article_token,caller_name='',notice_scope_checked=False,record_calls=False,consent_note=''):
        return self._start_batch(self.article_runs,article_token,caller_name,notice_scope_checked,record_calls,consent_note)

    def op_resolve_dispatch(self,call_id,outcome,phone_checked=False,correct_end=False):
        if self.active or self.batch:
            raise ValueError('请先结束当前通话或批次，再核实历史结果。')
        return self.tasks.resolve_dispatch(call_id,outcome,phone_checked,correct_end)

    def op_task_get(self,task_id):
        return self.tasks.get(task_id)

    def op_task_save(self,**values):
        values.setdefault('dialogue_provider',self.config['dialogue_provider'])
        return self.tasks.save(**values)

    def op_task_import(self,article_id,path):
        if self.batch or self.active:
            raise ValueError('请在通话和批次结束后导入任务名单。')
        return self.tasks.import_rows(article_id,local_import_path(path))

    def op_task_preview(self,task_id,contact_id,question=''):
        return self.tasks.preview(task_id,contact_id,question)

    def _task_settings(self):
        return digest([self.config,self.voice_provider,self.voice_id])

    def op_task_check(self,task_id,revision):
        return self.tasks.check(task_id,revision,self.config['dialogue_provider'],self._task_settings())

    def op_task_start(self,task_id,revision,token,scope_checked=False):
        task=self.tasks.checked_task(task_id,revision,token,scope_checked,self._task_settings())
        return self._start_batch(self.tasks.runs,token,task['caller_name'],scope_checked,
                                 bool(task['record_calls']),task['consent_note'],task)

    def op_task_demo_start(self,task_id,revision,token,scope_checked=False):
        if self.demo_model!='fixture' or self.active or self.batch or (self.sim and self.sim.state!='ended'):
            raise ValueError('请在空闲的独立模拟工作台演练任务。')
        task=self.tasks.checked_task(task_id,revision,token,scope_checked,self._task_settings())
        rows,_=self.tasks.schedule(self.tasks.runs,token,'ark',task['caller_name'],False,'',True,task)
        qid,cid,number,purpose,signature=rows[0]
        try:
            return self._start_call(qid,'manual',scope_checked,signature,
                                    expected_target=(cid,number,purpose),article_demo=True)
        except Exception:
            self.tasks.settle(task_id,'本地演练未能开始，请核对后重新检查。')
            raise

    def op_task_pause(self,task_id,revision):
        if not self.batch or (self.batch.task_id,self.batch.task_revision)!=(positive(task_id),positive(revision)):
            raise ValueError('运行中的任务已变化，请刷新后重试。')
        return self._stop_batch(self.batch)

    def op_task_cancel(self,task_id,revision):
        return self.tasks.cancel(task_id,revision)

    def _start_batch(self,runs,article_token,caller_name,notice_scope_checked,record_calls,consent_note,task=None):
        self.db.ensure_dispatch_clear()
        if self.demo_model or self.active or self.batch:raise ValueError('请在空闲的正式工作台启动无人值守。')
        if self.sim and self.sim.state!='ended':raise ValueError('请先结束模拟通话。')
        if not isinstance(caller_name,str) or not caller_name.strip() or len(caller_name)>60:raise ValueError('请填写实际来电单位或服务名称（最多 60 字）。')
        if type(notice_scope_checked) is not bool or type(record_calls) is not bool or not isinstance(consent_note,str) or len(consent_note)>400:
            raise ValueError('请核对批次授权设置。')
        self._refresh_portable_devices()
        article=runs.peek(article_token)
        require_scope(notice_scope_checked)
        if task is None and self.quick_check != (article_token,self._task_settings()):
            raise ValueError('设备或语音设置已变化，请重新检查。')
        cfg=self.config
        profile=self.tasks.profile(task) if task else None
        selected_voice=profile.get('voice_id') if profile and cfg['dialogue_provider']=='ark' else ''
        if selected_voice and self.voice_provider=='local' and selected_voice not in voices.local_voices():
            raise ValueError('本机没有助手选定的音色，请重新选择音色或配置对应服务。')
        if any(type(cfg[k]) is not int for k in ('input_id','output_id')):raise ValueError('请先选择这台电脑的来话与回话音频端点。')
        if record_calls and (not cfg['caller_device'] or not cfg['agent_device'] or cfg['agent_device']==cfg['caller_device']):
            raise ValueError('请先选择两条独立的录音端点。')
        if record_calls:_ffmpeg()
        if record_calls and cfg['auto_analyze'] and (not cfg['key'] or not cfg['ark_key']):
            raise ValueError('自动转写与分析所需密钥未配置，请补齐或关闭自动分析。')
        if cfg['dialogue_provider']=='gemini_live':
            gemini_live.preflight(cfg['gemini_key'])
        else:
            if cfg['audio_transport']=='rtc':self._rtc_media()
            if cfg['asr_provider']=='dashscope' and not cfg['key']:raise ValueError('所选来话识别需要百炼密钥。')
            if self.voice_provider=='fish' and not cfg['fish_key']:raise ValueError('所选音色需要 Fish Audio 密钥。')
            if not cfg['ark_key']:raise ValueError('文章通话需要设备设置中的方舟标准 API Key。')
        phone=android_phone.connected_phone()
        from guided_voice import _rate,_sound
        sd=_sound();_rate(sd,cfg['input_id'],'input');_rate(sd,cfg['output_id'],'output')
        if not task and self.portable_path and caller_name.strip()!=cfg['caller_name']:self.op_settings(caller_name=caller_name.strip())
        tasks,identity=self.tasks.schedule(runs,article_token,cfg['dialogue_provider'],caller_name.strip(),
                                           record_calls,consent_note.strip(),notice_scope_checked,task)
        b=auto_calls.Batch(self,tasks,phone,caller_name.strip(),record_calls,consent_note.strip(),notice_scope_checked)
        if task:
            b.ring_timeout=task['ring_timeout']
            b.interval_seconds=task['interval_seconds']
        if profile:
            b.template=profile['template']
        if selected_voice:
            b.voice_id=selected_voice
            if self.voice_provider=='local':b.prompt_voice=selected_voice
        b.task_id,b.task_revision=identity
        self.batch=b
        try:
            threading.Thread(target=b.run,daemon=True).start()
        except Exception:
            self.batch=None
            self.tasks.settle(b.task_id,'无法启动任务，请检查设备后重试。')
            raise
        return {'count':len(tasks)}

    def op_unattended_stop(self):
        return self._stop_batch(self.batch)

    def _article_task_current(self, queue_id, revision):
        task=self.tasks.for_queue(queue_id)
        if task and task['assistant_id']:
            try:self.tasks.profile(task)
            except ValueError:return False
        with self.db._db() as db:
            return current_task(db,queue_id,revision)

    def _stop_batch(self,b):
        if not b:return True
        b.cancel.set();b.message('已停止无人值守')
        if self.active and self.active==b.call_id:
            self._quiesce_phone(self.active,False)
            if self.handset and self.handset.hangup_available:self._hangup(self.active)
            elif self.handset and self.handset.state=='unknown' and not (self.handset.review or self.handset.bound):
                self.handset.release_on_bind=True
                b.message('已停止批次，正在核对本通以挂机；状态不明时请在手机上结束')
        self.batch_status=b.status
        return True

    def op_mark_dialed(self):
        self._check_phone_live()
        self.db.mark_call(self._current()['id'])
        return True

    def op_mark_connected(self):
        self._check_phone_live()
        if self.handset and self.handset.state=='dialing':raise ValueError('手机仍在拨号，请等待状态更新。')
        self.db.mark_call(self._current()['id'],connected=True)
        return True

    def op_consent(self,article_authorized=False,fish_authorized=False,rtc_authorized=False,ark_analysis_authorized=False,gemini_authorized=False):
        return self._grant_consent(article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,gemini_authorized=gemini_authorized)

    def _grant_consent(self,article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,verbal=None,gemini_authorized=False):
        self._check_phone_live()
        if self.handset and self.handset.state=='dialing':raise ValueError('请等待手机接通。')
        call=self._current()
        if not all(type(v) is bool for v in (article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,gemini_authorized)):raise ValueError('请明确确认本次授权。')
        self.db.set_recording_consent(call['id'],article_authorized=article_authorized,fish_authorized=fish_authorized,
                                      rtc_authorized=rtc_authorized,ark_analysis_authorized=ark_analysis_authorized,
                                      gemini_authorized=gemini_authorized,verbal=verbal)
        if verbal:
            self.db.log('permission','本机已取得本通明确口头同意。',call['id'],call['contact_id'])
            return True
        if ark_analysis_authorized and not call['ark_analysis_consent_at']:
            self.db.log('permission','坐席已登记本通转写文字由火山方舟提取要点的授权。',call['id'],call['contact_id'])
        if rtc_authorized and not call['rtc_consent_at']:
            self.db.log('permission','坐席已登记本通使用火山 RTC 传输双方语音的授权。',call['id'],call['contact_id'])
        if fish_authorized and call['voice_provider']=='fish' and not call['fish_consent_at']:
            self.db.log('permission','坐席已登记本通播报文字交由 Fish Audio 合成的授权。',call['id'],call['contact_id'])
        if article_authorized and not call['article_authorized']:
            name='火山方舟 DeepSeek-V4.1-Flash'
            if gemini_authorized:name='Google Gemini 4 Live（含原始来话音频）'
            if self.demo_model=='fixture':name='离线模拟模型'
            self.db.log('permission',f'坐席已登记本通必要问句与文章段落交由 {name} 处理的授权。',call['id'],call['contact_id'])
        if not call['recording_consent']:
            message='已登记本机模拟通话同意。' if self.demo_model else '坐席已登记本通 AI、录音及云处理同意。'
            self.db.log('permission',message,call['id'],call['contact_id'])
        return True

    def op_revoke(self):
        return self._revoke_call(self._current())

    def _revoke_call(self,call):
        active=self.active==call['id']
        try:
            if active:
                if self.batch:self.batch.end_reason='客户撤回本通同意。'
                try:self.op_bot_stop()
                finally:self.op_record_stop()
        finally:
            self.db.revoke_recording_consent(call['id'],include_ended=not active,queue_unlink=True)
            self.db.log('permission','本次处理授权已撤回。',call['id'],call['contact_id'])
            self._unlink_pending(call['id'])
        return True

    def op_record_start(self):
        self._check_phone_live()
        if self.demo_model: raise ValueError('演示库使用模拟文本，录音保持关闭。')
        call=self._current()
        if call['automated_record']==0:raise ValueError('本通口头授权范围未包括录音。')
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
        try:path=rec.stop()
        except RecordingPublishError as exc:
            # The WAV has passed validation. Keep it reachable for playback,
            # explicit deletion and any subsequent withdrawal of consent.
            path=exc.path
        self.db.attach_recording(self.active,path)
        self.db.log('recording','录音已结束并保存。',self.active,self._current()['contact_id'])
        return str(path)

    def _rtc_media(self):
        app_id=self.config['rtc_app_id']
        media=volc_rtc.RtcMedia(self.db,app_id,self.config['rtc_app_key'],self.config['rtc_budget'],
                                lambda msg:self.notify('rtc_media',msg))
        if volc_rtc.usage(self.db,app_id)+2>self.config['rtc_budget']:raise ValueError('本机的 RTC 免费分钟预算不足。')
        return media

    def op_bot_start(self,mode='article'):
        if self.handset and self.handset.handoff_deadline:
            raise ValueError('请先确认接管通话。')
        if self.stopping_voice_thread and self.stopping_voice_thread.is_alive():
            raise ValueError('上一次 AI 会话正在释放音频设备，请稍后再试。')
        self.stopping_voice_thread=None
        self._check_phone_live()
        self._refresh_portable_devices()
        call=self._current(); cid=call['contact_id']; ident=call['id']
        notice=call['purpose']=='notice'
        if mode!='article' or not call.get('article_id'):
            raise ValueError('请选择文章通话。')
        confirmed=call['seat_confirmed_connection_at'] or call['phone_connected_at']
        if not confirmed or not call['article_authorized']:
            raise ValueError('请先确认接通，并登记本通文章问答授权。')
        if not self.db.can_stream(ident,cid): raise ValueError('请先核对营销许可并登记本次 AI 与云处理同意。')
        live=call['inference_provider']=='gemini_live'
        if call['automated_post']==_POST_REVIEW_PENDING:
            raise ValueError('本通仍需核实客户的处理意愿，请人工接手。')
        if live:
            if self.demo_model or not call['gemini_consent_at'] or call['audio_transport']!='local':
                raise ValueError('请核对本通 Google Gemini 语音授权和本机音频端点。')
            gemini_live.preflight(self.config['gemini_key'])
        rtc=None
        if call['audio_transport']=='rtc':
            if self.demo_model or not call['rtc_consent_at']:
                raise ValueError('请确认电话接通，并取得本通将双方语音交由火山 RTC 实时传输的授权。')
            rtc=self._rtc_media()
        if call['voice_provider']=='fish':
            if not call['fish_consent_at']:raise ValueError('请先登记本通使用 Fish Audio 合成播报文字的授权。')
            if not self.config['fish_key']:raise ValueError('请在设备设置中填写 Fish Audio API Key。')
        if self.dialogue or (self.bot and self.bot.running):raise ValueError('当前 AI 已启动。')
        token=object()
        with self.db._db() as db:
            row=db.execute('SELECT params_json,article_basis FROM daily_queue WHERE id=?',(call['queue_id'],)).fetchone()
        def permitted():
            if self.active!=ident or self.voice_token is not token:return False
            if live and self.batch and self.batch.cancel.is_set():return False
            with self.db._db() as db:
                auth=db.execute("""SELECT inference_provider,gemini_consent_at FROM calls WHERE id=? AND outcome='active' AND phone_ended_at IS NULL
                    AND recording_consent=1 AND article_consent_at IS NOT NULL""",(ident,)).fetchone()
                return bool(auth and auth['inference_provider']==call['inference_provider']
                            and (not live or auth['gemini_consent_at'])
                            and current_task(db,call['queue_id'],row['article_basis']))
        lookup=None if live or self.demo_model=='fixture' else create_lookup(self.config['ark_key'])
        task=self.tasks.for_queue(call['queue_id'])
        dialogue=self.tasks.dialogue(task,self.articles.get(call['article_id'],call['article_version']),json.loads(row['params_json']),
                customer_name=call['name'],is_current=permitted,lookup=lookup,
                record=lambda event,plan:self.article_runs.record(ident,event,plan))
        self.voice_token=token
        self.dialogue=dialogue
        if self.demo_model:
            try:
                plan=dialogue.initial()
                if not dialogue.authorize(plan,'preview'):raise ValueError('文章或授权已变化。')
            except Exception:
                self.op_bot_stop()
                raise
            self.voice_phase='listening'
            return dict(mode='article',phase='listening',plan=plan)
        def phase_change(key):
            with self.lock:
                if self.active!=ident or self.voice_token is not token: return
                if self.batch:self.batch.last_activity=time.monotonic()
                phase, message=VOICE_EVENTS[key]
                self.voice_phase=phase
                self.db.log('voice',message,ident,cid)
                self.notify('activity',message)
        def handoff(reason):
            with self.lock:
                if self.active!=ident or self.voice_token is not token: return
                if self.batch and not self.batch.end_reason:self.batch.keep_line=True
                self._end_dialogue()
                self.voice_phase='handoff'
                self.db.log('handoff','AI 会话已停止，请人工接手。',ident,cid)
                self.notify('handoff',reason)
        def declined():
            with self.lock:
                self.db.set_permission(cid,'blocked','当次通话明确要求停止后续营销')
                if self.active==ident:
                    if self.batch:self.batch.end_reason='客户要求停止后续联系。'
                    self.disposition='declined'
                self.notify('changed','已记录拒绝后续营销。')
        def disconnected():
            if watched:return watched.state=='disconnected' or watched.transition
            with self.lock:
                return self.active!=ident and bool(self.db.get_call(ident)['ended_at'])
        def captured_request(text):
            phrase=_utterance(text)
            opt_out=_decline_kind(phrase)=='opt_out'
            withdraw=_explicit_withdrawal(phrase)
            review=needs_consent_review(phrase)
            if not (opt_out or withdraw or review):return False
            with self.lock:
                if self.closed:return True
                # A stopped worker can still own words captured before the stop.
                # Only its original call is eligible for revocation.
                if not disconnected() and self.active!=ident:return True
                if review:
                    if self.active==ident:
                        self.pending_consent_review=ident
                        if self.batch:
                            self.batch.cancel.set()
                            if watched:watched.offer_handoff(self,ident)
                        self._quiesce_phone(ident,True)
                        self.db.log('permission','疑似停联或撤回请求，已暂停自动处理，等待人工核对。',ident,cid)
                        self.notify('handoff','疑似停联或撤回请求。请人工核实意愿，按实际情况登记停联或撤回同意。')
                    return True
                if opt_out:declined()
                if withdraw:
                    self._revoke_call(self.db.get_call(ident))
                    self.notify('changed','客户撤回处理同意，已停止采集。')
            return True
        def reply(text,paragraph_ids=None):
            result=dialogue.live_reply(text,paragraph_ids or []) if live else dialogue.reply(text)
            with self.lock:
                if self.batch and self.active==ident and self.voice_token is token:
                    self.batch.last_activity=time.monotonic()
                    kind=result.get('kind')
                    if kind=='handoff':self.batch.keep_line=True
                    if kind in ('ack','stop','opt_out'):
                        result={**result,'end':True}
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
        def notice_played(plan):
            with self.lock:
                if self.active!=ident or self.voice_token is not token:return
                if self.batch and plan.get('kind') in ('ack','stop'):
                    self.batch.end_reason='客户已给出收悉原话，待复核。' if plan['kind']=='ack' else '客户要求结束本通。'
                dialogue.completed(plan)
        def render_voice(plan,rate):
            with self.lock:
                if self.active!=ident or self.voice_token is not token or not dialogue.still_current(plan):
                    raise ValueError('通话、授权或审核话术已变化，合成已停止。')
                current=self._current()
                if current['voice_provider']=='fish' and not current['fish_consent_at']:
                    raise ValueError('本通 Fish Audio 授权已撤回。')
                key=self.config['fish_key']
            return voices.synthesize(plan['text'],rate,call['voice_id'],call['voice_provider'],key)

        watched=self.handset
        def can_process():
            if watched and (watched.stop.is_set() or not watched.live or (self.batch and watched.automation_interrupted)):
                return False
            return dialogue.can_process() and (rtc is None or bool(self.db.get_call(ident)['rtc_consent_at']))

        options=(dict(api_key=self.config['gemini_key'],paragraphs=dialogue._payload('')['paragraphs'])
                 if live else dict(key=self.config['key'],workspace_id=self.config['workspace_id'],
                                   render_voice=render_voice,asr_provider=self.config['asr_provider'],rtc=rtc))
        # Both engines may still be recognizing a final request after hangup.
        # NULL is a seat-confirmed grant, 0 already forbids all post-processing.
        review_post=call['automated_post']!=0
        if review_post:
            options['on_review']=lambda clear:self._complete_post_review(ident,call['automated_post'],clear)
        agent=gemini_live.GeminiAgent if live else GuidedAgent
        bot=agent(self.config['input_id'],self.config['output_id'],status,**options,
                        get_initial=dialogue.initial,get_reply=reply,
                        can_process=can_process,authorize=dialogue.authorize,still_current=dialogue.still_current,
                        on_decline=declined,on_handoff=handoff,on_phase=phase_change,
                        on_played=notice_played,
                        on_interrupted=dialogue.interrupted,
                        on_captured_request=captured_request,disconnected=disconnected)
        self.voice_token=token;self.rtc_session=rtc
        try:
            if review_post:
                with self.db._db(write=True) as db:
                    db.execute('UPDATE calls SET automated_post=? WHERE id=?',(_POST_REVIEW_PENDING,ident))
                self.post_reviews[ident]=False
            bot.start()
        except Exception:
            if review_post:self._complete_post_review(ident,call['automated_post'],True)
            self.voice_token=self.rtc_session=None
            self._end_dialogue()
            self.db.log('error','AI 会话未能启动，请核对设备与配置。',ident,cid)
            raise
        self.bot=bot
        self.voice_phase='thinking'
        self.db.log('voice','AI 会话已启动，正在准备开场。',ident,cid)
        return True

    def _end_dialogue(self):
        if self.dialogue:
            self.dialogue.interrupted()
            self.dialogue = None

    def op_handoff(self):
        h=self.handset
        if h and (h.handoff_releasing or h.pending or h.state=='disconnected'):
            raise ValueError('本通正在结束或已经断开，无法接管。')
        if h and h.handoff_deadline:
            if not h.handoff_remaining or not h.live or h.automation_interrupted:
                raise ValueError('接管窗口已结束或线路待核实，请查看手机状态。')
            h.handoff_deadline=0.
        if self.batch:
            self.batch.cancel.set();self.batch.message('坐席接手，本批已暂停')
        call=self._current()
        self.op_bot_stop();self.voice_phase='handoff'
        self.db.log('handoff','已转给本机坐席，原客户通话保持进行中，请人工接管音频。',call['id'],call['contact_id'])
        self.notify('handoff','请接管原通话。独立电话会商需另一路服务。')
        return True

    def op_article_demo_turn(self,call_id,text):
        with self.lock:
            if self.closed or positive(call_id)!=self.active or not self.demo_model or not self.dialogue or self.demo_pending:raise ValueError('请在模拟工作台先开始文章对话，并等待上一轮完成。')
            if not isinstance(text,str) or not text.strip() or len(text)>500:raise ValueError('请填写简短的虚构客户问题。')
            dialogue=self.dialogue; ident=call_id
            self.demo_pending=True;self.voice_phase='thinking';self.notify('activity','正在核对文章原文。')
        try:
            plan=dialogue.reply(text)
            with self.lock:
                if dialogue is not self.dialogue or not dialogue.still_current(plan):
                    raise ValueError('文章对话已停止或本通依据已变化。')
                contact_id=self._current()['contact_id']
                if not plan.get('withdraw'):
                    if not dialogue.authorize(plan,'preview'):
                        raise ValueError('本通授权已结束。')
                    self.db.log('voice','已记录本轮文本演示结果。',ident,contact_id)
                if plan.get('declined'):
                    self.db.set_permission(contact_id,'blocked','模拟客户要求停止联系')
                    self.disposition='declined'
                if plan.get('withdraw'):
                    self.op_revoke()
                    self.voice_phase='handoff'
                elif plan.get('end'):
                    self.op_handoff()
                else:
                    self.voice_phase='listening'
                self.notify('changed','本轮文本演示已结束。')
                return {'mode':'article','phase':self.voice_phase,'plan':plan}
        except Exception:
            with self.lock:
                if self.dialogue is dialogue:self.op_handoff()
            raise
        finally:
            with self.lock:self.demo_pending=False

    def op_bot_stop(self):
        self.rtc_session=None
        self.voice_token=self.voice_phase=None
        bot,self.bot=self.bot,None
        try:
            if bot:
                worker=bot.thread
                self.stopping_voice_thread=worker
                bot.stop()
                # A callback can stop its own session. Other callbacks can be
                # waiting for the service lock held by this RPC.
                if worker and worker is not threading.current_thread():
                    worker.join(timeout=.25)
        finally:
            self._end_dialogue()
        if bot:
            self.db.log('voice','已停止本通 AI。',self.active)
        return True

    def op_finish(self,outcome,auto_analyze=None,hangup_adb=False,converted=False,connected=None,notice_result=None,phone_end_checked=False):
        call=self._current();ident=call['id']
        h=self.handset
        if type(phone_end_checked) is not bool:raise ValueError('请核对本次手机通话是否结束。')
        if hangup_adb and self.serial and call['phone_ended_at'] is None:
            self._hangup(ident)
            raise ValueError('已请求挂断，请在手机回报断开后登记结果。')
        if self.serial and not call['phone_ended_at']:
            if self.batch or not phone_end_checked or (h and (h.pending or not h.review)):
                raise ValueError('请先挂断当前手机通话，等待手机确认断开后保存。')
            # A held or substituted call can be hidden by an unsupported watcher.
            # A valid current roster always takes precedence over the seat's check.
            try:phone=android_phone.connected_phone(self.serial)
            except (ValueError,RuntimeError,OSError):phone=None
            if phone and TelecomWatch(phone,call['phone']).arm().state=='ambiguous':
                raise ValueError('手机仍有通话或待处理呼叫，请结束后再登记。')
        outcome=self.disposition or outcome
        answered=self.db.check_result(call,outcome,converted,connected)
        self.db.check_notice_result(call,notice_result,answered)
        self.op_bot_stop()
        recording_error=None
        try:
            self.op_record_stop()
        except Exception as exc:
            recording_error=safe_error(exc)
        self.db.finish_call(ident,outcome,converted,connected,notice_result)
        if h:h.stop.set()
        self.handset=None
        self.active=self.serial=self.disposition=None
        if not self.batch:
            task=self.tasks.for_queue(call['queue_id'])
            if task:
                self.tasks.settle(task['id'],'已登记当前通话，剩余名单请重新检查。')
        if recording_error:
            self.db.log('error','通话已保存，录音保存失败。',ident,call['contact_id'])
            self.notify('error','通话已保存，录音保存失败。'+recording_error)
        call=self.db.get_call(ident)
        if self.pending_consent_review==ident:
            self.pending_consent_review=None
            return True
        if (self.config['auto_analyze'] if auto_analyze is None else auto_analyze) and call['recording']:
            if ident in self.post_reviews:
                self.post_reviews[ident]=True
            elif not post_consent_error(call,'both'):
                self._auto_post(ident)
        return True

    def _complete_post_review(self,ident,grant,clear):
        with self.lock:
            if self.closed:return
            resume=self.post_reviews.pop(ident,False)
            if not clear:
                self.db.log('permission','末轮来话需人工核对，已暂停本通事后云处理。',ident)
                return
            with self.db._db(write=True) as db:
                restored=db.execute("""UPDATE calls SET automated_post=? WHERE id=? AND automated_post=?
                    AND recording_consent=1 AND article_consent_at IS NOT NULL""",
                    (grant,ident,_POST_REVIEW_PENDING)).rowcount
            if restored and resume:self._auto_post(ident)

    def _auto_post(self,ident):
        try:self.op_process(ident,'both')
        except (RuntimeError,ValueError) as exc:self.notify('status',f'通话已保存，云端处理未开始。{exc}')

    def op_call_detail(self,call_id):
        ident=positive(call_id)
        call=self.db.get_call(ident)
        with self.db._db() as db:
            article=self.article_runs.detail(db,ident)
            pending=bool(db.execute('SELECT 1 FROM pending_recording_deletions WHERE call_id=?',(ident,)).fetchone())
            history=read_history(db,ident) if call['historical'] and not article else {}
        task=self.tasks.for_queue(call['queue_id'])
        context={k:task[k] for k in ('id','name','assistant_name','goal')} if task else None
        return {'call':call,'article':article,'task':context,'pending_media_delete':pending,**history}

    def _editable_call(self,call_id):
        ident=positive(call_id)
        if ident<=self.db.historical_call_limit:
            raise ValueError('历史通话仅供查看。')
        return ident

    def op_playback(self,call_id):
        return str(self._wav(self.db.get_call(positive(call_id))['recording']))

    def op_delete_media(self,call_id):
        ident=self._editable_call(call_id)
        if ident==self.active or ident in self.processing: raise ValueError('通话或分析进行中。')
        saved=self.db.get_call(ident)['recording']
        if saved:self._wav(saved,must_exist=False)
        self.db.delete_call_data(ident,queue_unlink=True)
        self._unlink_pending(ident)
        return True

    def _unlink_pending(self,ident):
        with self.db._db(write=True) as db:
            for row in db.execute('SELECT path FROM pending_recording_deletions WHERE call_id=?',(ident,)):
                self._wav(row['path'],must_exist=False).unlink(missing_ok=True)
            db.execute('DELETE FROM pending_recording_deletions WHERE call_id=?',(ident,))

    # ---- simulated call (no phone line) -------------------------------
    def _sim_guard(self):
        if self.closed: raise ValueError('工作台已关闭。')
        if self.active is not None or self.batch:
            raise ValueError('请先结束当前通话或停止无人值守，再使用模拟通话。')

    def _sim(self):
        if self.sim is None:
            raise ValueError('请先发起一通模拟来电。')
        return self.sim

    def _sim_recognizer(self):
        if self.sim_recognizer is None:
            import local_asr
            self.sim_recognizer = local_asr.load_recognizer()
        return self.sim_recognizer

    def _sim_recognize(self, pcm):
        return self._sim_recognizer()(pcm)

    def op_sim_incoming(self, article_id, params=None, customer_name='', gemini_authorized=False):
        self._sim_guard()
        if self.sim and self.sim.state!='ended':raise ValueError('请先结束当前模拟通话。')
        if type(gemini_authorized) is not bool:raise ValueError('请明确选择本次模拟授权。')
        article = self.articles.get(positive(article_id))
        if not article['enabled']:
            raise ValueError('请选择已启用的文章。')
        params = {} if params is None else params
        if not isinstance(params, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in params.items()):
            raise ValueError('模拟客户字段格式无效。')
        name = (customer_name or '').strip()
        if len(name) > 40:
            raise ValueError('模拟客户称呼请控制在 40 字以内。')
        live=self.config['dialogue_provider']=='gemini_live'
        session=None
        if gemini_authorized:
            if not live or self.demo_model:
                raise ValueError('请在正式工作台选择 Gemini 实时语音模式。')
            gemini_live.preflight(self.config['gemini_key'])
            session=gemini_live.SimulationSession(self.config['gemini_key'])
        key = '' if self.demo_model or live else self.config['ark_key']
        self.sim = sim_call.SimCall(
            article, params, customer_name=name, voice_id=voices.DEFAULT if live else self.voice_id,
            voice_provider='local' if live else self.voice_provider,
            voice_key='' if live else self.config['fish_key'], lookup=create_lookup(key) if key else None,
            live_session=session,recognize=self._sim_recognize, is_current=lambda: self._sim_article_current(article),
            log=self.db.log, notify=self.notify)
        self.db.log('call', f'模拟来电已创建：{article["title"]}')
        return self.sim.snapshot()

    def _sim_article_current(self, article):
        try:
            latest = self.articles.get(article['id'])
        except Exception:
            return False
        return latest['enabled'] and latest['version'] == article['version']

    def op_sim_answer(self):
        self._sim_guard()
        return self._sim().answer()

    def op_sim_utter(self, text):
        self._sim_guard()
        return self._sim().utter(text)

    def op_sim_utter_audio(self, pcm, rate=sim_call.RATE):
        self._sim_guard()
        return self._sim().utter_audio(pcm, rate)

    def op_sim_playback(self, token, event):
        self._sim_guard()
        return self._sim().playback(token, event)

    def op_sim_hangup(self, side='agent'):
        self._sim_guard()
        return self._sim().hangup(side)

    def op_sim_state(self):
        return self.sim.snapshot() if self.sim else None

    def op_sim_reset(self):
        self._sim_guard()
        if self.sim and self.sim.state!='ended':self.sim.hangup()
        self.sim = None
        return True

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
        if not self.demo_model and self.active is None:
            try:
                android_phone.connected_phone()
                notes.append('安卓拨号已连接一台授权设备。请另行测试来话和回话音频。')
            except (ValueError,RuntimeError) as exc:
                notes.append('安卓拨号：'+str(exc))
        return dict(record=record,inputs=inputs,outputs=outputs,notes=notes)

    def op_settings(self,**values):
        provider=values.pop('voice_provider',self.voice_provider)
        if any(k not in self.config for k in values): raise ValueError('不支持的设置项。')
        dialogue_provider=values.get('dialogue_provider',self.config['dialogue_provider'])
        if dialogue_provider not in ('gemini_live','ark') or (self.demo_model and dialogue_provider!='ark'):
            raise ValueError('请选择有效的业务对话模式。')
        if self.active and (dialogue_provider!=self.config['dialogue_provider'] or 'gemini_key' in values):
            raise ValueError('本通已固定对话模式和凭证，请结束后再切换。')
        if self.sim and self.sim.state!='ended' and (dialogue_provider!=self.config['dialogue_provider'] or 'gemini_key' in values):
            raise ValueError('请先结束模拟通话再切换对话模式或凭证。')
        if 'asr_provider' not in values and 'key' in values and dialogue_provider=='ark':
            # Older clients use this key specifically to select Beijing speech recognition.
            values['asr_provider']='dashscope' if values['key'] else 'local'
        for k,v in values.items():
            if k in ('input_id','output_id'):
                if v is not None and (type(v) is not int or v<0): raise ValueError('请选择有效音频端点。')
            elif k=='rtc_budget':
                if type(v) is not int or not 0<=v<=volc_rtc.FREE_MINUTES:raise ValueError('RTC 本机月预算应为 0 至 10000 的整数。')
            elif k=='auto_analyze':
                if type(v) is not bool: raise ValueError('自动处理开关无效。')
            elif not isinstance(v,str): raise ValueError('设置值无效。')
        preferences=('audio_transport','rtc_app_id','rtc_budget')
        new={**self.config,**values}
        if self.active and self._current()['automated_consent_quote'] and new['asr_provider']!=self.config['asr_provider']:
            raise ValueError('本次自动授权已固定语音识别服务。')
        if new['audio_transport'] not in ('local','rtc'):
            raise ValueError('请选择有效的实时音频通道。')
        app_id=new['rtc_app_id']
        if app_id and (len(app_id)!=24 or not app_id.isascii() or not app_id.isalnum()):raise ValueError('RTC AppID 应为控制台提供的 24 位标识。')
        if self.active and any(new[k]!=self.config[k] for k in preferences):
            raise ValueError('本通已固定模型和音频通道，请结束通话后切换。')
        if self.demo_model and (new['audio_transport']!='local' or new['asr_provider']!='local' or provider!='local' or new['key']):
            raise ValueError('模拟工作台使用本机通道。')
        for k in ('fish_key','ark_key','rtc_app_key','gemini_key'):
            if k in values and (self.demo_model or any(ch.isspace() for ch in values[k])):
                raise ValueError('请在正式工作台中填写有效的服务密钥。')
        if app_id!=self.config['rtc_app_id'] and 'rtc_app_key' not in values:
            values['rtc_app_key']=''
        if 'asr_provider' in values:
            if values['asr_provider'] not in ('local','dashscope'):
                raise ValueError('请选择本机普通话或北京百炼识别。')
            if self.bot and self.bot.running and values['asr_provider']!=self.config['asr_provider']:
                raise ValueError('请先停止当前 AI 对话再切换来话识别方式。')
            if values['asr_provider']=='dashscope' and not values.get('key',self.config['key']):
                raise ValueError('北京百炼识别需要填写百炼 API Key。')
        if dialogue_provider=='ark' and provider=='fish' and not (values.get('fish_key') or self.config['fish_key']):
            raise ValueError('请先填写 Fish Audio API Key 再启用在线音色。')
        changed=dialogue_provider!=self.config['dialogue_provider'] or any(new[k]!=self.config[k] for k in preferences)
        if self.portable_path:
            if provider not in voices.PROVIDERS or (self.active and provider!=self.voice_provider):
                raise ValueError('请在通话结束后选择有效的音色服务。')
            self._save_portable(new,values,self.voice_id,provider)
            self.voice_provider=provider
        elif provider!=self.voice_provider or changed:
            self._set_voice(self.voice_id,provider,(dialogue_provider, *(new[k] for k in preferences)) if changed else None)
        self.config.update(values);return self._private_settings()

    def op_process(self,call_id,kind):
        ident=self._editable_call(call_id);call=self.db.get_call(ident)
        if kind not in ('asr','facts','both'):raise ValueError('请选择处理方式。')
        reason=post_consent_error(call,kind)
        if reason:raise ValueError(reason)
        if kind in ('asr','both') and not self.config['key']:raise ValueError('录音转写需要北京百炼密钥。')
        if kind in ('facts','both') and not self.config['ark_key']:raise ValueError('请配置方舟标准 API Key。')
        if kind in ('asr','both'): self._wav(call['recording'])
        if kind=='facts' and not call['transcript']:raise ValueError('请先完成转写。')
        if ident in self.processing: raise ValueError('本通记录正在处理。')
        if self.jobs.full():raise ValueError('云端处理队列已满，请稍后重试。')
        self.processing.add(ident)
        self.db.log('analysis','通话资料已加入云处理队列。',ident,call['contact_id'])
        self.jobs.put_nowait((ident,kind,self.config['key'],self.config['workspace_id'],self.config['ark_key']));return True

    def _work(self):
        while not self.closed or not self.jobs.empty():
            job=self.jobs.get()
            if job is None: return
            ident,kind,key,space,ark_key=job
            try:
                call=self.db.get_call(ident)
                reason=post_consent_error(call,kind)
                if reason:raise ValueError(reason)
                if kind in ('asr','both'):
                    text=transcribe(self._wav(call['recording']),key,space)
                    with self.lock:
                        reason=post_consent_error(self.db.get_call(ident),'asr')
                        if reason:raise ValueError(reason)
                        self.db.save_transcript(ident,text)
                    self.db.log('analysis','录音转写已保存。',ident,call['contact_id'])
                if kind in ('facts','both'):
                    call=self.db.get_call(ident)
                    reason=post_consent_error(call,'facts')
                    if reason:raise ValueError(reason)
                    text=call['transcript']
                    facts=analyze(text,ark_key,purpose=call['purpose'])
                    with self.lock:
                        reason=post_consent_error(self.db.get_call(ident),'facts')
                        if reason:raise ValueError(reason)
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
        try:
            with ExitStack() as cleanup:
                if self.sim and self.sim.state!='ended':cleanup.callback(self.sim.hangup)
                if self.active:
                    if self.serial and not self.disposition:
                        cleanup.callback(self.db.recover_interrupted)
                    else:
                        cleanup.callback(self.db.finish_call,self.active,self.disposition or 'interrupted')
                    cleanup.callback(self.op_record_stop)
                    if self.handset:cleanup.callback(self.handset.stop.set)
                cleanup.callback(self.op_bot_stop)
                if self.batch:self.op_unattended_stop()
        finally:
            self.sim=self.active=self.serial=self.handset=None
            self.closed=True
            if not self.jobs.full():self.jobs.put_nowait(None)
        return True


def safe_error(exc):
    if isinstance(exc,(ValueError,RuntimeError,FileNotFoundError)): return str(exc)[:700]
    if isinstance(exc,TypeError): return '请求参数不正确。'
    return '操作未完成。请检查文件、设备及其访问权限。'


def report_error(exc):
    # Include call frames, keeping exception messages (which may carry customer
    # input or upstream credentials) out of diagnostic output.
    print('Traceback (most recent call last):',file=sys.stderr)
    traceback.print_tb(exc.__traceback__,file=sys.stderr)
    print(type(exc).__name__,file=sys.stderr,flush=True)


def main():
    if sys.argv[1:] == ['--build-info']:
        print((Path(sys._MEIPASS) / "release-id.json").read_text(encoding="utf-8"))
        return 0
    # On Windows, first loading the native audio runtimes from a background thread
    # can wait on the CRT stdin lock while the command loop blocks in readline.
    for module in ('numpy','sherpa_onnx'):
        try:__import__(module)
        except ModuleNotFoundError as exc:
            if exc.name!=module:raise
    # Some desktop/PyInstaller hosts select a legacy console encoding for pipes.
    for stream in (sys.stdin,sys.stdout):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    output_lock=threading.Lock()
    def send(payload):
        with output_lock:
            sys.stdout.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+'\n');sys.stdout.flush()
    def event(name,message):
        payload={'event':name,'message':message}
        if name=='handoff':
            payload['call_id']=svc.active
        send(payload)
    folder=data_dir()
    # Resolve the workspace before choosing the sidecar's private working directory.
    model_path=voices.model_dir().resolve()
    if os.name=='nt' and model_path.is_dir():
        os.chdir(model_path)
    try:
        with exclusive_data(folder):
            svc=Service(folder,event,portable_path=portable_config.config_path())
            turn_slot=threading.BoundedSemaphore(1)
            sample_slots=threading.BoundedSemaphore(2)
            def run_turn(req,slot):
                try:
                    result=svc.call(req['op'],req.get('args',{}))
                    send({'id':req['id'],'ok':True,'result':result})
                except Exception as exc:
                    report_error(exc)
                    send({'id':req.get('id'),'ok':False,'error':safe_error(exc)})
                finally: slot.release()
            try:
                for line in sys.stdin:
                    ident=None
                    try:
                        request=json.loads(line);ident=request.get('id')
                        if request.get('op')=='_rtc_event':
                            media=svc.rtc_session
                            if media and media.session_id==request.get('sessionId'):
                                media.accept(request.get('message',{}))
                            continue
                        if request.get('op') in ('voice_sample','article_file','article_try','sim_utter','sim_utter_audio') or (request.get('op')=='article_demo_turn' and svc.demo_model):
                            slot=sample_slots if request.get('op')=='voice_sample' else turn_slot
                            if not slot.acquire(blocking=False):raise ValueError('请等待上一次语音或文字处理完成。')
                            threading.Thread(target=run_turn,args=(request,slot),daemon=True).start()
                            continue
                        result=svc.call(request.get('op'),request.get('args',{}))
                        send({'id':ident,'ok':True,'result':result})
                    except Exception as exc:
                        report_error(exc)
                        send({'id':ident,'ok':False,'error':safe_error(exc)})
                    if svc.closed:break
            finally:
                if not svc.closed:
                    try:svc.call('shutdown',{'force':True})
                    except Exception as exc:report_error(exc)
    except (ValueError,RuntimeError,OSError) as exc:
        report_error(exc)
        send({'event':'fatal','message':safe_error(exc)});return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
