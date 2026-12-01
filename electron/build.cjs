// Build a Windows directory release from a standalone Python engine and the compiled renderer.
const fs=require('node:fs/promises');
const path=require('node:path');
const os=require('node:os');
const {createPackage}=require('@electron/asar');
const {rcedit}=require('rcedit');
const esbuild=require('esbuild');
const meta=require('./package.json');

async function portableTemplate(){
  // The only configuration the packager may read is this checked-in public template.
  const template=JSON.parse(await fs.readFile(path.join(__dirname,'portable-settings.template.json'),'utf8'));
  const defaults={schema_version:1,rtc_budget:10000,audio_transport:'rtc',inference_provider:'ark',
    asr_provider:'local',voice_provider:'local',voice_id:'qinghe',auto_analyze:false};
  for(const key of ['caller_name','rtc_app_id','rtc_app_key','ark_key','openai_key','key','workspace_id',
    'fish_key','input_device','output_device','caller_device','agent_device'])defaults[key]='';
  if(!template||Object.keys(template).length!==Object.keys(defaults).length ||
     Object.entries(defaults).some(([key,value])=>template[key]!==value))
    throw Error('发行模板含有非公开默认值。请使用未填写的 portable-settings.template.json。');
  // Serialize the vetted object so duplicate raw JSON keys cannot smuggle additional text.
  return JSON.stringify(template,null,2)+'\n';
}

async function archiveUi(staging,destination){
  for(const file of ['main.cjs','preload.cjs','rtc-host.cjs','rtc-preload.cjs','icon.ico']) await fs.copyFile(path.join(__dirname,file),path.join(staging,file));
  await fs.cp(path.join(__dirname,'ui-dist'),path.join(staging,'ui-dist'),{recursive:true});
  await fs.writeFile(path.join(staging,'package.json'),JSON.stringify({name:meta.name,productName:meta.productName,version:meta.version,main:meta.main}));
  await createPackage(staging,destination);
}

async function bundleWorker(resources){
  const output = path.join(resources,'agents-worker.mjs');
  const result = await esbuild.build({
    absWorkingDir:__dirname, entryPoints:['agents-worker.mjs'], outfile:output,
    platform:'node',format:'esm',bundle:true,target:'node22',metafile:true,
    banner:{js:"import {createRequire as __nodeRequire} from 'node:module'; const require=__nodeRequire(import.meta.url);"},
    legalComments:'eof',
  });
  const packages = new Set();
  for(const file of Object.keys(result.metafile.inputs)){
    const match=file.match(/(?:^|\/)node_modules\/((?:@[^/]+\/)?[^/]+)/);
    if(match)packages.add(match[1]);
  }
  const notices=[];
  for(const dep of [...packages].sort()){
    const directory=path.join(__dirname,'node_modules',dep);
    let included=false;
    for(const name of await fs.readdir(directory)){
      if(/^(licen[sc]e|notice|copying)(\.|$)/i.test(name)){
        notices.push(`${dep} / ${name}\n${await fs.readFile(path.join(directory,name),'utf8')}`);included=true;
      }
    }
    if(!included){const info=JSON.parse(await fs.readFile(path.join(directory,'package.json'),'utf8'));notices.push(`${dep}: ${JSON.stringify(info.license||'see package')}`);}
  }
  await fs.writeFile(path.join(resources,'agents-licenses.txt'),notices.join('\n\n'));
}

