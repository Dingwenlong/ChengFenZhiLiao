"""Single-operator Windows desktop for consented product calls."""
import csv
import os
import queue as threadsafe
import re
import shutil
import subprocess
import threading
import uuid
from datetime import date
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from store import Store
from catalog import Catalog, PRODUCT_HEADERS
from customer_needs import CustomerNeeds, HEADERS as PROFILE_HEADERS
from product_dialogue import ProductDialogue
from media import Recorder, devices
from ai_service import transcribe, analyze

CONSENT_TEXT = '客户已明确同意由 AI 参与本次通话、录音，并将语音或转写交给阿里云百炼做转写和摘要。'
PERM = {'pending':'待确认','allowed':'已同意新品电话营销','blocked':'停止营销联系'}
STATUS = {'queued':'待呼叫','active':'处理中','done':'已处理','cancelled':'已撤销','canceled':'已撤销'}
RESULT = {'接通并结束':'connected','无人接听':'no_answer','忙线':'busy','明确拒绝后续营销':'declined','拨号失败':'failed','中途停止':'interrupted'}
FIELD = {'summary':'摘要','needs':'客户需求','next_action':'下一步','follow_up_time':'回访时间','customer_intent':'明确表达的意向'}

def present_date():
    return date.today().isoformat()

def display_phone(number):
    return number[:3]+'****'+number[-4:] if len(number)==11 else number

def data_dir():
    return Path(os.getenv('CALL_DESK_DATA') or (Path(os.getenv('LOCALAPPDATA') or Path.home())/'CustomerCallDesk'))

def enum_adb():
    adb=shutil.which('adb')
    if not adb:
        raise RuntimeError('未找到 Android 平台工具 adb。可改用 Windows 电话应用或手动拨号。')
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    run=subprocess.run([adb,'devices'],capture_output=True,text=True,timeout=10,creationflags=flags,check=True)
    serials=[line.split()[0] for line in run.stdout.splitlines()[1:] if len(line.split())==2 and line.split()[1]=='device']
    if len(serials)!=1: raise RuntimeError('需要且只能连接一台已授权调试的安卓手机。')
    return adb,serials[0]

