"""Private JSON-lines service owned by one Electron main process (no HTTP listener)."""
import base64
import json
import os
import queue
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import android_phone
import portable_config
import auto_calls
import sim_call
from article_book import ArticleBook, extract_file, suggest_purpose
from article_dialogue import ArticleDialogue, create_lookup
from article_runs import ArticleRuns, current_task
from phone_watch import TelecomWatch
import volc_rtc
from ai_service import analyze, transcribe
from catalog import Catalog, _now
from customer_needs import CustomerNeeds
from guided_voice import GuidedAgent
import voices
from media import Recorder, devices, _ffmpeg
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


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('请选择有效的记录。')
    return value


def post_consent_error(call,kind):
    if not call['recording_consent'] or call['outcome']=='active':
        return '需要已结束且同意云处理的通话。'
    # A NULL scope is the historical seat-confirmed grant. Automated grants
    # must include the post-call purpose and retain the customer's response.
    if call['automated_post'] is not None or call['automated_record'] is not None or call['automated_consent_quote']:
        if call['automated_post']!=1 or not call['automated_consent_quote'] or not call['automated_consent_prompt']:
            return '本通未授权事后云转写或分析。'
    if kind in ('facts','both') and call['inference_provider']=='ark' and not call['ark_analysis_consent_at']:
        return '本通未登记由火山方舟处理转写文字的授权。'
    return ''


