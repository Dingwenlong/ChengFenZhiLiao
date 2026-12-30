// The renderer pins the engine, local speech resources and source revision as one release.
const path=require('node:path');
const crypto=require('node:crypto');
const fs=process.versions.electron ? require('original-fs') : require('node:fs');
const VOICE_FILES=[
  'model.onnx','tokens.txt','lexicon.txt','phone.fst','date.fst','number.fst','new_heteronym.fst',
  'LICENSE.txt','NOTICE.txt','THIRD-PARTY.txt','asr/model.int8.onnx','asr/tokens.txt'
];

async function inventory(root,voices){
  const entries={};
  for(const name of ['app.asar','call-engine.exe',...voices.map(n=>'voices/'+n)]){
    const hash=crypto.createHash('sha256');
    for await(const chunk of fs.createReadStream(path.join(root,name)))hash.update(chunk);
    entries[name]=hash.digest('hex');
  }
  return entries;
}
async function writeManifest(root,info,voices=VOICE_FILES){
  const record={...info,files:await inventory(root,voices)};
  await fs.promises.writeFile(path.join(root,'release.json'),JSON.stringify(record,null,2)+'\n',{flag:'wx'});
}
async function verifyRelease(root,info,voices=VOICE_FILES){
  const stored=JSON.parse(await fs.promises.readFile(path.join(root,'release.json'),'utf8'));
  if(!/^[0-9a-f]{40}$/.test(info.commit)||stored.version!==info.version||stored.commit!==info.commit)
    throw Error('程序版本与发行清单不符。');
  const actual=await inventory(root,voices);
  if(Object.keys(actual).some(n=>actual[n]!==stored.files?.[n]))
    throw Error('界面、引擎或语音资源与发行清单不符。');
}
module.exports={VOICE_FILES,writeManifest,verifyRelease};
