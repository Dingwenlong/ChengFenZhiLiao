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
  bundle??=esbuild.build({stdin:{contents:"import './renderer/main.jsx'",resolveDir:__dirname},bundle:true,
    preserveSymlinks:true,write:false,loader:{'.css':'empty','.ico':'dataurl'},banner:{js:'const fixtureImages=()=>({});'},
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
  assert.equal(btn('开始拨打').disabled,false);
  await click('开始拨打');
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
  await until(()=>query('input[aria-label="模拟客户输入"]'),'article rehearsal did not start');
  const input=query('input[aria-label="模拟客户输入"]');
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(input,'标准价是多少？');
  input.dispatchEvent(new window.Event('input',{bubbles:true}));
  await actions(window).click('提交客户发言');
  await until(()=>query('[aria-label="文章对话记录"]'),'article turn did not render');
  assert.deepEqual(JSON.parse(JSON.stringify(submitted)),[{call_id:19,text:'标准价是多少？'}]);
  assert.match(query('[aria-label="文章对话记录"]').textContent,/标准价 98 元。第 2 段/);
  query('#nav-settings').click();
  await until(()=>query('.settings-grid'),'demo settings did not open');
  assert.equal(query('.settings-grid .path').textContent,'rehearsal-data');
  assert.equal(query('.settings-grid input,.settings-grid select'),null);
});
