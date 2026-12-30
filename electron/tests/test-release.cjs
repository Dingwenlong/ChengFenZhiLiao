const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const os=require('node:os');
const fs=require('node:fs');
const {writeManifest,verifyRelease}=require('../release.cjs');

test('published application refuses a missing or mixed component before starting the engine',async t=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'cfzl-manifest-'));
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
  const info={version:'3.1.0',commit:'a'.repeat(40)};
  const voices=['model.onnx','asr/tokens.txt'];
  const files=['app.asar','call-engine.exe',...voices.map(file=>'voices/'+file)];
  for(const file of files){
    fs.mkdirSync(path.dirname(path.join(root,file)),{recursive:true});
    fs.writeFileSync(path.join(root,file),file);
  }
  await assert.rejects(verifyRelease(root,info,voices));
  await writeManifest(root,info,voices);
  await verifyRelease(root,info,voices);
  await assert.rejects(verifyRelease(root,{...info,version:'2.7.0'},voices));
  await assert.rejects(verifyRelease(root,{...info,commit:'b'.repeat(40)},voices));
  for(const file of files){
    fs.writeFileSync(path.join(root,file),'other build');
    await assert.rejects(verifyRelease(root,info,voices));
    fs.writeFileSync(path.join(root,file),file);
  }
  fs.unlinkSync(path.join(root,'call-engine.exe'));
  await assert.rejects(verifyRelease(root,info,voices));
});
