const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const assert=require('node:assert/strict');

function tone(hz,samples,offset=0){
  const b=Buffer.alloc(samples*2);
  for(let i=0;i<samples;i++)b.writeInt16LE(Math.round(7500*Math.sin(2*Math.PI*hz*(i+offset)/16000)),i*2);
  return b.toString('base64');
}
function component(b,hz){
  let x=0,y=0;
  for(let i=0;i<b.length/2;i++){
    const angle=2*Math.PI*hz*i/16000,value=b.readInt16LE(2*i);
    x+=value*Math.cos(angle);y+=value*Math.sin(angle);
  }
  return Math.hypot(x,y)/(b.length/2);
}

async function runPeerCheck(dir){
  const {app}=require('electron');
  app.setPath('userData',path.join(dir,'profile'));
  app.on('window-all-closed',()=>{});
  app.on('browser-window-created',(_event,win)=>{
    win.webContents.session.webRequest.onBeforeRequest((request,reply)=>reply({cancel:/^(https?|wss?):/.test(request.url)}));
  });
  await app.whenReady();
  let timer,source,settled=false;
  const id='a'.repeat(32),appId='b'.repeat(24);
  const seen={phone:false,agent:false};
  const host=require(path.join(dir,'rtc-host.cjs')).createRtcHost((session,msg)=>{
    if(settled)return true;
    if(session!==id||msg.type==='error'){finish('Media session failed');return true;}
    if(msg.type==='ready'){
      host.command({type:'input',sessionId:id,pcm:''});
      host.command({type:'reply',sessionId:id,turn:'invalid',pcm:'AA=='});
      let pos=0;
      source=setInterval(()=>{host.command({type:'input',sessionId:id,pcm:tone(500,640,pos)});pos+=640;},40);
      host.command({type:'reply',sessionId:id,turn:'qa',pcm:tone(1000,32000)});
    }
    if(msg.type==='audio'){
      const frame=Buffer.from(msg.pcm,'base64');
      const expected=component(frame,msg.to==='phone'?1000:500),other=component(frame,msg.to==='phone'?500:1000);
      if(expected>500&&expected>3*other)seen[msg.to]=true;
    }
    if(msg.type==='sent'&&seen.phone&&seen.agent)finish();
    return true;
  });
  function finish(error){
    if(settled)return;
    settled=true;clearTimeout(timer);clearInterval(source);
    fs.writeFileSync(path.join(dir,'result.json'),JSON.stringify({error,seen}));
    host.shutdown();app.exit(error?1:0);
  }
  timer=setTimeout(()=>finish('Two distinct RTC return tones were not observed'),18000);
  host.command({type:'join',sessionId:id,appId,room:'local-check',tokens:{phone:'001'+appId,agent:'001'+appId}});
}
module.exports={runPeerCheck};

if(require.main===module){
  const test=require('node:test');
  test('RTC ignores empty, malformed and partial 16-bit PCM samples',async()=>{
    const {pcmSamples}=await import('../renderer/rtc-room.mjs');
    for(const pcm of ['',null,'AA==','@@@@'])assert.equal(pcmSamples(pcm),null);
    assert.deepEqual([...pcmSamples('AQA=')],[1]);
  });
  test('leave waits for delayed join and SDK cleanup before closing audio and acknowledging',async()=>{
    const {listenForRoom}=await import('../renderer/rtc-room.mjs');
    const events=[];
    let receive,finishJoin,finishLeave;
    const port={listen:fn=>{receive=fn;},report:m=>events.push(m.type)};
    listenForRoom(port,()=>({close:()=>events.push('audio closed')}),async(_ctx,_msg,closed)=>{
      await new Promise(resolve=>{finishJoin=resolve;});
      assert.ok(closed());
      return {close:async()=>{
        events.push('leaveRoom');
        await new Promise(resolve=>{finishLeave=resolve;});
      }};
    });
    const join=receive({type:'join'}),leave=receive({type:'leave'});
    assert.deepEqual(events,[]);
    finishJoin();await join;
    assert.deepEqual(events,['leaveRoom']);
    finishLeave();await leave;
    assert.deepEqual(events,['leaveRoom','audio closed','left']);
  });
  require('node:test')('two RTC peers transport distinct live audio in both directions without a cloud tenant',async()=>{
    const dir=fs.mkdtempSync(path.join(os.tmpdir(),'cfzl-rtc-test-'));
    try{
      fs.mkdirSync(path.join(dir,'ui-dist'));
      for(const f of ['rtc-host.cjs','rtc-preload.cjs'])fs.copyFileSync(path.join(__dirname,'..',f),path.join(dir,f));
      const html=fs.readFileSync(path.join(__dirname,'..','renderer','rtc.html'),'utf8').replace('rtc-client.mjs','peer.mjs');
      fs.writeFileSync(path.join(dir,'ui-dist','rtc.html'),html);
      await require('esbuild').build({entryPoints:[path.join(__dirname,'..','renderer/rtc-client.mjs')],bundle:true,format:'esm',
        outfile:path.join(dir,'ui-dist/peer.mjs'),alias:{'@volcengine/rtc':path.join(__dirname,'test-media/local-signaling.mjs')},
        plugins:[{name:'worklet-source',setup(b){
          b.onResolve({filter:/\?raw$/},a=>({namespace:'raw',path:path.resolve(a.resolveDir,a.path.slice(0,-4))}));
          b.onLoad({filter:/.*/,namespace:'raw'},a=>({contents:fs.readFileSync(a.path,'utf8'),loader:'text'}));
        }}]});
      fs.writeFileSync(path.join(dir,'package.json'),JSON.stringify({name:'rtc-test',version:'1.0.0',main:'main.cjs'}));
      fs.writeFileSync(path.join(dir,'main.cjs'),`require(${JSON.stringify(__filename)}).runPeerCheck(__dirname).catch(()=>require('electron').app.exit(1));`);
      const env={...process.env};delete env.ELECTRON_RUN_AS_NODE;
      const child=spawn(require('electron'),[dir],{env,windowsHide:true,stdio:['ignore','ignore','pipe']});
      let diagnostics='';
      child.stderr.setEncoding('utf8');
      child.stderr.on('data',chunk=>{diagnostics=(diagnostics+chunk).slice(-2000);});
      const watchdog=setTimeout(()=>child.kill(),30000);
      try{await new Promise((resolve,reject)=>{child.once('error',reject);child.once('close',resolve);});}
      finally{clearTimeout(watchdog);}
      assert.ok(fs.existsSync(path.join(dir,'result.json')),`Electron exited before reporting audio (code ${child.exitCode}): ${diagnostics}`);
      const result=JSON.parse(fs.readFileSync(path.join(dir,'result.json'),'utf8'));
      assert.equal(result.error,undefined);assert.deepEqual(result.seen,{phone:true,agent:true});
    }finally{
      if(path.dirname(dir)===os.tmpdir()&&path.basename(dir).startsWith('cfzl-rtc-test-'))fs.rmSync(dir,{recursive:true,force:true,maxRetries:3,retryDelay:100});
    }
  });
}
