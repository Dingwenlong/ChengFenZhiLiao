import React,{useEffect,useRef,useState} from 'react';
import {PhoneIncoming,PhoneCall,PhoneOff,Mic,Square,Send,VolumeX,RotateCcw,AlertCircle,BookOpen,ArrowRight,Cloud,Monitor,Headphones} from 'lucide-react';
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

function Connection({online,mode,children}){
  const Destination=online?Cloud:Monitor;
  return <div className="sim-route" aria-live="polite">
    <div className="sim-route-strip" aria-hidden="true">
      <Mic size={19}/><span/><LiquidOrb phase={online?'thinking':'idle'}/><span/><Destination size={21}/>
    </div>
    <strong>{mode}</strong>
    <p>{children}</p>
  </div>;
}

export default function SimCall({s,refresh,notify,go}){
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

  const useLive=sim?sim.gemini_live:authorized&&canUseGemini;
  const useArk=!geminiMode&&!s.article_demo_enabled&&s.settings?.has_ark_key;
  const useFish=!geminiMode&&!s.article_demo_enabled&&s.settings?.voice_provider==='fish';
  const mode=useLive?'Google Gemini 4 Live':useArk?'方舟文章问答':useFish?'本地问答 · Fish Audio 音色':'本地离线演练';
  const online=useLive||useArk||useFish;

  if(!sim)return <section className="sim-call" aria-label="模拟通话">
    <header className="sim-head">
      <div>
        <h2>模拟通话</h2>
        <p>{geminiMode?'默认使用本地规则。':''}接听后，用语音或文字扮演客户。演练全程不拨打真实电话。</p>
      </div>
    </header>
    <div className={'sim-prep'+(articles.length?' sim-setup':'')}>
      <section className="sim-material">
        <div className="sim-section-heading">
          <h3>话术与客户</h3>
          {articles.length>0&&go&&<button className="sim-link" onClick={()=>go('articles')}>话术手册<ArrowRight size={15}/></button>}
        </div>
        {!articles.length?<div className="sim-empty">
          <BookOpen size={36} strokeWidth={1.5} aria-hidden="true"/>
          <strong>还没有可演练的话术</strong>
          <p>在话术手册中上传或粘贴文章，核对内容后启用。</p>
          {go&&<Btn kind="primary" icon={BookOpen} onClick={()=>go('articles')}>前往话术手册</Btn>}
        </div>:<>
          <Field label="本通文章">
            <select aria-label="本通文章" value={article?articleId:''} onChange={e=>setArticleId(e.target.value)}>
              <option value="">选择已启用的文章</option>
              {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version}</option>)}
            </select>
          </Field>
          <Field label="模拟客户称呼（可选）">
            <input aria-label="模拟客户称呼" maxLength={40} value={name} onChange={e=>setName(e.target.value)} placeholder="例如张先生"/>
          </Field>
          {article?.fields?.length>0&&<div className="sim-fields">
            {article.fields.map(f=><Field key={f} label={f}>
              <input aria-label={'客户字段 '+f} maxLength={500} value={values[f]||''} onChange={e=>setValues({...values,[f]:e.target.value})}/>
            </Field>)}
          </div>}
          <p className="sim-tip">请填写虚构资料。{article?.fields?.length?'助手会将上面的字段填入本通话术。':'演练不会写入客户档案。'}</p>
        </>}
      </section>
      <aside className="sim-connection">
        <h3>本次连接</h3>
        <Connection mode={mode} online={online}>
          {useLive?'录完一句再发送，Gemini 根据所选文章回答。':
            <>{useArk?'方舟根据必要的文字问题和文章段落查找答案。':'在本机识别语音并查找文章内容。'}
            {useFish?'播报文字交由 Fish Audio 合成。':'使用本机音色播报。'}</>}
        </Connection>
        {geminiMode?<div className="sim-permission">
          <label className="check-row"><input type="checkbox" checked={authorized&&canUseGemini}
            disabled={!canUseGemini||!articles.length||Boolean(busy)} aria-describedby="sim-gemini-disclosure"
            onChange={event=>setAuthorized(event.target.checked)}/><span>授权本次模拟通话连接 Google Gemini 4 Live</span></label>
          <div id="sim-gemini-disclosure">
            <p>请仅使用虚构资料。授权后，Google 将处理原始录音、输入的文字和文章标准段落，可能产生 API 费用。</p>
            {!canUseGemini&&<p>请先配置 Gemini API Key。{go&&<button className="sim-link" onClick={()=>go('settings')}>前往设备设置<ArrowRight size={14}/></button>}</p>}
          </div>
        </div>:<p className="sim-tip">接听后可随时打断播报，试问价格、预约时间或其他文章内容。</p>}
        <div className="sim-actions">
          <Btn kind="primary" icon={PhoneIncoming} disabled={!article||Boolean(busy)} onClick={incoming}>{busy==='incoming'?'正在创建…':'模拟来电'}</Btn>
        </div>
      </aside>
    </div>
    {error&&<p className="sim-error" role="alert"><AlertCircle size={15}/>{error}</p>}
  </section>;

  const ended=sim.state==='ended';
  const hangupDisabled=Boolean(busy)&&!(sim.gemini_live&&busy==='say');
  const phase=!ended&&busy==='say'?'thinking':sim.phase;
  return <section className="sim-call sim-conversation" aria-label="模拟通话">
    <header className="sim-head">
      <div>
        <h2 title={sim.article.title}>{sim.article.title}</h2>
        <p>模拟通话 · v{sim.article.version}{sim.customer_name&&' · '+sim.customer_name} · {mode}{sim.gemini_live&&' · 每次录完一句再发送'}</p>
      </div>
      <div className={'sim-phase phase-'+phase} role="status">
        {sim.turns.length>0&&!ended&&<LiquidOrb phase={phase}/>}
        {PHASE_LABEL[phase]||phase}
      </div>
    </header>
    <div className="sim-room">
      <div className="sim-thread" ref={thread} role="log" aria-label="通话记录">
        {sim.turns.length?sim.turns.map(t=><article key={t.turn_id}>
          {t.question&&<div className="sim-customer">
            <span>模拟客户</span>
            <p className="sim-question">{t.question}</p>
          </div>}
          <div className="sim-reply">
            <span><Headphones size={15} aria-hidden="true"/>语音助手{KIND_LABEL[t.kind]&&' · '+KIND_LABEL[t.kind]}</span>
            <p className="sim-answer">{t.text}</p>
            {(t.spoken===false||t.citations?.length>0)&&<small>{[t.spoken===false?'未播报':'',t.citations?.length?('引用第 '+t.citations.join('、')+' 段'):''].filter(Boolean).join(' · ')}</small>}
          </div>
        </article>):<div className="sim-empty">
          {!ended&&<LiquidOrb phase={phase}/>}
          <strong>{ended?'本次没有对话记录':sim.state==='ringing'?'等待接听模拟来电':'等待第一轮对话'}</strong>
          {!ended&&<p>接听后，这里会显示客户发言、助手答复和引用段落。</p>}
        </div>}
      </div>
      {heard&&!ended&&<p className="sim-heard"><strong>最近识别</strong> {heard}</p>}
      {ended?<div className="sim-controls">
        <p className="sim-ended" role="status">本通已结束 · {sim.ended_label||sim.ended_reason}</p>
        <Btn kind="primary" icon={RotateCcw} disabled={Boolean(busy)} onClick={reset}>再来一通</Btn>
      </div>:<>
        {sim.state==='connected'&&<div className="sim-compose">
          {recording?<Btn kind="primary" icon={Square} onClick={finishMic}>停止并发送</Btn>
            :<Btn icon={Mic} disabled={Boolean(busy)} onClick={startMic}>开始说话</Btn>}
          <form className="sim-say" onSubmit={e=>{e.preventDefault();if(text.trim())say(text.trim())}}>
            <input aria-label="模拟客户发言" placeholder={recording?'正在录音，最长 '+MAX_SECONDS+' 秒':'输入模拟客户的发言，按回车发送'} maxLength={300} value={text} onChange={e=>setText(e.target.value)}/>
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
              <small>{recording?'正在录音，':'语音每次'}最多 {MAX_SECONDS} 秒</small>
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
