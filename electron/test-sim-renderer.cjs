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
  const bundle=await require('esbuild').build({stdin:{contents,resolveDir:__dirname},bundle:true,preserveSymlinks:true,write:false,
    loader:{'.css':'empty','.ico':'dataurl'},banner:{js:'const fixtureImages=()=>({});'},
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
