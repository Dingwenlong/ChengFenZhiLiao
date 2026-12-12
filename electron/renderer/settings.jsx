import React,{useMemo,useRef,useState} from 'react';
import {SlidersHorizontal,AudioLines,KeyRound,Database,ScanLine,Save,Eye,EyeOff,RotateCcw,MessagesSquare} from 'lucide-react';
import {PageTools,Btn,Field,InfoLine,readError,request} from './shared';
import './settings.css';

const blankKeys={key:'',fish_key:'',ark_key:'',rtc_app_key:'',gemini_key:''};
const withBlankKeys=settings=>({dialogue_provider:'ark',...settings,...blankKeys});

// 密钥字段：一眼看出"已配置 / 未配置 / 本次将更新"，并可切换明文核对。
// 定义在模块作用域，避免每次输入都重新挂载导致输入框失焦。
function keyState(has,typed){return typed?.trim()?{cls:'ok',text:'本次将更新'}:has?{cls:'ok',text:'已配置 · 留空沿用'}:{cls:'missing',text:'未配置'}}
function KeyField({label,has,value,onChange,note,required,shown,toggle,disabled}){
  const state=keyState(has,value);
  return <Field label={<>{label}{required&&<em className="tag req">必填</em>}<span className={'key-status '+state.cls}><i/>{state.text}</span></>} note={note}>
    <div className="key-input">
      <input type={shown?'text':'password'} aria-label={label} autoComplete="off" disabled={disabled} value={value} onChange={e=>onChange(e.target.value)}/>
      <button type="button" disabled={disabled} className="key-toggle" aria-label={(shown?'隐藏':'显示')+label} onClick={e=>{e.preventDefault();toggle(label)}}>{shown?<EyeOff size={15}/>:<Eye size={15}/>}</button>
    </div>
  </Field>;
}

export default function DeviceSettings(props){
 const {s}=props;
 if(s.article_demo_enabled)return <div className="settings-grid">
   <section className="setting-block"><h2><AudioLines/>模拟文章演练</h2>
     <p>文章问答在本机运行。模拟通话使用本机普通话识别和本机音色，可在「现场」切换数字人。</p>
   </section>
   <section className="setting-block"><h2><Database/>演练资料</h2><p className="path">{s.data_dir}</p></section>
 </div>;
 return <Settings {...props}/>;
}

