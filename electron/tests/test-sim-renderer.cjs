const assert=require('node:assert/strict');
const test=require('node:test');
const {JSDOM}=require('jsdom');

// The actual React component runs in an isolated DOM with synthetic audio and IPC.
async function exercise(React,createRoot,SimCall){
  const root=createRoot(document.getElementById('root'));
  let sim={state:'connected',phase:'listening',turns:[],article:{title:'测试文章',version:1}};
  const requests=[],tracks=[];
  let broken=true,processor,deadline,refreshes=0;
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const button=label=>Array.from(document.querySelectorAll('button')).find(b=>b.textContent===label);
  const delay=window.setTimeout.bind(window);
  async function waitFor(condition,message){
    for(let i=0;i<200;i++){
      if(condition())return;
      await new Promise(resolve=>delay(resolve,10));
    }
    throw Error(message);
  }
  function render(){root.render(React.createElement(SimCall,{s:{sim},refresh:async()=>{refreshes++;render();},notify:()=>{}}));}
  window.setTimeout=(fn,ms,...args)=>{
    if(ms===20000){deadline=fn;return 0;}
    return delay(fn,ms,...args);
  };
  Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async()=>{
    const track={stops:0,stop(){this.stops++;}};tracks.push(track);
    return {getTracks:()=>[track]};
  }}});
  const node=()=>({connect(){},disconnect(){}});
  window.AudioContext=class{
    constructor(){if(broken)throw Error('device initialization failed');this.sampleRate=48000;this.state='running';}
    createMediaStreamSource(){return node();}
    createScriptProcessor(){return processor=node();}
    async close(){this.state='closed';}
  };
  window.desk={request:async(op,args)=>{
    requests.push({op,args});
    if(op==='sim_playback'&&args.event==='cancel')sim={...sim,phase:'listening',clip:null};
    return null;
  }};
  try{
    render();
    await waitFor(()=>button('开始说话'),'microphone button did not render');
    button('开始说话').click();
    await waitFor(()=>document.querySelector('[role=alert]'),'initialization error did not render');
    check(tracks.length===1&&tracks[0].stops===1,'a failed AudioContext leaked a microphone track');
    broken=false;
    for(const automatic of [false,true]){
      const before=requests.length;
      button('开始说话').click();
      await waitFor(()=>button('停止并发送'),'capture did not start');
      processor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array([0,.5,-.5])}});
      if(automatic)deadline();else button('停止并发送').click();
      await waitFor(()=>requests.length>before&&button('开始说话')&&!button('开始说话').disabled,'capture did not finish');
      const {op,args}=requests[before];
      check(op==='sim_utter_audio'&&args.rate===48000,'PCM request lost the actual sample rate');
      check(atob(args.pcm).length===6&&tracks.at(-1).stops===1,'PCM or microphone cleanup was incorrect');
      deadline(); // A late timer from the same capture must not send again.
      check(requests.length===before+1,'capture was submitted twice');
    }
    sim={...sim,phase:'speaking',clip:{token:'active-clip'}};render();
    await waitFor(()=>document.querySelector('[role=status]').textContent==='正在播报','speaking state did not render');
    const before=refreshes;
    button('停止播报').click();
    await waitFor(()=>document.querySelector('[role=status]').textContent==='聆听中','cancel did not refresh the phase');
    const {op,args}=requests.at(-1);
    check(refreshes>before&&op==='sim_playback'&&args.event==='cancel'&&args.token==='active-clip','wrong playback cancelled');
    return true;
  }finally{root.unmount();}
}

async function rendererBundle(contents){
  const bundle=await require('esbuild').build({stdin:{contents,resolveDir:require('node:path').dirname(__dirname)},bundle:true,preserveSymlinks:true,write:false,
    loader:{'.css':'empty','.ico':'dataurl','.wgsl':'text'},banner:{js:'const fixtureImages=()=>({});'},
    define:{'process.env.NODE_ENV':'"production"','import.meta.glob':'fixtureImages'}});
  return bundle.outputFiles[0].text;
}

test('simulated call renderer cleans up capture, reports device rate, and refreshes stopped playback',async()=>{
  const bundle=await rendererBundle(`
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import SimCall from './renderer/sim-call.jsx';
    window.exercise=()=>(${exercise.toString()})(React,createRoot,SimCall);
  `);
  const dom=new JSDOM('<div id="root"></div>',{runScripts:'outside-only'});
  try{
    dom.window.eval(bundle);
    assert.equal(await dom.window.exercise(),true);
  }finally{dom.window.close();}
});

