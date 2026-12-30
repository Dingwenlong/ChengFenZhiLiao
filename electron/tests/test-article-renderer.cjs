const assert=require('node:assert/strict');
const test=require('node:test');
const {JSDOM}=require('jsdom');
const esbuild=require('esbuild');

async function until(check,message){
  for(let i=0;i<200;i++){
    if(check())return;
    await new Promise(resolve=>setTimeout(resolve,10));
  }
  assert.fail(message);
}

let bundle;
async function workbench(t){
  bundle??=esbuild.build({stdin:{contents:"import './renderer/main.jsx'",resolveDir:require('node:path').dirname(__dirname)},bundle:true,
    preserveSymlinks:true,write:false,loader:{'.css':'empty','.ico':'dataurl','.wgsl':'text'},banner:{js:'const fixtureImages=()=>({});'},
    define:{'process.env.NODE_ENV':'"production"','import.meta.glob':'fixtureImages'}});
  const dom=new JSDOM('<div id="root"></div>',{url:'https://desk.invalid/#/sim',runScripts:'outside-only'});
  t.after(()=>dom.window.close());
  let listener;
  const desk={snapshot:{articles:[],active:null,sim:null},request:async op=>{
    assert.equal(op,'snapshot');return desk.snapshot;
  },onEvent:fn=>{listener=fn;return ()=>{};},
    windowControls:{onState:()=>()=>{},getState:async()=>({focused:true,maximized:false})}};
  dom.window.desk=desk;
  dom.window.eval((await bundle).outputFiles[0].text);
  const query=selector=>dom.window.document.querySelector(selector);
  await until(()=>listener&&query('section.sim-call'),'workbench did not load');
  return {desk,query,window:dom.window,emit:event=>listener(event)};
}

function actions(window){
  const btn=label=>[...window.document.querySelectorAll('button')].find(b=>b.textContent===label);
  const click=async label=>{await until(()=>btn(label)&&!btn(label).disabled,label+' missing');btn(label).click();};
  return {btn,click};
}

function editValue(window,control,value){
  if(control.tagName==='SELECT'){
    control.value=value;
    control.dispatchEvent(new window.Event('change',{bubbles:true}));
  }else{
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(control,value);
    control.dispatchEvent(new window.Event('input',{bubbles:true}));
  }
}

test('orb presets persist across pages and preview never starts a real call', async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const {click}=actions(window);
  const operations=[];
  desk.snapshot={...desk.snapshot,logs:[
    {id:12,kind:'call',message:'模拟通话已接通：到店提醒'},
    {id:11,kind:'call',message:'客户已接通',call_id:3}
  ],contacts:[],voices:[{id:'qinghe',name:'清禾'}],
    settings:{dialogue_provider:'ark',voice_provider:'local'},runtime:{phase:'idle'}};
  desk.request=async op=>{
    operations.push(op);
    assert.ok(['activity','snapshot'].includes(op));
    return op==='activity'?{}:desk.snapshot;
  };
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new window.Event('close'));};
  emit({event:'phone_state'});
  query('#nav-live').click();
  await until(()=>query('.orb-trigger'),'orb selector did not load');
  const orb=()=>query('.liquid-orb');
  assert.doesNotMatch(query('.live-home').textContent,/模拟/);
  assert.equal(query('.journal-scroll [data-kind=trial]'),null);
  assert.match(query('.journal-scroll [data-kind=call]').textContent,/客户已接通.*通话 #3/);
  await click('试拨记录');
  await until(()=>query('.journal-scroll [data-kind=trial]'),'trial events did not open');
  assert.match(query('.journal-scroll').textContent,/已接通 · 到店提醒/);
  assert.doesNotMatch(query('.journal-scroll').textContent,/客户已接通|模拟/);
  await click('现场事件');
  assert.equal(orb().dataset.style,'siri');
  assert.equal(orb().dataset.renderer,'preview');
  assert.equal(orb().dataset.state,'idle');
  query('.orb-trigger').click();
  await until(()=>query('.orb-dialog[open]'),'style gallery did not open');
  const entries=window.document.querySelectorAll('.orb-gallery button');
  assert.equal(entries.length,13);
  assert.equal(new Set([...entries].map(b=>b.textContent)).size,13);
  await click('量子丝带');
  await until(()=>!query('.orb-dialog')&&orb().dataset.style==='particleRibbon','style not applied');
  await click('预览状态');
  await click('正在核对答复');
  await until(()=>orb().dataset.state==='thinking','orb did not react');
  query('#nav-sim').click();
  await until(()=>query('.sim-call'),'did not enter rehearsal');
  query('#nav-live').click();
  await until(()=>orb()?.dataset.state==='idle','idle state did not return');
  assert.equal(orb().dataset.style,'particleRibbon');
  assert.ok(!operations.includes('unattended_start'));
  assert.equal(query('.character'), null);
});

