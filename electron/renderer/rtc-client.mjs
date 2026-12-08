import rtc,{AudioSourceType,MediaType,RTCAutoPlayPolicy,StreamIndex} from '@volcengine/rtc';
import worklet from './rtc-capture.worklet.js?raw';
import {joinAudioRoom,listenForRoom} from './rtc-room.mjs';

const port=window.rtcPort;
listenForRoom(port,()=>new AudioContext({sampleRate:48000,latencyHint:'interactive'}),
  async(context,message,isClosed)=>{
    await context.resume();
    if(isClosed())return;
    const script=URL.createObjectURL(new Blob([worklet],{type:'text/javascript'}));
    try{await context.audioWorklet.addModule(script);}finally{URL.revokeObjectURL(script);}
    if(isClosed())return;
    return joinAudioRoom({rtc,main:StreamIndex.STREAM_INDEX_MAIN,audio:MediaType.AUDIO,
      external:AudioSourceType.AUDIO_SOURCE_TYPE_EXTERNAL,manual:RTCAutoPlayPolicy.PLAY_MANUALLY},
      context,message,m=>port.report(m),isClosed);
  });
