import React,{useEffect,useRef,useState} from 'react';
import {PhoneIncoming,PhoneCall,PhoneOff,Mic,Square,Send,Volume2,RotateCcw,AlertCircle} from 'lucide-react';
import {Btn,Field,InfoLine,readError,request} from './shared';
import {pcmSource} from './voice-picker';
import './sim-call.css';

const PHASE_LABEL={ringing:'来电中',listening:'聆听中',thinking:'正在核对答复',speaking:'正在播报',ended:'已结束'};
const MAX_SECONDS=20;

function encodePcm(chunks){
  const total=chunks.reduce((n,c)=>n+c.length,0);
  const bytes=new Uint8Array(total*2);
  let offset=0;
  for(const chunk of chunks){
    for(let i=0;i<chunk.length;i++){bytes[offset++]=chunk[i]&255;bytes[offset++]=chunk[i]>>8&255;}
  }
  let binary='';
  for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode.apply(null,bytes.subarray(i,i+8192));
  return btoa(binary);
}

export default function SimCall({s,refresh,notify}){
  const sim=s.sim;
  const geminiMode=!s.article_demo_enabled&&s.settings?.dialogue_provider==='gemini_live';
  const canUseGemini=geminiMode&&Boolean(s.settings?.has_gemini_key);
  const [authorized,setAuthorized]=useState(false);
  const articles=(s.articles||[]).filter(a=>a.enabled);
  const [articleId,setArticleId]=useState(''),[name,setName]=useState(''),[values,setValues]=useState({}),[text,setText]=useState('');
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[recording,setRecording]=useState(false),[heard,setHeard]=useState('');
  const audio=useRef(null),mic=useRef(null),thread=useRef(null),working=useRef(null);
  const article=articles.find(a=>String(a.id)===articleId);

  useEffect(()=>{setValues({});setAuthorized(false)},[articleId,article?.version]);
  useEffect(()=>{if(!canUseGemini)setAuthorized(false)},[canUseGemini]);
  useEffect(()=>{if(thread.current)thread.current.scrollTop=thread.current.scrollHeight},[sim?.turns?.length]);
  useEffect(()=>()=>{working.current=null;stopAudio(true);stopMic()},[]);

  function stopAudio(cancel){
    const run=audio.current;
    audio.current=null;
    if(!run)return;
    if(run.timer)clearInterval(run.timer);
    if(run.source){run.source.onended=null;try{run.source.stop()}catch{}}
    if(run.context&&run.context.state!=='closed')run.context.close().catch(()=>{});
    if(cancel&&run.token)request('sim_playback',{token:run.token,event:'cancel'}).catch(()=>{});
  }
  function stopMic(){
    const run=mic.current;
    mic.current=null;
    if(!run)return;
    clearTimeout(run.timer);
    run.processor?.disconnect();run.source?.disconnect();
    run.stream?.getTracks().forEach(t=>t.stop());
    if(run.context&&run.context.state!=='closed')run.context.close().catch(()=>{});
    setRecording(false);
  }

  async function play(clip){
    stopAudio(true);
    if(!clip?.audio)return;
    const run={token:clip.audio.token};
    audio.current=run;
    const signal=event=>request('sim_playback',{token:run.token,event});
    try{
      run.context=new AudioContext();
      await run.context.resume();
      const source=pcmSource(run.context,clip.audio);
      run.source=source;
      await signal('start');
      if(audio.current!==run){await signal('cancel');return;}
      source.onended=async()=>{
        if(audio.current!==run)return;
        try{await signal('finish');await refresh()}
        catch(e){if(audio.current===run)setError(readError(e))}
        finally{if(audio.current===run){stopAudio(false);refresh().catch(()=>{})}}
      };
      source.start();
      let checking=false;
      run.timer=setInterval(async()=>{
        if(checking||audio.current!==run)return;
        checking=true;
        try{if(!await signal('check'))throw Error('本次播报已停止：文章或通话状态已变化。')}
        catch(e){if(audio.current===run){stopAudio(false);setError(readError(e))}}
        finally{checking=false}
      },400);
    }catch(e){
      if(audio.current===run){
        stopAudio(false);setError(readError(e));
        await signal('cancel').catch(()=>{});await refresh().catch(()=>{});
      }
    }
  }

  async function run(label,fn){
    const interrupt=sim?.gemini_live&&label==='hangup'&&working.current?.label==='say';
    if(working.current&&!interrupt)return;
    const task={label};
    working.current=task;setBusy(label);setError('');
    try{
      const result=await fn();
      await refresh();
      return working.current===task?result:null;
    }catch(e){
      if(working.current===task)setError(readError(e));
      await refresh().catch(()=>{});
      return null;
    }finally{
      if(working.current===task){working.current=null;setBusy('')}
    }
  }

  async function incoming(){
    const args={article_id:Number(articleId),params:values,customer_name:name};
    if(canUseGemini&&authorized)args.gemini_authorized=true;
    setAuthorized(false);
    const result=await run('incoming',()=>request('sim_incoming',args));
    if(result)notify('模拟来电已创建，请接听。');
  }
  async function answer(){
    const result=await run('answer',()=>request('sim_answer',{}));
    if(result)await play(result);
  }
  async function say(input,heardText){
    if(mic.current||working.current)return;
    // The simulated customer is speaking over the reply: stop local playback before asking for the next one,
    // so a receipt for the superseded clip can never be mistaken for a dropped call.
    stopAudio(true);
    const result=await run('say',()=>request('sim_utter',{text:input}));
    if(result){setText('');if(heardText)setHeard(heardText);await play(result)}
  }
  async function hangup(side){
    stopAudio(true);stopMic();
    await run('hangup',()=>request('sim_hangup',{side}));
  }
  async function reset(){stopAudio(true);stopMic();setHeard('');setText('');setAuthorized(false);await run('reset',()=>request('sim_reset',{}))}

  async function startMic(){
    if(mic.current||working.current)return;
    const capture={chunks:[]};
    mic.current=capture;
    setError('');
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true}});
      if(mic.current!==capture){stream.getTracks().forEach(track=>track.stop());return}
      capture.stream=stream;
      const context=capture.context=new AudioContext({sampleRate:16000});
      const source=capture.source=context.createMediaStreamSource(stream);
      const processor=capture.processor=context.createScriptProcessor(4096,1,1);
      let remaining=MAX_SECONDS*context.sampleRate;
      processor.onaudioprocess=e=>{
        if(mic.current!==capture||remaining<=0)return;
        const data=e.inputBuffer.getChannelData(0).subarray(0,remaining);
        const pcm=new Int16Array(data.length);
        for(let i=0;i<data.length;i++)pcm[i]=Math.max(-1,Math.min(1,data[i]))*32767;
        capture.chunks.push(pcm);remaining-=data.length;
      };
      source.connect(processor);processor.connect(context.destination);
      capture.timer=setTimeout(()=>{if(mic.current===capture)finishMic()},MAX_SECONDS*1000);
      setRecording(true);
      stopAudio(true); // Speaking over the reply interrupts it, as on a real call.
    }catch(e){if(mic.current===capture){stopMic();setError('无法使用麦克风：'+readError(e))}}
  }
  async function finishMic(){
    const current=mic.current;
    if(!current)return;
    stopMic();
    stopAudio(true);
    const pcm=encodePcm(current.chunks);
    if(!pcm){setError('没有录到声音，请重试。');return}
    const result=await run('say',()=>request('sim_utter_audio',{pcm,rate:current.context.sampleRate}));
    if(result){setHeard(result.turns?.at(-1)?.heard||'');await play(result)}
  }

  if(!sim)return <section className="sim-call" aria-label="模拟通话">
    <header className="sim-head"><h2>模拟通话</h2><p>{geminiMode
      ?'默认使用本地规则离线演练。每通可单独授权使用 Gemini 4 Live，不拨打真实电话。'
      :'在应用内完成语音对话，无需发起真实手机通话。用于验证话术、多轮问答与异常处理。'}</p></header>
    {!articles.length?<p className="sim-empty">请先在「话术手册」上传并启用一篇文章。</p>:<div className="sim-setup" style={{overflowY:'auto'}}>
      <Field label="本通文章"><select aria-label="本通文章" value={article?articleId:''} onChange={e=>setArticleId(e.target.value)}>
        <option value="">选择已启用的文章</option>
        {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version}</option>)}
      </select></Field>
      <Field label="模拟客户称呼（可选）"><input aria-label="模拟客户称呼" maxLength={40} value={name} onChange={e=>setName(e.target.value)} placeholder="例如：张先生"/></Field>
      {article?.fields?.map(f=><Field key={f} label={f}><input aria-label={'客户字段 '+f} maxLength={500} value={values[f]||''} onChange={e=>setValues({...values,[f]:e.target.value})}/></Field>)}
      {geminiMode&&<div>
        <label className="check-row"><input type="checkbox" checked={authorized&&canUseGemini}
          disabled={!canUseGemini||Boolean(busy)} aria-describedby="sim-gemini-disclosure"
          onChange={event=>setAuthorized(event.target.checked)}/><span>授权本次模拟通话连接 Google Gemini 4 Live</span></label>
        <div id="sim-gemini-disclosure"><InfoLine>{!canUseGemini&&'请先在「设备设置」配置 Gemini API Key。'}
          请仅使用虚构资料。授权后，Google 将处理原始录音、输入的文字和文章标准段落，可能产生 API 费用。每次录完一句再发送，最长 {MAX_SECONDS} 秒。</InfoLine>
        </div>
      </div>}
      <div className="sim-actions"><Btn kind="primary" icon={PhoneIncoming} disabled={!article||Boolean(busy)} onClick={incoming}>{busy==='incoming'?'正在创建…':'模拟来电'}</Btn></div>
    </div>}
    {error&&<p className="sim-error" role="alert"><AlertCircle size={15}/>{error}</p>}
  </section>;

  const ended=sim.state==='ended';
  const hangupDisabled=Boolean(busy)&&!(sim.gemini_live&&busy==='say');
  return <section className="sim-call" aria-label="模拟通话">
    <header className="sim-head">
      <div><h2>模拟通话 · {sim.article.title}</h2><p>{sim.customer_name?('模拟客户：'+sim.customer_name+' · '):''}v{sim.article.version}
        {sim.gemini_live?' · Google Gemini 4 Live · 每次录完一句再发送':(geminiMode||s.article_demo_enabled)?' · 本地离线演练':''}</p></div>
      <span className={'sim-phase phase-'+sim.phase} role="status">{PHASE_LABEL[sim.phase]||sim.phase}</span>
    </header>
    {ended&&<p className="sim-ended" role="status">本通已结束：{sim.ended_label||sim.ended_reason}</p>}
    <div className="sim-thread" ref={thread} aria-label="通话记录">
      {sim.turns.length?sim.turns.map(t=><article key={t.turn_id} className={t.question?'customer':''}>
        {t.question&&<p className="sim-question">模拟客户　{t.question}</p>}
        <p className="sim-answer">{t.text}</p>
        <small>{[t.kind,t.spoken===false?'未播报':'',t.citations?.length?('引用第 '+t.citations.join('、')+' 段'):''].filter(Boolean).join(' · ')}</small>
      </article>):<p className="sim-empty">接听后，这里会显示每一轮的客户发言与 AI 播报。</p>}
    </div>
    {heard&&<p className="sim-heard">最近一次语音识别：{heard}</p>}
    {!ended&&<div className="sim-controls">
      {sim.state==='ringing'&&<Btn kind="primary" icon={PhoneCall} disabled={Boolean(busy)} onClick={answer}>{busy==='answer'?'正在接通…':'接听'}</Btn>}
      {sim.state==='connected'&&<>
        {recording?<Btn kind="primary" icon={Square} onClick={finishMic}>停止并发送</Btn>
          :<Btn icon={Mic} disabled={Boolean(busy)} onClick={startMic}>开始说话</Btn>}
        <form className="sim-say" onSubmit={e=>{e.preventDefault();if(text.trim())say(text.trim())}}>
          <input aria-label="模拟客户发言" placeholder="或直接输入客户发言，例如：多少钱？" maxLength={300} value={text} onChange={e=>setText(e.target.value)}/>
          <Btn type="submit" icon={Send} disabled={recording||Boolean(busy)||!text.trim()}>{busy==='say'?'处理中':'发送'}</Btn>
        </form>
        <Btn kind="quiet" icon={Volume2} disabled={!sim.clip||Boolean(busy)} onClick={()=>run('cancel',()=>{
          const token=audio.current?.token||sim.clip.token;
          stopAudio(false);return request('sim_playback',{token,event:'cancel'});
        })}>停止播报</Btn>
      </>}
      <Btn kind="danger" icon={PhoneOff} disabled={hangupDisabled} onClick={()=>hangup('agent')}>坐席挂断</Btn>
      <Btn kind="quiet" icon={PhoneOff} disabled={hangupDisabled} onClick={()=>hangup('customer')}>客户挂断</Btn>
    </div>}
    {ended&&<div className="sim-controls"><Btn kind="primary" icon={RotateCcw} disabled={Boolean(busy)} onClick={reset}>再来一通</Btn></div>}
    {error&&<p className="sim-error" role="alert"><AlertCircle size={15}/>{error}</p>}
  </section>;
}