def adb_action(args,serial=None):
    adb,current=enum_adb()
    if serial and current!=serial: raise RuntimeError('当前手机与发起通话的手机不同。')
    p=subprocess.run([adb,'-s',current,'shell',*args],capture_output=True,text=True,timeout=12,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode or re.search(r'(Exception|Error:|Permission Denial)',p.stderr+p.stdout,re.I):
        raise RuntimeError('安卓设备拒绝此操作。请在手机上检查权限或手动控制通话。')
    return current

def ask_error(root,err):
    messagebox.showerror('操作未完成',str(err) or type(err).__name__,parent=root)

class App:
    def __init__(self,root,folder):
        self.root=root; self.folder=Path(folder); self.db=Store(self.folder)
        self.catalog=Catalog(self.folder); self.profiles=CustomerNeeds(self.folder)
        self.preview_dialogue=None; self.preview_id=None
        self.recorddir=self.folder/'recordings'; self.recorddir.mkdir(exist_ok=True)
        self.active=None; self.rec=None; self.bot=None; self.serial=None; self.cloud_busy=False
        self.jobs=threadsafe.Queue(); self.auto_analyze=tk.BooleanVar(value=False)
        self.events=threadsafe.Queue(); self.call_day=present_date(); self.call_context=tk.StringVar(value='当前没有进行中的通话')
        self.status=tk.StringVar(value='就绪'); self.capture_map={}; self.playback_map={}; self.exit_in_progress=False
        root.title('新品电话工作台'); root.geometry('1040x720'); root.minsize(870,600)
        root.option_add('*Font', ('Microsoft YaHei UI',10)); st=ttk.Style(root); st.configure('Treeview',rowheight=28)
        self.tabs=ttk.Notebook(root); self.tabs.pack(fill='both',expand=True,padx=12,pady=10)
        self.people=self.page('客户名单'); self.products=self.page('产品与初配'); self.tasks=self.page('今日通话'); self.history=self.page('通话档案'); self.setup=self.page('设备与 AI')
        self.contacts_ui(); self.products_ui(); self.queue_ui(); self.history_ui(); self.setup_ui()
        ttk.Label(root,textvariable=self.status,anchor='w',wraplength=970).pack(fill='x',padx=17,pady=(0,10))
        self.refresh(); root.protocol('WM_DELETE_WINDOW',self.close); root.after(150,self.pump)

    def page(self,title):
        f=ttk.Frame(self.tabs,padding=10); self.tabs.add(f,text=title); return f

    def bar(self,frame):
        b=ttk.Frame(frame); b.pack(fill='x',pady=(2,7)); return b

    def button(self,parent,text,action):
        def invoke():
            try: action()
            except Exception as exc: ask_error(self.root,exc)
        b=ttk.Button(parent,text=text,command=invoke); b.pack(side='left',padx=(0,5)); return b

    def grid(self,frame,cols,height=12):
        panel=ttk.Frame(frame); panel.pack(fill='both',expand=True)
        t=ttk.Treeview(panel,columns=[c[0] for c in cols],show='headings',height=height,selectmode='browse')
        scroll=ttk.Scrollbar(panel,orient='vertical',command=t.yview);t.configure(yscrollcommand=scroll.set)
        for k,title,w in cols: t.heading(k,text=title);t.column(k,width=w,minwidth=45,anchor='w')
        t.pack(side='left',expand=True,fill='both');scroll.pack(side='right',fill='y');return t

    def label(self,frame,title):
        ttk.Label(frame,text=title,wraplength=940,justify='left').pack(anchor='w',pady=(3,9))

    def contacts_ui(self):
        f=self.people;self.label(f,'导入号码后，登记客户同意接收新品营销电话的时间、渠道和依据。已拒绝的号码会从候选名单中排除。')
        b=self.bar(f);self.button(b,'导入 CSV / Excel',self.import_csv);self.button(b,'保存空白模板',self.template);self.button(b,'登记营销同意',lambda:self.permission('allowed'));self.button(b,'停止营销联系',lambda:self.permission('blocked'))
        b=self.bar(f);self.query=tk.StringVar();ttk.Label(b,text='搜索姓名或号码').pack(side='left',padx=5);ttk.Entry(b,textvariable=self.query,width=26).pack(side='left',padx=4); self.button(b,'搜索',self.refresh)
        self.ct=self.grid(f,[('name','姓名',120),('phone','手机号',140),('permission','联系状态',150),('evidence','依据',460)])
        b=self.bar(f);self.button(b,'查看选中客户的初配与问答',lambda:self.preview_from(self.ct));self.button(b,'编辑客户初配资料',self.edit_profile)

    def products_ui(self):
        f=self.products
        self.label(f,'发布审核完成的整版问答，再导入客户已有的需求标签或业务员预选的产品编号。请在「客户名单」或「今日通话」选择想预演的客户。')
        b=self.bar(f)
        self.button(b,'发布产品问答表',lambda:self.import_product_data(True))
        self.button(b,'导入客户初配资料',lambda:self.import_product_data(False))
        self.button(b,'产品问答模板',lambda:self.save_headers(PRODUCT_HEADERS,'产品问答模板.csv'))
        self.button(b,'初配资料模板',lambda:self.save_headers(PROFILE_HEADERS,'客户初配资料模板.csv'))
        self.catalog_info=tk.StringVar();ttk.Label(f,textvariable=self.catalog_info).pack(anchor='w',pady=6)
        self.preview_text=tk.Text(f,height=15,wrap='word',font=('Microsoft YaHei UI',10)); self.preview_text.pack(fill='both',expand=True,pady=6);self.preview_text.configure(state='disabled')
        b=self.bar(f);self.preview_question=tk.StringVar();ttk.Entry(b,textvariable=self.preview_question).pack(side='left',expand=True,fill='x',padx=(0,8));self.button(b,'模拟客户提问',self.try_question);self.button(b,'重新初配',self.restart_preview)

    def save_headers(self, headers, name):
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile=name,filetypes=[('CSV','*.csv')])
        if path:
            with open(path,'w',newline='',encoding='utf-8-sig') as target:csv.writer(target).writerow(headers)

    def edit_profile(self):
        who=self.selected(self.ct)
        if not who:raise ValueError('请选择客户。')
        tags,source,_,preferred=self.profiles.get(who)
        new_tags=simpledialog.askstring('客户资料','填写客户业务需求，各标签用 | 分隔。',initialvalue='|'.join(tags),parent=self.root)
        if new_tags is None:return
        new_pref=simpledialog.askstring('人工初选（可留空）','已由业务员选定时填产品编号；留空则按标签匹配。',initialvalue=preferred,parent=self.root)
        if new_pref is None:return
        new_source=simpledialog.askstring('资料来源','填写需求或人工预选的依据。',initialvalue=source,parent=self.root)
        if new_source is None:return
        self.profiles.set(who,new_tags,new_source,new_pref)
        self.preview_from(self.ct)

    def import_product_data(self, products):
        path=filedialog.askopenfilename(filetypes=[('业务资料','*.csv *.xlsx')]);
        if not path:return
        if products:
            if not messagebox.askyesno('发布到实际通话','表内标注「发布」或「停用」的版本将按生效时间用于实际通话。确认内容已经业务审核？',parent=self.root):return
            stats=self.catalog.import_products(path)
            msg=f"已新增 {stats['versions']} 个版本、{stats['questions']} 条答复，已有相同版本 {stats['unchanged']} 个。"
        else:
            count=self.profiles.import_file(path);msg=f'已更新 {count} 位客户的拨前资料。'
        self.refresh();self.restart_preview();self.status.set(msg)

    def preview_from(self, tree):
        selected=self.selected(tree)
        if not selected:raise ValueError('请先选择一位客户。')
        self.preview_id=next(r['contact_id'] for r in self.db.queue() if r['id']==selected) if tree is self.qt else selected
        self.tabs.select(self.products);self.restart_preview()

    def preview_line(self,text,clear=False):
        self.preview_text.configure(state='normal')
        if clear:self.preview_text.delete('1.0','end')
        self.preview_text.insert('end',text+'\n\n');self.preview_text.see('end');self.preview_text.configure(state='disabled')

    def show_preview_plan(self,plan):
        row=plan['row'];info=''
        if row:
            info=f"\n依据　{row['product_name']}（{row['product_id']}）第 {row['version']} 版 · {row['topic']} · {row['source']}\n产品适用需求　{'、'.join(row['needs'])}"
        self.preview_line('预计播报　'+plan['text']+info)

    def restart_preview(self):
        if self.preview_id is None:return
        self.preview_dialogue=ProductDialogue(self.db,self.catalog,self.profiles,self.preview_id)
        tags,source,_,preferred=self.preview_dialogue.profile
        self.preview_line(f"客户编号 {self.preview_id}　已有需求：{'、'.join(tags) or '待核实'}　预选编号：{preferred or '按需求匹配'}\n资料来源　{source or '未登记'}",clear=True)
        self.show_preview_plan(self.preview_dialogue.initial())

    def try_question(self):
        if self.preview_dialogue is None:raise ValueError('请从客户名单选择一位客户并打开初配预览。')
        question=self.preview_question.get().strip()
        if question:
            self.preview_line('模拟提问　'+question);self.show_preview_plan(self.preview_dialogue.reply(question));self.preview_question.set('')

    def queue_ui(self):
        f=self.tasks;self.label(f,'每个本地自然日最多安排 300 名客户，同时处理一路。请以手机显示的接听、挂断状态为准。')
        b=self.bar(f);self.button(b,'生成 / 补齐今日名单',self.plan);self.button(b,'开始选中客户',self.dial);self.button(b,'开始下一位',lambda:self.dial(True));self.button(b,'复制当前号码',self.copy_phone)
        self.qt=self.grid(f,[('name','客户姓名',220),('phone','号码',230),('status','今日进度',230)],7)
        self.button(self.bar(f),'预览选中任务的初配产品与依据',lambda:self.preview_from(self.qt))
        ttk.Label(f,textvariable=self.call_context,wraplength=940).pack(anchor='w',pady=8)
        b=self.bar(f);self.button(b,'登记本次录音及云处理同意',self.consent);self.button(b,'开始录音',self.start_record);self.button(b,'停止录音',self.stop_record);self.button(b,'开启 AI 对话',self.start_bot);self.button(b,'停止 AI',self.stop_bot);self.button(b,'客户撤回本次同意',self.revoke)
        b=self.bar(f);self.outcome=tk.StringVar(value='');ttk.Label(b,text='处理结果').pack(side='left');ttk.Combobox(b,textvariable=self.outcome,values=list(RESULT),state='readonly',width=18).pack(side='left',padx=5);self.button(b,'结束并保存结果',self.finish)
        ttk.Checkbutton(f,text='结束时将当次已同意的录音送至百炼，自动转写、提取字段并入库',variable=self.auto_analyze).pack(anchor='w',pady=4)

    def history_ui(self):
        f=self.history;b=self.bar(f);self.button(b,'刷新',self.refresh);self.button(b,'转写录音',lambda:self.run_ai('asr'));self.button(b,'提取关键信息',lambda:self.run_ai('facts'));self.button(b,'播放录音',self.play);self.button(b,'清除本通录音和分析',self.purge)
        self.ht=self.grid(f,[('date','开始时间',170),('name','客户',130),('phone','手机号',140),('status','结果',150),('audio','录音',65)],6)
        self.detail=tk.Text(f,height=13,wrap='word',font=('Microsoft YaHei UI',10));self.detail.pack(fill='both',expand=True,pady=7);self.detail.configure(state='disabled'); self.ht.bind('<<TreeviewSelect>>',lambda e:self.show_detail())

    def setup_ui(self):
        f=self.setup; self.label(f,'手机使用原 SIM。先验证客户语音经虚拟线 A 回到电脑、AI 回复经虚拟线 B 送到手机，再用实际端点配置。')
        self.dial_mode=tk.StringVar(value='Windows 默认电话应用');self.chan1=tk.StringVar();self.chan2=tk.StringVar();self.ai_in=tk.StringVar();self.ai_out=tk.StringVar()
        self.key=tk.StringVar(value=os.getenv('DASHSCOPE_API_KEY',''));self.wid=tk.StringVar(value=os.getenv('DASHSCOPE_WORKSPACE_ID',''))
        def row(title,var,values=None,secret=False):
            b=self.bar(f);ttk.Label(b,text=title,width=25).pack(side='left'); w=ttk.Entry(b,textvariable=var,show='•' if secret else '') if values is None else ttk.Combobox(b,textvariable=var,values=values,state='readonly'); w.pack(side='left',expand=True,fill='x');return w
        row('拨号方式',self.dial_mode,['Windows 默认电话应用','安卓 ADB 已授权手机','手动拨号'])
        self.rc1=row('录音 · 客户来话（A 录音端）',self.chan1,[]);self.rc2=row('录音 · 我方回话（B 录音端）',self.chan2,[])
        self.li=row('AI 听取（A 录音端）',self.ai_in,[]);self.lo=row('AI 播放（B 播放端）',self.ai_out,[])
        b=self.bar(f);self.button(b,'扫描可用音频设备',self.scan)
        row('北京百炼 API Key（仅本次）',self.key,secret=True);row('北京业务空间 ID（可选）',self.wid)
        self.label(f,'客户声音交给百炼识别。产品介绍和答复由本地已发布的问答决定，Windows 中文语音负责朗读。请在「产品与初配」准备和预演。')
        self.label(f,'操作员开场可说明企业名称和新品来意，询问是否愿意继续，再告知 AI、录音、云端处理目的和保存期限，按实际答复登记。')
        self.label(f,'本机数据目录  '+str(self.folder))

    def selected(self,tree):
        s=tree.selection();return int(s[0]) if s else None

    def redraw(self,tree,rows,fmt):
        sel=set(tree.selection());tree.delete(*tree.get_children());
        for r in rows:
            key=str(r['id']);tree.insert('','end',iid=key,values=fmt(r));
            if key in sel:tree.selection_set(key)

    def refresh(self):
        counts=self.catalog.counts();self.catalog_info.set(f"已登记 {counts['products']} 个产品，共 {counts['versions']} 个版本。")
        self.redraw(self.ct,self.db.contacts(self.query.get().strip()),lambda r:(r['name'],display_phone(r['phone']),PERM.get(r['permission'],r['permission']),r['evidence']))
        self.redraw(self.qt,self.db.queue(),lambda r:(r['name'],display_phone(r['phone']),STATUS.get(r['status'],r['status'])))
        self.redraw(self.ht,self.db.calls(),lambda r:(r['started_at'],r['name'],display_phone(r['phone']),next((k for k,v in RESULT.items() if v==r['outcome']),r['outcome'] or '处理中'),'已保存' if r['recording'] else '—'))
        self.show_detail()

    def template(self):
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='客户导入模板.csv',filetypes=[('CSV','*.csv')]);
        if path:
            with open(path,'w',encoding='utf-8-sig',newline='') as f: csv.writer(f).writerow(['手机号','姓名'])

    def import_csv(self):
        p=filedialog.askopenfilename(filetypes=[('客户名单','*.csv *.xlsx'),('CSV','*.csv'),('Excel 工作簿','*.xlsx')]);
        if p:
            r=self.db.import_file(Path(p));self.refresh();self.status.set(f"已新增 {r['added']}，重复 {r['duplicate']}，无效 {r['invalid']}。新客户为待确认。")

    def permission(self,state):
        i=self.selected(self.ct)
        if not i:raise ValueError('请选择客户。')
        if state=='allowed':
            ev=simpledialog.askstring('登记电话营销同意','填写同意时间、渠道、可核验记录和同意的产品范围。',parent=self.root)
            if not ev:return
        else:
            if not messagebox.askyesno('停止联系','将这位客户加入停止营销联系名单？',parent=self.root):return
            ev='操作员登记停止营销联系'
        self.db.set_permission(i,state,ev);self.refresh()

    def plan(self):
        num=self.db.make_queue();self.refresh();self.status.set(f'今日名单本次新增 {num} 人。')

    def dial(self,next_one=False):
        if self.active:raise ValueError('请先结束当前通话。')
        rows=self.db.queue(); sel=self.selected(self.qt); r=next((x for x in rows if x['status']=='queued' and (next_one or x['id']==sel)),None)
        if not r:raise ValueError('没有可拨打的选中客户。请先生成今日名单。')
        opening=ProductDialogue(self.db,self.catalog,self.profiles,r['contact_id']).initial()
        row=opening['row']; match=(row['product_name']+' · '+row['product_id']+f" · 第 {row['version']} 版") if row else '待核实需求或资料，暂无唯一可推荐产品'
        if not messagebox.askyesno('发起单次联系',f"联系 {r['name'] or '客户'}（{display_phone(r['phone'])}）？\n拨前初配：{match}",parent=self.root): return
        call_id=self.db.start_call(r['id']);self.active=call_id; self.serial=None; self.outcome.set(''); self.call_context.set(f"当前联系　{r['name']}　{display_phone(r['phone'])}　请在手机上确认接听状态")
        try:
            if self.dial_mode.get().startswith('Windows'):os.startfile('tel:'+r['phone'])
            elif self.dial_mode.get().startswith('安卓'):self.serial=adb_action(['am','start','-a','android.intent.action.CALL','-d','tel:'+r['phone']])
            else:self.copy_phone()
        finally:self.refresh()
        self.status.set('已打开拨号流程。Windows 可能要求选用电话应用或确认号码；请核对后发起呼叫。')

    def current(self):
        if not self.active:raise ValueError('当前没有通话任务。')
        return self.db.get_call(self.active)

    def copy_phone(self):
        r=self.current();self.root.clipboard_clear();self.root.clipboard_append(r['phone']);self.status.set('当前客户号码已复制。')

    def consent(self):
        self.current()
        if messagebox.askyesno('由操作员记录客户当次答复',CONSENT_TEXT+'\n\n只有客户已明确同意上述用途时，选择“是”。',parent=self.root):
            self.db.set_recording_consent(self.active);self.status.set('已登记本次同意，可开启录音或 AI。')

    def scan(self):
        try:devs=devices(); self.rc1['values']=devs;self.rc2['values']=devs;msg=f'录音输入 {len(devs)} 个。'
        except Exception as e:msg=str(e)
        try:
            from live_agent import get_devices
            inputs,outputs=get_devices();self.capture_map={f'{i} | {n}':i for i,n in inputs};self.playback_map={f'{i} | {n}':i for i,n in outputs};self.li['values']=list(self.capture_map);self.lo['values']=list(self.playback_map)
        except Exception as e:msg+=' 实时 AI 设备：'+str(e)
        self.status.set(msg)

    def revoke(self):
        call = self.current()
        if not call['recording_consent']:return
        self.stop_bot()
        try:
            self.stop_record()
        finally:
            saved=self.current()['recording']
            path=Path(saved).resolve() if saved else None
            self.db.revoke_recording_consent(self.active)
            if path and path.parent==self.recorddir.resolve():path.unlink(missing_ok=True)
            self.refresh();self.status.set('本次授权已撤回，已停止 AI、录音和后续云处理。')

    def start_record(self):
        r=self.current()
        if not r['recording_consent']:raise ValueError('请先取得并登记本次录音及云处理同意。')
        if self.rec or r['recording']:raise ValueError('本通已开始或已保存录音。')
        if not self.chan1.get() or not self.chan2.get() or self.chan1.get()==self.chan2.get():raise ValueError('在设备页选择两个不同的录音输入，分别采集 A、B 两端。')
        p=self.recorddir/f'{self.active}-{uuid.uuid4().hex}.wav';rec=Recorder(p,self.chan1.get(),self.chan2.get());rec.start();self.rec=rec
        self.status.set('正在录制客户和我方两个声音方向。')

    def stop_record(self):
        if self.rec:
            rec=self.rec;self.rec=None;p=rec.stop();self.db.attach_recording(self.active,str(p));self.status.set('录音已保存。');self.refresh()

    def start_bot(self):
        r=self.current()
        if not r['recording_consent']:raise ValueError('请先登记客户同意 AI 和云端音频处理。')
        if self.bot and self.bot.running:raise ValueError('AI 会话已经启动。')
        if self.ai_in.get() not in self.capture_map or self.ai_out.get() not in self.playback_map: raise ValueError('先在设备页扫描并选择 AI 的虚拟输入与输出。')
        if not self.catalog.options(r['contact_id']):raise ValueError('本客户没有有效产品资料，请先核对产品版本和客户授权范围。')
        if not self.key.get().strip():raise ValueError('请在设备页填写云服务密钥。')
        from guided_voice import GuidedAgent
        cid=r['contact_id'];call=r['id']
        dialogue=ProductDialogue(self.db,self.catalog,self.profiles,cid,call)
        def opt_out():
            self.db.set_permission(cid,'blocked','本次语音识别到明确拒绝后续营销；可核对通话档案。')
            self.events.put(('optout',call))
        def reply(heard):
            plan=dialogue.reply(heard)
            if plan.get('withdraw'):
                self.events.put(('withdraw',call))
                raise RuntimeError('客户要求停止录音或 AI 处理。')
            return plan
        agent=GuidedAgent(self.capture_map[self.ai_in.get()],self.playback_map[self.ai_out.get()],
            lambda v:self.events.put(('status',str(v))),key=self.key.get().strip(),workspace_id=self.wid.get().strip(),
            get_initial=dialogue.initial,get_reply=reply,authorize=dialogue.authorize,
            can_process=dialogue.can_process,still_current=dialogue.still_current,on_decline=opt_out,
            on_handoff=lambda why:self.events.put(('handoff',call,str(why))))
        agent.start();self.bot=agent

    def stop_bot(self):
        if self.bot:
            self.bot.stop();self.bot=None;self.status.set('AI 会话已停止。')

    def finish(self):
        self.current(); result=RESULT.get(self.outcome.get())
        if not result:raise ValueError('请选择实际处理结果。')
        if self.serial:
            if not messagebox.askyesno('挂断当前通话','已确认手机中仍是本次呼叫，发送挂断键？选“否”后请手动挂断。',parent=self.root):
                if not messagebox.askyesno('确认电话已结束','已在手机上结束本次呼叫？',parent=self.root):return
            else:adb_action(['input','keyevent','KEYCODE_ENDCALL'],self.serial)
        elif not messagebox.askyesno('确认电话已结束','已在手机或“手机连接”中挂断，或本次未接通？',parent=self.root):return
        self.stop_bot();self.stop_record();call_id=self.active;self.db.finish_call(call_id,result);self.active=None;self.serial=None;self.outcome.set('');self.call_context.set('当前没有进行中的通话');self.refresh();self.status.set('处理结果已保存。')
        r=self.db.get_call(call_id)
        if self.auto_analyze.get() and r['recording_consent'] and r['recording']:
            if not self.key.get().strip():self.status.set('录音已保存。填写云服务密钥后，可从档案中转写与提取。');return
            self.add_job('both',r)

    def history_call(self):
        k=self.selected(self.ht)
        if not k:raise ValueError('请先在通话档案中选择一条记录。')
        return self.db.get_call(k)

    def show_detail(self):
        if not hasattr(self,'detail'):return
        k=self.selected(self.ht); content='选择通话可查看转写、提取的字段和对应原话。'
        if k:
            r=self.db.get_call(k);facts=r['analysis'] or {};lines=[]
            for f,l in FIELD.items():
                v=facts.get(f) or {};lines.append(f"{l}　{v.get('value') or '未提及'}"+(f"　〔{v.get('evidence')}〕" if v.get('evidence') else ''))
            content=('\n'.join(lines) if facts else '尚未提取关键信息')+'\n\n通话转写\n'+(r['transcript'] or '尚无转写')
            audit=self.catalog.history(k)
            if audit:
                content+='\n\n播前核验记录（对端是否听清以录音核实）\n'+'\n'.join(f"{a['checked_at']}　{a['product_id']} v{a['version']} / {a['topic']}　{a['answer']}　依据：{a['source']}" for a in audit)
        self.detail.configure(state='normal');self.detail.delete('1.0','end');self.detail.insert('1.0',content);self.detail.configure(state='disabled')

    def run_ai(self,kind):
        if self.cloud_busy:raise ValueError('已有分析任务正在进行。')
        r=self.history_call();key=self.key.get().strip()
        if not r['recording_consent'] or not key:raise ValueError('此操作需要当次云处理同意与北京百炼 API Key。')
        if self.active==r['id']:raise ValueError('通话结束后再处理。')
        arg=r['recording'] if kind=='asr' else r['transcript']
        if not arg:raise ValueError('请先录音。提取关键信息还需要先完成转写。')
        if not messagebox.askyesno('云端处理',f"仅将本通{'录音' if kind=='asr' else '转写'}发送到已配置的阿里云百炼，继续？",parent=self.root):return
        self.add_job(kind,r)

    def add_job(self,kind,r):
        self.jobs.put((kind,r,self.key.get().strip(),self.wid.get().strip()))
        self.next_job()

    def next_job(self):
        if self.cloud_busy:return
        try:kind,r,key,space=self.jobs.get_nowait()
        except threadsafe.Empty:return
        self.cloud_busy=True;self.status.set(f"正在云端处理第 {r['id']} 通记录…")
        def worker():
            try:
                text=r['transcript']
                if kind in ('asr','both'):
                    text=transcribe(Path(r['recording']),key,space);self.db.save_transcript(r['id'],text)
                if kind in ('facts','both'):self.db.save_analysis(r['id'],analyze(text,key,space))
                self.events.put(('saved',r['id']))
            except Exception as e:self.events.put(('error',f"第 {r['id']} 通处理未完成：{e}。可在通话档案重试。"))
        threading.Thread(target=worker,daemon=True).start()

    def pump(self):
        while True:
            try:e=self.events.get_nowait()
            except threadsafe.Empty:break
            if e[0]=='status':self.status.set(e[1]);continue
            if e[0]=='withdraw':
                if self.active==e[1]:
                    try:self.revoke()
                    except Exception as ex:ask_error(self.root,ex)
                continue
            if e[0]=='optout':
                if self.active==e[1]:self.outcome.set('明确拒绝后续营销');self.call_context.set('客户拒绝后续营销，已列入停拨名单。请确认挂断。')
                self.refresh();continue
            if e[0]=='handoff':
                if self.active==e[1]:self.call_context.set('需要人工接手　'+e[2])
                continue
            self.cloud_busy=False
            try:
                if e[0]=='error':raise RuntimeError(e[1])
                self.refresh();self.status.set(f'第 {e[1]} 通云端结果已入库，请在通话档案核对。')
            except Exception as ex:ask_error(self.root,ex)
            self.next_job()
        if self.call_day!=present_date():self.call_day=present_date();self.refresh()
        if not self.exit_in_progress:self.root.after(180,self.pump)

    def play(self):
        p=self.history_call()['recording'];
        if not p or not Path(p).is_file():raise ValueError('此记录没有可播放的录音。')
        os.startfile(p)

    def purge(self):
        r=self.history_call()
        if self.cloud_busy or self.active==r['id']:raise ValueError('等通话或分析结束后再清除。')
        if not messagebox.askyesno('清除本通私密内容','将删除这次录音、转写及分析，保留拨号结果和拒绝联系标记。继续？',parent=self.root):return
        path=Path(r['recording']).resolve() if r['recording'] else None
        if path and path.parent!=self.recorddir.resolve():raise ValueError('检测到应用目录之外的文件，已停止清理。')
        if path:path.unlink(missing_ok=True)
        self.db.delete_call_data(r['id']);self.refresh()

    def close(self):
        if self.cloud_busy:messagebox.showinfo('处理进行中','请等待本次云端处理结束。',parent=self.root);return
        if self.active:
            if not messagebox.askyesno('存在进行中的通话','请先在手机上挂断。确认电话已结束并将本次记为中断后退出？',parent=self.root):return
            try:self.stop_bot();self.stop_record();self.db.finish_call(self.active,'interrupted')
            except Exception as e:ask_error(self.root,e);return
        self.exit_in_progress=True;self.root.destroy()

def main():
    root=tk.Tk();root.withdraw();folder=data_dir();folder.mkdir(parents=True,exist_ok=True)
    # Windows holds the byte-range lock until this process exits, even after a crash.
    import msvcrt
    lock=(folder/'desktop.lock').open('a+b');lock.seek(0)
    try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:messagebox.showinfo('新品回访工作台','此数据目录已有工作台在运行。',parent=root);root.destroy();lock.close();return
    try:
        app=App(root,folder);n=app.db.recover_interrupted();app.refresh()
        if n:app.status.set(f'上次异常退出的 {n} 通联系已记为中断，请检查手机和录音目录。')
        root.deiconify();root.mainloop()
    finally:lock.close()

if __name__=='__main__':main()
