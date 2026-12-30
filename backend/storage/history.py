from pathlib import Path
from backend.integrations.ai_service import analyze, transcribe
from backend.storage.call_archive import read_history
from backend.app.validation import positive, safe_error
from backend.calls.authorization import post_consent_error, _POST_REVIEW_PENDING


class History:
    def __init__(self, app):
        self.app = app

    def _wav(self, raw, *, must_exist=True):
        app = self.app
        if not raw:
            raise ValueError('没有可用的录音。')
        path = Path(raw).resolve()
        if path.parent != app.record_dir or path.suffix.lower() != '.wav' or (must_exist and not path.is_file()):
            raise ValueError('录音不可用或不在本工作台录音目录中。')
        return path

    def _complete_post_review(self,ident,grant,clear):
        app = self.app
        with app.lock:
            if app.closed:return
            resume=app.post_reviews.pop(ident,False)
            if not clear:
                app.db.log('permission','末轮来话需人工核对，已暂停本通事后云处理。',ident)
                return
            with app.db._db(write=True) as db:
                restored=db.execute("""UPDATE calls SET automated_post=? WHERE id=? AND automated_post=?
                    AND recording_consent=1 AND article_consent_at IS NOT NULL""",
                    (grant,ident,_POST_REVIEW_PENDING)).rowcount
            if restored and resume:self._auto_post(ident)

    def _auto_post(self,ident):
        app = self.app
        try:self.op_process(ident,'both')
        except (RuntimeError,ValueError) as exc:app.notify('status',f'通话已保存，云端处理未开始。{exc}')

    def op_call_detail(self,call_id):
        app = self.app
        ident=positive(call_id)
        call=app.db.get_call(ident)
        with app.db._db() as db:
            article=app.article_runs.detail(db,ident)
            pending=bool(db.execute('SELECT 1 FROM pending_recording_deletions WHERE call_id=?',(ident,)).fetchone())
            history=read_history(db,ident) if call['historical'] and not article else {}
        task=app.tasks.for_queue(call['queue_id'])
        context={k:task[k] for k in ('id','name','assistant_name','goal')} if task else None
        return {'call':call,'article':article,'task':context,'pending_media_delete':pending,**history}

    def _editable_call(self,call_id):
        app = self.app
        ident=positive(call_id)
        if ident<=app.db.historical_call_limit:
            raise ValueError('历史通话仅供查看。')
        return ident

    def op_playback(self,call_id):
        app = self.app
        return str(self._wav(app.db.get_call(positive(call_id))['recording']))

    def op_delete_media(self,call_id):
        app = self.app
        ident=self._editable_call(call_id)
        if ident==app.active or ident in app.processing: raise ValueError('通话或分析进行中。')
        saved=app.db.get_call(ident)['recording']
        if saved:self._wav(saved,must_exist=False)
        app.db.delete_call_data(ident,queue_unlink=True)
        self._unlink_pending(ident)
        return True

    def _unlink_pending(self,ident):
        app = self.app
        with app.db._db(write=True) as db:
            for row in db.execute('SELECT path FROM pending_recording_deletions WHERE call_id=?',(ident,)):
                self._wav(row['path'],must_exist=False).unlink(missing_ok=True)
            db.execute('DELETE FROM pending_recording_deletions WHERE call_id=?',(ident,))

    def op_process(self,call_id,kind):
        app = self.app
        ident=self._editable_call(call_id);call=app.db.get_call(ident)
        if kind not in ('asr','facts','both'):raise ValueError('请选择处理方式。')
        reason=post_consent_error(call,kind)
        if reason:raise ValueError(reason)
        if kind in ('asr','both') and not app.config['key']:raise ValueError('录音转写需要北京百炼密钥。')
        if kind in ('facts','both') and not app.config['ark_key']:raise ValueError('请配置方舟标准 API Key。')
        if kind in ('asr','both'): self._wav(call['recording'])
        if kind=='facts' and not call['transcript']:raise ValueError('请先完成转写。')
        if ident in app.processing: raise ValueError('本通记录正在处理。')
        if app.jobs.full():raise ValueError('云端处理队列已满，请稍后重试。')
        app.processing.add(ident)
        app.db.log('analysis','通话资料已加入云处理队列。',ident,call['contact_id'])
        app.jobs.put_nowait((ident,kind,app.config['key'],app.config['workspace_id'],app.config['ark_key']));return True

    def _work(self):
        app = self.app
        while not app.closed or not app.jobs.empty():
            job=app.jobs.get()
            if job is None: return
            ident,kind,key,space,ark_key=job
            try:
                call=app.db.get_call(ident)
                reason=post_consent_error(call,kind)
                if reason:raise ValueError(reason)
                if kind in ('asr','both'):
                    text=transcribe(self._wav(call['recording']),key,space)
                    with app.lock:
                        reason=post_consent_error(app.db.get_call(ident),'asr')
                        if reason:raise ValueError(reason)
                        app.db.save_transcript(ident,text)
                    app.db.log('analysis','录音转写已保存。',ident,call['contact_id'])
                if kind in ('facts','both'):
                    call=app.db.get_call(ident)
                    reason=post_consent_error(call,'facts')
                    if reason:raise ValueError(reason)
                    text=call['transcript']
                    facts=analyze(text,ark_key,purpose=call['purpose'])
                    with app.lock:
                        reason=post_consent_error(app.db.get_call(ident),'facts')
                        if reason:raise ValueError(reason)
                        app.db.save_analysis(ident,facts)
                if kind in ('facts','both'): app.db.log('analysis','关键信息与引文已保存。',ident,call['contact_id'])
                message=f'第 {ident} 通的处理结果已保存。'
            except Exception as exc:
                message=f'第 {ident} 通云端处理未完成。{safe_error(exc)}'
                app.db.log('error','云处理未完成，可在通话档案中检查并重试。',ident)
            finally:
                with app.lock: app.processing.discard(ident)
                app.jobs.task_done()
            app.notify('changed',message)
