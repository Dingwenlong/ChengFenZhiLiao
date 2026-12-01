import React,{useState} from 'react';
import {SlidersHorizontal,AudioLines,KeyRound,Database,ScanLine,Save} from 'lucide-react';
import {PageTools,Btn,Field,InfoLine,readError,request} from './shared';

export default function Settings({s,act,notify}){
 const [cfg,set]=useState(()=>({...s.settings,key:'',openai_key:'',fish_key:'',ark_key:'',rtc_app_key:''})),[devs,putDevs]=useState({record:[],inputs:[],outputs:[],notes:[]}),[scanning,scanState]=useState(false),[saveError,setSaveError]=useState('');
 const change=(k,v)=>set(c=>({...c,[k]:v}));
 async function scan(){scanState(true);try{const list=await request('devices');putDevs(list);notify(list.record.length||list.inputs.length?`发现 ${list.record.length} 个录音端点、${list.inputs.length} 个语音输入。`:'未发现可用音频端点，请检查虚拟声卡与 FFmpeg。')}catch(e){notify(e.message,true)}finally{scanState(false)}}
 function selector(k,label,source,ids=false){const v=cfg[k]??'';let opts=source.map(x=>ids?[x.id,x.name]:[x,x]);if(v!==''&&!opts.some(x=>x[0]===v))opts=[[v,`已选 · ${v}`],...opts];return <Field label={label}><select value={v} onChange={e=>change(k,ids?(e.target.value===''?null:Number(e.target.value)):e.target.value)}><option value="">选择端点</option>{opts.map(([id,n])=><option key={id} value={id}>{n}</option>)}</select></Field>}
 function save(){
   setSaveError('');
   act(async()=>{
     const keys=['workspace_id','caller_device','agent_device','input_id','output_id','auto_analyze','voice_provider','asr_provider','inference_provider','audio_transport','rtc_app_id','rtc_budget'];
     if(!s.sdk_demo_enabled)keys.push('caller_name');
     const values=Object.fromEntries(keys.map(k=>[k,cfg[k]]));
     for(const key of ['key','openai_key','fish_key','rtc_app_key','ark_key']){
       if(cfg[key]?.trim())values[key]=cfg[key].trim();
     }
     try{
       const updated=await request('settings',values);
       set({...updated,key:'',openai_key:'',fish_key:'',ark_key:'',rtc_app_key:''});
     }catch(error){setSaveError(readError(error));throw error;}
   },s.sdk_demo_enabled?'模拟工作台设置已更新。':'便携配置已保存。');
 }

 return <><PageTools><Btn kind="primary" icon={Save} onClick={save}>保存设置</Btn></PageTools>{saveError&&<p role="alert" className="error-inline">{saveError}</p>}<div className="settings-grid"><section className="setting-block"><div className="sub-head"><h2><AudioLines/>通话音频</h2><Btn kind="quiet" icon={ScanLine} disabled={scanning} onClick={scan}>{scanning?'扫描中…':'扫描设备'}</Btn></div><InfoLine>无线通话先在 Windows「手机连接」启用蓝牙呼叫。A 路把客户声音送给 AI，B 路把 AI 的回答送回电话。</InfoLine><Field label="实时音频通道"><select aria-label="实时音频通道" value={cfg.audio_transport} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('audio_transport',e.target.value)}><option value="rtc">火山 RTC · 纯音频</option><option value="local">本机音频直连</option></select></Field>
    {cfg.audio_transport==='rtc'&&<><Field label="RTC AppID"><input aria-label="RTC AppID" disabled={Boolean(s.active)} value={cfg.rtc_app_id||''} maxLength={24} onChange={e=>change('rtc_app_id',e.target.value.trim())}/></Field>
      <Field label="RTC AppKey" note={cfg.has_rtc_key?'已配置，留空沿用。':'用于签发本通的 RTC 房间令牌。'}><input type="password" aria-label="RTC AppKey" autoComplete="off" value={cfg.rtc_app_key} onChange={e=>change('rtc_app_key',e.target.value)}/></Field>
      <Field label="分配给本机的每月免费分钟" note={'每个 AppID 每月获赠 10,000 分钟。本机本月已预留 '+cfg.rtc_used+' 分钟，每通有电话端和 AI 端两位参与者。若 AppID 共用，按剩余额度调低，平台超额会计费。'}><input type="number" aria-label="分配给本机的每月免费分钟" min={0} max={10000} disabled={Boolean(s.active)} value={cfg.rtc_budget} onChange={e=>change('rtc_budget',Number(e.target.value))}/></Field></>}
    {selector('caller_device','录音 · 客户来话（A 录音端）',devs.record)}{selector('agent_device','录音 · 我方答复（B 录音端）',devs.record)}{selector('input_id','AI 听取（A 录音端）',devs.inputs,true)}{selector('output_id','AI 播放（B 播放端）',devs.outputs,true)}{devs.notes?.map(n=><small key={n}>{n}</small>)}</section><div><section className="setting-block"><h2><KeyRound/>语音与分析服务</h2>
    <Field label="通话中的来话识别" note="本机识别支持普通话。北京百炼使用下面的密钥，录音的事后云转写和分析另行启动。"><select aria-label="通话中的来话识别" disabled={Boolean(s.bot)} value={cfg.asr_provider} onChange={e=>change('asr_provider',e.target.value)}><option value="local">本机普通话</option><option value="dashscope">北京百炼 · 在线识别</option></select></Field>
    <Field label="数字人播报音色"><select aria-label="数字人播报音色" value={cfg.voice_provider} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('voice_provider',e.target.value)}><option value="local">本机音色 · 离线合成</option><option value="fish">Fish Audio · 在线合成</option></select></Field>
    {!s.sdk_demo_enabled&&<Field label="Fish Audio API Key" note={cfg.has_fish_key?'已配置，留空沿用。':'选用在线合成时填写。'}><input type="password" aria-label="Fish Audio API Key" autoComplete="off" value={cfg.fish_key} onChange={e=>change('fish_key',e.target.value)}/></Field>}
    <Field label="北京地域百炼 API Key" note={cfg.has_key?'已配置，留空沿用。':'在线识别或事后云转写时使用。'}><input type="password" autoComplete="off" aria-label="北京地域百炼 API Key" value={cfg.key||''} onChange={e=>change('key',e.target.value)}/></Field><Field label="业务空间 ID（可选）"><input value={cfg.workspace_id||''} onChange={e=>change('workspace_id',e.target.value)}/></Field><label className="check-row"><input type="checkbox" checked={!!cfg.auto_analyze} onChange={e=>change('auto_analyze',e.target.checked)}/><span>挂断后自动转写已获同意的录音，并提取通话要点</span></label></section><section className="setting-block"><h2><SlidersHorizontal/>单通自动</h2>
    {!s.sdk_demo_enabled&&<Field label="来电单位或服务名称" note="无人值守时会在开场报出这个名称。"><input aria-label="来电单位或服务名称" maxLength={60} value={cfg.caller_name||''} disabled={Boolean(s.unattended?.enabled)} onChange={e=>change('caller_name',e.target.value)}/></Field>}
    <Field label="推理文字模型"><select aria-label="推理文字模型" value={cfg.inference_provider} disabled={Boolean(s.active)||s.sdk_demo_enabled} onChange={e=>change('inference_provider',e.target.value)}><option value="ark">DeepSeek-V4.1-Flash · 火山方舟北京</option><option value="openai">OpenAI · 原有模型</option></select></Field>
    {cfg.inference_provider==='ark'?<Field label="方舟标准 API Key" note={(cfg.has_ark_key?'已配置，留空沿用。':'')+'使用标准推理 API，模型用量单独计费。'}><input type="password" aria-label="方舟标准 API Key" autoComplete="off" value={cfg.ark_key} onChange={e=>change('ark_key',e.target.value)}/></Field>:<Field label="OpenAI API Key" note={cfg.has_openai_key?'已配置，留空沿用。':'用于本通文字判断。'}><input type="password" aria-label="OpenAI API Key" autoComplete="off" value={cfg.openai_key} onChange={e=>change('openai_key',e.target.value)}/></Field>}
    {s.sdk_demo_enabled?<p className="muted">当前为独立模拟工作台。</p>:<Btn onClick={()=>act(()=>window.desk.openDemo(),"已打开独立模拟工作台。")}>打开模拟客户工作台</Btn>}</section><section className="setting-block"><h2><Database/>本地资料</h2>
    {!s.sdk_demo_enabled&&<><h3>程序目录中的配置</h3><p className="path">{s.settings.portable_path}</p><p className="muted">填写并保存的密钥随此文件携带，请仅在自己的设备间传递。留空沿用已有密钥或本机环境变量。更换电脑后，扫描并核对来话和回话设备。</p>{s.settings.portable_error&&<p role="alert" className="error-inline">{s.settings.portable_error}</p>}<h3>客户库与录音</h3></>}<p className="path">{s.data_dir}</p><p className="muted">数据库和录音保存在当前 Windows 用户目录。</p></section></div></div></>
}