async function until(check,message){
  for(let i=0;i<200;i++){
    if(check())return;
    await new Promise(resolve=>setTimeout(resolve,10));
  }
  assert.fail(message);
}

let workbenchBundle;
async function workbench(t){
  workbenchBundle??=rendererBundle("import './renderer/main.jsx';");
  const dom=new JSDOM('<div id="root"></div>',{url:'https://desk.invalid/#/sim',runScripts:'outside-only'});
  t.after(()=>dom.window.close());
  let listener;
  const desk={snapshot:{active:{id:1},sim:null,articles:[]},request:async op=>{
    assert.equal(op,'snapshot');return desk.snapshot;
  },onEvent:fn=>{listener=fn;return ()=>{};},
    windowControls:{onState:()=>()=>{},getState:async()=>({focused:true,maximized:false})}};
  dom.window.desk=desk;
  dom.window.eval(await workbenchBundle);
  const query=selector=>dom.window.document.querySelector(selector);
  await until(()=>listener&&query('section.sim-call'),'workbench did not load');
  return {desk,query,emit:event=>listener(event),window:dom.window};
}

test('simulated Gemini sessions require a key and a new opt-in for every call',async t=>{
  const {desk,emit,query,window}=await workbench(t);
  const article={id:5,title:'到店提醒',version:2,fields:[],enabled:true};
  const requests=[];
  const optIn=()=>query('.sim-setup input[type=checkbox]');
  const button=label=>[...window.document.querySelectorAll('button')].find(b=>b.textContent===label);
  const update=settings=>{
    desk.snapshot={active:null,sim:null,articles:[article],settings};
    emit({event:'phone_state'});
  };
  desk.request=async(op,args)=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='sim_incoming'){
      requests.push(JSON.parse(JSON.stringify(args)));
      const sim={article,gemini_live:args.gemini_authorized===true,state:'ringing',phase:'ringing',turns:[]};
      desk.snapshot={...desk.snapshot,sim};
      return sim;
    }
    if(op==='sim_hangup'){
      desk.snapshot={...desk.snapshot,sim:{...desk.snapshot.sim,state:'ended',phase:'ended'}};
      return desk.snapshot.sim;
    }
    if(op==='sim_reset'){desk.snapshot={...desk.snapshot,sim:null};return true;}
    throw Error('Unexpected request '+op);
  };
  async function start(){
    button('发起来电').click();
    await until(()=>button('坐席挂断')&&!button('坐席挂断').disabled,'simulated call did not start');
    assert.equal(query('.sim-call').textContent.match(/模拟/g)?.length,1);
  }
  async function reset(){
    button('坐席挂断').click();
    await until(()=>button('再来一通')&&!button('再来一通').disabled,'simulated hangup failed');
    button('再来一通').click();
    await until(()=>button('发起来电')&&!button('发起来电').disabled,'simulation did not reset');
  }
  update({dialogue_provider:'ark',has_gemini_key:true});
  await until(()=>query('.sim-setup'),'simulation setup missing');
  assert.equal(query('.sim-head h2').textContent,'模拟通话');
  assert.doesNotMatch(query('.sim-setup').textContent,/模拟/);
  assert.equal(optIn(),null);
  const select=query('[aria-label="本通文章"]');
  select.value=String(article.id);
  select.dispatchEvent(new window.Event('change',{bubbles:true}));
  update({dialogue_provider:'gemini_live',has_gemini_key:false});
  await until(()=>optIn()?.disabled,'missing key did not disable the consent option');
  assert.match(query('#sim-gemini-disclosure').textContent,/Gemini API Key/);
  assert.match(query('.sim-head').textContent,/不拨打真实电话/);
  assert.ok(!optIn().checked);
  const ordinary={article_id:article.id,params:{},customer_name:''};
  await start();
  assert.deepEqual(requests[0],ordinary);
  assert.match(query('.sim-head').textContent,/本地规则/);
  await reset();
  update({dialogue_provider:'gemini_live',has_gemini_key:true});
  await until(()=>optIn()&&!optIn().disabled,'configured key did not enable opt-in');
  assert.equal(optIn().checked,false);
  assert.match(query('.sim-setup').textContent,/仅本次授权连接 Google Gemini 4 Live/);
  assert.match(query('#sim-gemini-disclosure').textContent,/虚构资料.*原始录音.*文字.*文章标准段落.*API 费用/);
  optIn().click();
  await until(()=>optIn().checked,'authorization failed');
  await start();
  assert.deepEqual(requests[1],{...ordinary,gemini_authorized:true});
  assert.match(query('.sim-head').textContent,/Google Gemini 4 Live.*录完一句再发送/);
  await reset();
  assert.equal(optIn().checked,false);
  await start();
  assert.deepEqual(requests[2],ordinary);
  assert.match(query('.sim-head').textContent,/本地规则/);
});

