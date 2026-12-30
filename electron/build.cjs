// Build a Windows directory release from a standalone Python engine and the compiled renderer.
const fs=require('node:fs/promises');
const path=require('node:path');
const os=require('node:os');
const {createPackage}=require('@electron/asar');
const {rcedit}=require('rcedit');
const meta=require('./package.json');
const {VOICE_FILES,writeManifest,verifyRelease}=require('./release.cjs');
const {execFileSync}=require('node:child_process');
const info={version:meta.version,commit:process.env.CFZL_RELEASE_COMMIT};

async function portableTemplate(){
  // The only configuration the packager may read is this checked-in public template.
  const template=JSON.parse(await fs.readFile(path.join(__dirname,'portable-settings.template.json'),'utf8'));
  const defaults={schema_version:1,rtc_budget:10000,audio_transport:'rtc',
    dialogue_provider:'ark',asr_provider:'local',voice_provider:'local',voice_id:'qinghe',auto_analyze:false};
  for(const key of ['caller_name','rtc_app_id','rtc_app_key','ark_key','key','workspace_id',
    'fish_key','input_device','output_device','caller_device','agent_device'])defaults[key]='';
  if(!template||Object.keys(template).length!==Object.keys(defaults).length ||
     Object.entries(defaults).some(([key,value])=>template[key]!==value))
    throw Error('发行模板含有非公开默认值。请使用未填写的 portable-settings.template.json。');
  // Serialize the vetted object so duplicate raw JSON keys cannot smuggle additional text.
  return JSON.stringify(template,null,2)+'\n';
}

async function archiveUi(staging,destination){
  for(const file of ['main.cjs','desk-access.cjs','preload.cjs','rtc-host.cjs','rtc-preload.cjs','icon.ico','release.cjs']) await fs.copyFile(path.join(__dirname,file),path.join(staging,file));
  await fs.cp(path.join(__dirname,'ui-dist'),path.join(staging,'ui-dist'),{recursive:true});
  await fs.writeFile(path.join(staging,'package.json'),JSON.stringify({name:meta.name,productName:meta.productName,...info,main:meta.main}));
  await createPackage(staging,destination);
}

async function build(){
  if(process.platform!=='win32')throw Error('请在 Windows 上打包桌面版。');
  if(!process.argv[2]||!process.argv[3]||!process.env.CFZL_VOICES||!/^[a-f0-9]{40}$/.test(info.commit))
    throw Error('请用 npm run package:win 构建完整的版本目录。');
  const engine=path.resolve(process.argv[2]);
  const engineId=JSON.parse(execFileSync(engine,['--build-info'],{encoding:'utf8',timeout:60000,windowsHide:true}));
  if(engineId.version!==info.version||engineId.commit!==info.commit)throw Error('引擎与桌面程序版本不一致。');
  await Promise.all([fs.access(engine),fs.access(path.join(__dirname,'ui-dist','index.html'))]);
  const portableSettings=await portableTemplate();
  const directory=path.resolve(process.argv[3]);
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
    for(const filename of VOICE_FILES){
      await fs.copyFile(path.join(process.env.CFZL_VOICES,filename),path.join(voiceDest,filename));
    }
    for (const file of ['使用说明.md','客户导入模板.csv']) {
      await fs.copyFile(path.join(__dirname,'..','docs',file),path.join(directory,file));
    }
    const notices=['Liquid Orb Editor · https://github.com/LerSent001/orb\n'+
      await fs.readFile(path.join(__dirname,'renderer','orb','LICENSE'),'utf8')];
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
    await writeManifest(path.join(directory,'resources'),info);
    await verifyRelease(path.join(directory,'resources'),info);
    console.log('已验证完整发行包 '+info.version);
  }finally{
    // Staging was created by fs.mkdtemp here. Remove only the content that this build produced.
    if(path.dirname(staging)===os.tmpdir()&&path.basename(staging).startsWith('call-desk-app-'))await fs.rm(staging,{recursive:true,force:true});
  }
}
build().catch(err=>{console.error(err.message);process.exitCode=1;});
