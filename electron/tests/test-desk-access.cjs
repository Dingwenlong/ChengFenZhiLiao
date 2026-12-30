const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const os=require('node:os');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {EventEmitter}=require('node:events');
const {allowMicrophone,recordingFile,stopEngine}=require('../desk-access.cjs');

test('only the active workbench main frame can request or check microphone access',()=>{
  const entry=path.resolve('ui-dist/index.html');
  const url=pathToFileURL(entry).href+'#/sim';
  const wc={getURL:()=>url};
  const window={isDestroyed:()=>false,webContents:wc};
  const details={isMainFrame:true,requestingUrl:url};
  const allow=(overrides,contents=wc,permission='media')=>allowMicrophone(window,contents,permission,{...details,...overrides},entry);
  assert.equal(allow({mediaTypes:['audio']}),true);
  assert.equal(allow({mediaType:'audio'}),true);
  for(const denied of [{},{mediaType:'video'},{mediaTypes:[]},{mediaTypes:['audio','video']},
    {mediaTypes:['audio'],isMainFrame:false},{mediaType:'audio',requestingUrl:'https://example.invalid/'},
    {mediaType:'audio',requestingUrl:pathToFileURL(path.resolve('rtc.html')).href}]){
    assert.equal(allow(denied),false);
  }
  assert.equal(allow({mediaType:'audio'},{getURL:()=>url}),false);
  assert.equal(allow({mediaType:'audio'},wc,'display-capture'),false);
  assert.equal(allow({mediaType:'audio'},null),false);
  wc.getURL=()=>'about:blank';
  assert.equal(allow({mediaTypes:['audio']}),false);
});

test('playback resolves only regular WAV files directly in the recordings directory',async t=>{
  const root=await fs.mkdtemp(path.join(os.tmpdir(),'desk-recording-test-'));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const recordings=path.join(root,'recordings');
  await fs.mkdir(recordings);
  const local=path.join(recordings,'audio.WAV');
  const outside=path.join(root,'audio.wav');
  const text=path.join(recordings,'notes.txt');
  for(const file of [local,outside,text])await fs.writeFile(file,'');
  assert.equal(await recordingFile(root,local),await fs.realpath(local));
  for(const file of [outside,text,path.join(recordings,'..','audio.wav')])await assert.rejects(recordingFile(root,file));
});

test('shutdown closes stdin, gives the service a grace period and kills a stuck child',async()=>{
  for(const stuck of [false,true]){
    const engine=new EventEmitter();
    engine.exitCode=engine.signalCode=null;
    let ended=false,killed=false;
    engine.stdin={writable:true,end(){ended=true;if(!stuck)setImmediate(()=>engine.emit('close'));}};
    engine.kill=()=>{killed=true;engine.emit('close');};
    await new Promise(resolve=>stopEngine(engine,resolve,30));
    assert.equal(ended,true);
    assert.equal(killed,stuck);
  }
});