test('a pending Gemini simulation turn can be hung up without showing a late error',async t=>{
  const {desk,emit,query,window}=await workbench(t);
  const sim={state:'connected',phase:'listening',gemini_live:true,article:{title:'模拟话术',version:2},turns:[]};
  desk.snapshot={active:null,sim,settings:{dialogue_provider:'gemini_live',has_gemini_key:true}};
  let rejectTurn,reads=0;
  desk.request=async(op,args)=>{
    if(op==='snapshot'){reads++;return desk.snapshot;}
    if(op==='sim_utter')return new Promise((_,reject)=>{rejectTurn=reject;});
    if(op==='sim_hangup'){
      assert.equal(args.side,'customer');
      desk.snapshot={...desk.snapshot,sim:{...sim,state:'ended',phase:'ended',ended_label:'客户挂断'}};
      return desk.snapshot.sim;
    }
    throw Error('Unexpected request '+op);
  };
  emit({event:'phone_state'});
  await until(()=>query('.sim-say'),'live simulation did not load');
  const input=query('.sim-say input');
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(input,'请介绍一下');
  input.dispatchEvent(new window.Event('input',{bubbles:true}));
  await until(()=>!query('.sim-say button').disabled,'message did not update');
  query('.sim-say button').click();
  await until(()=>rejectTurn&&query('.sim-say button').disabled,'turn was not pending');
  const hangup=[...window.document.querySelectorAll('button')].find(b=>b.textContent==='客户挂断');
  assert.equal(hangup.disabled,false);
  hangup.click();
  await until(()=>query('.sim-ended'),'pending turn blocked hangup');
  const before=reads;
  rejectTurn(Error('模拟通话已结束'));
  await until(()=>reads>before,'late rejection did not settle');
  assert.equal(query('.sim-error'),null);
  assert.match(query('.sim-ended').textContent,/客户挂断/);
});

test('fatal events render a red alert and show reconnect controls',async t=>{
  const {emit,query}=await workbench(t);
  emit({event:'fatal',message:'本地服务断开'});
  await until(()=>query('.toast.bad[role=alert]'),'fatal alert did not render');
  assert.equal(query('.toast span').textContent,'本地服务断开');
  assert.match(query('.offline').textContent,/重新连接/);
});

test('persistent handoff belongs to its call and disappears when a new call becomes active',async t=>{
  const {desk,emit,query}=await workbench(t);
  emit({event:'handoff',message:'第一通需要人工接手',call_id:1});
  await until(()=>query('.handoff')?.textContent.includes('第一通需要人工接手'),'handoff did not render');
  desk.snapshot={...desk.snapshot,active:{id:2}};
  emit({event:'phone_state',message:'已切换通话'});
  await until(()=>!query('.handoff'),'previous call handoff was still visible');
  assert.ok(query('section.sim-call'),'the workbench must remain usable');
});

test('a pending handoff is visible across routes and confirms the exact call',async t=>{
  const {desk,emit,query}=await workbench(t);
  desk.snapshot={...desk.snapshot,active:{id:7,phone_state:'active',handoff_remaining:20}};
  let accepted;
  desk.request=async(op,args)=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='handoff'){
      accepted=args.call_id;
      desk.snapshot={...desk.snapshot,active:{...desk.snapshot.active,handoff_remaining:0}};
      return true;
    }
    throw Error('Unexpected request '+op);
  };
  emit({event:'phone_state'});
  await until(()=>query('.handoff .accept-line'),'countdown did not appear');
  assert.match(query('.handoff').textContent,/秒/);
  query('.accept-line').click();
  await until(()=>accepted===7&&!query('.accept-line'),'takeover was not acknowledged');
});

test('a child render failure leaves an actionable workbench error page',async t=>{
  const {desk,emit,query,window}=await workbench(t);
  // React reports this intentionally injected rendering exception to the renderer console.
  window.console.error=()=>{};
  desk.snapshot={...desk.snapshot,sim:{state:'connected',article:{title:'测试文章',version:1},turns:null}};
  emit({event:'phone_state',message:'测试快照'});
  await until(()=>query('main.offline[role=alert]'),'error boundary did not render');
  assert.equal(query('.offline h2').textContent,'工作台显示异常');
  assert.equal(query('.offline button').textContent,'重新加载工作台');
});
