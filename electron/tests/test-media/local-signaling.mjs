// Test-only signaling. Audio still traverses two real Chromium WebRTC/Opus connections.
export const MediaType={AUDIO:1},StreamIndex={STREAM_INDEX_MAIN:0};
export const AudioSourceType={AUDIO_SOURCE_TYPE_EXTERNAL:0},RTCAutoPlayPolicy={PLAY_MANUALLY:2};
const members=new Map();
let negotiation;

async function description(pc,description){
  await pc.setLocalDescription(description);
  if(pc.iceGatheringState!=='complete'){
    await new Promise(resolve=>{
      const check=()=>{if(pc.iceGatheringState==='complete'){pc.removeEventListener('icegatheringstatechange',check);resolve();}};
      pc.addEventListener('icegatheringstatechange',check);check();
    });
  }
  return pc.localDescription;
}
async function negotiate(){
  const a=members.get('phone').pc,b=members.get('agent').pc;
  await b.setRemoteDescription(await description(a,await a.createOffer()));
  await a.setRemoteDescription(await description(b,await b.createAnswer()));
  for(const peer of members.values()){
    peer.events.get('onUserPublishStream')({userId:peer.id==='phone'?'agent':'phone',mediaType:MediaType.AUDIO});
  }
}
export default {
  createEngine(appId,options){
    if(options.autoPlayPolicy!==2)throw Error('System speaker should not be used');
    const pc=new RTCPeerConnection({iceServers:[]});
    const peer={
      pc,events:new Map(),on(name,fn){this.events.set(name,fn);},
      async setAudioSourceType(index,type){if(index!==0||type!==0)throw Error('Expected custom main audio');},
      async setExternalAudioTrack(index,track){if(index||track.kind!=='audio')throw Error('Invalid track');pc.addTrack(track,new MediaStream([track]));},
      async joinRoom(token,room,user,cfg){
        if(!token.startsWith('001'+appId)||cfg.isAutoPublish||cfg.isAutoSubscribeVideo||cfg.isAutoSubscribeAudio)throw Error('Room config');
        this.id=user.userId;members.set(this.id,this);
      },
      async publishStream(type){
        if(type!==MediaType.AUDIO)throw Error('Unexpected media type');
        this.published=true;
        if(!negotiation&&[...members.values()].every(p=>p.published))negotiation=negotiate();
        if(negotiation)await negotiation;
      },
      async subscribeStream(user,type){if(user===this.id||type!==MediaType.AUDIO)throw Error('Unexpected subscription');},
      getRemoteStreamTrack(){return this.remote;},
      async leaveRoom(){pc.close();}
    };
    pc.ontrack=e=>{peer.remote=e.track;};
    return peer;
  },
  destroyEngine(engine){engine.pc.close();}
};