class Service:
    def __init__(self, folder, notify=lambda *args: None, *, portable_path=None):
        self.folder = Path(folder).resolve()
        fresh = not (self.folder/'calls.sqlite3').exists()
        self.demo_model = demo_mode(self.folder)
        self.portable_path=Path(portable_path) if portable_path and not self.demo_model else None
        self.portable=portable_config.load(self.portable_path) if self.portable_path else {}
        self.db = Store(self.folder)
        self.articles = ArticleBook(self.db)
        self.article_runs = ArticleRuns(self.db,self.articles)
        self.article_demo_tasks = []
        self.notices = NoticeBook(self.db)
        self.sdk_receipts = SdkReceipts(self.db)
        self.catalog = Catalog(self.folder)
        self.profiles = CustomerNeeds(self.folder)
        self.record_dir = self.folder / 'recordings'
        self.record_dir.mkdir(exist_ok=True)
        self.recovered = self.db.recover_interrupted()
        self.notify = notify
        self.config = dict(caller_name='',key=os.getenv('DASHSCOPE_API_KEY', ''), workspace_id=os.getenv('DASHSCOPE_WORKSPACE_ID', ''),
                           asr_provider='dashscope' if os.getenv('DASHSCOPE_API_KEY','').strip() else 'local',
                           caller_device='', agent_device='', input_id=None, output_id=None, auto_analyze=False,
                           openai_key=os.getenv('OPENAI_API_KEY',''),
                           inference_provider='ark', audio_transport='rtc', rtc_budget=volc_rtc.FREE_MINUTES,
                           ark_key='' if self.demo_model else os.getenv('ARK_API_KEY',''),
                           rtc_app_id=os.getenv('VOLC_RTC_APP_ID',''),rtc_app_key='' if self.demo_model else os.getenv('VOLC_RTC_APP_KEY',''),
                           fish_key='' if self.demo_model else (os.getenv('FISH_API_KEY') or os.getenv('FISH_AUDIO_API_KEY','')))
        with self.db._db() as db:
            saved=db.execute('SELECT voice_id,provider FROM voice_defaults WHERE id=1').fetchone()
            connection=db.execute('SELECT inference_provider,audio_transport,rtc_app_id,rtc_budget FROM connection_defaults WHERE id=1').fetchone()
        if connection:
            self.config.update(dict(connection))
        if self.config['audio_transport']=='rtc':
            self.config['asr_provider']='local'
        if self.demo_model:
            self.config.update(inference_provider='openai',audio_transport='local',rtc_app_id='',rtc_app_key='',ark_key='')
        self.voice_id=saved['voice_id'] if saved and saved['voice_id'] in voices.BY_ID else voices.DEFAULT
        self.voice_provider=saved['provider'] if saved and not self.demo_model and saved['provider'] in voices.PROVIDERS else 'local'
        if self.voice_provider=='local' and self.voice_id not in voices.local_voices():
            # The installed offline model may not carry this profile; keep a voice that can actually speak.
            self.voice_id=voices.DEFAULT
        if self.portable:
            self.config.update({k:v for k,v in self.portable.items() if k in self.config})
            self.voice_id=self.portable.get('voice_id',self.voice_id)
            self.voice_provider=self.portable.get('voice_provider',self.voice_provider)
            self._refresh_portable_devices()
        if not self.portable.get('rtc_app_key') and os.getenv('VOLC_RTC_APP_ID') and self.config['rtc_app_id']!=os.getenv('VOLC_RTC_APP_ID'):
            self.config['rtc_app_key']=''
        self.active = self.serial = self.rec = self.bot = self.rtc_session = None
        self.sim = None
        self.sim_recognizer = None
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
        self.handset=None
        self.batch=None
        self.batch_status=''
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
        cancel_batch=self.batch if op=='unattended_stop' else None
        if cancel_batch:cancel_batch.cancel.set()
        if op in ('sdk_demo_turn','prepare_notice_audio','voice_sample','article_try','article_file'):return handler(**args)
        with self.lock:
            if self.closed:
                raise ValueError('工作台已关闭。')
            if cancel_batch:return self._stop_batch(cancel_batch)
            if op in ('mark_dialed','mark_connected','consent','record_start','record_stop','bot_start','bot_stop','handoff','revoke','finish') and 'call_id' in args:
                args=dict(args)
                if positive(args.pop('call_id'))!=self.active:raise ValueError('当前通话已切换，请重新核对。')
            if self.batch and op in ('settings','select_voice','start_call','consent','bot_start','mark_connected','finish','record_start'):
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
                    phone_hangup_pending=bool(h and h.pending))
        call['sdk_authorized']=bool(call.get('sdk_consent_at'))
        with self.db._db() as db:
            binding=db.execute("""SELECT q.article_id,q.article_version,v.title AS article_title FROM daily_queue q
                LEFT JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version WHERE q.id=?""",(call['queue_id'],)).fetchone()
            call.update(dict(binding))
            if call['purpose']=='notice':
                call['notice']=public_receipt(db,call['id'])
        return call

    def _private_settings(self):
        return {**{k:v for k,v in self.config.items() if k not in ('key','openai_key','fish_key','ark_key','rtc_app_key')},
                'portable_path':str(self.portable_path) if self.portable_path else '',
                'has_key':bool(self.config['key']),'has_openai_key':bool(self.config['openai_key']),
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
        label=PHASE_LABELS[phase]
        if active and active['phone_monitored']:
            if active['phone_state']=='disconnected':phase,label='processing','手机已确认断开'
            elif active['phone_needs_review']:phase,label='handoff','请在手机上核对通话'
            elif active['phone_hangup_pending']:phase,label='processing','等待手机确认挂机'
            elif active['phone_transition']:phase,label='processing','等待手机回报线路状态'
        return {'date':day,'stats':stats,'logs':logs,
                'runtime':{'phase':phase,'label':label,'call_id':self.active}}

    def op_snapshot(self):
        activity=self.op_activity()
        with self.db._db() as db:
            calls = [dict(r) for r in db.execute('''SELECT a.id,a.contact_id,a.started_at,a.ended_at,a.outcome,
                a.dialed_at,a.connected_at,a.converted,
                a.recording_consent,(a.recording<>'') AS recording,(a.transcript<>'') AS has_transcript,
                (a.analysis<>'{}') AS has_analysis,c.name,c.phone,a.purpose,n.name AS notice_name,n.played_at,n.confirmed_at,n.follow_up,q.case_ref,
                q.article_id,q.article_version,v.title AS article_title
                FROM calls a JOIN contacts c ON a.contact_id=c.id JOIN daily_queue q ON a.queue_id=q.id
                LEFT JOIN notice_receipts n ON n.call_id=a.id LEFT JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version
                ORDER BY a.id DESC''')]
            products = [dict(r) for r in db.execute('''SELECT e.*, (SELECT count(*) FROM product_faq f WHERE f.product_id=e.product_id AND f.version=e.version) AS questions,
                CASE WHEN starts>? THEN '待生效' WHEN EXISTS(SELECT 1 FROM product_editions n WHERE n.product_id=e.product_id AND n.version>e.version AND n.starts<=?) THEN '已替代'
                WHEN e.status='停用' THEN '已停用' WHEN ends IS NOT NULL AND ends<=? THEN '已过期' ELSE '有效' END AS effective_status
                FROM product_editions e ORDER BY product_id,version DESC''', (_now(),)*3)]
        for product in products:
            product['needs'] = json.loads(product.pop('needs_json'))
        return {**activity,
                'unattended':{'enabled':bool(self.batch and not self.batch.cancel.is_set()),
                              'status':self.batch.status if self.batch else self.batch_status},
                'sdk_demo_enabled':bool(self.demo_model),'sdk_demo_model':self.demo_model,
                'articles':self.articles.list(),'article_demo_remaining':len(self.article_demo_tasks),
                'notices':self.notices.list(),'voices':voices.public_roster(),'voice_id':self.voice_id,
                'single_auto':{'mode':self.sdk_mode, 'active':bool((self.sdk_worker or self.sdk_mode in ('notice','article')) and self.voice_phase!='handoff')},
                'contacts': self.db.contacts(), 'queue': self.db.queue(),
                'calls': calls, 'products': products, 'catalog': self.catalog.counts(),
                'active': self._current() if self.active else None, 'recording': bool(self.rec),
                'bot': bool(self.bot and self.bot.running), 'busy': bool(self.processing), 'processing': sorted(self.processing),
                'disposition': self.disposition, 'settings': self._private_settings(), 'data_dir': str(self.folder), 'recovered': self.recovered,
                'sim': self.sim.snapshot() if self.sim else None}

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
        rows=self.db.search_contacts(keyword, day, permission, status)
        titles={}
        for row in rows:
            if row.get('article_id'):
                identity=(row['article_id'],row['article_version'])
                if identity not in titles:titles[identity]=self.articles.get(*identity)['title']
                row['article_title']=titles[identity]
        return rows

    def op_publish_notice(self,record):
        return self.notices.save_version(record)

    def op_article_file(self,path):
        return extract_file(path)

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
        return self.article_runs.check(article_id,recipients)

    def op_article_demo_start(self,article_token,notice_scope_checked=False):
        if self.demo_model!='fixture' or self.active or self.batch:
            raise ValueError('请在空闲的离线模拟工作台中演示文章。')
        article=self.article_runs.peek(article_token)
        if article['purpose']=='notice' and notice_scope_checked is not True:
            raise ValueError('请先核对模拟名单的通知事项。')
        self.article_demo_tasks=self.article_runs.activate(article_token)
        return self.op_article_demo_next()

    def op_article_demo_next(self):
        if self.demo_model!='fixture' or self.active or not self.article_demo_tasks:
            raise ValueError('请先结束当前模拟通话，或重新检查演示名单。')
        qid,cid,number,purpose,revision=self.article_demo_tasks[0]
        try:
            result=self._start_call(qid,'manual',purpose=='notice',revision,expected_target=(cid,number,purpose),article_demo=True)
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
            key=self.config['ark_key'] if not self.demo_model else ''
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

    def op_confirm_sale(self,call_id):
        self.db.confirm_sale(positive(call_id))
        return True

    def op_review_notice(self,call_id,action,quote=''):
        self.db.review_notice(positive(call_id),{'action':action,'quote':quote})
        return True

    def op_make_queue(self):
        added=self.db.make_queue(300)
        self.db.log('queue',f'已生成今日名单，本次新增 {added} 位客户。')
        return added

    def op_start_call(self, queue_id, mode='manual',scope_checked=False,revision=None):
        return self._start_call(queue_id,mode,scope_checked,revision)

    def _start_call(self,queue_id,mode,scope_checked,revision,expected_serial=None,expected_target=None,article_demo=False):
        if self.demo_model and mode!='manual': raise ValueError('模拟工作台仅接受本地手动模拟，已禁止真实拨号。')
        if mode not in ('manual','tel','adb'): raise ValueError('请选择拨号方式。')
        queue_id=positive(queue_id)
        if self.active is not None: raise ValueError('已有进行中的通话，请先登记结果。')
        phone=android_phone.connected_phone(expected_serial) if mode=='adb' else None
        if mode!='manual' and self.config['audio_transport']=='rtc':
            self._rtc_media()  # validate credentials and budget before transmitting a dial request
        voice=voices.BY_ID[self.voice_id]
        handset=None
        if phone:
            with self.db._db() as db:
                target=db.execute('SELECT c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id WHERE q.id=?',(queue_id,)).fetchone()
            if not target:raise ValueError('无有效的排期任务。')
            handset=auto_calls.Handset(TelecomWatch(phone,target['phone']))
            initial=handset.watch.arm()
            if initial.state=='ambiguous' or (expected_target and initial.state!='ready'):raise ValueError(initial.detail)
            if initial.state!='ready':handset=None
        if expected_target and not article_demo and self.batch.cancel.is_set():raise ValueError('无人值守已停止。')
        self.active = self.db.start_call(queue_id,scope_checked=scope_checked,revision=revision,
                    voice=(voice.id,self.voice_provider,voices.reference(voice,self.voice_provider)),
                    inference_provider='ark' if article_demo or (expected_target and self.batch.article) else self.config['inference_provider'],
                    audio_transport=self.config['audio_transport'],
                    expected_number=target['phone'] if phone else None,expected_target=expected_target,
                    cancellation=self.batch.cancel if expected_target and not article_demo else None,article_demo=article_demo)
        self.serial = self.disposition = self.voice_phase = None
        call = self._current()
        try:
            if mode=='tel': os.startfile('tel:'+call['phone'])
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
        if h.release_uncertain and h.state!='disconnected':
            h.detail='手机尚未确认上次挂机，请在手机上核对。';h.can_end=False
        if previous[0]!=h.state:
            self.db.mark_phone(cid,h.state,'local_request' if h.requested_at and h.state=='disconnected' else '')
        if h.state=='disconnected':
            h.pending=False;h.can_end=False
            self._quiesce_phone(cid,False)
            self.db.log('call','手机已确认本通断开。',cid)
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
        return self._hangup(call_id)

    def op_unattended_start(self,caller_name='',notice_scope_checked=False,record_calls=False,consent_note='',article_token=None):
        if self.demo_model or self.active or self.batch:raise ValueError('请在空闲的正式工作台启动无人值守。')
        if not isinstance(caller_name,str) or not caller_name.strip() or len(caller_name)>60:raise ValueError('请填写实际来电单位或服务名称（最多 60 字）。')
        if type(notice_scope_checked) is not bool or type(record_calls) is not bool or not isinstance(consent_note,str) or len(consent_note)>400:
            raise ValueError('请核对批次授权设置。')
        self._refresh_portable_devices()
        tasks=[]
        article=self.article_runs.peek(article_token) if article_token is not None else None
        if article and article['purpose']=='notice' and not notice_scope_checked:
            raise ValueError('请核对本批客户的联系许可涵盖这篇通知。')
        for r in ([] if article else self.db.queue()):
            if r['status']!='queued' or r.get('article_id'):continue
            rev=None
            if r['purpose']=='notice':
                if not notice_scope_checked:continue
                try:rev=self.op_preview_notice(r['id'])['revision']
                except ValueError:continue
            elif not self.catalog.options(r['contact_id']):continue
            tasks.append((r['id'],r['contact_id'],r['phone'],r['purpose'],rev))
        if not article and not tasks:raise ValueError('今天没有已获许可且具有有效话术的待拨任务。')
        cfg=self.config
        if any(type(cfg[k]) is not int for k in ('input_id','output_id')):raise ValueError('请先选择这台电脑的来话与回话音频端点。')
        if record_calls and (not cfg['caller_device'] or not cfg['agent_device'] or cfg['agent_device']==cfg['caller_device']):
            raise ValueError('请先选择两条独立的录音端点。')
        if record_calls:_ffmpeg()
        if record_calls and cfg['auto_analyze'] and (not cfg['key'] or ((article or cfg['inference_provider']=='ark') and not cfg['ark_key'])):
            raise ValueError('自动转写与分析所需密钥未配置，请补齐或关闭自动分析。')
        if cfg['audio_transport']=='rtc':self._rtc_media()
        if cfg['asr_provider']=='dashscope' and not cfg['key']:raise ValueError('所选来话识别需要百炼密钥。')
        if self.voice_provider=='fish' and not cfg['fish_key']:raise ValueError('所选音色需要 Fish Audio 密钥。')
        if article and not cfg['ark_key']:raise ValueError('文章通话需要设备设置中的方舟标准 API Key。')
        if any(r[3]=='product' for r in tasks) and not cfg['ark_key' if cfg['inference_provider']=='ark' else 'openai_key']:
            raise ValueError('产品任务需要所选文字模型的 API Key。')
        phone=android_phone.connected_phone()
        from guided_voice import _rate,_sound
        sd=_sound();_rate(sd,cfg['input_id'],'input');_rate(sd,cfg['output_id'],'output')
        if self.portable_path and caller_name.strip()!=cfg['caller_name']:self.op_settings(caller_name=caller_name.strip())
        if article:tasks=self.article_runs.activate(article_token)
        b=auto_calls.Batch(self,tasks,phone,caller_name.strip(),record_calls,consent_note.strip(),article=bool(article))
        self.batch=b
        threading.Thread(target=b.run,daemon=True).start()
        return {'count':len(tasks)}

    def op_unattended_stop(self):
        return self._stop_batch(self.batch)

    def _article_task_current(self, queue_id, revision):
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

    def op_consent(self,sdk_authorized=False,fish_authorized=False,sdk_provider='openai',rtc_authorized=False,ark_analysis_authorized=False):
        return self._grant_consent(sdk_authorized,fish_authorized,sdk_provider,rtc_authorized,ark_analysis_authorized)

    def _grant_consent(self,sdk_authorized,fish_authorized,sdk_provider,rtc_authorized,ark_analysis_authorized,verbal=None):
        self._check_phone_live()
        if self.handset and self.handset.state=='dialing':raise ValueError('请等待手机接通。')
        call=self._current()
        if not all(type(v) is bool for v in (sdk_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized)):raise ValueError('请明确确认本次授权。')
        self.db.set_recording_consent(call['id'],sdk_authorized=sdk_authorized,fish_authorized=fish_authorized,
                                      sdk_provider=sdk_provider,rtc_authorized=rtc_authorized,ark_analysis_authorized=ark_analysis_authorized,verbal=verbal)
        if verbal:
            self.db.log('permission','本机已取得本通明确口头同意。',call['id'],call['contact_id'])
            return True
        if ark_analysis_authorized and not call['ark_analysis_consent_at']:
            self.db.log('permission','坐席已登记本通转写文字由火山方舟提取要点的授权。',call['id'],call['contact_id'])
        if rtc_authorized and not call['rtc_consent_at']:
            self.db.log('permission','坐席已登记本通使用火山 RTC 传输双方语音的授权。',call['id'],call['contact_id'])
        if fish_authorized and call['voice_provider']=='fish' and not call['fish_consent_at']:
            self.db.log('permission','坐席已登记本通播报文字交由 Fish Audio 合成的授权。',call['id'],call['contact_id'])
        if sdk_authorized and not call['sdk_authorized']:
            name='火山方舟 DeepSeek-V4.1-Flash' if sdk_provider=='ark' else 'OpenAI'
            if self.demo_model=='fixture':name='离线模拟模型'
            self.db.log('permission',f'坐席已登记本通必要问句与目录信息交由 {name} 处理的授权。',call['id'],call['contact_id'])
        if not call['recording_consent']:
            self.db.log('permission','坐席已登记本通 AI、录音及云处理同意。',call['id'],call['contact_id'])
        return True

    def op_revoke(self):
        call=self._current(); self.op_bot_stop()
        if self.batch:self.batch.end_reason='客户撤回本通同意。'
        saved=call['recording']
        try:
            if self.rec: saved=self.op_record_stop()
        finally:
            self.db.revoke_recording_consent(call['id'])
            self.db.log('permission','本次处理授权已撤回。',call['id'],call['contact_id'])
            if saved: self._wav(saved,must_exist=False).unlink(missing_ok=True)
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
        path=rec.stop(); self.db.attach_recording(self.active,path)
        self.db.log('recording','录音已结束并保存。',self.active,self._current()['contact_id'])
        return str(path)

    def _rtc_media(self):
        app_id=self.config['rtc_app_id']
        media=volc_rtc.RtcMedia(self.db,app_id,self.config['rtc_app_key'],self.config['rtc_budget'],
                                lambda msg:self.notify('rtc_media',msg))
        if volc_rtc.usage(self.db,app_id)+2>self.config['rtc_budget']:raise ValueError('本机的 RTC 免费分钟预算不足。')
        return media

    def op_bot_start(self,mode='rules'):
        self._check_phone_live()
        self._refresh_portable_devices()
        call=self._current(); cid=call['contact_id']; ident=call['id']
        notice=call['purpose']=='notice'
        article=bool(call.get('article_id'))
        if mode not in ('rules','sdk','notice','article') or article!=(mode=='article') or (not article and notice!=(mode=='notice')):
            raise ValueError('通话模式与本次任务用途不符。')
        confirmed=call['seat_confirmed_connection_at'] or call['phone_connected_at']
        if notice and not confirmed:raise ValueError('请先确认本次通知电话已接通。')
        if self.demo_model and mode=='rules':raise ValueError('模拟窗口请使用单通自动。')
        if mode in ('sdk','article') and (not confirmed or not call['sdk_authorized']):
            raise ValueError('请先确认本次已经接通，并登记本通 SDK 云处理授权。')
        if not self.db.can_stream(ident,cid): raise ValueError('请先核对营销许可并登记本次 AI 与云处理同意。')
        rtc=None
        if call['audio_transport']=='rtc':
            if self.demo_model or not call['rtc_consent_at'] or not confirmed:
                raise ValueError('请确认电话接通，并取得本通将双方语音交由火山 RTC 实时传输的授权。')
            rtc=self._rtc_media()
        if call['voice_provider']=='fish':
            if not call['fish_consent_at']:raise ValueError('请先登记本通使用 Fish Audio 合成播报文字的授权。')
            if not self.config['fish_key']:raise ValueError('请在设备设置中填写 Fish Audio API Key。')
        if (self.bot and self.bot.running) or self.sdk_dialogue: raise ValueError('当前 AI 已启动。')
        if not notice and not article and not self.catalog.options(cid): raise ValueError('没有已生效、适用于本客户的产品答复，请核实资料。')
        token=object()
        if article:
            with self.db._db() as db:
                row=db.execute('SELECT params_json,article_basis FROM daily_queue WHERE id=?',(call['queue_id'],)).fetchone()
            def permitted():
                if self.active!=ident or self.voice_token is not token:return False
                with self.db._db() as db:
                    auth=db.execute("""SELECT 1 FROM calls WHERE id=? AND outcome='active' AND phone_ended_at IS NULL
                        AND recording_consent=1 AND sdk_consent_at IS NOT NULL""",(ident,)).fetchone()
                    return bool(auth and current_task(db,call['queue_id'],row['article_basis']))
            lookup=None if self.demo_model=='fixture' else create_lookup(self.config['ark_key'])
            dialogue=ArticleDialogue(self.articles.get(call['article_id'],call['article_version']),json.loads(row['params_json']),
                    customer_name=call['name'],is_current=permitted,lookup=lookup,
                    record=lambda event,plan:self.article_runs.record(ident,event,plan))
            self.voice_token=token
            self.sdk_dialogue=dialogue;self.sdk_mode='article'
            if self.demo_model:
                try:
                    plan=dialogue.initial()
                    if not dialogue.authorize(plan,'preview'):raise ValueError('文章或授权已变化。')
                except Exception:
                    self.op_bot_stop()
                    raise
                self.voice_phase='listening'
                return dict(mode='article',phase='listening',plan=plan)
        else:
            dialogue=NoticeDialogue(self.db,call) if notice else ProductDialogue(self.db,self.catalog,self.profiles,cid,ident)
        if notice and not article:
            self.sdk_dialogue=dialogue;self.sdk_mode='notice'
            if self.demo_model:
                self.voice_token=token
                plan=dialogue.initial()
                if not dialogue.authorize(plan,'preview'):
                    self.op_bot_stop();raise ValueError('通知或授权已失效。')
                self.voice_phase='listening'
                return {'mode':'notice','phase':'listening','plan':plan}
        if mode=='sdk':
            provider=call['inference_provider']
            self.sdk_worker=AgentWorker(self.demo_model or 'live',self.config['ark_key' if provider=='ark' else 'openai_key'],provider)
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
                if self.batch:self.batch.last_activity=time.monotonic()
                phase, message=VOICE_EVENTS[key]
                self.voice_phase=phase
                self.db.log('voice',message,ident,cid)
                self.notify('activity',message)
        def handoff(reason):
            with self.lock:
                if self.active!=ident or self.voice_token is not token: return
                if article and self.batch and not self.batch.end_reason:self.batch.keep_line=True
                self._end_sdk()
                self.voice_phase='handoff'
                self.db.log('handoff','AI 会话已停止，请人工接手。',ident,cid)
                self.notify('handoff',reason)
        def declined():
            with self.lock:
                if self.active==ident and self.voice_token is token:
                    self.db.set_permission(cid,'blocked','当次通话明确要求停止后续营销')
                    if self.batch:self.batch.end_reason='客户要求停止后续联系。'
                    self.disposition='declined';self.notify('changed','已记录拒绝后续营销，请核对并结束通话。')
        def reply(text):
            result=dialogue.reply(text)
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
        def authorize(plan):
            if not dialogue.authorize(plan):return False
            return mode!='sdk' or self.sdk_receipts.add(ident,'ark' if call['inference_provider']=='ark' else 'sdk',plan)
        def notice_played(plan):
            with self.lock:
                if self.active!=ident or self.voice_token is not token:return
                if self.batch and plan.get('kind') in ('ack','stop'):
                    self.batch.end_reason='客户已给出收悉原话，待复核。' if plan['kind']=='ack' else '客户要求结束本通。'
                if article:
                    dialogue.completed(plan)
                elif notice and dialogue.completed(plan):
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

        watched=self.handset
        def can_process():
            if watched and (watched.stop.is_set() or not watched.live or (self.batch and watched.automation_interrupted)):
                return False
            return dialogue.can_process() and (rtc is None or bool(self.db.get_call(ident)['rtc_consent_at']))

        bot=GuidedAgent(self.config['input_id'],self.config['output_id'],status,key=self.config['key'],
                        workspace_id=self.config['workspace_id'],get_initial=dialogue.initial,get_reply=reply,
                        can_process=can_process,authorize=authorize,still_current=dialogue.still_current,
                        on_decline=declined,on_handoff=handoff,on_phase=phase_change,
                        on_played=notice_played if notice or article or self.batch else None,render_voice=render_voice,
                        on_interrupted=dialogue.interrupted if article else None,
                        asr_provider=self.config['asr_provider'],rtc=rtc)
        self.voice_token=token;self.rtc_session=rtc
        try: bot.start()
        except Exception:
            self.voice_token=self.rtc_session=None
            self._end_sdk()
            self.db.log('error','AI 会话未能启动，请核对设备与配置。',ident,cid)
            raise
        self.bot=bot
        self.voice_phase='thinking'
        self.db.log('voice','AI 会话已启动，正在准备开场。',ident,cid)
        return True

    def _end_sdk(self):
        self.demo_clip=None
        if isinstance(self.sdk_dialogue,ArticleDialogue):self.sdk_dialogue.interrupted()
        worker,self.sdk_worker=self.sdk_worker,None
        self.sdk_mode='off';self.sdk_dialogue=None
        if worker:worker.stop()

    def op_handoff(self):
        if self.batch:
            self.batch.cancel.set();self.batch.message('坐席接手，本批已暂停')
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
                    ok=dialogue.authorize(plan,'preview') if mode in ('notice','article') else self.sdk_receipts.add(ident,mode,plan)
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
        self.rtc_session=None
        self.voice_token=self.voice_phase=None
        bot,self.bot=self.bot,None
        if bot:bot.stop()
        self._end_sdk()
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
        self.op_bot_stop(); self.op_record_stop();self.db.finish_call(ident,outcome,converted,connected,notice_result)
        if h:h.stop.set()
        self.handset=None
        self.active=self.serial=self.disposition=None
        call=self.db.get_call(ident)
        if (self.config['auto_analyze'] if auto_analyze is None else auto_analyze) and call['recording'] and not post_consent_error(call,'both'):
            try: self.op_process(ident,'both')
            except (RuntimeError, ValueError) as exc: self.notify('status',f'通话已保存，云端处理未开始。{exc}')
        return True

    def op_call_detail(self,call_id):
        ident=positive(call_id)
        with self.db._db() as db:
            article=self.article_runs.detail(db,ident)
            notice=None if article else public_receipt(db,ident)
            turns=[dict(r) for r in db.execute('SELECT * FROM notice_turns WHERE call_id=? ORDER BY id',(ident,))] if notice else []
        return {'call':self.db.get_call(ident),'audit':self.catalog.history(ident),'sdk_turns':self.sdk_receipts.for_call(ident),'notice':notice,'notice_turns':turns,'article':article}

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

    def op_sim_incoming(self, article_id, params=None, customer_name=''):
        self._sim_guard()
        article = self.articles.get(positive(article_id))
        if not article['enabled']:
            raise ValueError('请选择已启用的文章。')
        params = {} if params is None else params
        if not isinstance(params, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in params.items()):
            raise ValueError('模拟客户字段格式无效。')
        name = (customer_name or '').strip()
        if len(name) > 40:
            raise ValueError('模拟客户称呼请控制在 40 字以内。')
        key = '' if self.demo_model else self.config['ark_key']
        self.sim = sim_call.SimCall(
            article, params, customer_name=name, voice_id=self.voice_id, voice_provider=self.voice_provider,
            voice_key=self.config['fish_key'], lookup=create_lookup(key) if key else None,
            recognize=self._sim_recognize, is_current=lambda: self._sim_article_current(article),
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
        if 'asr_provider' not in values and 'key' in values:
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
        preferences=('inference_provider','audio_transport','rtc_app_id','rtc_budget')
        new={**self.config,**values}
        if self.active and self._current()['automated_consent_quote'] and new['asr_provider']!=self.config['asr_provider']:
            raise ValueError('本次自动授权已固定语音识别服务。')
        if new['inference_provider'] not in ('openai','ark') or new['audio_transport'] not in ('local','rtc'):
            raise ValueError('请选择有效的文字模型和实时音频通道。')
        app_id=new['rtc_app_id']
        if app_id and (len(app_id)!=24 or not app_id.isascii() or not app_id.isalnum()):raise ValueError('RTC AppID 应为控制台提供的 24 位标识。')
        if self.active and any(new[k]!=self.config[k] for k in preferences):
            raise ValueError('本通已固定模型和音频通道，请结束通话后切换。')
        if self.demo_model and (new['audio_transport']!='local' or new['inference_provider']!='openai'):
            raise ValueError('模拟工作台使用本机通道。')
        for k in ('fish_key','ark_key','rtc_app_key'):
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
        if provider=='fish' and not (values.get('fish_key') or self.config['fish_key']):
            raise ValueError('请先填写 Fish Audio API Key 再启用在线音色。')
        changed=any(new[k]!=self.config[k] for k in preferences)
        if self.portable_path:
            if provider not in voices.PROVIDERS or (self.active and provider!=self.voice_provider):
                raise ValueError('请在通话结束后选择有效的音色服务。')
            self._save_portable(new,values,self.voice_id,provider)
            self.voice_provider=provider
        elif provider!=self.voice_provider or changed:
            self._set_voice(self.voice_id,provider,tuple(new[k] for k in preferences) if changed else None)
        self.config.update(values);return self._private_settings()

    def op_process(self,call_id,kind):
        ident=positive(call_id);call=self.db.get_call(ident)
        if kind not in ('asr','facts','both'):raise ValueError('请选择处理方式。')
        reason=post_consent_error(call,kind)
        if reason:raise ValueError(reason)
        if kind in ('asr','both') and not self.config['key']:raise ValueError('录音转写需要北京百炼密钥。')
        ark=call['inference_provider']=='ark'
        if kind in ('facts','both'):
            if not self.config['ark_key' if ark else 'key']:raise ValueError('请配置本通文字分析服务的密钥。')
        if kind in ('asr','both'): self._wav(call['recording'])
        if kind=='facts' and not call['transcript']:raise ValueError('请先完成转写。')
        if ident in self.processing: raise ValueError('本通记录正在处理。')
        if self.jobs.full():raise ValueError('云端处理队列已满，请稍后重试。')
        self.processing.add(ident)
        self.db.log('analysis','通话资料已加入云处理队列。',ident,call['contact_id'])
        self.jobs.put_nowait((ident,kind,self.config['key'],self.config['workspace_id'],self.config['ark_key'] if ark else None));return True

    def _work(self):
        while True:
            job=self.jobs.get()
            if job is None: return
            ident,kind,key,space,ark_key=job
            try:
                call=self.db.get_call(ident)
                reason=post_consent_error(call,kind)
                if reason:raise ValueError(reason)
                if kind in ('asr','both'):
                    text=transcribe(self._wav(call['recording']),key,space);self.db.save_transcript(ident,text)
                    self.db.log('analysis','录音转写已保存。',ident,call['contact_id'])
                if kind in ('facts','both'):
                    call=self.db.get_call(ident)
                    reason=post_consent_error(call,'facts')
                    if reason:raise ValueError(reason)
                    text=call['transcript']
                    if call['inference_provider']=='ark':
                        facts=analyze(text,ark_key,purpose=call['purpose'],provider='ark')
                    else:
                        facts=analyze(text,key,space,purpose=call['purpose'])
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
        if self.batch:self.op_unattended_stop()
        self.op_bot_stop()
        self.sim=None
        if self.active:
            if self.handset:self.handset.stop.set()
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
            svc=Service(folder,event,portable_path=portable_config.config_path())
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
                        if request.get('op')=='_rtc_event':
                            media=svc.rtc_session
                            if media and media.session_id==request.get('sessionId'):
                                media.accept(request.get('message',{}))
                            continue
                        if request.get('op') in ('voice_sample','article_file','article_try') or (request.get('op') in ('sdk_demo_turn','prepare_notice_audio') and svc.demo_model):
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
    except (ValueError,RuntimeError,OSError) as exc:
        send({'event':'fatal','message':safe_error(exc)});return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
