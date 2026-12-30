import React,{useEffect,useRef,useState} from 'react';
import {PhoneIncoming,PhoneCall,PhoneOff,Mic,Square,Send,VolumeX,RotateCcw,AlertCircle,BookOpen,ArrowRight,Cloud,Monitor,Headphones,Keyboard,UserRound} from 'lucide-react';
import {Btn,Field,readError,request} from './shared';
import {pcmSource} from './voice-picker';
import {LiquidOrb} from './liquid-orb';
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

const KIND_LABEL={intro:'开场白',clarify:'追问',ack:'确认收悉',handoff:'转人工',stop:'结束对话',opt_out:'停止联系'};

function Connection({online,mode,voice}){
  const Destination=online?Cloud:Monitor;
  return <aside className="sim-connection" aria-label="语音连接">
    <LiquidOrb phase="idle"/>
    <div className="sim-route" aria-live="polite">
      <Destination size={17}/>{mode}
    </div>
    <div className="sim-route-strip">
      <span aria-label="语音或文字输入" role="img"><Mic size={17}/><Keyboard size={19}/></span>
      <i aria-hidden="true"/>
      <span><Headphones size={17}/>{voice}</span>
    </div>
  </aside>;
}

export default function SimCall({s,refresh,go}){
  const sim=s.sim;
  const geminiMode=!s.article_demo_enabled&&s.settings?.dialogue_provider==='gemini_live';
  const canUseGemini=geminiMode&&Boolean(s.settings?.has_gemini_key);
  const [authorized,setAuthorized]=useState(false);
  const articles=(s.articles||[]).filter(a=>a.enabled);
  const [articleId,setArticleId]=useState(''),[name,setName]=useState(''),[values,setValues]=useState({}),[text,setText]=useState('');
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[recording,setRecording]=useState(false);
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
    await run('incoming',()=>request('sim_incoming',args));
  }
  async function answer(){
    const result=await run('answer',()=>request('sim_answer',{}));
    if(result)await play(result);
  }
  async function say(input){
    if(mic.current||working.current)return;
    // The simulated customer is speaking over the reply: stop local playback before asking for the next one,
    // so a receipt for the superseded clip can never be mistaken for a dropped call.
    stopAudio(true);
    const result=await run('say',()=>request('sim_utter',{text:input}));
    if(result){setText('');await play(result)}
  }
  async function hangup(side){
    stopAudio(true);stopMic();
    await run('hangup',()=>request('sim_hangup',{side}));
  }
  async function reset(){stopAudio(true);stopMic();setText('');setAuthorized(false);await run('reset',()=>request('sim_reset',{}))}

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
    if(result)await play(result);
  }

  const useLive=sim?sim.gemini_live:authorized&&canUseGemini;
  const useArk=!geminiMode&&!s.article_demo_enabled&&s.settings?.has_ark_key;
  const useFish=!geminiMode&&!s.article_demo_enabled&&s.settings?.voice_provider==='fish';
  const mode=useLive?'Google Gemini 4 Live':useArk?'方舟文章问答':useFish?'本地问答 · Fish Audio':'本地规则';
  const online=useLive||useArk||useFish;
  const voice=useLive?'Gemini Live':geminiMode?'清禾':s.voices?.find(v=>v.id===s.voice_id)?.name||'语音助手';

  if(!sim)return <section className="sim-call" aria-labelledby="sim-title">
    <header className="sim-head">
      <h2 id="sim-title">模拟通话</h2>
      <span className="sim-line-info"><PhoneOff size={15}/>不拨打真实电话</span>
    </header>
    <div className={'sim-prep'+(articles.length?' sim-setup':'')}>
      <section className="sim-material">
        {!articles.length?<div className="sim-empty">
          <span className="sim-book"><BookOpen size={32} strokeWidth={1.5} aria-hidden="true"/></span>
          <strong>请先启用一篇话术</strong>
          {go&&<Btn kind="primary" icon={BookOpen} onClick={()=>go('articles')}>前往话术手册</Btn>}
        </div>:<>
          <div className="sim-article">
            <div className="sim-section-heading">
              <label htmlFor="sim-article"><BookOpen size={16}/>本通文章</label>
              {go&&<button className="sim-link" onClick={()=>go('articles')}>话术手册<ArrowRight size={14}/></button>}
            </div>
            <select id="sim-article" aria-label="本通文章" value={article?articleId:''} onChange={e=>setArticleId(e.target.value)}>
              <option value="">选择文章</option>
              {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version}</option>)}
            </select>
          </div>
          <Field label={<><UserRound size={16}/>客户称呼<small>选填</small></>}>
            <input aria-label="客户称呼" maxLength={40} value={name} onChange={e=>setName(e.target.value)} placeholder="请使用虚构称呼，如林女士"/>
          </Field>
          {article?.fields?.length>0&&<div className="sim-fields">
            {article.fields.map(f=><Field key={f} label={f}>
              <input aria-label={'客户字段 '+f} maxLength={500} value={values[f]||''} onChange={e=>setValues({...values,[f]:e.target.value})}/>
            </Field>)}
          </div>}
          {geminiMode?<div className="sim-permission">
            <label className="check-row"><input type="checkbox" checked={authorized&&canUseGemini}
              disabled={!canUseGemini||Boolean(busy)} aria-describedby="sim-gemini-disclosure"
              onChange={event=>setAuthorized(event.target.checked)}/><span>仅本次授权连接 Google Gemini 4 Live</span></label>
            <div id="sim-gemini-disclosure">
              <p>请使用虚构资料。Google 将处理原始录音、输入文字和文章标准段落，可能产生 API 费用。</p>
              {!canUseGemini&&<p>未配置 Gemini API Key。{go&&<button className="sim-link" onClick={()=>go('settings')}>设备设置<ArrowRight size={14}/></button>}</p>}
            </div>
          </div>:online&&<p className="sim-tip">仅用虚构资料。{useArk&&'方舟处理问题和相关段落。'}{useFish&&'Fish Audio 合成播报文字。'}</p>}
          <div className="sim-actions">
            <Btn kind="primary" icon={PhoneIncoming} disabled={!article||Boolean(busy)} onClick={incoming}>{busy==='incoming'?'正在创建…':'发起来电'}</Btn>
          </div>
        </>}
      </section>
      <Connection mode={mode} online={online} voice={voice}/>
    </div>
    {error&&<p className="sim-error" role="alert"><AlertCircle size={15}/>{error}</p>}
  </section>;

  const ended=sim.state==='ended';
  const hangupDisabled=Boolean(busy)&&!(sim.gemini_live&&busy==='say');
  const phase=recording?'recording':!ended&&busy==='say'?'thinking':sim.phase;
  return <section className="sim-call sim-conversation" aria-labelledby="sim-title">
    <header className="sim-head">
      <div>
        <h2 id="sim-title">模拟通话</h2>
        <p title={sim.article.title}>{sim.article.title} · v{sim.article.version} · {mode}{sim.gemini_live&&' · 录完一句再发送'}</p>
      </div>
      <div className={'sim-phase phase-'+phase} role="status">
        {sim.turns.length>0&&!ended&&<LiquidOrb phase={phase}/>}
        {recording?'录音中':PHASE_LABEL[phase]||phase}
      </div>
    </header>
    <div className="sim-room">
      <div className="sim-thread" ref={thread} role="log" aria-label="通话记录">
        {sim.turns.length?sim.turns.map(t=><article key={t.turn_id}>
          {t.question&&<div className="sim-customer">
            <span>{sim.customer_name||'客户'}{t.heard?<Mic size={14} aria-label="语音识别"/>:<Keyboard size={14} aria-label="文字输入"/>}</span>
            <p className="sim-question">{t.question}</p>
            {t.heard&&t.heard!==t.question&&<small>识别原文　{t.heard}</small>}
          </div>}
          <div className="sim-reply">
            <span><Headphones size={15} aria-hidden="true"/>语音助手{KIND_LABEL[t.kind]&&' · '+KIND_LABEL[t.kind]}</span>
            <p className="sim-answer">{t.text}</p>
            {(t.spoken===false||t.citations?.length>0)&&<small>{[t.spoken===false?'未播报':'',t.citations?.length?('引用第 '+t.citations.join('、')+' 段'):''].filter(Boolean).join(' · ')}</small>}
          </div>
        </article>):<div className="sim-empty sim-wait">
          {!ended&&<LiquidOrb phase={phase}/>}
          <strong>{ended?'暂无对话':sim.state==='ringing'?sim.customer_name||'客户来电':'等待发言'}</strong>
        </div>}
      </div>
      {ended?<div className="sim-controls">
        <p className="sim-ended" role="status">{sim.ended_reason==='error'?'通话异常结束':sim.ended_label||sim.ended_reason}</p>
        <Btn kind="primary" icon={RotateCcw} disabled={Boolean(busy)} onClick={reset}>再来一通</Btn>
      </div>:<>
        {sim.state==='connected'&&<div className="sim-compose">
          {recording?<Btn kind="primary" icon={Square} onClick={finishMic}>停止并发送</Btn>
            :<Btn icon={Mic} disabled={Boolean(busy)} onClick={startMic}>开始说话</Btn>}
          <form className="sim-say" onSubmit={e=>{e.preventDefault();if(text.trim())say(text.trim())}}>
            <input aria-label="客户发言" placeholder={recording?'录音中，最长 '+MAX_SECONDS+' 秒':'输入客户发言'} maxLength={300} value={text} onChange={e=>setText(e.target.value)}/>
            <Btn kind="primary" type="submit" icon={Send} disabled={recording||Boolean(busy)||!text.trim()}>{busy==='say'?'处理中':'发送'}</Btn>
          </form>
        </div>}
        <div className="sim-controls">
          {sim.state==='ringing'?<Btn kind="primary" icon={PhoneCall} disabled={Boolean(busy)} onClick={answer}>{busy==='answer'?'正在接通…':'接听'}</Btn>
            :<div className="sim-playback">
              <Btn kind="quiet" icon={VolumeX} disabled={!sim.clip||Boolean(busy)} onClick={()=>run('cancel',()=>{
                const token=audio.current?.token||sim.clip.token;
                stopAudio(false);return request('sim_playback',{token,event:'cancel'});
              })}>停止播报</Btn>
            </div>}
          <div className="sim-hangup">
            <Btn kind="quiet" icon={PhoneOff} disabled={hangupDisabled} onClick={()=>hangup('customer')}>客户挂断</Btn>
            <Btn kind="danger" icon={PhoneOff} disabled={hangupDisabled} onClick={()=>hangup('agent')}>坐席挂断</Btn>
          </div>
        </div>
      </>}
    </div>
    {error&&<p className="sim-error" role="alert"><AlertCircle size={15}/>{error}</p>}
  </section>;
}
