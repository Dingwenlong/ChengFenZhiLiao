const { contextBridge, ipcRenderer } = require('electron');

const request = (op, args = {}) => ipcRenderer.invoke('desk:request', op, args);
function onEvent(listener) {
  if (typeof listener !== 'function') throw new TypeError('事件处理程序无效');
  const callback = (_event, payload) => listener(payload);
  ipcRenderer.on('desk:event', callback);
  return () => ipcRenderer.removeListener('desk:event', callback);
}
contextBridge.exposeInMainWorld('desk', {
  windowControls: {
    getState: () => ipcRenderer.invoke('window:get-state'),
    minimize: () => ipcRenderer.invoke('window:minimize'),
    toggleMaximize: () => ipcRenderer.invoke('window:toggle-maximize'),
    close: () => ipcRenderer.invoke('window:close'),
    onState(listener) {
      if (typeof listener !== 'function') throw new TypeError('需要窗口状态回调。');
      const callback = (_event, state) => listener(state);
      ipcRenderer.on('window:state', callback);
      return () => ipcRenderer.removeListener('window:state', callback);
    },
  },
  request, call: request, onEvent, subscribe: onEvent,
  importArticle: () => ipcRenderer.invoke('desk:import-article'),
  importFile: kind => ipcRenderer.invoke('desk:import', kind),
  importTaskRows: articleId => ipcRenderer.invoke('desk:import','task',articleId),
  saveTemplate: kind => ipcRenderer.invoke('desk:save-template', kind),
  playRecording: callId => ipcRenderer.invoke('desk:play', callId),
  copyActiveNumber: () => ipcRenderer.invoke('desk:copy-active'),
  openDemo: () => ipcRenderer.invoke('desk:open-demo'),
});
