const { app, BrowserWindow, clipboard, dialog, ipcMain, session, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const fsSync = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { fileURLToPath } = require('node:url');

const applicationTitle = '成分知了';
const articleOperations = ['article_get','article_publish','article_disable','article_try','article_candidates','article_check','article_suggest','article_demo_start','article_demo_next'];
const entry = path.join(__dirname, 'ui-dist', 'index.html');
const exposed = new Set(['select_voice','voice_sample','prepare_notice_audio','notice_audio_event','confirm_sale','review_notice','publish_notice','notice_commit','schedule_notice','preview_notice','snapshot','activity','product_detail','search_contacts','preview','profile','permission','make_queue','start_call','hangup_call','unattended_start','unattended_stop','mark_dialed','mark_connected','consent','revoke','record_start','record_stop','bot_start','bot_stop','sdk_demo_turn','handoff','finish','call_detail','delete_media','devices','settings','process','sim_incoming','sim_answer','sim_utter','sim_utter_audio','sim_playback','sim_hangup','sim_state','sim_reset']);
// A captured utterance is base64 PCM, so the simulated call carries a larger payload than ordinary requests.
const AUDIO_OPS = new Set(['sim_utter_audio']);
const MAX_PAYLOAD = 256 * 1024;
const MAX_AUDIO_PAYLOAD = 4 * 1024 * 1024;
const templates = new Map([
  ['notices',['通知话术模板','通知编号,版本,名称,通知正文,问题,审核答复,来源,有效起始,有效截止,状态']],
  ['notice_cases',['通知名单模板','手机号,排期,业务事项号']],
  ['contacts',['客户导入模板','姓名,手机号']],
  ['profiles',['客户初配资料模板','手机号,客户需求标签,资料来源,预选产品编号']],
  ['products',['产品问答模板','产品编号,版本,产品名称,话题/问题,标准答复,来源,有效起始,有效截止,状态,适用需求']],
  ['assignments',['产品限定范围模板','手机号,产品编号,优先级']],
]);
let window, child, nextId = 0, fatal = '', quitting = false, closing = false;
const pending = new Map();
const rtcMedia=require('./rtc-host.cjs').createRtcHost((sessionId,message)=>{
  if(!child?.stdin.writable||(!['error','sent'].includes(message.type)&&child.stdin.writableLength>1024*1024))return false;
  child.stdin.write(JSON.stringify({op:'_rtc_event',sessionId,message})+'\n');
  return true;
});

function terminateRequests(message) {
  rtcMedia.shutdown();
  fatal = message;
  for (const {reject,timer} of pending.values()) { clearTimeout(timer); reject(new Error(message)); }
  pending.clear();
  if (window && !window.isDestroyed()) window.webContents.send('desk:event', {event:'fatal',message});
}

function startEngine() {
  const exe = app.isPackaged ? path.join(process.resourcesPath,'call-engine.exe') : 'python';
  const args = app.isPackaged ? [] : ['-X','utf8','-B','-u',path.join(__dirname,'..','electron_service.py')];
  const worker=app.isPackaged ? path.join(process.resourcesPath,'agents-worker.mjs') : path.join(__dirname,'agents-worker.mjs');
  child = spawn(exe,args,{windowsHide:true, stdio:['pipe','pipe','pipe'], env:{...process.env,PYTHONUTF8:'1',PYTHONIOENCODING:'utf-8',CALL_DESK_SDK_NODE:process.execPath,CALL_DESK_SDK_WORKER:worker}});
  child.stderr.resume();
  child.stdin.on('error',()=>terminateRequests(fatal || '本机数据服务已断开。请重新打开工作台。'));
  child.on('error',()=>terminateRequests('本机数据服务无法启动，请核对程序目录。'));
  child.on('exit',()=>{child=null;if (!quitting) terminateRequests(fatal || '本机数据服务已退出。请重新打开工作台。');});
  const reader=readline.createInterface({input:child.stdout,crlfDelay:Infinity});
  reader.on('line',line=>{
    let msg;
    try {msg=JSON.parse(line);} catch {terminateRequests('本机数据服务返回了无法读取的结果。');return;}
    if (msg.event==='fatal') { terminateRequests(msg.message); return; }
    if (msg.event==='rtc_media') {rtcMedia.command(msg.message);return;}
    if (msg.event) {
      if (window && !window.isDestroyed()) window.webContents.send('desk:event',msg);
      return;
    }
    const task=pending.get(msg.id);
    if (!task) return;
    pending.delete(msg.id);clearTimeout(task.timer);
    if (msg.ok) task.resolve(msg.result); else task.reject(new Error(msg.error||'本次操作未完成。'));
  });
}

function call(op,args={}) {
  if (fatal || !child?.stdin.writable) return Promise.reject(new Error(fatal||'本机数据服务当前不可用。'));
  if (pending.size>=64) return Promise.reject(new Error('操作较多，请稍后再试。'));
  return new Promise((resolve,reject)=>{
    const id=++nextId;
    const timer=setTimeout(()=>{pending.delete(id);reject(new Error('本机服务响应超时。请刷新并核对结果。'));},120000);
    pending.set(id,{resolve,reject,timer});
    child.stdin.write(JSON.stringify({id,op,args})+'\n','utf8');
  });
}

function verifySender(event) {
  if (!window || window.isDestroyed() || event.sender!==window.webContents || event.senderFrame!==window.webContents.mainFrame) throw new Error('请求来源无效。');
  const url=new URL(event.senderFrame.url);
  if (url.protocol!=='file:' || path.resolve(fileURLToPath(url))!==path.resolve(entry)) throw new Error('仅本地工作台可以执行此操作。');
}

function handler(name,fn) {
  ipcMain.handle(name,(event,...args)=>{verifySender(event);return fn(...args);});
}

function windowState() {
  return {
    maximized: window.isMaximized(),
    focused: window.isFocused(),
    minimized: window.isMinimized(),
  };
}

function notifyWindowState() {
  if (window && !window.isDestroyed() && !window.webContents.isDestroyed()) {
    window.webContents.send('window:state', windowState());
  }
}

function bindIpc(){
  handler('desk:open-demo', async () => {
    if (app.commandLine.hasSwitch('sdk-demo') || process.env.CALL_DESK_SDK_DEMO==='1') throw new Error('当前已经是模拟工作台。');
    const args = app.isPackaged ? ['--sdk-demo'] : [__dirname,'--sdk-demo'];
    const demo = spawn(process.execPath,args,{stdio:'ignore',detached:true});
    await new Promise((resolve,reject)=>{demo.once('spawn',resolve);demo.once('error',()=>reject(new Error('模拟工作台启动失败。')))});
    demo.unref();return true;
  });
  handler('window:get-state', windowState);
  handler('window:minimize', () => {
    window.minimize();
    return windowState();
  });
  handler('window:toggle-maximize', () => {
    if (window.isMaximized()) window.unmaximize();
    else window.maximize();
    return windowState();
  });
  handler('window:close', () => { window.close(); });
  handler('desk:request',(op,args={})=>{
    const limit = AUDIO_OPS.has(op) ? MAX_AUDIO_PAYLOAD : MAX_PAYLOAD;
    if (!(exposed.has(op) || articleOperations.includes(op)) || !args || typeof args!=='object' || Array.isArray(args) || Buffer.byteLength(JSON.stringify(args))>limit) throw new Error('请求类型或参数无效。');
    return call(op,args);
  });
  handler('desk:import-article',async ()=>{
    const picked=await dialog.showOpenDialog(window,{title:'上传文章',properties:['openFile'],
      filters:[{name:'文章',extensions:['docx','txt','md','pdf']}]});
    if (picked.canceled || picked.filePaths.length!==1) return null;
    const file=picked.filePaths[0];
    const stat=await fs.stat(file);
    if (!stat.isFile() || !/\.(docx|txt|md|pdf)$/i.test(file) || stat.size>20*1024*1024)
      throw Error('请选择 20 MB 以内的 Word、文本、Markdown 或 PDF 文章。');
    return call('article_file',{path:file});
  });
  handler('desk:import',async (kind,context={})=>{
    if (!templates.has(kind)) throw new Error('文件类型无效。');
    const result=await dialog.showOpenDialog(window,{title:templates.get(kind)[0].replace('模板','')+' · 选择数据文件',properties:['openFile'],filters:[{name:'CSV 或 Excel 文件',extensions:['csv','xlsx']}]});
    if (result.canceled || result.filePaths.length!==1) return null;
    const file=result.filePaths[0];const info=await fs.stat(file);
    if (!info.isFile() || !/\.(csv|xlsx)$/i.test(file) || info.size>30*1024*1024) throw new Error('请选择 30 MB 以内的 CSV 或 XLSX 文件。');
    if(kind==='notices'||kind==='notice_cases'){
      return call('notice_file',{kind:kind==='notices'?'definitions':'recipients',path:file,code:context.code||null});
    }
    return call('import_file',{kind,path:file});
  });
  handler('desk:save-template',async (kind,context={})=>{
    if (!templates.has(kind)) throw new Error('模板类型无效。');
    const [name,standard]=templates.get(kind);
    const line=kind==='notice_cases'?(await call('notice_headers',{code:context.code,version:context.version})).join(','):standard;
    const chosen=await dialog.showSaveDialog(window,{title:'保存导入模板',defaultPath:name+'.csv',filters:[{name:'CSV',extensions:['csv']}]});
    if (chosen.canceled || !chosen.filePath) return false;
    if (path.extname(chosen.filePath).toLowerCase()!=='.csv') throw new Error('模板文件应使用 .csv 后缀。');
    await fs.writeFile(chosen.filePath,'\uFEFF'+line+'\r\n',{encoding:'utf8'}); return true;
  });
  handler('desk:play',async callId=>{
    if (!Number.isSafeInteger(callId)||callId<=0) throw new Error('请选择一通有效记录。');
    const file=await call('playback',{call_id:callId});
    if (path.extname(file).toLowerCase()!=='.wav') throw new Error('找不到这通电话的录音。');
    const error=await shell.openPath(file);if (error) throw new Error('无法打开本机 WAV 播放器。');
  });
  handler('desk:copy-active',async()=>{
    const active=(await call('snapshot')).active;
    if (!active||!/^1[3-9]\d{9}$/.test(active.phone)) throw new Error('请先开始一通联系。');
    clipboard.writeText(active.phone);return true;
  });
}

async function createWindow(){
  session.defaultSession.setPermissionRequestHandler((_wc,_permission,answer)=>answer(false));
  session.defaultSession.setPermissionCheckHandler(()=>false);
  session.defaultSession.webRequest.onHeadersReceived((details,reply)=>reply({responseHeaders:{...details.responseHeaders,'Content-Security-Policy':["default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'"]}}));
  window=new BrowserWindow({width:1440,height:940,minWidth:1024,minHeight:680,show:false,frame:false,backgroundColor:'#f6f6f6',title:applicationTitle,icon:path.join(__dirname,'icon.ico'),autoHideMenuBar:true,webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true,webSecurity:true,webviewTag:false,devTools:!app.isPackaged}});
  window.on('page-title-updated', event => event.preventDefault());
  for (const eventName of ['maximize','unmaximize','focus','blur','minimize','restore']) {
    window.on(eventName,notifyWindowState);
  }
  window.removeMenu();window.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  window.webContents.on('will-navigate',e=>e.preventDefault());
  window.webContents.on('will-attach-webview',e=>e.preventDefault());
  window.once('ready-to-show',()=>window.show());
  window.on('close',event=>{
    if(quitting)return;
    event.preventDefault();if(closing)return;closing=true;
    (async()=>{
      try{if(child&&!fatal)await call('shutdown');quitting=true;window.destroy();}
      catch(error){if(!window.isDestroyed())await dialog.showMessageBox(window,{type:'info',message:'工作台正在处理业务',detail:error.message,buttons:['返回工作台']});}
      finally{closing=false;}
    })();
  });
  await window.loadFile(entry);
}

