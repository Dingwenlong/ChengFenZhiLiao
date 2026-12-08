const {BrowserWindow,session,ipcMain}=require('electron');
const path=require('node:path');
const {fileURLToPath}=require('node:url');

// The UI never sees call audio, room tokens, or the internal media channel.
function createRtcHost(returnFrame){
  let current=null;
  const page=path.join(__dirname,'ui-dist','rtc.html');
  const rooms=new Set();
  function destroy(r){rooms.delete(r);if(!r.win.isDestroyed())r.win.destroy();}
  function close(r=current){
    if(!r||r.closing)return;
    r.closing=true;r.join=null;
    if(current===r)current=null;
    if(r.loaded&&!r.win.isDestroyed())r.win.webContents.send('rtc:command',{type:'leave'});
    // The SDK join may still be pending. Normally the renderer reports left
    // after both peers exit; keep a watchdog for a hung renderer or SDK.
    if(r.loaded)setTimeout(()=>destroy(r),25000).unref();
    else destroy(r);
  }
  function failure(r){
    if(!r||r.closing)return;
    returnFrame(r.id,{type:'error'});close(r);
  }
  function trusted(event,r){
    if(!r||r.win.isDestroyed()||event.sender!==r.win.webContents||event.senderFrame!==r.win.webContents.mainFrame)return false;
    try{return path.resolve(fileURLToPath(event.senderFrame.url))===path.resolve(page);}catch{return false;}
  }
  ipcMain.on('rtc:loaded',event=>{
    const r=current;
    if(!trusted(event,r)||r.loaded)return;
    r.loaded=true;r.win.webContents.send('rtc:command',r.join);r.join=null;
  });
  ipcMain.on('rtc:report',(event,m)=>{
    const r=current;
    if(m?.type==='left'){
      for(const old of rooms)if(old.closing&&trusted(event,old)){destroy(old);break;}
      return;
    }
    if(!trusted(event,r)||!m)return;
    if(m.type==='error'){failure(r);return;}
    if(m.type==='audio'&&(!['phone','agent'].includes(m.to)||typeof m.pcm!=='string'||m.pcm.length!==1708)){failure(r);return;}
    if(['ready','audio','sent'].includes(m.type)&&!returnFrame(r.id,m))failure(r);
  });
  return {
    command(message){
      const {sessionId:id,...m}=message;
      if(!/^[a-f0-9]{32}$/.test(id))return;
      if(m.type==='join'){
        if(current?.id===id)return;
        if(current)failure(current);
        const isolated=session.fromPartition('rtc-'+id,{cache:false});
        isolated.setPermissionRequestHandler((_wc,_p,cb)=>cb(false));
        isolated.setPermissionCheckHandler(()=>false);
        const win=new BrowserWindow({show:false,webPreferences:{session:isolated,preload:path.join(__dirname,'rtc-preload.cjs'),
          contextIsolation:true,sandbox:true,nodeIntegration:false,webSecurity:true,webviewTag:false,devTools:false,
          backgroundThrottling:false,autoplayPolicy:'no-user-gesture-required'}});
        const r={id,win,join:m,loaded:false,closing:false};rooms.add(r);current=r;
        win.webContents.setWindowOpenHandler(()=>({action:'deny'}));
        win.webContents.on('will-navigate',e=>e.preventDefault());
        win.webContents.on('will-attach-webview',e=>e.preventDefault());
        win.webContents.on('render-process-gone',()=>failure(r));
        win.webContents.on('preload-error',()=>failure(r));
        win.on('closed',()=>{rooms.delete(r);if(!r.closing)failure(r);});
        win.loadFile(page).catch(()=>failure(r));
      }else if(current?.id===id){
        if(m.type==='stop')close();
        else if(current.loaded&&['input','reply','abort'].includes(m.type))current.win.webContents.send('rtc:command',m);
      }
    },
    shutdown(){for(const r of rooms){close(r);destroy(r);}}
  };
}
module.exports={createRtcHost};
