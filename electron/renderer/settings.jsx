import React,{useMemo,useRef,useState} from 'react';
import {SlidersHorizontal,AudioLines,KeyRound,Database,ScanLine,Save,Eye,EyeOff,RotateCcw} from 'lucide-react';
import {PageTools,Btn,Field,InfoLine,readError,request} from './shared';
import './settings.css';

const blankKeys={key:'',openai_key:'',fish_key:'',ark_key:'',rtc_app_key:''};
const withBlankKeys=settings=>({...settings,...blankKeys});

// 密钥字段：一眼看出"已配置 / 未配置 / 本次将更新"，并可切换明文核对。
// 定义在模块作用域，避免每次输入都重新挂载导致输入框失焦。
function keyState(has,typed){return typed?.trim()?{cls:'ok',text:'本次将更新'}:has?{cls:'ok',text:'已配置 · 留空沿用'}:{cls:'missing',text:'未配置'}}
function KeyField({label,has,value,onChange,note,required,shown,toggle}){
  const state=keyState(has,value);
  return <Field label={<>{label}{required&&<em className="tag req">必填</em>}<span className={'key-status '+state.cls}><i/>{state.text}</span></>} note={note}>
    <div className="key-input">
      <input type={shown?'text':'password'} aria-label={label} autoComplete="off" value={value} onChange={e=>onChange(e.target.value)}/>
      <button type="button" className="key-toggle" aria-label={(shown?'隐藏':'显示')+label} onClick={e=>{e.preventDefault();toggle(label)}}>{shown?<EyeOff size={15}/>:<Eye size={15}/>}</button>
    </div>
  </Field>;
}

