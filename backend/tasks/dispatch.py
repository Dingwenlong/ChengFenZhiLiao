import threading
from backend.integrations import android_phone
from backend.customers.contact_permissions import require_scope
from backend.integrations import gemini_live
from backend.calls import auto_calls
from backend.tasks.eligibility import current_task, digest
from backend.integrations import voices
from backend.integrations.media import _ffmpeg
from backend.app.validation import positive, local_import_path


class Dispatch:
    def __init__(self, app):
        self.app = app

    def op_unattended_start(self,article_token,caller_name='',notice_scope_checked=False,record_calls=False,consent_note=''):
        app = self.app
        return self._start_batch(app.article_runs,article_token,caller_name,notice_scope_checked,record_calls,consent_note)

    def op_resolve_dispatch(self,call_id,outcome,phone_checked=False,correct_end=False):
        app = self.app
        if app.active or app.batch:
            raise ValueError('请先结束当前通话或批次，再核实历史结果。')
        return app.tasks.resolve_dispatch(call_id,outcome,phone_checked,correct_end)

    def op_task_get(self,task_id):
        app = self.app
        return app.tasks.get(task_id)

    def op_task_save(self,**values):
        app = self.app
        values.setdefault('dialogue_provider',app.config['dialogue_provider'])
        return app.tasks.save(**values)

    def op_task_import(self,article_id,path):
        app = self.app
        if app.batch or app.active:
            raise ValueError('请在通话和批次结束后导入任务名单。')
        return app.tasks.import_rows(article_id,local_import_path(path))

    def op_task_preview(self,task_id,contact_id,question=''):
        app = self.app
        return app.tasks.preview(task_id,contact_id,question)

    def _task_settings(self):
        app = self.app
        return digest([app.config,app.voice_provider,app.voice_id])

    def op_task_check(self,task_id,revision):
        app = self.app
        return app.tasks.check(task_id,revision,app.config['dialogue_provider'],self._task_settings())

    def op_task_start(self,task_id,revision,token,scope_checked=False):
        app = self.app
        task=app.tasks.checked_task(task_id,revision,token,scope_checked,self._task_settings())
        return self._start_batch(app.tasks.runs,token,task['caller_name'],scope_checked,
                                 bool(task['record_calls']),task['consent_note'],task)

    def op_task_demo_start(self,task_id,revision,token,scope_checked=False):
        app = self.app
        if app.demo_model!='fixture' or app.active or app.batch or (app.sim and app.sim.state!='ended'):
            raise ValueError('请在空闲的独立模拟工作台演练任务。')
        task=app.tasks.checked_task(task_id,revision,token,scope_checked,self._task_settings())
        rows,_=app.tasks.schedule(app.tasks.runs,token,'ark',task['caller_name'],False,'',True,task)
        qid,cid,number,purpose,signature=rows[0]
        try:
            return app.line._start_call(qid,'manual',scope_checked,signature,
                                    expected_target=(cid,number,purpose),article_demo=True)
        except Exception:
            app.tasks.settle(task_id,'本地演练未能开始，请核对后重新检查。')
            raise

    def op_task_pause(self,task_id,revision):
        app = self.app
        if not app.batch or (app.batch.task_id,app.batch.task_revision)!=(positive(task_id),positive(revision)):
            raise ValueError('运行中的任务已变化，请刷新后重试。')
        return self._stop_batch(app.batch)

    def op_task_cancel(self,task_id,revision):
        app = self.app
        return app.tasks.cancel(task_id,revision)

    def _start_batch(self,runs,article_token,caller_name,notice_scope_checked,record_calls,consent_note,task=None):
        app = self.app
        app.db.ensure_dispatch_clear()
        if app.demo_model or app.active or app.batch:raise ValueError('请在空闲的正式工作台启动无人值守。')
        if app.sim and app.sim.state!='ended':raise ValueError('请先结束模拟通话。')
        if not isinstance(caller_name,str) or not caller_name.strip() or len(caller_name)>60:raise ValueError('请填写实际来电单位或服务名称（最多 60 字）。')
        if type(notice_scope_checked) is not bool or type(record_calls) is not bool or not isinstance(consent_note,str) or len(consent_note)>400:
            raise ValueError('请核对批次授权设置。')
        app.devices.verify_audio_endpoints()
        runs.peek(article_token)
        require_scope(notice_scope_checked)
        if task is None and app.quick_check != (article_token,self._task_settings()):
            raise ValueError('设备或语音设置已变化，请重新检查。')
        cfg=app.config
        profile=app.tasks.profile(task) if task else None
        selected_voice=profile.get('voice_id') if profile and cfg['dialogue_provider']=='ark' else ''
        if selected_voice and app.voice_provider=='local' and selected_voice not in voices.local_voices():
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
            if cfg['audio_transport']=='rtc':app.conversation._rtc_media()
            if cfg['asr_provider']=='dashscope' and not cfg['key']:raise ValueError('所选来话识别需要百炼密钥。')
            if app.voice_provider=='fish' and not cfg['fish_key']:raise ValueError('所选音色需要 Fish Audio 密钥。')
            if not cfg['ark_key']:raise ValueError('文章通话需要设备设置中的方舟标准 API Key。')
        phone=android_phone.connected_phone()
        from backend.integrations.guided_voice import _rate,_sound
        sd=_sound();_rate(sd,cfg['input_id'],'input');_rate(sd,cfg['output_id'],'output')
        if not task and app.portable_path and caller_name.strip()!=cfg['caller_name']:app.devices.op_settings(caller_name=caller_name.strip())
        tasks,identity=app.tasks.schedule(runs,article_token,cfg['dialogue_provider'],caller_name.strip(),
                                           record_calls,consent_note.strip(),notice_scope_checked,task)
        b=auto_calls.Batch(app,tasks,phone,caller_name.strip(),record_calls,consent_note.strip(),notice_scope_checked)
        if task:
            b.ring_timeout=task['ring_timeout']
            b.interval_seconds=task['interval_seconds']
        if profile:
            b.template=profile['template']
        if selected_voice:
            b.voice_id=selected_voice
            if app.voice_provider=='local':b.prompt_voice=selected_voice
        b.task_id,b.task_revision=identity
        app.batch=b
        try:
            threading.Thread(target=b.run,daemon=True).start()
        except Exception:
            app.batch=None
            app.tasks.settle(b.task_id,'无法启动任务，请检查设备后重试。')
            raise
        return {'count':len(tasks)}

    def op_unattended_stop(self):
        app = self.app
        return self._stop_batch(app.batch)

    def _article_task_current(self, queue_id, revision):
        app = self.app
        task=app.tasks.for_queue(queue_id)
        if task and task['assistant_id']:
            try:app.tasks.profile(task)
            except ValueError:return False
        with app.db._db() as db:
            return current_task(db,queue_id,revision)

    def _stop_batch(self,b):
        app = self.app
        if not b:return True
        b.cancel.set();b.message('已停止无人值守')
        if app.active and app.active==b.call_id:
            app.line._quiesce_phone(app.active,False)
            if app.handset and app.handset.hangup_available:app.line._hangup(app.active)
            elif app.handset and app.handset.state=='unknown' and not (app.handset.review or app.handset.bound):
                app.handset.release_on_bind=True
                b.message('已停止批次，正在核对本通以挂机；状态不明时请在手机上结束')
        app.batch_status=b.status
        return True
