const assert=require('node:assert/strict');
const test=require('node:test');
const {JSDOM}=require('jsdom');
const esbuild=require('esbuild');

const article={id:1,version:3,title:'到店预约',purpose:'notice',enabled:true,fields:['姓名','时间']};
const product={id:2,version:1,title:'随行杯',purpose:'product',enabled:true,fields:[]};
const contacts=['甲','乙','丙','丁','戊'].map((name,i)=>({id:i+1,name,phone:'1380000000'+(i+1),permission:'allowed'}));
const member=(contact_id,extra={})=>({...contacts[contact_id-1],contact_id,status:'pending',params:{},...extra});
const date='2026-12-16';
const task=(values={})=>({id:7,revision:3,state:'draft',name:'预约提醒',article_id:1,article_title:article.title,
  article_version:3,goal:'确认预约',purpose:'notice',caller_name:'测试门店',scheduled_day:date,assistant_id:null,
  record_calls:false,consent_note:'',dialogue_provider:'ark',recipients:[member(1,{params:{姓名:'甲',时间:'上午十点'}})],...values});
const clone=x=>JSON.parse(JSON.stringify(x));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,what){
  for(let i=0;i<200;i++){if(check())return;await sleep(10);}
  assert.fail('未出现 '+what);
}

let bundle;
async function mount(t,{rows=[],extra={},initialId}={}){
  bundle??=esbuild.build({
    stdin:{resolveDir:require('node:path').dirname(__dirname),contents:`
      import React from 'react';
      import {createRoot} from 'react-dom/client';
      import Tasks from './renderer/tasks';
      const root=createRoot(document.querySelector('#root'));
      window.render=()=>root.render(React.createElement(Tasks,window.data));
      window.unmount=()=>root.unmount();
    `},bundle:true,write:false,loader:{'.css':'empty'},define:{'process.env.NODE_ENV':'"production"'}
  });
  const dom=new JSDOM('<div id="root"></div>',{runScripts:'outside-only',url:'https://tasks.invalid/'});
  const {window:w}=dom;
  const $=selector=>w.document.querySelector(selector);
  const all=selector=>Array.from(w.document.querySelectorAll(selector));
  const input=label=>$('[aria-label="'+label+'"]');
  const button=(label,selector='button')=>all(selector).find(b=>b.textContent===label);
  const click=async(label,selector)=>{
    await until(()=>button(label,selector)&&!button(label,selector).matches(':disabled'),label);
    button(label,selector).click();
  };
  const edit=(field,value)=>{
    const node=typeof field==='string'?input(field):field;
    assert.ok(node,'字段不存在 '+field);
    const drop=node.tagName==='SELECT';
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node),'value').set.call(node,value);
    node.dispatchEvent(new w.Event(drop?'change':'input',{bubbles:true}));
  };
  const calls=[],routes=[],followups=[],details=[],messages=[],custom={};
  const list=clone(rows);
  const s={date,tasks:list,contacts,settings:{caller_name:'测试门店',dialogue_provider:'ark'},articles:[article,product],
    assistants:[{id:5,name:'预约助手',revision:1,purpose:'notice',article_ids:[1],goal:'核实到店时间'},
      {id:6,name:'产品助手',revision:2,purpose:'product',article_ids:[],goal:'了解需求'}],...extra};
  const report={};
  const data={s,initialId,go:page=>routes.push(page),registerLeaveGuard:fn=>{report.guard=fn;},
    notify:text=>messages.push(text),refresh:async()=>{w.render();return s;},
    openFollowup:value=>followups.push(clone(value)),openCall:id=>details.push(id)};
  w.data=data;
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  w.HTMLDialogElement.prototype.close=function(){this.open=false;};
  const operations=op=>calls.filter(c=>c.op===op).map(c=>c.args);
  w.desk={
    importTaskRows:async id=>{calls.push({op:'import',args:id});return custom.import(id);},
    request:async(op,input={})=>{
      const args=clone(input);
      calls.push({op,args});
      if(custom[op])return custom[op](args);
      const row=list.find(a=>a.id===args.task_id);
      switch(op){
        case 'task_get':return clone(row);
        case 'task_save':{
          const a=s.articles.find(a=>a.id===args.article_id);
          const profile=s.assistants.find(a=>a.id===args.assistant_id);
          const saved=task({...args,id:row?.id||list.length+20,revision:(row?.revision||0)+1,
            assistant_revision:profile?.revision,article_title:a.title,purpose:a.purpose,
            recipients:args.recipients.map(r=>member(r.contact_id,r))});
          if(row)list[list.indexOf(row)]=saved;else list.unshift(saved);
          return clone(saved);
        }
        case 'task_preview':return {kind:'answer',text:'已预约上午十点',citations:[{paragraph:2,text:'上午十点',title:'接待须知',version:4}]};
        case 'task_check':return {token:'checked-'+operations('task_check').length,issues:[],
          count:row.recipients.filter(r=>r.status==='pending').length};
        case 'task_start':case 'task_demo_start':return {count:1};
        case 'task_pause':case 'task_cancel':
          row.state=op==='task_pause'?'paused':'cancelled';row.revision++;return true;
        default:throw Error('未预期的操作 '+op);
      }
    }
  };
  w.eval((await bundle).outputFiles[0].text);
  t.after(()=>{w.unmount();w.close();});
  w.render();
  await until(()=>$('.tasks-top'),'任务中心');
  return {w,$,all,input,button,click,edit,s,operations,custom,routes,followups,details,report,messages};
}

