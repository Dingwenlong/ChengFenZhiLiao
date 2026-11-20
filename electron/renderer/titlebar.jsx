import React, {useEffect, useState} from 'react';

const buttons = [
  {name:'minimize', label:'最小化', path:'M2 8h10'},
  {name:'toggleMaximize', label:'最大化', path:'M2.5 2.5h9v9h-9z'},
  {name:'close', label:'关闭窗口', path:'m2.5 2.5 9 9m0-9-9 9'},
];

export default function WindowControls({onError}) {
  const [state,setState] = useState({maximized:false, focused:true});
  const api = window.desk.windowControls;
  useEffect(() => {
    let active = true;
    let receivedUpdate = false;
    const unsubscribe = api.onState(next => {
      if (active) { receivedUpdate = true; setState(next); }
    });
    api.getState().then(next => { if (active && !receivedUpdate) setState(next); })
      .catch(error => { if (active) onError(error); });
    return () => { active = false; unsubscribe(); };
  }, [api,onError]);

  return <div className="window-controls" role="group" aria-label="窗口控制" data-focused={state.focused}>
    {buttons.map(({name,label,path}) => {
      const restore = name === 'toggleMaximize' && state.maximized;
      const title = restore ? '还原' : label;
      return <button type="button" key={name} className={'window-action window-'+name}
        aria-label={title} title={title} onClick={() => api[name]().catch(onError)}>
        <svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.1" aria-hidden="true" focusable="false">
          <path d={restore ? 'M4.5 4.5V2h7.5v7.5H9.5M2 4.5h7.5V12H2z' : path}/>
        </svg>
      </button>;
    })}
  </div>;
}