async function build(){
  if(process.platform!=='win32')throw Error('请在 Windows 上打包桌面版。');
  if(process.argv[2]==='--worker-only') { const dir=path.resolve(process.argv[3]);await fs.mkdir(dir,{recursive:true});await bundleWorker(dir);return; }
  if(process.argv[2]==='--refresh-ui') {
    const destination=path.resolve(__dirname,'..','发布版',meta.productName,'resources','app.asar');
    await fs.access(destination);
    const staging=await fs.mkdtemp(path.join(os.tmpdir(),'call-desk-app-'));
    const created=path.join(staging,'..',path.basename(staging)+'.asar');
    try {
      await archiveUi(staging,created);
      await fs.copyFile(created,destination);
    } finally {
      if(path.dirname(staging)===os.tmpdir()&&path.basename(staging).startsWith('call-desk-app-')){
        await fs.rm(staging,{recursive:true,force:true});await fs.rm(created,{force:true});
      }
    }
    return;
  }
  let engine=process.argv[2];
  if(!engine)throw Error('用法：npm run package:win -- <已打包的 call-engine.exe> [全新的发布目录]');
  engine=path.resolve(engine);
  await Promise.all([fs.access(engine),fs.access(path.join(__dirname,'ui-dist','index.html'))]);
  const portableSettings=await portableTemplate();
  const directory=process.argv[3] ? path.resolve(process.argv[3]) : path.resolve(__dirname,'..','发布版',meta.productName);
  await fs.mkdir(path.dirname(directory),{recursive:true});
  // Refuse to overwrite a previous release. A fresh build can be inspected before replacing it.
  await fs.mkdir(directory);
  const staging=await fs.mkdtemp(path.join(os.tmpdir(),'call-desk-app-'));
  try{
    await fs.cp(path.dirname(require('electron')),directory,{recursive:true,filter:source=>path.basename(source)!=='default_app.asar'});
    await fs.writeFile(path.join(directory,'成分知了配置.json'),portableSettings,{encoding:'utf8',flag:'wx'});
    await archiveUi(staging,path.join(directory,'resources','app.asar'));
    await fs.copyFile(engine,path.join(directory,'resources','call-engine.exe'));
    const voiceDest=path.join(directory,'resources','voices');
    await fs.mkdir(path.join(voiceDest,'asr'),{recursive:true});
    for(const filename of ['model.onnx','tokens.txt','lexicon.txt','phone.fst','date.fst','number.fst','speakers.txt','LICENSE.txt','NOTICE.txt','THIRD-PARTY.txt','asr/model.int8.onnx','asr/tokens.txt']){
      await fs.copyFile(path.join(__dirname,'.voice-model',filename),path.join(voiceDest,filename));
    }
    await bundleWorker(path.join(directory,'resources'));
    for (const file of ['使用说明.md','产品问答模板.csv','客户导入模板.csv','客户初配资料模板.csv']) {
      await fs.copyFile(path.join(__dirname,'..',file),path.join(directory,file));
    }
    const notices=[];
    for(const dep of ['react','react-dom','scheduler','lucide-react','@volcengine/rtc','eventemitter3']) {
      for(const license of ['LICENSE','LICENSE.md','LICENSE.txt']) {
        try { notices.push(dep+'\n'+await fs.readFile(path.join(__dirname,'node_modules',dep,license),'utf8')); break; }
        catch(error) { if(error.code!=='ENOENT')throw error; }
      }
    }
    await fs.writeFile(path.join(directory,'resources','renderer-licenses.txt'),notices.join('\n\n'));
    const exe=path.join(directory,meta.productName+'.exe');
    await fs.rename(path.join(directory,'electron.exe'),exe);
    await rcedit(exe,{'icon':path.join(__dirname,'icon.ico'),'file-version':meta.version,'product-version':meta.version,
      'version-string':{ProductName:meta.productName,FileDescription:meta.productName,InternalName:'CustomerCallWorkbench',OriginalFilename:meta.productName+'.exe',CompanyName:''}});
    console.log(exe);
  }finally{
    // Staging was created by fs.mkdtemp here. Remove only the content that this build produced.
    if(path.dirname(staging)===os.tmpdir()&&path.basename(staging).startsWith('call-desk-app-'))await fs.rm(staging,{recursive:true,force:true});
  }
}
build().catch(err=>{console.error(err.message);process.exitCode=1;});