test('orb waits for the GPU without flashing a gallery image and falls back when unavailable',async t=>{
  const {desk,emit,query,window}=await workbench(t);
  let respond;
  Object.defineProperty(window.navigator,'gpu',{value:{
    requestAdapter:()=>new Promise(resolve=>{respond=resolve;})
  }});
  desk.snapshot={...desk.snapshot,logs:[],contacts:[],voices:[{id:'qinghe',name:'清禾'}],
    settings:{dialogue_provider:'ark',voice_provider:'local'},runtime:{phase:'idle'}};
  desk.request=async op=>op==='activity'?{}:desk.snapshot;
  emit({event:'phone_state'});
  query('#nav-live').click();
  await until(()=>respond&&query('.orb-panel .liquid-orb'),'orb renderer did not initialize');
  const el=query('.orb-panel .liquid-orb');
  assert.equal(el.dataset.renderer,'loading');
  assert.equal(el.querySelector('img'),null);
  const canvas=el.querySelector('canvas');
  respond(null);
  await until(()=>el.dataset.renderer==='preview','missing WebGPU preview');
  assert.ok(el.querySelector('img'));
  assert.equal(el.querySelector('canvas'),canvas);
});

test('Gemini Live saves only typed credentials, keeps previous audio settings and skips unchanged device IDs',async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const {click}=actions(window);
  desk.snapshot.settings={input_id:2,output_id:5,voice_provider:'fish',asr_provider:'dashscope',audio_transport:'rtc',
    workspace_id:'',rtc_budget:10000,rtc_used:0,rtc_app_id:'',caller_name:'预约中心',auto_analyze:false};
  const saved=[];
  desk.request=async(op,args)=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='devices')return {inputs:[{id:2,name:'内置麦克风'},{id:9,name:'来话 A'}],outputs:[],record:[]};
    assert.equal(op,'settings');
    saved.push(JSON.parse(JSON.stringify(args)));
    const {gemini_key,...options}=args;
    desk.snapshot.settings={...desk.snapshot.settings,...options,has_gemini_key:true};
    return desk.snapshot.settings;
  };
  emit({event:'phone_state'});
  query('#nav-settings').click();
  const mode=()=>query('select[aria-label="实时对话模式"]');
  const key=()=>query('input[aria-label="Gemini API Key"]');
  await until(mode,'dialogue selector missing');
  assert.equal(mode().value,'ark');
  assert.ok(query('[aria-label="RTC AppKey"]'));
  editValue(window,mode(),'gemini_live');
  await until(key,'Gemini key field missing');
  assert.equal(key().type,'password');
  assert.match(query('#block-dialogue').textContent,/GEMINI_API_KEY/);
  assert.equal(query('[aria-label="RTC AppKey"],[aria-label="数字人播报音色"],[aria-label="通话中的来话识别"]'),null);
  assert.match(query('.settings-overview').textContent,/待填写 Gemini API Key/);
  editValue(window,key(),'  test-only  ');
  await until(()=>!query('.settings-chip.warn'),'Gemini required a legacy provider or recording devices');
  query('.check-row input').click();
  await until(()=>query('.settings-chip.warn')?.textContent.includes('录音自动分析'),'missing post-call credentials overlooked');
  query('.check-row input').click();
  const save=async n=>{
    await click('保存设置');
    await until(()=>saved.length===n&&query('.app-shell').getAttribute('aria-busy')==='false','save failed');
  };
  await save(1);
  assert.deepEqual(saved[0],{dialogue_provider:'gemini_live',gemini_key:'test-only',workspace_id:'',auto_analyze:false,caller_name:'预约中心'});
  assert.equal(key().value,'');
  await click('扫描设备');
  await until(()=>query('#block-audio option[value="9"]'),'device scan did not finish');
  editValue(window,query('[aria-label="来电单位或服务名称"]'),'测试门店');
  editValue(window,key(),'   ');
  await save(2);
  assert.equal(saved[1].caller_name,'测试门店');
  for(const name of ['gemini_key','input_id','output_id'])assert.equal(Object.hasOwn(saved[1],name),false);
  editValue(window,query('#block-audio option[value="9"]').parentElement,'9');
  await save(3);
  assert.equal(saved[2].input_id,9);
  assert.equal(Object.hasOwn(saved[2],'output_id'),false);
  editValue(window,mode(),'ark');
  await until(()=>query('[aria-label="RTC AppKey"]'),'legacy mode did not return');
  assert.equal(key(),null);
  assert.equal(query('[aria-label="数字人播报音色"]').value,'fish');
  assert.equal(query('[aria-label="通话中的来话识别"]').value,'dashscope');
  await save(4);
  assert.equal(saved[3].dialogue_provider,'ark');
  assert.equal(Object.hasOwn(saved[3],'gemini_key'),false);
  assert.equal(saved[3].audio_transport,'rtc');
});