export default function Settings({s,act,notify}){
 const [cfg,set]=useState(()=>withBlankKeys(s.settings)),[devs,putDevs]=useState({record:[],inputs:[],outputs:[],notes:[]}),[scanning,scanState]=useState(false),[saveError,setSaveError]=useState(''),[reveal,setReveal]=useState({});
 const baseline=useRef(withBlankKeys(s.settings));
 const dirty=useMemo(()=>JSON.stringify(cfg)!==JSON.stringify(baseline.current),[cfg]);
 const change=(k,v)=>set(c=>({...c,[k]:v}));
 function reset(){set(withBlankKeys(baseline.current));setSaveError('');notify('已放弃未保存的修改。')}
 async function scan(){scanState(true);try{const list=await request('devices');putDevs(list);notify(list.record.length||list.inputs.length?`发现 ${list.record.length} 个录音端点、${list.inputs.length} 个语音输入。`:'未发现可用音频端点，请检查虚拟声卡与 FFmpeg。')}catch(e){notify(e.message,true)}finally{scanState(false)}}
 function selector(k,label,source,ids=false){const v=cfg[k]??'';let opts=source.map(x=>ids?[x.id,x.name]:[x,x]);if(v!==''&&!opts.some(x=>x[0]===v))opts=[[v,`已选 · ${v}`],...opts];return <Field label={label}><select value={v} onChange={e=>change(k,ids?(e.target.value===''?null:Number(e.target.value)):e.target.value)}><option value="">选择端点</option>{opts.map(([id,n])=><option key={id} value={id}>{n}</option>)}</select></Field>}
 function save(){
   setSaveError('');
   act(async()=>{
     const keys=['workspace_id','caller_device','agent_device','input_id','output_id','auto_analyze','voice_provider','asr_provider','inference_provider','audio_transport','rtc_app_id','rtc_budget'];
     if(!s.sdk_demo_enabled)keys.push('caller_name');
     const values=Object.fromEntries(keys.map(k=>[k,cfg[k]]));
     for(const key of Object.keys(blankKeys)){
       if(cfg[key]?.trim())values[key]=cfg[key].trim();
     }
     try{
       const updated=await request('settings',values);
       const next=withBlankKeys(updated);
       baseline.current=next;set(next);
     }catch(error){setSaveError(readError(error));throw error;}
   },s.sdk_demo_enabled?'模拟工作台设置已更新。':'便携配置已保存。');
 }

 // 密钥字段：状态与明文切换由模块级 KeyField 渲染。
 const toggleReveal=label=>setReveal(r=>({...r,[label]:!r[label]}));
 const keyField=(label,has,value,onChange,note,required)=><KeyField key={label} {...{label,has,value,onChange,note,required,shown:!!reveal[label],toggle:toggleReveal}}/>;

 // 配置概览：把四个区块是否就绪集中到顶部，点击可跳到对应区块。
 const rtc=cfg.audio_transport==='rtc';
 const endpointsReady=Boolean(cfg.caller_device&&cfg.agent_device&&cfg.input_id!=null&&cfg.output_id!=null);
 const audioOk=(!rtc||(cfg.rtc_app_id?.trim()&&(cfg.has_rtc_key||cfg.rtc_app_key?.trim())))&&endpointsReady;
 const overview=[
   {id:'block-audio',label:'通话音频',ok:audioOk,
    text:!endpointsReady?'待选择音频端点':rtc&&!cfg.rtc_app_id?.trim()?'待填写 RTC AppID':rtc&&!(cfg.has_rtc_key||cfg.rtc_app_key?.trim())?'待填写 RTC AppKey':'已就绪'},
   {id:'block-voice',label:'语音与分析',ok:cfg.asr_provider==='local'||cfg.has_key||cfg.key?.trim(),
    text:cfg.asr_provider==='local'?'本机识别 · 无需密钥':(cfg.has_key||cfg.key?.trim())?'百炼密钥已配置':'待填写百炼 API Key'},
   {id:'block-voice',label:'数字人音色',ok:cfg.voice_provider==='local'||cfg.has_fish_key||cfg.fish_key?.trim(),
    text:cfg.voice_provider==='local'?'本机音色 · 无需密钥':(cfg.has_fish_key||cfg.fish_key?.trim())?'Fish Audio 密钥已配置':'待填写 Fish Audio 密钥'},
   {id:'block-auto',label:'推理模型',ok:cfg.inference_provider==='openai'?(cfg.has_openai_key||cfg.openai_key?.trim()):(cfg.has_ark_key||cfg.ark_key?.trim()),
    text:cfg.inference_provider==='openai'?((cfg.has_openai_key||cfg.openai_key?.trim())?'OpenAI 密钥已配置':'待填写 OpenAI 密钥'):((cfg.has_ark_key||cfg.ark_key?.trim())?'方舟密钥已配置':'待填写方舟 API Key')},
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
   <div className="settings-grid"><section className="setting-block" id="block-audio"><div className="sub-head"><h2><AudioLines/>通话音频</h2><Btn kind="quiet" icon={ScanLine} disabled={scanning} onClick={scan}>{scanning?'扫描中…':'扫描设备'}</Btn></div><InfoLine>无线通话先在 Windows「手机连接」启用蓝牙呼叫。A 路把客户声音送给 AI，B 路把 AI 的回答送回电话。</InfoLine>
     {!devs.record.length&&!devs.inputs.length&&<InfoLine>{scanning?'正在扫描本机音频端点…':'尚未扫描音频设备。选择下方端点前，请先点击右上角「扫描设备」。'}</InfoLine>}
     <Field label="实时音频通道"><select aria-label="实时音频通道" value={cfg.audio_transport} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('audio_transport',e.target.value)}><option value="rtc">火山 RTC · 纯音频</option><option value="local">本机音频直连</option></select></Field>
    {rtc&&<><Field label={<>RTC AppID<em className="tag req">必填</em></>}><input aria-label="RTC AppID" disabled={Boolean(s.active)} value={cfg.rtc_app_id||''} maxLength={24} onChange={e=>change('rtc_app_id',e.target.value.trim())}/></Field>
      {keyField('RTC AppKey',cfg.has_rtc_key,cfg.rtc_app_key,v=>change('rtc_app_key',v),'用于签发本通的 RTC 房间令牌。',true)}
      <Field label="分配给本机的每月免费分钟" note={'每个 AppID 每月获赠 10,000 分钟。本机本月已预留 '+cfg.rtc_used+' 分钟，每通有电话端和 AI 端两位参与者。若 AppID 共用，按剩余额度调低，平台超额会计费。'}><input type="number" aria-label="分配给本机的每月免费分钟" min={0} max={10000} disabled={Boolean(s.active)} value={cfg.rtc_budget} onChange={e=>change('rtc_budget',Number(e.target.value))}/></Field></>}
    {selector('caller_device','录音 · 客户来话（A 录音端）',devs.record)}{selector('agent_device','录音 · 我方答复（B 录音端）',devs.record)}{selector('input_id','AI 听取（A 录音端）',devs.inputs,true)}{selector('output_id','AI 播放（B 播放端）',devs.outputs,true)}{devs.notes?.map(n=><small key={n}>{n}</small>)}</section><div><section className="setting-block" id="block-voice"><h2><KeyRound/>语音与分析服务</h2>
    <Field label="通话中的来话识别" note="本机识别支持普通话。北京百炼使用下面的密钥，录音的事后云转写和分析另行启动。"><select aria-label="通话中的来话识别" disabled={Boolean(s.bot)} value={cfg.asr_provider} onChange={e=>change('asr_provider',e.target.value)}><option value="local">本机普通话</option><option value="dashscope">北京百炼 · 在线识别</option></select></Field>
    <Field label="数字人播报音色"><select aria-label="数字人播报音色" value={cfg.voice_provider} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('voice_provider',e.target.value)}><option value="local">本机音色 · 离线合成</option><option value="fish">Fish Audio · 在线合成</option></select></Field>
    {!s.sdk_demo_enabled&&keyField('Fish Audio API Key',cfg.has_fish_key,cfg.fish_key,v=>change('fish_key',v),'选用在线合成时填写。')}
    {keyField('北京地域百炼 API Key',cfg.has_key,cfg.key||'',v=>change('key',v),'在线识别或事后云转写时使用。')}
    <Field label={<>业务空间 ID<em className="tag opt">可选</em></>}><input value={cfg.workspace_id||''} onChange={e=>change('workspace_id',e.target.value)}/></Field><label className="check-row"><input type="checkbox" checked={!!cfg.auto_analyze} onChange={e=>change('auto_analyze',e.target.checked)}/><span>挂断后自动转写已获同意的录音，并提取通话要点</span></label></section><section className="setting-block" id="block-auto"><h2><SlidersHorizontal/>单通自动</h2>
    {!s.sdk_demo_enabled&&<Field label={<>来电单位或服务名称<em className="tag req">必填</em></>} note="无人值守时会在开场报出这个名称。"><input aria-label="来电单位或服务名称" maxLength={60} value={cfg.caller_name||''} disabled={Boolean(s.unattended?.enabled)} onChange={e=>change('caller_name',e.target.value)}/></Field>}
    <Field label="推理文字模型"><select aria-label="推理文字模型" value={cfg.inference_provider} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('inference_provider',e.target.value)}><option value="ark">DeepSeek-V4.1-Flash · 火山方舟北京</option><option value="openai">OpenAI · 原有模型</option></select></Field>
    {cfg.inference_provider==='ark'?keyField('方舟标准 API Key',cfg.has_ark_key,cfg.ark_key,v=>change('ark_key',v),'使用标准推理 API，模型用量单独计费。'):keyField('OpenAI API Key',cfg.has_openai_key,cfg.openai_key,v=>change('openai_key',v),'用于本通文字判断。')}
    {s.sdk_demo_enabled?<p className="muted">当前为独立模拟工作台。</p>:<Btn onClick={()=>act(()=>window.desk.openDemo(),"已打开独立模拟工作台。")}>打开模拟客户工作台</Btn>}</section><section className="setting-block" id="block-data"><h2><Database/>本地资料</h2>
    {!s.sdk_demo_enabled&&<><h3>程序目录中的配置</h3><p className="path">{s.settings.portable_path}</p><p className="muted">填写并保存的密钥随此文件携带，请仅在自己的设备间传递。留空沿用已有密钥或本机环境变量。更换电脑后，扫描并核对来话和回话设备。</p>{s.settings.portable_error&&<p role="alert" className="error-inline">{s.settings.portable_error}</p>}<h3>客户库与录音</h3></>}<p className="path">{s.data_dir}</p><p className="muted">数据库和录音保存在当前 Windows 用户目录。</p></section></div></div></>;
}
