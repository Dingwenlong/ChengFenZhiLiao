// Wait for an in-flight SDK join to settle before acknowledging leave to the host.
export function listenForRoom(port,createContext,connect){
  let context,room,joining,closed=false;
  port.listen(async message=>{
    if(closed)return;
    try{
      if(message.type==='leave'){
        closed=true;
        try{await joining;}finally{
          try{await room?.close();}finally{
            try{await context?.close();}finally{port.report({type:'left'});}
          }
        }
      }else if(message.type==='join'&&!joining){
        context=createContext();
        joining=connect(context,message,()=>closed).then(result=>{room=result;});
        await joining;
      }else room?.command(message);
    }catch{if(!closed)port.report({type:'error'});}
  });
}

export function pcmSamples(pcm){
  if(typeof pcm!=='string'||!pcm)return null;
  let decoded;
  try{decoded=atob(pcm);}catch{return null;}
  if(!decoded.length||decoded.length%2)return null;
  return new Int16Array(Uint8Array.from(decoded,v=>v.charCodeAt(0)).buffer);
}

// Only custom tracks cross these two SDK peers. No browser microphone, loudspeaker or camera is opened.
export async function joinAudioRoom(sdk,context,config,report,isClosed){
  const {rtc,main,audio,external,manual}=sdk;
  const peers={};
  let published=false,ready=false,closing=false,cleanup,turn='',reply=null;
  const nextStart={phone:0};
  const alive=()=>!closing&&!isClosed();
  const send=m=>{if(alive())report(m);};
  function fail(){send({type:'error'});void close();}
  function abort(){
    turn='';
    if(reply){reply.onended=null;try{reply.stop();}catch{}reply.disconnect();reply=null;}
  }
  async function close(){
    if(closing)return cleanup;
    closing=true;abort();
    cleanup=Promise.allSettled(Object.values(peers).map(async p=>{
      if(p.player){p.player.pause();p.player.srcObject=null;}
      p.reader?.disconnect();p.node?.disconnect();p.quiet?.disconnect();p.clock?.stop();
      p.destination.stream.getTracks().forEach(t=>t.stop());
      try{await p.engine.leaveRoom();}finally{rtc.destroyEngine(p.engine);}
    }));
    await cleanup;
  }
  async function subscribe(role,other,event){
    if(!alive())return;
    if(event.userId!==other||event.mediaType!==audio){fail();return;}
    const p=peers[role];
    if(p.subscribing)return;
    p.subscribing=true;
    try{
      await p.engine.subscribeStream(other,audio);
      let track;
      for(let i=0;i<150&&alive();i++){
        track=p.engine.getRemoteStreamTrack(other,main,'audio');
        if(track)break;
        await new Promise(resolve=>setTimeout(resolve,25));
      }
      if(!alive())return;
      if(!track||track.kind!=='audio')throw Error('No remote audio');
      track.addEventListener('ended',()=>{if(alive())fail();},{once:true});
      const stream=new MediaStream([track]);
      // Chromium's WebRTC playout must be pulled even when the actual phone sink
      // is driven by PortAudio. The muted element never feeds the system speakers.
      p.player=new Audio();p.player.muted=true;p.player.srcObject=stream;
      await p.player.play();
      if(!alive())return;
      p.reader=context.createMediaStreamSource(stream);
      p.node=new AudioWorkletNode(context,'remote-pcm');
      p.quiet=context.createGain();p.quiet.gain.value=0;
      p.reader.connect(p.node);p.node.connect(p.quiet);p.quiet.connect(context.destination);
      p.node.port.onmessage=({data})=>{
        if(!alive())return;
        p.decoding=true;
        if(published&&!ready&&peers.phone?.decoding&&peers.agent?.decoding){ready=true;send({type:'ready'});}
        if(!ready||(role==='phone'&&!turn))return;
        const pcm=btoa(String.fromCharCode(...new Uint8Array(data)));
        send({type:'audio',to:role,turn:role==='phone'?turn:undefined,pcm});
      };
    }catch{if(alive())fail();}
  }
  try{
    for(const role of ['phone','agent']){
      const other=role==='phone'?'agent':'phone';
      const engine=rtc.createEngine(config.appId,{autoPlayPolicy:manual});
      const destination=context.createMediaStreamDestination();
      destination.channelCount=1;
      const clock=context.createConstantSource();clock.offset.value=0;clock.connect(destination);clock.start();
      peers[role]={engine,destination,clock};
      engine.on('onError',fail);
      engine.on('onConnectionStateChanged',e=>{if(alive()&&ready&&[1,4,6].includes(e.state))fail();});
      engine.on('onUserJoined',e=>{if(e.userInfo?.userId!==other)fail();});
      engine.on('onUserLeave',()=>{if(alive())fail();});
      engine.on('onUserUnpublishStream',()=>{if(alive())fail();});
      engine.on('onUserPublishStream',event=>{void subscribe(role,other,event);});
      await engine.setAudioSourceType(main,external);
      await engine.setExternalAudioTrack(main,destination.stream.getAudioTracks()[0]);
      if(!alive())throw Error('closed');
      await engine.joinRoom(config.tokens[role],config.room,{userId:role},{
        isAutoPublish:false,isAutoSubscribeAudio:false,isAutoSubscribeVideo:false});
      if(!alive())throw Error('closed');
    }
    await Promise.all(Object.values(peers).map(p=>p.engine.publishStream(audio)));
    published=true;
    if(!alive())throw Error('closed');
  }catch(e){await close();throw e;}
  function source(role,pcm){
    const samples=pcmSamples(pcm);
    if(!samples)return null;
    const buffer=context.createBuffer(1,samples.length,16000);
    const channel=buffer.getChannelData(0);
    for(let i=0;i<samples.length;i++)channel[i]=samples[i]/32768;
    const node=context.createBufferSource();node.buffer=buffer;node.connect(peers[role].destination);
    return node;
  }
  return {close,command(m){
    if(!alive()||!ready)return;
    if(m.type==='input'){
      const node=source('phone',m.pcm);
      if(!node)return;
      const at=Math.max(context.currentTime+.012,nextStart.phone);
      if(at-context.currentTime>.65){fail();return;}
      nextStart.phone=at+node.buffer.duration;node.onended=()=>node.disconnect();node.start(at);
    }else if(m.type==='reply'){
      const node=source('agent',m.pcm);
      if(!node)return;
      abort();turn=m.turn;reply=node;
      reply.onended=()=>{if(turn===m.turn)send({type:'sent',turn});};reply.start(context.currentTime+.045);
    }else if(m.type==='abort'&&m.turn===turn)abort();
  }};
}
