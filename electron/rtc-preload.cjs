const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('rtcPort',{
  listen(fn){ipcRenderer.on('rtc:command',(_event,message)=>fn(message));ipcRenderer.send('rtc:loaded');},
  report(message){ipcRenderer.send('rtc:report',message);}
});
