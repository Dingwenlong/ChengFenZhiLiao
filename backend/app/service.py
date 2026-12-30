"""Desktop composition root. One session, one lock and one owned phone line."""
from backend.app.devices import DeviceSettings
from backend.app.workspace import Workspace
from backend.tasks.dispatch import Dispatch
from backend.calls.session import CallSession
from backend.calls.conversation import Conversation
from backend.storage.history import History
from backend.simulation.rehearsal import Rehearsal
import os
import queue
import threading
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from backend.dialogue import assistant_profiles
from backend.customers import crm
from backend.storage import portable_config
from backend.dialogue.article_book import ArticleBook
from backend.tasks.article_runs import ArticleRuns
from backend.tasks.outreach import TaskCenter
from backend.integrations import volc_rtc
from backend.simulation.article_demo import demo_mode, seed_demo
from backend.storage.call_archive import archive_rows
from backend.integrations import voices
from backend.storage.store import Store
from backend.app.validation import positive


PHASE_LABELS = {
    'idle':'待命', 'preparing':'准备联系', 'dialing':'已拨出，等待接通',
    'connected':'已接通', 'listening':'聆听中', 'thinking':'处理客户问题',
    'speaking':'正在回答', 'handoff':'等待人工接手', 'processing':'处理通话档案',
}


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
        self.devices = DeviceSettings(self)
        self.workspace = Workspace(self)
        self.dispatch = Dispatch(self)
        self.line = CallSession(self)
        self.conversation = Conversation(self)
        self.history = History(self)
        self.rehearsal = Rehearsal(self)
        # Controllers may expose commands, never internal helpers. Fail if two
        # features would silently claim the same IPC operation.
        for controller in (self.devices,self.workspace,self.dispatch,self.line,self.conversation,self.history,self.rehearsal):
            for method in vars(type(controller)):
                if method.startswith('op_'):
                    op=method[3:]
                    if op in self.modules or hasattr(self,method):
                        raise RuntimeError('重复注册的桌面操作。')
                    self.modules[op]=controller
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
            self.devices._refresh_portable_devices()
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
        threading.Thread(target=self.history._work, daemon=True).start()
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
                self.rehearsal._sim_guard()
                simulation=self.rehearsal._sim()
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
                return self.dispatch._stop_batch(cancel_batch)
            if op in ('mark_dialed','mark_connected','consent','record_start','record_stop','bot_start','bot_stop','handoff','revoke','finish') and 'call_id' in args:
                args=dict(args)
                if positive(args.pop('call_id'))!=self.active:raise ValueError('当前通话已切换，请重新核对。')
            if self.batch and op in ('settings','select_voice','consent','bot_start','mark_connected','finish','record_start'):
                raise ValueError('无人值守批次正在处理，请先停止无人值守再手动操作。')
            if self.batch and op=='bot_stop':return self.conversation.op_handoff()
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
                'disposition': self.disposition, 'settings': self.devices._private_settings(), 'data_dir': str(self.folder), 'recovered': self.recovered,
                'sim': self.sim.snapshot() if self.sim else None}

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
                    cleanup.callback(self.line.op_record_stop)
                    if self.handset:cleanup.callback(self.handset.stop.set)
                cleanup.callback(self.conversation.op_bot_stop)
                if self.batch:self.dispatch.op_unattended_stop()
        finally:
            self.sim=self.active=self.serial=self.handset=None
            self.closed=True
            if not self.jobs.full():self.jobs.put_nowait(None)
        return True