test('Gemini mode explains live audio processing, leaves trials local and gates customer speech on consent',async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const {btn,click}=actions(window);
  const article={id:7,version:2,title:'随行杯',purpose:'product',enabled:true,fields:[],body:'随行杯标准价 98 元。'};
  const call={id:18,name:'模拟客户',phone:'13800000018',article_id:7,article_title:article.title,article_version:2,
    connected_at:'2026-03-01T10:00:00',purpose:'product',recording_consent:1,article_authorized:true,
    inference_provider:'gemini_live',voice_id:'gemini_live',voice_provider:'gemini_live',audio_transport:'local'};
  desk.snapshot={active:null,articles:[article],logs:[],voices:[{id:'qinghe',name:'清禾'}],unattended:{enabled:false},
    settings:{dialogue_provider:'gemini_live',has_gemini_key:true,has_ark_key:true,caller_name:'预约中心',voice_provider:'fish'}};
  let granted,start;
  desk.request=async(op,args)=>{
    switch(op){
      case 'snapshot':return desk.snapshot;
      case 'activity':return {logs:[]};
      case 'article_get':return article;
      case 'article_candidates':return [{contact_id:12,name:'陈女士',phone:'13800000012',scheduled:true}];
      case 'article_check':return {title:article.title,version:2,count:1,token:'checked-article'};
      case 'unattended_start':start=args;desk.snapshot={...desk.snapshot,active:call};return true;
      case 'consent':granted=args;desk.snapshot={...desk.snapshot,active:{...call,gemini_consent_at:'2026-03-01T10:00:01'}};return true;
      default:throw Error('unexpected '+op);
    }
  };
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  emit({event:'phone_state'});
  await until(()=>query('.sim-route')?.textContent.includes('本地规则'),'live model mislabeled as simulation');
  query('#nav-articles').click();
  await until(()=>query('.article-index-row'),'article did not load');
  query('.article-index-row').click();
  await click('试问');
  await until(()=>query('.article-trial'),'article trial did not open');
  assert.match(query('.article-trial').textContent,/本机试问/);
  query('#nav-live').click();
  await click('开始无人值守');
  assert.equal(query('.voice-picker'),null);
  await until(()=>query('dialog[open]'),'batch did not open');
  editValue(window,query('[aria-label="本批文章"]'),'7');
  await click('检查文章');
  await until(()=>query('.article-start'),'product batch check failed');
  assert.match(query('.article-start').textContent,/Google Gemini 4 Live.*原始来话音频/);
  assert.doesNotMatch(query('.article-start').textContent,/火山方舟/);
  assert.equal(btn('开始拨打').disabled,true);
  query('.article-start input[type=checkbox][required]').click();
  await click('开始拨打');
  assert.equal(start,undefined);
  await click('确认开始实拨');
  await until(()=>btn('补充 Gemini 语音授权'),'missing supplementary consent');
  assert.equal(start.notice_scope_checked,true);
  assert.ok(btn('开始文章对话').disabled);
  await click('补充 Gemini 语音授权');
  await until(()=>query('form.dialog'),'missing consent dialog');
  assert.match(query('form.dialog').textContent,/Google Gemini 4 Live.*原始来话音频/);
  assert.doesNotMatch(query('form.dialog').textContent,/Fish Audio|火山 RTC/);
  const required=query('form.dialog').querySelectorAll('input[required]');
  assert.equal(required.length,2);
  required[0].click();
  query('form.dialog button[type="submit"]').click();
  assert.equal(granted,undefined);
  required[1].click();
  query('form.dialog button[type="submit"]').click();
  await until(()=>granted&&!query('form.dialog')&&!btn('开始文章对话').disabled,'Gemini consent was not applied');
  assert.deepEqual(JSON.parse(JSON.stringify(granted)),{call_id:18,article_authorized:true,gemini_authorized:true,
    ark_analysis_authorized:false,rtc_authorized:false,fish_authorized:false});
  query('#nav-settings').click();
  await until(()=>query('[aria-label="实时对话模式"]')?.disabled,'mode should be locked for active calls');
  assert.ok(query('input[aria-label="Gemini API Key"]').disabled);
});

