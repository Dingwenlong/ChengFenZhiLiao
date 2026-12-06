import React,{useEffect,useRef,useState} from 'react';
import {Check,ChevronDown,Headphones,Square,Volume2} from 'lucide-react';
import {request,readError} from './shared';

const images=import.meta.glob('./assets/assistant/**/*.webp',{eager:true,import:'default'});
export function portrait(id,pose='idle') {
  const dir=id==='qinghe'?'':id+'/';
  return images[`./assets/assistant/${dir}${pose}.webp`];
}

export function pcmSource(context,{pcm,rate}) {
  const bytes=Uint8Array.from(atob(pcm),c=>c.charCodeAt(0));
  const samples=new DataView(bytes.buffer);
  const buffer=context.createBuffer(1,bytes.length/2,rate), channel=buffer.getChannelData(0);
  for(let i=0;i<channel.length;i++)channel[i]=samples.getInt16(2*i,true)/32768;
  const source=context.createBufferSource();
  source.buffer=buffer;source.connect(context.destination);
  return source;
}

export default function VoicePicker({roster,selected,provider,locked,refresh}) {
  const [open,setOpen]=useState(false),[error,setError]=useState(''),[playing,setPlaying]=useState(''),[saving,setSaving]=useState(false);
  const area=useRef(null),button=useRef(null),playback=useRef(null);
  const voice=roster.find(v=>v.id===selected)||roster[0];
  function stop(){
    const run=playback.current;
    playback.current=null;
    if(run){if(run.source){run.source.onended=null;try{run.source.stop()}catch{}}run.ctx.close().catch(()=>{});}
  }
  function close(){stop();setPlaying('');setOpen(false);setError('');}
  useEffect(()=>()=>stop(),[]);
  useEffect(()=>{close()},[locked,provider]);
  useEffect(()=>{
    if(!open)return;
    function dismiss(e){if(!area.current?.contains(e.target))close()}
    function key(e){if(e.key==='Escape'){close();button.current?.focus()}}
    document.addEventListener('pointerdown',dismiss);document.addEventListener('keydown',key);
    return ()=>{document.removeEventListener('pointerdown',dismiss);document.removeEventListener('keydown',key)};
  },[open]);
  async function choose(id){
    if(saving)return;
    stop();setPlaying('');setSaving(true);setError('');
    try{await request('select_voice',{voice_id:id});await refresh();close();button.current?.focus();}
    catch(e){setError(readError(e))}finally{setSaving(false)}
  }
  async function listen(id){
    const previous=playback.current?.id;stop();setPlaying('');setError('');
    if(previous===id)return;
    let run;
    try{
      run={id,ctx:new AudioContext()};playback.current=run;setPlaying(id);
      await run.ctx.resume();const clip=await request('voice_sample',{voice_id:id});
      if(playback.current!==run)return;
      run.source=pcmSource(run.ctx,clip);
      run.source.onended=()=>{if(playback.current===run){stop();setPlaying('')}};
      run.source.start();
    }catch(e){if(!run||playback.current===run){stop();setPlaying('');setError(readError(e))}}
  }
  if(!voice)return null;
  return <div className="voice-picker" ref={area}>
    <button ref={button} type="button" className="voice-trigger" aria-label={'切换数字人，当前'+voice.name} aria-expanded={open} disabled={locked} onClick={()=>open?close():setOpen(true)}>
      <Headphones size={16}/><b>{voice.name}</b>{!locked&&<ChevronDown size={13}/>}
    </button>
    {open&&<div className="voice-options" role="group" aria-label="选择数字人">
      <div className="voice-menu-head"><strong>选择数字人</strong><span>{provider==='fish'?'Fish Audio':'本机音色'}</span></div>
      {roster.map(v=>{
        const cloudOnly=provider!=='fish'&&v.local===false;
        return <div className={'voice-option '+(v.id===selected?'chosen':'')} key={v.id}>
        <button type="button" className="voice-choice" aria-label={'选用'+v.name} aria-pressed={v.id===selected} disabled={saving||cloudOnly} title={cloudOnly?'该音色仅支持 Fish Audio 云端合成':''} onClick={()=>choose(v.id)}>
          <img src={portrait(v.id)} alt=""/><span><b>{v.name}</b><small>{v.tone}{cloudOnly?' · 仅云端':''}</small></span>{v.id===selected&&<Check size={14}/>}
        </button>
        <button type="button" className="voice-listen" title={playing===v.id?'停止试听':'试听'+v.name} aria-label={(playing===v.id?'停止试听':'试听')+v.name} disabled={cloudOnly} onClick={()=>listen(v.id)}>{playing===v.id?<Square size={14}/>:<Volume2 size={16}/>}</button>
      </div>})}
      {error&&<p role="alert">{error}</p>}
    </div>}
  </div>;
}