test('assistant preference prefills the next task and permits an explicit model override',async t=>{
  const {edit,click,input,operations}=await mount(t,{rows:[task()],extra:{
    assistants:[{id:5,name:'预约助手',revision:1,purpose:'notice',article_ids:[1],goal:'核实到店时间',dialogue_provider:'gemini_live'}]}});
  await until(()=>input('业务助手'),'选择助手');
  edit('业务助手','5');
  await until(()=>input('对话模型').value==='gemini_live','首选模型');
  edit('对话模型','ark');
  await click('保存草稿');
  await until(()=>operations('task_save').length===1,'保存');
  assert.equal(operations('task_save')[0].dialogue_provider,'ark');
  assert.equal(operations('task_save')[0].assistant_id,5);
});

test('task roster uses tags and intent without adding excluded people or changing selection',async t=>{
  const {click,custom,edit,all,$}=await mount(t,{rows:[task()],extra:{crm:{open:0}}});
  custom.crm_profiles=()=>[
    {contact_id:1,tags:['老客户'],intent:'low'},
    {contact_id:2,tags:['周末到店'],intent:'high'},
    {contact_id:3,tags:['周末到店'],intent:'medium'},
  ];
  await click('客户名单');
  edit('按客户意向选择','high');
  await until(()=>all('.task-person').length===1,'按意向选择客户');
  assert.match($('.task-person').textContent,/乙.*周末到店/);
  edit('按客户意向选择','');
  edit('搜索姓名、号码或标签','周末');
  await until(()=>all('.task-person').length===2,'按客户标签过滤');
  assert.equal($('.task-roster-head strong').textContent,'已选 1 / 300 人');
});

test('new draft selects a version and assistant, imports without overwriting edits, then previews locally',async t=>{
  const ui=await mount(t,{initialId:'new'});
  const {w,$,input,edit,click,operations,report,custom}=ui;
  assert.equal(operations('task_get').length,0);
  edit('任务名称','演练一');
  edit('文章及版本','1');
  assert.match(input('业务助手').textContent,/预约助手/);
  assert.doesNotMatch(input('业务助手').textContent,/产品助手/);
  edit('业务助手','5');
  await until(()=>input('业务目标')?.value==='核实到店时间','助手目标');
  await until(()=>report.guard,'离开保护');
  let departed=false;
  report.guard(()=>{departed=true;});
  await until(()=>$('dialog[open]'),'未保存提示');
  await click('返回','dialog button');
  assert.equal(departed,false);
  await click('选择客户');
  await until(()=>$('.task-person'),'客户名单');
  assert.match($('.task-roster').textContent,/姓名、手机号、时间.*写入客户库/);
  $('.task-person input[type=checkbox]').click();
  await until(()=>$('.task-fields'),'逐客字段');
  edit('甲 · 138 **** 0001 · 时间','上午十点');
  custom.import=()=>({added:1,duplicate:1,blocked:0,invalid:1,missing:['地点'],
    recipients:[member(1,{params:{时间:'晚八点'}}),member(2,{params:{姓名:'乙',时间:'下周五'}})]});
  await click('批量导入');
  await until(()=>$('.task-import'),'导入报告');
  assert.match($('.task-import').textContent,/无效 1 条.*地点/);
  assert.deepEqual(operations('import'),[1]);
  assert.equal(input('甲 · 138 **** 0001 · 时间').value,'上午十点');
  assert.equal(input('乙 · 138 **** 0002 · 时间').value,'下周五');
  await click('保存草稿');
  await until(()=>operations('task_save').length===1&&!report.guard,'保存与解除离开保护');
  const args=operations('task_save')[0];
  assert.deepEqual(args,{name:'演练一',article_id:1,article_version:3,assistant_id:5,goal:'核实到店时间',
    caller_name:'测试门店',scheduled_day:date,dialogue_provider:'ark',record_calls:false,consent_note:'',ring_timeout:45,interval_seconds:3,
    recipients:[{contact_id:1,params:{姓名:'甲',时间:'上午十点'}},{contact_id:2,params:{姓名:'乙',时间:'下周五'}}]});
  await click('预演与检查');
  await click('预演开场');
  await until(()=>$('.task-preview'),'本地开场');
  assert.deepEqual(operations('task_preview')[0],{task_id:20,contact_id:1,question:''});
  assert.match($('.task-preview').textContent,/接待须知.*v4.*第 2 段/);
  edit('预演客户','2');edit('客户问题','什么时候到店？');
  await click('试问');
  await until(()=>operations('task_preview').length===2,'试问');
  assert.deepEqual(operations('task_preview')[1],{task_id:20,contact_id:2,question:'什么时候到店？'});
  assert.equal(operations('task_start').length,0);
  await click('任务设置');edit('任务名称','再次编辑');await click('保存草稿');
  await until(()=>operations('task_save').length===2,'更新草稿');
  assert.equal(operations('task_save')[1].revision,1);
  assert.equal(operations('task_save')[1].task_id,20);
  assert.equal(w.document.querySelector('[role=alert]'),null);
});

