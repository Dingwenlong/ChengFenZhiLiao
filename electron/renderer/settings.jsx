import React, {useEffect, useRef, useState} from 'react';
import {AudioLines, CircleAlert, Database, Eye, EyeOff, FileAudio, MessagesSquare,
  MonitorPlay, RotateCcw, Save, ScanLine} from 'lucide-react';
import {Btn, Field, readError, request} from './shared';
import './settings.css';

const blankKeys = {key:'', fish_key:'', ark_key:'', rtc_app_key:'', gemini_key:''};
const withBlankKeys = settings => ({dialogue_provider:'ark', ...settings, ...blankKeys});
const deviceFields = ['caller_device', 'agent_device', 'input_id', 'output_id'];

function settingsPayload(cfg, baseline) {
  const gemini = cfg.dialogue_provider === 'gemini_live';
  const keys = ['dialogue_provider', 'workspace_id', 'auto_analyze', 'caller_name'];
  if (!gemini) keys.push('voice_provider', 'asr_provider', 'audio_transport', 'rtc_app_id', 'rtc_budget');
  // Numeric device indexes can change after a scan. Never rebind an untouched endpoint.
  for (const key of deviceFields) if (cfg[key] !== baseline[key]) keys.push(key);
  const values = Object.fromEntries(keys.map(k => [k,cfg[k]]));
  const credentials = gemini ? ['gemini_key','key','ark_key'] : ['key','ark_key','fish_key','rtc_app_key'];
  for (const key of credentials) if (cfg[key]?.trim()) values[key] = cfg[key].trim();
  return values;
}

function KeyField({label, value, has, onChange, note, required, disabled}) {
  const [shown, setShown] = useState(false);
  const typed = Boolean(value.trim());
  useEffect(()=>{if(!typed)setShown(false);},[typed]);
  const status = typed ? '待保存' : has ? '已配置' : required ? '待填写' : '可选';
  return <div className="field settings-key">
    <span>{label}<small className={typed||has?'key-ok':required?'key-needed':''}>{status}</small></span>
    <div className="key-input">
      <input type={shown&&typed?'text':'password'} aria-label={label} autoComplete="off" spellCheck={false}
        placeholder={has?'留空沿用现有密钥':'输入密钥'} value={value} disabled={disabled}
        onChange={e=>onChange(e.target.value)}/>
      <button type="button" className="key-toggle" disabled={disabled||!typed}
        aria-label={(shown&&typed?'隐藏':'显示')+label} aria-pressed={Boolean(shown&&typed)}
        title={typed?'显示或隐藏本次输入':'只能查看本次输入的密钥'} onClick={()=>setShown(!shown)}>
        {shown&&typed?<EyeOff size={16}/>:<Eye size={16}/>}
      </button>
    </div>
    {note&&<small>{note}</small>}
  </div>;
}

