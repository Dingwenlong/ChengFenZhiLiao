from backend.dialogue.article_book import extract_file, suggest_purpose
from backend.dialogue.article_dialogue import ArticleDialogue, create_lookup
from backend.app.validation import positive, local_import_path


class Workspace:
    def __init__(self, app):
        self.app = app

    def op_import_file(self, kind, path):
        app = self.app
        if kind != 'contacts':
            raise ValueError('选择有效的导入类型。')
        path = local_import_path(path)
        if path.suffix.lower() not in ('.csv', '.xlsx') or not path.is_file():
            raise ValueError('请选择本机 CSV 或 XLSX 文件。')
        result = app.db.import_file(path)
        app.db.log('import', f"已导入 {result['added']} 位客户，重复 {result['duplicate']} 条，无效 {result['invalid']} 条。")
        return result

    def op_grant_contacts(self, contact_ids, scope, evidence, verified=False):
        app = self.app
        count=app.db.grant_contacts(contact_ids,scope,evidence,verified)
        app.db.log('permission',f'已批量核实 {count} 位客户的联系许可。')
        return count

    def op_permission(self, contact_id, permission, evidence='', scope=''):
        app = self.app
        if app.active and permission!='blocked' and app._current()['contact_id']==contact_id:
            raise ValueError('当前正在联系该客户，请先结束本通或直接登记停止联系。')
        app.db.set_permission(positive(contact_id),permission,evidence,scope)
        app.db.log('permission',{'allowed':'已登记联系用途与依据。','pending':'联系许可已设为待确认。','blocked':'已登记停止联系。'}[permission],contact_id=contact_id)
        if app.active and permission!='allowed' and app._current()['contact_id']==contact_id:
            if permission=='blocked':
                app.disposition='declined'
                if app.batch:
                    app.batch.end_reason='客户要求停止后续联系。'
            app.line._quiesce_phone(app.active,True)
            if app.batch and app.handset and not app.handset.live:
                app.dispatch._stop_batch(app.batch)
        return True

    def op_search_contacts(self, keyword='', day='', permission='', status=''):
        app = self.app
        rows=app.db.search_contacts(keyword, day, permission, status)
        with app.db._db() as db:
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
        app = self.app
        return app.articles.get(positive(article_id),positive(version) if version is not None else None)

    def op_article_publish(self,title,body,purpose,source='',article_id=None,expected_version=None):
        app = self.app
        return app.articles.publish(title,body,purpose,article_id=article_id,expected_version=expected_version,source=source)

    def op_article_disable(self,article_id,expected_version):
        app = self.app
        return app.articles.disable(positive(article_id),positive(expected_version))

    def op_article_candidates(self,article_id):
        app = self.app
        return app.article_runs.candidates(positive(article_id))

    def op_article_check(self,article_id,recipients,version=None):
        app = self.app
        article=app.articles.get(positive(article_id))
        if version is not None and positive(version)!=article['version']:
            raise ValueError('文章版本已变化，请重新选择。')
        result = app.article_runs.check(article_id,recipients)
        app.quick_check = (result['token'],app.dispatch._task_settings()) if result['token'] else None
        return result

    def op_article_demo_start(self,article_token,notice_scope_checked=False):
        app = self.app
        if app.demo_model!='fixture' or app.active or app.batch:
            raise ValueError('请在空闲的离线模拟工作台中演示文章。')
        if app.article_runs.peek(article_token)['purpose']=='notice' and notice_scope_checked is not True:
            raise ValueError('请核实模拟名单的通知范围。')
        app.article_demo_tasks=app.article_runs.activate(article_token)
        return self.op_article_demo_next()

    def op_article_demo_next(self):
        app = self.app
        if app.demo_model!='fixture' or app.active or not app.article_demo_tasks:
            raise ValueError('请先结束当前模拟通话，或重新检查演示名单。')
        qid,cid,number,purpose,revision=app.article_demo_tasks[0]
        try:
            result=app.line._start_call(qid,'manual',True,revision,expected_target=(cid,number,purpose),article_demo=True)
        except Exception:
            app.article_demo_tasks.clear()
            raise
        app.article_demo_tasks.pop(0)
        return result

    def op_article_try(self,article_id,question,history=None,params=None,version=None):
        app = self.app
        if not isinstance(question,str) or not question.strip() or len(question)>500:
            raise ValueError('请输入不超过 500 字的试问。')
        history=[] if history is None else history
        if not isinstance(history,list) or len(history)>8 or any(not isinstance(q,str) or len(q)>500 for q in history):
            raise ValueError('试问上下文无效。')
        with app.lock:
            article=app.articles.get(positive(article_id))
            if not article['enabled'] or (version is not None and positive(version)!=article['version']):
                raise ValueError('请重新选择已启用的文章版本。')
            key=app.config['ark_key'] if not app.demo_model and app.config['dialogue_provider']=='ark' else ''
        def valid():
            if app.closed:return False
            latest=app.articles.get(article_id)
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
        app = self.app
        app.db.confirm_sale(app.history._editable_call(call_id))
        return True

    def op_review_notice(self,call_id,action,quote='',manual_delivery=False):
        app = self.app
        app.db.review_notice(app.history._editable_call(call_id),{'action':action,'quote':quote,'manual_delivery':manual_delivery})
        return True
