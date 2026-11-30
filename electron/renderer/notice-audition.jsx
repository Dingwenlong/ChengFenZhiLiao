import React, {useEffect, useRef, useState} from 'react';
import {Volume2, Square} from 'lucide-react';
import {Btn, readError, request} from './shared';
import {pcmSource} from './voice-picker';

export default function NoticeAudition({callId}) {
  const session = useRef(null);
  const [stage,setStage] = useState('idle');
  const [error,setError] = useState('');

  function dispose(run, cancel) {
    if (!run) return;
    clearInterval(run.timer);
    if (run.source) {
      run.source.onended=null;
      try { run.source.stop(); } catch {}
    }
    if (run.context.state!=='closed') run.context.close().catch(()=>{});
    if (cancel && run.token) request('notice_audio_event',{call_id:callId,token:run.token,event:'cancel'}).catch(()=>{});
    if (session.current===run) session.current=null;
  }
  useEffect(()=>()=>dispose(session.current,true),[callId]);

  async function play() {
    const running=session.current;
    if (running) {dispose(running,true);setStage('idle');return;}
    setError('');
    let run;
    try {
      run={context:new AudioContext()};
      session.current=run;setStage('preparing');
      await run.context.resume();
      const clip=await request('prepare_notice_audio',{call_id:callId});
      run.token=clip.token;
      const signal=event=>request('notice_audio_event',{call_id:callId,token:clip.token,event});
      if (session.current!==run) {await signal('cancel');return;}
      const source=pcmSource(run.context,clip);
      run.source=source;
      await signal('start');
      if (session.current!==run) {await signal('cancel');return;}
      source.onended=async()=>{
        clearInterval(run.timer);
        try {await signal('finish');}
        catch(e) {if(session.current===run)setError(readError(e));}
        finally {if(session.current===run){dispose(run,false);setStage('idle');}}
      };
      source.start();setStage('playing');
      let checking=false;
      run.timer=setInterval(async()=>{
        if(checking||session.current!==run)return;
        checking=true;
        try {if(!await signal('check'))throw Error('通知或授权已变化，试听已停止。');}
        catch(e){if(session.current===run){dispose(run,true);setStage('idle');setError(readError(e));}}
        finally{checking=false}
      },300);
    } catch(e) {
      if(!run||session.current===run){dispose(run,true);setStage('idle');setError(readError(e));}
    }
  }
  return <div className="notice-audition">
    <Btn icon={stage==='idle'?Volume2:Square} onClick={play}>
      {stage==='preparing'?'取消合成':stage==='playing'?'停止试听':'本机试听通知'}
    </Btn>
    {error&&<span role="alert">{error}</span>}
  </div>;
}