test('real launch requires a fresh check, scope checkbox and an independent second confirmation',async t=>{
  const {click,button,$,operations,routes}=await mount(t,{rows:[task()]});
  await click('预演与检查');await click('检查任务');
  await until(()=>button('开始手机实拨'),'实拨开关');
  assert.ok(button('开始手机实拨').disabled);
  assert.equal(button('演练下一位'),undefined);
  $('.task-launch input').click();
  await click('开始手机实拨');
  await until(()=>$('dialog[open]'),'实拨确认');
  assert.match($('dialog').textContent,/真实电话.*1 位客户.*到店预约.*v3/);
  assert.match($('dialog').textContent,/等待接听 45 秒，确认挂机后至少间隔 3 秒/);
  await click('返回','dialog button');
  assert.equal(operations('task_start').length,0);
  await click('重新检查');
  await until(()=>operations('task_check').length===2&&button('开始手机实拨')?.disabled,'重新核对');
  assert.equal($('.task-launch input').checked,false);
  $('.task-launch input').click();
  await click('开始手机实拨');await click('确认开始实拨');
  await until(()=>routes.includes('live'),'回到现场');
  assert.deepEqual(operations('task_start'),[{task_id:7,revision:3,token:'checked-2',scope_checked:true}]);
  assert.deepEqual(operations('task_demo_start'),[]);
});

test('independent rehearsal requires scope and starts one local simulation without real dial controls',async t=>{
  const {click,button,$,operations,routes}=await mount(t,{rows:[task({recipients:[member(1),member(2)]})],extra:{article_demo_enabled:true}});
  await until(()=>$('.task-form'),'演练设置');
  assert.equal($('.task-form input[type=checkbox]'),null);
  assert.equal($('[aria-label="等待接听时长"],[aria-label="确认挂机后最短间隔"]'),null);
  await click('预演与检查');await click('预演开场');await click('检查任务');
  await until(()=>$('.task-inspection'),'模拟检查');
  assert.match($('.task-review').textContent,/独立模拟工作台/);
  assert.equal(button('开始手机实拨'),undefined);
  assert.equal($('.task-launch'),null);
  assert.equal(button('演练下一位').disabled,true);
  assert.equal($('.task-demo-step input').checked,false);
  $('.task-demo-step input').click();
  await click('演练下一位');
  await until(()=>routes.includes('live'),'模拟演练进入现场');
  assert.equal($('dialog'),null);
  assert.deepEqual(operations('task_demo_start'),[{task_id:7,revision:3,token:'checked-1',scope_checked:true}]);
  assert.deepEqual(operations('task_start'),[]);
});

test('resuming an isolated simulation requires a fresh check and only offers the remaining customer',async t=>{
  const paused=task({state:'paused',revision:8,recipients:[member(1,{status:'done'}),member(2)]});
  const {click,button,$,input,operations,routes}=await mount(t,{rows:[paused],extra:{article_demo_enabled:true}});
  await click('恢复前检查');
  await until(()=>input('预演客户'),'演练客户');
  assert.equal(input('预演客户').value,'2');
  assert.equal(button('演练下一位'),undefined);
  await click('检查任务');
  await until(()=>$('.task-demo-step input'),'勾选模拟名单');
  assert.equal($('.task-demo-step input').checked,false);
  $('.task-demo-step input').click();
  await click('演练下一位');
  await until(()=>routes.includes('live'),'下一位模拟客户');
  assert.deepEqual(operations('task_demo_start'),[{task_id:7,revision:8,token:'checked-1',scope_checked:true}]);
  assert.deepEqual(operations('task_start'),[]);
});