function Settings({s,act,notify}){
 const [cfg,set]=useState(()=>withBlankKeys(s.settings)),[devs,putDevs]=useState({record:[],inputs:[],outputs:[],notes:[]}),[scanning,scanState]=useState(false),[saveError,setSaveError]=useState(''),[reveal,setReveal]=useState({});
 const baseline=useRef(withBlankKeys(s.settings));
 const dirty=useMemo(()=>JSON.stringify(cfg)!==JSON.stringify(baseline.current),[cfg]);
 const gemini=cfg.dialogue_provider==='gemini_live';
 const locked=Boolean(s.active||s.unattended?.enabled||(s.sim&&s.sim.state!=='ended'));
 const change=(k,v)=>set(c=>({...c,[k]:v}));
 function reset(){set(withBlankKeys(baseline.current));setSaveError('');setReveal({});notify('已放弃未保存的修改。')}
 async function scan(){scanState(true);try{const list=await request('devices');putDevs(list);notify(list.record.length||list.inputs.length?`发现 ${list.record.length} 个录音端点、${list.inputs.length} 个语音输入。`:'未发现可用音频端点，请检查虚拟声卡与 FFmpeg。')}catch(e){notify(e.message,true)}finally{scanState(false)}}
 function selector(k,label,source,ids=false){const v=cfg[k]??'';let opts=source.map(x=>ids?[x.id,x.name]:[x,x]);if(v!==''&&!opts.some(x=>x[0]===v))opts=[[v,`已选 · ${v}`],...opts];return <Field label={label}><select value={v} onChange={e=>change(k,ids?(e.target.value===''?null:Number(e.target.value)):e.target.value)}><option value="">选择端点</option>{opts.map(([id,n])=><option key={id} value={id}>{n}</option>)}</select></Field>}
 function save(){
   setSaveError('');
   act(async()=>{
     const keys=['dialogue_provider','workspace_id','auto_analyze','caller_name'];
     if(!gemini)keys.push('voice_provider','asr_provider','audio_transport','rtc_app_id','rtc_budget');
     // A connected device's numeric index can change between scans.
     for(const key of ['caller_device','agent_device','input_id','output_id']){
       if(cfg[key]!==baseline.current[key])keys.push(key);
     }
     const values=Object.fromEntries(keys.map(k=>[k,cfg[k]]));
     const credentials=gemini?['gemini_key','key','ark_key']:['key','ark_key','fish_key','rtc_app_key'];
     for(const key of credentials){
       if(cfg[key]?.trim())values[key]=cfg[key].trim();
     }
     try{
       const updated=await request('settings',values);
       const next=withBlankKeys(updated);
       baseline.current=next;set(next);setReveal({});
     }catch(error){setSaveError(readError(error));throw error;}
   },gemini?'设置已保存。手动填写的 Gemini 密钥仅本次运行有效。':'便携配置已保存。');
 }

 // 密钥字段：状态与明文切换由模块级 KeyField 渲染。
 const toggleReveal=label=>setReveal(r=>({...r,[label]:!r[label]}));
 const keyField=(label,has,value,onChange,note,required,disabled=false)=><KeyField key={label} {...{label,has,value,onChange,note,required,disabled,shown:!!reveal[label],toggle:toggleReveal}}/>;

 // 只展示当前通话模式和已启用的录音处理所需的服务。
 const rtc=!gemini&&cfg.audio_transport==='rtc';
 const endpointsReady=cfg.input_id!=null&&cfg.output_id!=null;
 const hasArk=Boolean(cfg.has_ark_key||cfg.ark_key?.trim());
 const hasAsr=Boolean(cfg.has_key||cfg.key?.trim());
 const hasGemini=Boolean(cfg.has_gemini_key||cfg.gemini_key?.trim());
 const audioOk=(!rtc||(cfg.rtc_app_id?.trim()&&(cfg.has_rtc_key||cfg.rtc_app_key?.trim())))&&endpointsReady;
 const overview=[
   {id:'block-audio',label:'通话音频',ok:audioOk,
    text:!endpointsReady?'待选择音频端点':rtc&&!cfg.rtc_app_id?.trim()?'待填写 RTC AppID':rtc&&!(cfg.has_rtc_key||cfg.rtc_app_key?.trim())?'待填写 RTC AppKey':'已就绪'},
   ...(gemini?[
     {id:'block-dialogue',label:'Gemini 4 Live',ok:hasGemini,text:hasGemini?'已配置':'待填写 Gemini API Key'},
   ]:[
     {id:'block-voice',label:'来话识别',ok:cfg.asr_provider==='local'||hasAsr,
      text:cfg.asr_provider==='local'?'本机识别 · 无需密钥':hasAsr?'百炼密钥已配置':'待填写百炼 API Key'},
     {id:'field-voice-provider',label:'数字人音色',ok:cfg.voice_provider==='local'||cfg.has_fish_key||cfg.fish_key?.trim(),
      text:cfg.voice_provider==='local'?'本机音色 · 无需密钥':(cfg.has_fish_key||cfg.fish_key?.trim())?'Fish Audio 密钥已配置':'待填写 Fish Audio 密钥'},
     {id:'block-auto',label:'文章推理',ok:hasArk,text:hasArk?'方舟密钥已配置':'待填写方舟 API Key'},
   ]),
   ...(cfg.auto_analyze?[{id:'block-voice',label:'录音自动分析',ok:hasAsr&&hasArk,
     text:!hasAsr?'待填写百炼 API Key':!hasArk?'待填写方舟 API Key':'已配置'}]:[]),
 ];
 const pending=overview.filter(o=>!o.ok).length;
 const jump=id=>document.getElementById(id)?.scrollIntoView({behavior:'smooth',block:'start'});

 return <><PageTools summary={pending?`还有 ${pending} 项待完善，修改后请保存设置。`:'当前配置完整，修改后请保存设置。'}>
   <div className="save-bar">
     {dirty&&<span className="dirty-flag" role="status">有未保存的修改</span>}
     {dirty&&<Btn kind="quiet" icon={RotateCcw} onClick={reset}>放弃修改</Btn>}
     <Btn kind="primary" icon={Save} onClick={save}>保存设置</Btn>
   </div></PageTools>
   {saveError&&<p role="alert" className="error-inline">{saveError}</p>}
   <nav className="settings-overview" aria-label="配置概览">{overview.map((o,i)=>
     <button key={o.label} type="button" className={'settings-chip '+(o.ok?'ok':'warn')} onClick={()=>jump(o.id)}>
       <i aria-hidden="true"/><b>{o.label}</b><small>{o.text}</small>
     </button>)}</nav>
   <div className="settings-grid"><div>
    <section className="setting-block" id="block-dialogue">
      <h2><MessagesSquare/>通话模型</h2>
      <Field label="实时对话模式" note={locked?'请先结束当前通话、模拟或批次，再切换模式。':'保存后用于下一通正式外呼或模拟通话。'}>
        <select aria-label="实时对话模式" value={cfg.dialogue_provider} disabled={locked}
          onChange={e=>change('dialogue_provider',e.target.value)}>
          <option value="ark">火山方舟 DeepSeek · 语音识别与合成</option>
          <option value="gemini_live">Google Gemini 4 Live · 原生语音</option>
        </select>
      </Field>
      {gemini?<><InfoLine>本机清禾先征询同意。客户同意后，Google Gemini 4 Live 接收原始来话音频和文章标准段落。客户专属字段在本机填写并播报。</InfoLine>
        {keyField('Gemini API Key',cfg.has_gemini_key,cfg.gemini_key,v=>change('gemini_key',v),
          '启动时读取环境变量 GEMINI_API_KEY。手动输入的密钥仅保留在本次运行的内存中，退出后清除。',true,locked)}
        <p className="muted">正式通话使用本机 A/B 音频直连。话术手册试问使用本地规则。模拟通话默认离线，可在「模拟通话」单独授权本次连接 Gemini。</p>
      </>:<InfoLine>来话先转为文字，火山方舟根据文章回答，再由所选音色播报。</InfoLine>}
    </section>
    <section className="setting-block" id="block-audio"><div className="sub-head"><h2><AudioLines/>通话音频</h2><Btn kind="quiet" icon={ScanLine} disabled={scanning} onClick={scan}>{scanning?'扫描中…':'扫描设备'}</Btn></div><InfoLine>无线通话先在 Windows「手机连接」启用蓝牙呼叫。A 路把客户声音送给 AI，B 路把 AI 的回答送回电话。</InfoLine>
     {!devs.record.length&&!devs.inputs.length&&<InfoLine>{scanning?'正在扫描本机音频端点…':'尚未扫描音频设备。选择下方端点前，请先点击右上角「扫描设备」。'}</InfoLine>}
    {!gemini&&<Field label="实时音频通道"><select aria-label="实时音频通道" value={cfg.audio_transport} disabled={locked} onChange={e=>change('audio_transport',e.target.value)}><option value="rtc">火山 RTC · 纯音频</option><option value="local">本机音频直连</option></select></Field>}
    {rtc&&<><Field label={<>RTC AppID<em className="tag req">必填</em></>}><input aria-label="RTC AppID" disabled={Boolean(s.active)} value={cfg.rtc_app_id||''} maxLength={24} onChange={e=>change('rtc_app_id',e.target.value.trim())}/></Field>
      {keyField('RTC AppKey',cfg.has_rtc_key,cfg.rtc_app_key,v=>change('rtc_app_key',v),'用于签发本通的 RTC 房间令牌。',true)}
      <Field label="分配给本机的每月免费分钟" note={'每个 AppID 每月获赠 10,000 分钟。本机本月已预留 '+cfg.rtc_used+' 分钟，每通有电话端和 AI 端两位参与者。若 AppID 共用，按剩余额度调低，平台超额会计费。'}><input type="number" aria-label="分配给本机的每月免费分钟" min={0} max={10000} disabled={Boolean(s.active)} value={cfg.rtc_budget} onChange={e=>change('rtc_budget',Number(e.target.value))}/></Field></>}
    {selector('input_id','AI 听取（A 录音端）',devs.inputs,true)}
    {selector('output_id','AI 播放（B 播放端）',devs.outputs,true)}
    <p className="muted">如需录音，另选两条独立的录音端点。</p>
    {selector('caller_device','录音 · 客户来话（A 录音端）',devs.record)}
    {selector('agent_device','录音 · 我方答复（B 录音端）',devs.record)}
    {devs.notes?.map(n=><small key={n}>{n}</small>)}
    </section></div><div>
    <section className="setting-block" id="block-voice"><h2><KeyRound/>{gemini?'录音转写与分析':'语音与分析服务'}</h2>
    {gemini?<InfoLine>录音可选。若启用录音自动分析，需要同时配置百炼和方舟，并取得客户授权。</InfoLine>:<>
    <Field label="通话中的来话识别" note="本机识别支持普通话。北京百炼使用下面的密钥，录音的事后云转写和分析另行启动。"><select aria-label="通话中的来话识别" disabled={Boolean(s.bot)} value={cfg.asr_provider} onChange={e=>change('asr_provider',e.target.value)}><option value="local">本机普通话</option><option value="dashscope">北京百炼 · 在线识别</option></select></Field>
    <div id="field-voice-provider"><Field label="数字人播报音色"><select aria-label="数字人播报音色" value={cfg.voice_provider} disabled={Boolean(s.active)} onChange={e=>change('voice_provider',e.target.value)}><option value="local">本机音色 · 离线合成</option><option value="fish">Fish Audio · 在线合成</option></select></Field></div>
    {keyField('Fish Audio API Key',cfg.has_fish_key,cfg.fish_key,v=>change('fish_key',v),'选用在线合成时填写。')}
    </>}
    {keyField('北京地域百炼 API Key',cfg.has_key,cfg.key||'',v=>change('key',v),gemini?'仅用于通话后的录音转写。':'在线识别或事后云转写时使用。',cfg.auto_analyze||(!gemini&&cfg.asr_provider==='dashscope'))}
    {gemini&&keyField('方舟标准 API Key',cfg.has_ark_key,cfg.ark_key,v=>change('ark_key',v),'仅用于通话后的转写文字分析。',cfg.auto_analyze)}
    <Field label={<>业务空间 ID<em className="tag opt">可选</em></>}><input value={cfg.workspace_id||''} onChange={e=>change('workspace_id',e.target.value)}/></Field><label className="check-row"><input type="checkbox" checked={!!cfg.auto_analyze} onChange={e=>change('auto_analyze',e.target.checked)}/><span>挂断后自动转写已获同意的录音，并提取通话要点</span></label></section><section className="setting-block" id="block-auto"><h2><SlidersHorizontal/>文章对话</h2>
    <Field label={<>来电单位或服务名称<em className="tag req">必填</em></>} note="无人值守时会在开场报出这个名称。"><input aria-label="来电单位或服务名称" maxLength={60} value={cfg.caller_name||''} disabled={Boolean(s.unattended?.enabled)} onChange={e=>change('caller_name',e.target.value)}/></Field>
    {!gemini&&keyField('方舟标准 API Key',cfg.has_ark_key,cfg.ark_key,v=>change('ark_key',v),'文章对话和已获授权的通话要点分析使用火山方舟 DeepSeek-V4.1-Flash。',true)}
    <Btn onClick={()=>act(()=>window.desk.openDemo(),"已打开独立模拟工作台。")}>打开模拟客户工作台</Btn></section><section className="setting-block" id="block-data"><h2><Database/>本地资料</h2>
    <h3>程序目录中的配置</h3><p className="path">{s.settings.portable_path}</p><p className="muted">手动输入的 Gemini 密钥仅本次运行有效。手动填写的其他服务密钥以明文保存到此文件，请仅在自己的设备间传递。留空沿用已有密钥或本机环境变量。更换电脑后，扫描并核对来话和回话设备。</p>{s.settings.portable_error&&<p role="alert" className="error-inline">{s.settings.portable_error}</p>}<h3>客户库与录音</h3><p className="path">{s.data_dir}</p><p className="muted">数据库和录音保存在当前 Windows 用户目录。</p></section></div></div></>;
}