test('archived Gemini calls keep the recorded voice provider and post-call analysis uses Ark',async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const call={id:18,contact_id:12,name:'模拟客户',phone:'13800000018',purpose:'product',outcome:'connected',
    started_at:'2026-03-01T10:00:00',ended_at:'2026-03-01T10:02:00',connected_at:'2026-03-01T10:00:20',
    inference_provider:'gemini_live',voice_id:'gemini_live',voice_provider:'gemini_live',audio_transport:'local',
    gemini_consent_at:'2026-03-01T10:00:21',ark_analysis_consent_at:'2026-03-01T10:00:21',transcript:'收到'};
  desk.snapshot={settings:{dialogue_provider:'ark'},calls:[call]};
  desk.request=async op=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='call_detail')return {call,article:{title:'随行杯',version:2,purpose:'product'}};
    throw Error('unexpected '+op);
  };
  emit({event:'phone_state'});
  query('#nav-archive').click();
  await until(()=>query('.archive-row'),'archive did not open');
  query('.archive-row').click();
  await until(()=>query('.reader-title'),'archive detail did not load');
  assert.match(query('.reader').textContent,/Google Gemini 4 Live.*已登记语音授权/);
  await actions(window).click('提取要点');
  await until(()=>query('form.dialog'),'missing post-call provider');
  assert.match(query('.dialog-hint').textContent,/火山方舟/);
});

test('article handbook opens and the checked batch starts with its reviewed consent scope',async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const article={id:7,version:2,title:'到店预约',purpose:'notice',enabled:true,fields:[]};
  desk.snapshot={active:null,articles:[article],logs:[],voices:[{id:'qinghe',name:'清和'}],
    settings:{caller_name:'预约中心',voice_provider:'local'},unattended:{enabled:false}};
  const calls=[];
  desk.request=async(op,args)=>{
    calls.push({op,args});
    switch(op){
      case 'snapshot':return desk.snapshot;
      case 'activity':return {logs:[]};
      case 'article_candidates':return [{contact_id:12,name:'陈女士',phone:'13800000012',scheduled:true}];
      case 'article_check':return {title:article.title,version:2,count:1,token:'checked-article'};
      case 'unattended_start':return true;
      default:throw Error('Unexpected request '+op);
    }
  };
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  const {btn,click}=actions(window);
  emit({event:'phone_state'});
  query('#nav-articles').click();
  await until(()=>query('.article-index-row'),'article index did not load');
  assert.ok(btn('上传文章'));
  await click('粘贴正文');
  await until(()=>query('textarea[aria-label="原文预览"]'),'article editor did not open');
  await click('取消');
  query('#nav-live').click();
  await click('开始无人值守');
  await until(()=>query('dialog[open]'),'batch dialog did not open');
  const select=query('select[aria-label="本批文章"]');
  select.value=String(article.id);select.dispatchEvent(new window.Event('change',{bubbles:true}));
  await click('检查文章');
  await until(()=>query('.article-check-result'),'check results did not render');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.find(c=>c.op==='article_check').args)),
    {article_id:7,version:2,recipients:[{contact_id:12,params:{}}]});
  assert.equal(btn('开始拨打').disabled,true);
  const scope=query('.article-start input[type=checkbox][required]');
  assert.equal(scope.checked,false);
  scope.click();
  await until(()=>!btn('开始拨打').disabled,'scope checkbox did not unlock the batch');
  await click('检查文章');
  await until(()=>query('.article-start input[type=checkbox][required]')?.checked===false,'scope was not reset on re-check');
  assert.equal(btn('开始拨打').disabled,true);
  query('.article-start input[type=checkbox][required]').click();
  await click('开始拨打');
  assert.equal(calls.some(c=>c.op==='unattended_start'),false);
  await click('确认开始实拨');
  await until(()=>!query('dialog'),'checked batch did not start');
  assert.deepEqual(JSON.parse(JSON.stringify(calls.find(c=>c.op==='unattended_start').args)),
    {article_token:'checked-article',caller_name:'预约中心',notice_scope_checked:true,record_calls:false,consent_note:''});
});