test('pause or cancel explicitly, recheck pending recipients only, and route to call and follow-up',async t=>{
  const first=member(1,{status:'done',outcome:'connected',connected:1,call_id:11,needs_review:1});
  const running=task({state:'running',recipients:[first,member(2)],total:2,done:1,pending:1,connected:1});
  const {click,$,input,all,operations,details,followups}=await mount(t,{rows:[running]});
  await click('详情');await click('跟进');
  assert.deepEqual(details,[11]);assert.deepEqual(followups,[{contact_id:1,call_id:11}]);
  await click('暂停任务');await click('确认暂停');
  await click('恢复前检查');await click('检查任务');
  await until(()=>$('.task-launch'),'恢复前重检');
  assert.deepEqual(operations('task_pause'),[{task_id:7,revision:3}]);
  assert.deepEqual(operations('task_check'),[{task_id:7,revision:4}]);
  assert.equal(input('预演客户').value,'2');
  assert.equal(all('[aria-label="预演客户"] option').length,1);
  assert.equal($('.task-launch input').checked,false);
  await click('取消任务');await click('确认取消任务');
  await until(()=>$('.task-detail-head')?.textContent.includes('已取消'),'取消任务');
  assert.deepEqual(operations('task_cancel'),[{task_id:7,revision:4}]);
  assert.deepEqual(operations('task_start'),[]);
});

test('same-day retry copies only eligible unconnected members into a new next-day draft',async t=>{
  const done=task({state:'completed',ring_timeout:60,interval_seconds:10,recipients:[
    member(1,{status:'done',outcome:'no_answer',connected:0,params:{姓名:'甲',时间:'周四'}}),
    member(2,{status:'done',outcome:'interrupted'}),member(3,{status:'done',outcome:'busy',permission:'blocked'}),
    member(4,{status:'done',outcome:'failed',connected:1}),member(5,{status:'blocked'})]});
  const {click,operations,input}=await mount(t,{rows:[done]});
  await click('重试未接通');await click('创建草稿','dialog button');
  await until(()=>input('计划日期')?.value==='2026-12-17','重试草稿');
  const [args]=operations('task_save');
  assert.deepEqual(args.recipients,[{contact_id:1,params:{姓名:'甲',时间:'周四'}}]);
  assert.equal('task_id' in args,false);
  assert.equal(args.ring_timeout,60);
  assert.equal(args.interval_seconds,10);
  assert.equal('revision' in args,false);
  assert.deepEqual(operations('task_start'),[]);
  assert.deepEqual(operations('task_check'),[]);
});

test('task timing offers supported seconds, persists integers and appears in the summary and real-call confirmation',async t=>{
  const {input,click,edit,$,operations}=await mount(t,{rows:[task()]});
  const ring='等待接听时长',interval='确认挂机后最短间隔';
  await until(()=>input(ring),'拨号设置');
  assert.deepEqual(Array.from(input(ring).options,o=>Number(o.value)),[30,45,60]);
  assert.deepEqual(Array.from(input(interval).options,o=>Number(o.value)),[1,3,5,10,30,60]);
  assert.equal(input(ring).value,'45');
  assert.equal(input(interval).value,'3');
  edit(ring,'30');edit(interval,'60');
  await click('保存草稿');
  await until(()=>operations('task_save').length===1,'保存拨号设置');
  assert.equal(operations('task_save')[0].ring_timeout,30);
  assert.equal(operations('task_save')[0].interval_seconds,60);
  await click('复制任务');await click('创建草稿','dialog button');
  await until(()=>operations('task_save').length===2,'复制拨号设置');
  assert.equal(operations('task_save')[1].ring_timeout,30);
  assert.equal(operations('task_save')[1].interval_seconds,60);
  await click('预演与检查');await click('检查任务');
  await until(()=>$('.task-launch input'),'核对联系范围');
  $('.task-launch input').click();
  await click('开始手机实拨');
  await until(()=>$('dialog[open]'),'拨号设置确认');
  const expected=/等待接听 30 秒，确认挂机后至少间隔 60 秒/;
  assert.match($('dialog').textContent,expected);
  await click('返回','dialog button');
  assert.equal(operations('task_start').length,0);
  const paused=await mount(t,{rows:[task({state:'paused',ring_timeout:30,interval_seconds:60})]});
  await paused.click('任务信息');await until(()=>paused.$('.task-summary'),'任务摘要');
  assert.match(paused.$('.task-summary').textContent,expected);
});

