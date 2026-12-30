import React,{useEffect,useMemo,useRef,useState} from 'react';
import {Check,ChevronDown,X} from 'lucide-react';
import {styleNames} from './orb/presets';
import {createPresetOrbStateConfiguration,resolveOrbStateParams} from './orb/orb-states';
import {createOrbRenderer} from './orb/orb-renderer';
import './liquid-orb.css';

const titles={
  siri:'Siri 波澜',voiceWave:'声纹薄膜',particleRibbon:'量子丝带',blueDrop:'蓝晶液滴',
  violetEmber:'紫焰流核',refractiveBlob:'折射软体',chromaticMetal:'色差液态金属',
  aurora:'极光帷幕',frost:'冰霜流体',chrome:'液态铬',opal:'虹彩欧泊',spectrum:'彩色声场',plasma:'神经电浆'
};
const thumbnails=import.meta.glob('./orb/presets/*.png',{eager:true,import:'default'});
const thumbnail=style=>thumbnails['./orb/presets/'+style+'.png'];
const preference='call-desk.orb.style';
export function storedStyle(){
  try{
    const style=localStorage.getItem(preference);
    if(styleNames.includes(style))return style;
  }catch{}
  return 'siri';
}

export function LiquidOrb({phase,styleName=storedStyle()}){
  const canvas=useRef(null);
  // Gallery images have different framing. Only show one if live rendering is unavailable.
  const [renderer,setRenderer]=useState(()=>navigator.gpu?'loading':'preview');
  const state=['idle','ended','handoff'].includes(phase)?'idle':'thinking';
  const settings=useMemo(()=>{
    const profile=createPresetOrbStateConfiguration(styleName);
    return {state,params:resolveOrbStateParams(profile,state),
      activationDuration:profile.activationDuration,transitionDuration:profile.transitionDuration};
  },[styleName,state]);
  const target=useRef(settings);
  useEffect(()=>{target.current=settings},[settings]);
  useEffect(()=>{
    if(!navigator.gpu)return;
    return createOrbRenderer({canvas:canvas.current,getTarget:()=>target.current,
      onReady:()=>setRenderer('webgpu'),onError:()=>setRenderer('preview')});
  },[]);
  return <div className="liquid-orb" data-style={styleName} data-state={state}
      data-renderer={renderer} role="img" aria-label={titles[styleName]+' · 液态玻璃球'}
      style={{'--orb-bg':settings.params.canvasColor,'--orb-edge':settings.params.radius*100+'%'}}>
    {renderer==='preview'&&<img alt="" draggable="false" src={thumbnail(styleName)}/>}
    <canvas ref={canvas} aria-hidden="true"/>
  </div>;
}

export function OrbPicker({value,onChange}){
  const dialog=useRef(null);
  const trigger=useRef(null);
  const [open,setOpen]=useState(false);
  function choose(style){
    try{localStorage.setItem(preference,style)}catch{}
    onChange(style);
    dialog.current.close();
  }
  useEffect(()=>{
    if(!open)return;
    dialog.current.showModal();
    dialog.current.querySelector('[aria-pressed=true]')?.focus();
  },[open]);
  return <>
    <button ref={trigger} className="orb-trigger" type="button" onClick={()=>setOpen(true)} aria-haspopup="dialog"
      aria-label={'切换球体样式，当前'+titles[value]} title="切换球体样式">
      <img src={thumbnail(value)} alt=""/>{titles[value]}<ChevronDown size={14}/>
    </button>
    {open&&<dialog ref={dialog} className="orb-dialog" aria-labelledby="orb-title"
      onClose={()=>{setOpen(false);trigger.current?.focus()}}
      onClick={e=>{if(e.target===e.currentTarget)dialog.current.close()}}>
      <div className="orb-dialog-inner">
        <div className="orb-dialog-head">
          <h2 id="orb-title">球体样式</h2>
          <button type="button" className="icon-btn" aria-label="关闭样式选择" onClick={()=>dialog.current.close()}><X size={19}/></button>
        </div>
        <div className="orb-gallery">
          {styleNames.map(name=><button key={name} type="button" aria-pressed={name===value}
            aria-label={titles[name]} onClick={()=>choose(name)}>
            <img alt="" src={thumbnail(name)} draggable="false"/><span>{titles[name]}{name===value&&<Check size={15}/>}</span>
          </button>)}
        </div>
      </div>
    </dialog>}
  </>;
}
