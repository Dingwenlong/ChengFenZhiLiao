import rtc,{AudioSourceType,MediaType,RTCAutoPlayPolicy,StreamIndex} from '@volcengine/rtc';
import worklet from './rtc-capture.worklet.js?raw';
import {joinAudioRoom} from './rtc-room.mjs';

const port=window.rtcPort;
let room,context,closed=false,joining=false;
port.listen(async message=>{
  try{
    if(message.type==='leave'){
      closed=true;await room?.close();await context?.close();port.report({type:'left'});return;
    }
    if(closed)return;
    if(message.type==='join'&&!joining){
      joining=true;
      context=new AudioContext({sampleRate:48000,latencyHint:'interactive'});
      await context.resume();
      const script=URL.createObjectURL(new Blob([worklet],{type:'text/javascript'}));
      try{await context.audioWorklet.addModule(script);}finally{URL.revokeObjectURL(script);}
      room=await joinAudioRoom({rtc,main:StreamIndex.STREAM_INDEX_MAIN,audio:MediaType.AUDIO,
        external:AudioSourceType.AUDIO_SOURCE_TYPE_EXTERNAL,manual:RTCAutoPlayPolicy.PLAY_MANUALLY},
        context,message,m=>port.report(m),()=>closed);
      if(closed)await room.close();
    }else room?.command(message);
  }catch{if(!closed)port.report({type:'error'});}
});