function Endpoint({label, current, devices, change, numeric=false}) {
  const value=current??'';
  const rows=devices.map(device=>numeric?[device.id,device.name]:[device,device]);
  if(value!==''&&!rows.some(([id])=>id===value))rows.unshift([value,'已选 · '+value]);
  return <Field label={label}>
    <select aria-label={label} value={value} title={rows.find(([id])=>id===value)?.[1]}
      onChange={e=>change(numeric?(e.target.value===''?null:Number(e.target.value)):e.target.value)}>
      <option value="">选择端点</option>
      {rows.map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select>
  </Field>;
}

function Section({id, title, note, action, children}) {
  return <section id={id} className="settings-section" aria-labelledby={id+'-title'}>
    <header>
      <div><h2 id={id+'-title'}>{title}</h2>{note&&<p>{note}</p>}</div>
      {action}
    </header>
    <div className="settings-fields">{children}</div>
  </section>;
}

export default function DeviceSettings(props) {
  if(props.s.article_demo_enabled)return <div className="settings-grid">
    <section className="setting-block"><h2><AudioLines/>模拟文章演练</h2>
      <p>试问和模拟通话均在本机运行。可在「现场」切换音色和球体样式。</p>
    </section>
    <section className="setting-block"><h2><Database/>演练资料</h2><p className="path">{props.s.data_dir}</p></section>
  </div>;
  return <Settings {...props}/>;
}

function Settings({s,act,notify}) {
  const baseline=useRef(withBlankKeys(s.settings));
  const [cfg,set]=useState(baseline.current);
  const [devs,putDevs]=useState({record:[],inputs:[],outputs:[],notes:[]});
  const [scanning,setScanning]=useState(false);
  const [saving,setSaving]=useState(false);
  const [saveError,setSaveError]=useState('');
  const [active,setActive]=useState('block-dialogue');
  const pane=useRef(null),jumpTarget=useRef(null);
  const dirty=JSON.stringify(cfg)!==JSON.stringify(baseline.current);
  const locked=Boolean(s.active||s.unattended?.enabled||(s.sim&&s.sim.state!=='ended'));
  const gemini=cfg.dialogue_provider==='gemini_live';
  const rtc=!gemini&&cfg.audio_transport==='rtc';
  const dash=!gemini&&cfg.asr_provider==='dashscope';
  const fish=!gemini&&cfg.voice_provider==='fish';
  const hasArk=cfg.has_ark_key||cfg.ark_key.trim();
  const hasAsr=cfg.has_key||cfg.key.trim();
  const hasGemini=cfg.has_gemini_key||cfg.gemini_key.trim();
  const hasFish=cfg.has_fish_key||cfg.fish_key.trim();
  const hasRtc=(cfg.rtc_app_id===baseline.current.rtc_app_id&&cfg.has_rtc_key)||cfg.rtc_app_key.trim();
  const recordingReady=cfg.caller_device&&cfg.agent_device&&cfg.caller_device!==cfg.agent_device;
  const modelIssue=gemini&&!hasGemini?'待填写 Gemini API Key':!gemini&&!hasArk?'待填写方舟密钥':
    dash&&!hasAsr?'待填写百炼密钥':fish&&!hasFish?'待填写 Fish Audio 密钥':!cfg.caller_name?.trim()?'待填写来电单位':'';
  const audioIssue=cfg.input_id==null||cfg.output_id==null?'待选择音频端点':
    rtc&&!cfg.rtc_app_id?.trim()?'待填写 RTC AppID':rtc&&!hasRtc?'待填写 RTC AppKey':'';
  const postIssue=cfg.auto_analyze&&(!hasAsr||!hasArk)?
    '录音自动分析缺少密钥':cfg.auto_analyze&&!recordingReady?'录音自动分析缺少端点':'';
  const groups=[
    {id:'block-dialogue',title:'对话与来电',icon:MessagesSquare,issue:modelIssue,detail:gemini?'Gemini 4 Live':'方舟 DeepSeek'},
    {id:'block-audio',title:'通话音频',icon:AudioLines,issue:audioIssue,detail:rtc?'火山 RTC':'本机直连'},
    {id:'block-voice',title:'录音与分析',icon:FileAudio,issue:postIssue,detail:cfg.auto_analyze?'录音自动分析已开启':'录音自动分析已关闭'},
    {id:'block-data',title:'本地资料',icon:Database,issue:s.settings.portable_error?'需检查配置文件':'',detail:'配置文件与客户库'},
  ];
  const pending=groups.filter(group=>group.issue).length;

  function jump(id) {
    const target=document.getElementById(id);
    const scroll=pane.current;
    if(!target||!scroll)return;
    scroll.scrollTop=target.offsetTop;
    jumpTarget.current=scroll.scrollTop;
    setActive(id);
  }
  function trackSection(event) {
    const el=event.currentTarget;
    if(jumpTarget.current===el.scrollTop)return;
    jumpTarget.current=null;
    const last=el.scrollTop+el.clientHeight>=el.scrollHeight-2;
    const current=last?groups.at(-1):groups.findLast(g=>document.getElementById(g.id).offsetTop<=el.scrollTop+50);
    setActive(current?.id||groups[0].id);
  }
  function change(key,value) {
    setSaveError('');
    set(state=>({...state,[key]:value}));
  }
  function reset(){
    set(baseline.current);setSaveError('');
    notify('已放弃未保存的修改。');
  }
  async function scan(){
    setScanning(true);
    try{
      const list=await request('devices');
      putDevs(list);
      const {inputs,outputs,record}=list;
      notify(inputs.length||outputs.length||record.length
        ?'发现 '+inputs.length+' 个输入、'+outputs.length+' 个输出和 '+record.length+' 个录音端点。'
        :'未发现音频端点，请检查虚拟声卡与 FFmpeg。');
    }catch(e){notify(readError(e),true);}
    finally{setScanning(false);}
  }
  function save() {
    setSaveError('');
    act(async()=>{
      setSaving(true);
      try{
        const updated=await request('settings',settingsPayload(cfg,baseline.current));
        baseline.current=withBlankKeys(updated);
        set(baseline.current);
      }catch(error){setSaveError(readError(error));throw error;}
      finally{setSaving(false);}
    },gemini&&cfg.gemini_key.trim()?'设置已保存。手动输入的 Gemini 密钥仅本次运行有效。':'设置已保存。');
  }
  const keyField=(key,label,has,required,note,disabled=false)=>
    <KeyField key={key} label={label} has={has} required={required} note={note} disabled={disabled}
      value={cfg[key]} onChange={value=>change(key,value)}/>;
  const endpoint=(key,label,devices,numeric=false)=>
    <Endpoint current={cfg[key]} label={label} devices={devices} numeric={numeric} change={value=>change(key,value)}/>;

  return <>
    <header className="settings-toolbar">
      <h1>设备设置</h1>
      <span role="status" className={pending||dirty?'needs-attention':''}>
        {dirty?'有未保存的修改':pending?pending+' 个分组待完善':'已填写必要设置'}
      </span>
      <div className="save-bar">
        {dirty&&<Btn kind="quiet" icon={RotateCcw} onClick={reset} disabled={saving}>放弃修改</Btn>}
        <Btn kind="primary" icon={Save} onClick={save} disabled={saving}>{saving?'保存中…':'保存设置'}</Btn>
      </div>
    </header>
    {saveError&&<p role="alert" className="error-inline">{saveError}</p>}
    <div className="settings-grid settings-workspace">
      <aside className="settings-side">
        <nav className="settings-overview" aria-label="配置概览">
          {groups.map(({id,icon:Icon,title,issue,detail})=>
            <button type="button" key={id} className={'settings-chip '+(issue?'warn':'ok')}
              aria-current={active===id?'location':undefined} aria-controls={id} onClick={()=>jump(id)}>
              <Icon size={18}/><span><b>{title}</b><small>{issue||detail}</small></span>
              {issue&&<CircleAlert aria-label="待完善" size={15}/>}
            </button>)}
        </nav>
        <Btn kind="quiet" icon={MonitorPlay} disabled={saving} onClick={()=>act(()=>window.desk.openDemo(),'已打开独立模拟工作台。')}>打开模拟客户工作台</Btn>
      </aside>
      <div className="settings-pane" ref={pane} onScroll={trackSection}>
        <fieldset disabled={saving}>
          <Section id="block-dialogue" title="对话与来电"
            note={locked?'当前通话、模拟或批次结束后可以切换模式。':'保存后用于下一通电话。无人值守时，助手会在开场报出来电单位。'}>
            <Field label="实时对话模式">
              <select aria-label="实时对话模式" value={cfg.dialogue_provider} disabled={locked}
                onChange={e=>change('dialogue_provider',e.target.value)}>
                <option value="ark">火山方舟 DeepSeek · 文字问答</option>
                <option value="gemini_live">Google Gemini 4 Live · 原生语音</option>
              </select>
            </Field>
            <Field label="来电单位或服务名称">
              <input aria-label="来电单位或服务名称" maxLength={60} value={cfg.caller_name||''}
                placeholder="请输入实际来电单位" disabled={Boolean(s.unattended?.enabled)}
                onChange={e=>change('caller_name',e.target.value)}/>
            </Field>
            {gemini?<>{keyField('gemini_key','Gemini API Key',cfg.has_gemini_key,true,
              '启动时读取 GEMINI_API_KEY。手动输入的密钥仅本次运行有效。',locked)}
              <p className="settings-caption">本机清禾征得同意后，Google 处理原始来话音频和文章标准段落。专属字段在本机填写并播报。试问使用本地规则，模拟通话可单独授权连接 Gemini。</p>
            </>:<>
              {keyField('ark_key','方舟标准 API Key',cfg.has_ark_key,true,'用于文章问答和已获授权的通话要点分析。')}
              <p className="settings-caption">来话转为文字后，由方舟 DeepSeek 根据文章作答，再用所选音色播报。已保存的密钥由当前 Windows 用户保护。</p>
              <Field label="通话中的来话识别">
                <select aria-label="通话中的来话识别" disabled={Boolean(s.bot)} value={cfg.asr_provider}
                  onChange={e=>change('asr_provider',e.target.value)}>
                  <option value="local">本机普通话</option><option value="dashscope">北京百炼 · 在线识别</option>
                </select>
              </Field>
              <Field label="播报音色">
                <select aria-label="数字人播报音色" disabled={Boolean(s.active)} value={cfg.voice_provider}
                  onChange={e=>change('voice_provider',e.target.value)}>
                  <option value="local">本机音色 · 离线合成</option><option value="fish">Fish Audio · 在线合成</option>
                </select>
              </Field>
              {dash&&keyField('key','北京地域百炼 API Key',cfg.has_key,true,'用于在线来话识别和录音转写。')}
              {(fish||cfg.fish_key)&&keyField('fish_key','Fish Audio API Key',cfg.has_fish_key,fish,'仅在获得客户授权后使用在线合成。')}
            </>}
          </Section>
          <Section id="block-audio" title="通话音频"
            action={<Btn icon={ScanLine} disabled={scanning} onClick={scan}>{scanning?'扫描中…':'扫描设备'}</Btn>}
            note="先扫描设备。A 路接收客户声音，B 路将助手的回答送回电话。">
            {endpoint('input_id','AI 听取（A 录音端）',devs.inputs,true)}
            {endpoint('output_id','AI 播放（B 播放端）',devs.outputs,true)}
            {gemini?<p className="settings-full settings-note">Gemini 使用本机音频直连。</p>:<>
              <Field label="实时音频通道">
                <select aria-label="实时音频通道" value={cfg.audio_transport} disabled={locked}
                  onChange={e=>change('audio_transport',e.target.value)}>
                  <option value="rtc">火山 RTC · 纯音频</option><option value="local">本机音频直连</option>
                </select>
              </Field>
              {rtc&&<>
                <Field label="分配给本机的每月免费分钟">
                  <input type="number" aria-label="分配给本机的每月免费分钟" min={0} max={10000}
                    disabled={Boolean(s.active)} value={cfg.rtc_budget??10000} onChange={e=>change('rtc_budget',Number(e.target.value))}/>
                </Field>
                <Field label="RTC AppID">
                  <input aria-label="RTC AppID" disabled={Boolean(s.active)} value={cfg.rtc_app_id||''} maxLength={24}
                    placeholder="24 位 AppID" onChange={e=>change('rtc_app_id',e.target.value.trim())}/>
                </Field>
                {keyField('rtc_app_key','RTC AppKey',hasRtc,true)}
                <p className="settings-full settings-note">本机本月已预留 {cfg.rtc_used||0} 分钟。每通按两人计时，共用 AppID 时请核对额度，超额会计费。</p>
              </>}
            </>}
            {devs.notes?.map(n=><p className="settings-note settings-full" key={n}>{n}</p>)}
          </Section>
          <Section id="block-voice" title="录音与分析"
            note="录音可选。请先在「通话音频」扫描设备，再选择两条独立的录音端点。">
            {endpoint('caller_device','录音 · 客户来话（A 录音端）',devs.record)}
            {endpoint('agent_device','录音 · 我方答复（B 录音端）',devs.record)}
            <label className="check-row settings-full">
              <input type="checkbox" checked={!!cfg.auto_analyze} onChange={e=>change('auto_analyze',e.target.checked)}/>
              <span>挂断后自动转写已获授权的录音，并提取通话要点</span>
            </label>
            {!dash&&keyField('key','北京地域百炼 API Key',cfg.has_key,cfg.auto_analyze,'用于录音转写。')}
            {gemini&&keyField('ark_key','方舟标准 API Key',cfg.has_ark_key,cfg.auto_analyze,'用于分析转写文字。')}
            <Field label="百炼业务空间 ID">
              <input aria-label="业务空间 ID" value={cfg.workspace_id||''} placeholder="可选" onChange={e=>change('workspace_id',e.target.value)}/>
            </Field>
            {!gemini&&<p className="settings-note settings-full">分析使用「对话与来电」中配置的方舟密钥。{dash&&'转写沿用来话识别的百炼密钥。'}</p>}
          </Section>
          <Section id="block-data" title="本地资料">
            <div className="settings-full"><h3>便携配置</h3><p className="path">{s.settings.portable_path}</p>
              <p className="settings-note">Gemini 密钥不会写入文件。普通设置可随程序复制。更换电脑或 Windows 用户后，请重新填写服务密钥。</p>
              {s.settings.portable_error&&<p role="alert" className="error-inline">{s.settings.portable_error}</p>}
            </div>
            <div className="settings-full"><h3>客户库与录音</h3><p className="path">{s.data_dir}</p>
              <p className="settings-note">保存在当前 Windows 用户目录，复制程序时不会随配置一起迁移。</p>
            </div>
          </Section>
        </fieldset>
      </div>
    </div>
  </>;
}