// Keep the same Chromium profile and single-instance namespace across the rename.
// An explicitly supplied user-data-dir selects an isolated demo or test profile.
if (app.commandLine.hasSwitch('sdk-demo')) {
  const dir=fsSync.mkdtempSync(path.join(os.tmpdir(),'chengfen-demo-'));
  fsSync.mkdirSync(path.join(dir,'profile'));
  app.setPath('userData',path.join(dir,'profile'));
  process.env.CALL_DESK_DATA=path.join(dir,'data');
  process.env.CALL_DESK_SDK_DEMO='1';process.env.CALL_DESK_SEED_DEMO='1';process.env.CALL_DESK_DEMO_MODEL='fixture';
  delete process.env.OPENAI_API_KEY;delete process.env.DASHSCOPE_API_KEY;
  delete process.env.ARK_API_KEY;delete process.env.VOLC_RTC_APP_KEY;
  delete process.env.FISH_API_KEY;delete process.env.FISH_AUDIO_API_KEY;
} else if (!app.commandLine.hasSwitch('user-data-dir')) {
  app.setPath('userData', path.join(app.getPath('appData'), '新品电话工作台'));
}
app.setName(applicationTitle);
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance',()=>{if(window&&!window.isDestroyed()){if(window.isMinimized())window.restore();window.show();window.focus();}});
  app.whenReady().then(async()=>{app.setAppUserModelId('CustomerCallWorkbench.Desktop');bindIpc();startEngine();await createWindow();}).catch(()=>{dialog.showErrorBox('启动失败','无法载入桌面程序，请检查整个发行目录是否完整。');app.exit(1);});
  app.on('window-all-closed',()=>app.quit());
  app.on('will-quit',()=>{quitting=true;rtcMedia.shutdown();if(child?.stdin.writable)child.stdin.end();});
}
