const fs=require('node:fs/promises');
const path=require('node:path');
const {fileURLToPath}=require('node:url');

function isEntry(url,entry){
  try {
    const page=new URL(url);
    return page.protocol==='file:'&&!page.host&&path.relative(entry,fileURLToPath(page))==='';
  } catch { return false; }
}

function allowMicrophone(window,contents,permission,details,entry){
  if(permission!=='media'||!window||window.isDestroyed()||!contents||contents!==window.webContents||
     details?.isMainFrame!==true||!isEntry(contents.getURL(),entry)||!isEntry(details.requestingUrl,entry))return false;
  if(Array.isArray(details.mediaTypes))return details.mediaTypes.length===1&&details.mediaTypes[0]==='audio';
  return details.mediaType==='audio';
}

async function recordingFile(dataDir,file){
  const error=()=>new Error('找不到这通电话的录音。');
  if(typeof file!=='string'||!path.isAbsolute(file)||path.extname(file).toLowerCase()!=='.wav')throw error();
  const root=path.join(await fs.realpath(dataDir),'recordings');
  if(path.relative(root,path.dirname(file))!=='')throw error();
  const actual=await fs.realpath(file);
  if(path.relative(root,path.dirname(actual))!==''||path.extname(actual).toLowerCase()!=='.wav'||
     !(await fs.stat(actual)).isFile())throw error();
  return actual;
}

function stopEngine(engine,done,grace=2000){
  if(engine.exitCode!==null||engine.signalCode!==null){done();return;}
  const timer=setTimeout(()=>engine.kill(),grace);
  engine.once('close',()=>{clearTimeout(timer);done();});
  if(engine.stdin.writable)engine.stdin.end();
}

module.exports={allowMicrophone,isEntry,recordingFile,stopEngine};