test('task filters, stale versions and execution errors never grant permission to dial',async t=>{
  const stale=task({id:15,name:'过期文章',article_version:1,assistant_id:5,assistant_revision:0});
  const standard=task({id:7,name:'普通任务'});
  const {click,all,edit,input,custom,operations,$}=await mount(t,{rows:[stale,standard]});
  await until(()=>input('文章及版本'),'任务表单');
  assert.equal(input('文章及版本').value,'');
  assert.equal(input('业务助手').value,'stale');
  await click('预演与检查');await click('检查任务');
  await until(()=>$('.task-inspection'),'旧版本阻断');
  assert.equal($('.task-launch'),null);
  edit('任务状态','completed');
  assert.equal(all('.task-entries button').length,0);
  edit('任务状态','draft');
  edit('搜索任务、文章或助手','普通');
  await until(()=>all('.task-entries button').length===1,'按名称搜索');
  $('.task-entries button').click();
  await until(()=>input('任务名称')?.value==='普通任务','任务切换');
  custom.task_check=()=>({token:null,count:1,issues:[{severity:'error',location:'甲',message:'缺少时间',fix:'填写后重新检查'}]});
  await click('预演与检查');await click('检查任务');
  await until(()=>$('.task-inspection')?.textContent.includes('填写后重新检查'),'检查反馈');
  assert.equal($('.task-launch'),null);
  delete custom.task_check;
  custom.task_start=()=>{throw Error('设置发生变化');};
  await click('重新检查');
  await until(()=>$('.task-launch input'),'重新授权');
  $('.task-launch input').click();
  await click('开始手机实拨');await click('确认开始实拨');
  await until(()=>$('.task-alert')?.textContent.includes('设置发生变化'),'启动被拒');
  assert.equal($('.task-launch'),null);
  assert.equal(operations('task_start').length,1);
});

test('paused calls need manual completion, and a later resume rechecks only previously uncalled recipients',async t=>{
  const paused=task({state:'paused',active:1,scheduled_day:'2026-12-15',recipients:[
    member(1,{status:'active',call_id:6}),member(2)]});
  const {button,click,operations,w,s,$,routes}=await mount(t,{rows:[paused]});
  await until(()=>button('恢复前检查'),'暂停操作');
  assert.ok(button('恢复前检查').disabled);
  assert.ok(button('取消任务').disabled);
  await click('预演与检查');
  await until(()=>button('检查任务'),'重检入口');
  assert.ok(button('检查任务').disabled);
  s.tasks[0].active=0;
  s.tasks[0].recipients[0].status='done';
  w.render();
  await until(()=>button('检查任务')&&!button('检查任务').matches(':disabled'),'通话结束');
  await click('检查任务');
  await until(()=>$('.task-launch input'),'出现授权框');
  $('.task-launch input').click();
  await click('恢复手机实拨');
  await until(()=>$('dialog[open]'),'恢复确认');
  assert.match($('dialog').textContent,/1 位客户/);
  await click('确认恢复实拨');
  await until(()=>routes.includes('live'),'恢复后回到现场');
  assert.deepEqual(operations('task_start'),[{task_id:7,revision:3,token:'checked-1',scope_checked:true}]);
});

test('draft edits invalidate approval, and future or model-mismatched tasks cannot be launched',async t=>{
  const {click,button,$,operations,edit}=await mount(t,{rows:[task()]});
  await click('预演与检查');await click('检查任务');
  await until(()=>$('.task-launch input'),'出现授权框');
  $('.task-launch input').click();
  await click('任务设置');await until(()=>$('[aria-label="计划日期"]'),'返回任务设置');
  edit('计划日期','2026-12-17');
  await click('预演与检查');
  await until(()=>button('检查任务'),'编辑后原授权失效');
  assert.equal($('.task-launch'),null);
  await click('检查任务');
  await until(()=>$('.task-alert')?.textContent.includes('计划日期'),'日期拦截');
  await click('任务设置');await until(()=>$('[aria-label="计划日期"]'),'再次编辑');
  edit('计划日期',date);edit('对话模型','gemini_live');
  await click('预演与检查');
  await click('检查任务');
  await until(()=>$('.task-alert')?.textContent.includes('设备设置'),'模型拦截');
  assert.equal($('.task-launch'),null);
  assert.deepEqual(operations('task_start'),[]);
});