test('contact imports, permission changes and scoped history work with a read-only historical call',async t=>{
  const {desk,emit,query,window}=await workbench(t);
  const contact={id:8,name:'陈女士',phone:'13800000008',permission:'allowed',evidence:'门店登记'};
  const call={id:12,contact_id:8,name:contact.name,phone:contact.phone,historical:true,outcome:'connected',
    purpose:'notice',recording:1,transcript:'已收到',started_at:'2025-02-20T09:00:00',ended_at:'2025-02-20T09:02:00'};
  desk.snapshot={...desk.snapshot,contacts:[contact],calls:[call,{...call,id:13,contact_id:9,name:'另一位客户'}],active:null};
  desk.request=async(op,args)=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='search_contacts')return [contact];
    if(op==='permission'){contact.permission=args.permission;return true;}
    if(op==='call_detail')return {call,notice:{name:'预约提醒',body:'请携带凭证',confirmed_quote:'已收到'}};
    throw Error('Unexpected request '+op);
  };
  let saved,played,imported;
  desk.saveTemplate=async kind=>{saved=kind;return true;};
  desk.importFile=async kind=>{imported=kind;return {added:1,duplicate:0,invalid:0};};
  desk.playRecording=async id=>{played=id;};
  const {click}=actions(window);
  emit({event:'phone_state'});
  query('#nav-contacts').click();
  await click('导入模板');await until(()=>saved==='contacts'&&query('.toast')?.textContent.includes('模板已保存')&&
    query('.app-shell').getAttribute('aria-busy')==='false','contact template was not saved');
  await click('导入客户');await until(()=>imported==='contacts'&&query('.toast')?.textContent.includes('新增 1 位客户'),
    'contact import did not finish');
  await click('详情');
  await until(()=>query('.contact-detail'),'contact detail did not open');
  assert.equal(query('.contact-filters')?.textContent.includes('联系许可'),false);
  assert.equal(query('.contact-table thead')?.textContent.includes('联系许可'),false);
  await click('停止联系');
  await until(()=>query('form.dialog'),'permission dialog did not open');
  query('form.dialog button[type=submit]').click();
  await until(()=>!query('form.dialog')&&contact.permission==='blocked','permission update did not succeed');
  await click('查看通话记录');
  await until(()=>query('.archive-row'),'contact archive did not load');
  assert.equal(window.document.querySelectorAll('.archive-row').length,1);
  query('.archive-row').click();
  await until(()=>query('.reader-title'),'historical detail did not load');
  assert.match(query('.reader').textContent,/请携带凭证/);
  assert.match(query('.reader').textContent,/已收到/);
  assert.deepEqual([...query('.reader').querySelectorAll('button')].map(b=>b.textContent),['播放录音']);
  await click('播放录音');await until(()=>played===12,'wrong historical recording');
});

test('standalone rehearsal submits the simulated customer question to the active article and shows its citation',async t=>{
  const {desk,emit,window,query}=await workbench(t);
  const call={id:19,name:'模拟客户',phone:'13800000019',article_id:3,article_title:'随身杯',article_version:1,
    connected_at:'2026-03-01T10:00:00',purpose:'product',recording_consent:1,article_authorized:true};
  desk.snapshot={active:call,article_demo_enabled:true,data_dir:'rehearsal-data',single_auto:{active:true},logs:[],
    voices:[{id:'qinghe',name:'清和'}],settings:{voice_provider:'local'},unattended:{enabled:false}};
  const turns=[],submitted=[];
  desk.request=async(op,args)=>{
    if(op==='snapshot')return desk.snapshot;
    if(op==='activity')return {logs:[]};
    if(op==='call_detail'){
      assert.equal(args.call_id,call.id);
      return {call,article:{turns:[...turns]}};
    }
    if(op==='article_demo_turn'){
      submitted.push(args);
      turns.push({turn_id:'one',event:'preview',question:args.text,text:'标准价 98 元。',citations:[{paragraph:2}]});
      return {plan:{text:'标准价 98 元。'}};
    }
    throw Error('Unexpected request '+op);
  };
  emit({event:'phone_state'});
  query('#nav-live').click();
  await until(()=>query('input[aria-label="客户发言"]'),'article rehearsal did not start');
  assert.match(query('.desk-heading').textContent,/离线演练/);
  const input=query('input[aria-label="客户发言"]');
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(input,'标准价是多少？');
  input.dispatchEvent(new window.Event('input',{bubbles:true}));
  await actions(window).click('发送');
  await until(()=>query('[aria-label="文章对话记录"]'),'article turn did not render');
  assert.deepEqual(JSON.parse(JSON.stringify(submitted)),[{call_id:19,text:'标准价是多少？'}]);
  assert.match(query('[aria-label="文章对话记录"]').textContent,/标准价 98 元。第 2 段/);
  query('#nav-settings').click();
  await until(()=>query('.settings-grid'),'demo settings did not open');
  assert.equal(query('.settings-grid .path').textContent,'rehearsal-data');
  assert.equal(query('.settings-grid input,.settings-grid select'),null);
});
