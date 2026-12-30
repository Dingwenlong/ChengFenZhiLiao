const assert=require('node:assert/strict');
const test=require('node:test');
const {JSDOM}=require('jsdom');
const esbuild=require('esbuild');

async function until(check,message){
  for(let i=0;i<180;i++){
    const result=check();
    if(result)return result;
    await new Promise(resolve=>setTimeout(resolve,10));
  }
  assert.fail(message);
}

let bundle;
async function desk(t,route='contacts',permission='allowed'){
  bundle??=esbuild.build({stdin:{contents:"import './renderer/main.jsx'",resolveDir:require('node:path').dirname(__dirname)},
    bundle:true,write:false,preserveSymlinks:true,loader:{'.css':'empty','.ico':'dataurl','.wgsl':'text'},
    banner:{js:'const fixtureImages=()=>({});'},define:{'process.env.NODE_ENV':'"production"','import.meta.glob':'fixtureImages'}});
  const {window}=new JSDOM('<div id="root"></div>',{url:'https://desk.invalid/#/'+route,runScripts:'outside-only'});
  t.after(()=>window.close());
  const customer={id:9,name:'虚构客户',phone:'13800000009',permission,evidence:'模拟门店预约'};
  const blocked={id:10,name:'已停联客户',phone:'13800000010',permission:'blocked',evidence:'停止联系'};
  const call={...customer,id:83,contact_id:9,article_id:2,article_title:'门店预约',purpose:'product',
    outcome:'connected',started_at:'2026-04-02T10:14',dialed_at:'2026-04-02T10:14',connected_at:'2026-04-02T10:15',
    ended_at:'2026-04-02T10:18'};
  const profile={contact_id:9,tags:['门店'],intent:'medium',note:'上午方便',history:[]};
  const source={call_id:83,article_title:'门店预约',started_at:call.started_at,quotes:['请明天再来电'],basis:'current',
    suggestions:[{field:'next_action',value:'确认到店日期',evidence:'请明天再来电'}]};
  const rows=[];
  const ops=[];
  let reviewed=false;
  const request=async(op,args={})=>{
    ops.push([op,JSON.parse(JSON.stringify(args))]);
    if(op==='snapshot')return {contacts:[customer,blocked],calls:[call],articles:[],active:null,settings:{},tasks:[],
      crm:{open:rows.filter(r=>r.status==='open').length,due:0,review:reviewed?0:1}};
    if(op==='search_contacts')return [{...customer,article_id:2,queue_id:1}, {...customer,article_id:2,queue_id:2},blocked];
    if(op==='crm_profiles')return [profile,{contact_id:10,tags:[],intent:'unknown'}];
    if(op==='crm_context')return {...profile,contact:customer,sources:[source],call:args.call_id?source:null};
    if(op==='crm_save_profile'){Object.assign(profile,args);return true;}
    if(op==='grant_contacts')return 1;
    if(op==='permission'){customer.permission=args.permission;return true;}
    if(op==='crm_create'){rows.push({...customer,...args,id:31,status:'open'});return {id:31};}
    if(op==='crm_close'){Object.assign(rows[0],args);return true;}
    if(op==='crm_followups'){
      const hits=rows.filter(r=>r.status===args.status);
      return {rows:hits,total:hits.length};
    }
    if(op==='crm_reviews'){
      const reviews=reviewed?[]:[{...call,call_id:83,stage:'product_pending',needs_review:true}];
      return {rows:reviews,total:reviews.length};
    }
    if(op==='crm_review_product'){reviewed=args.reviewed;return true;}
    if(op==='call_detail')return {call,article:{title:call.article_title,body:'门店营业时间',version:1,purpose:'product',turns:[]}};
    throw Error('Unexpected request '+op);
  };
  window.desk={request,onEvent:()=>()=>{},windowControls:{onState:()=>()=>{},getState:async()=>({focused:true,maximized:false})}};
  window.eval((await bundle).outputFiles[0].text);
  const query=selector=>window.document.querySelector(selector);
  const all=selector=>[...window.document.querySelectorAll(selector)];
  const button=(name,root='')=>all(root+' button').find(b=>b.textContent.trim()===name);
  async function click(name,root){
    const btn=await until(()=>{const b=button(name,root);return b&&!b.disabled&&b;},'按钮不可用 '+name);
    btn.click();
  }
  function edit(selector,value){
    const el=query(selector);
    assert.ok(el,selector);
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,value);
    el.dispatchEvent(new window.Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
  }
  await until(()=>query('.page-'+route),'未能进入 '+route);
  return {ops,query,all,button,click,edit};
}

test('客户按人合并排期，标签筛选、档案编辑与停联保护',async t=>{
  const {ops,all,query,button,click,edit}=await desk(t);
  await until(()=>all('.contact-row').length===2,'同一联系人应只显示一行');
  edit('.contact-filters input[type=search]','门店');
  await click('搜索');
  await until(()=>all('.contact-row').length===1,'未按标签筛选');
  await click('详情');
  await click('编辑档案');
  await until(()=>query('form.dialog textarea'),'没有档案表单');
  edit('form.dialog select','high');
  edit('form.dialog input','预约，门店');
  edit('form.dialog textarea','下午方便');
  await click('保存','form.dialog');
  await until(()=>query('.crm-profile')?.textContent.includes('下午方便'),'备注未刷新');
  assert.deepEqual(ops.find(([op])=>op==='crm_save_profile')[1],{contact_id:9,intent:'high',tags:['预约','门店'],note:'下午方便'});
  await click('停止联系','.contact-detail');
  await click('停止联系','form.dialog');
  await until(()=>button('安排跟进')?.disabled,'停联后仍允许创建跟进');
  assert.equal(button('核对许可'),undefined);
  assert.equal(ops.some(([op])=>op==='crm_create'),false);
});

test('通话详情带入客户原话，确认前不创建待办，预约回拨不触发拨号',async t=>{
  const {ops,query,button,click,edit}=await desk(t,'archive');
  (await until(()=>query('.archive-row'),'通话未显示')).click();
  await click('安排跟进');
  await until(()=>query('.crm-quote')?.textContent==='请明天再来电','客户原话未显示');
  assert.equal(query('.crm-create textarea').value,'');
  assert.equal(query('.crm-create input[type=datetime-local]').value,'');
  await click('采用建议');
  edit('.crm-field-pair select','callback');
  edit('.crm-create input[type=datetime-local]','2027-04-03T11:00');
  assert.equal(button('确认安排').disabled,true);
  assert.equal(ops.some(([op])=>op==='crm_create'),false);
  query('.crm-create input[type=checkbox]').click();
  await click('确认安排');
  await until(()=>query('.crm-item')?.textContent.includes('确认到店日期'),'未显示已创建的待办');
  assert.deepEqual(ops.find(([op])=>op==='crm_create')[1],
    {contact_id:9,call_id:83,basis:'current',kind:'callback',due_at:'2027-04-03T11:00',note:'确认到店日期',confirmed:true});
  await click('完成','.crm-item');
  await click('确认完成','form.dialog');
  await until(()=>query('.crm-list .empty'),'完成后仍列为待处理');
  edit('select[aria-label="待办状态"]','done');
  await until(()=>query('.crm-item')?.textContent.includes('已完成'),'已完成筛选无效');
  await click('查看来源通话');
  await until(()=>query('.reader-title')?.textContent.includes('虚构客户'),'不能回看来源通话');
  assert.equal(ops.some(([op])=>['unattended_start','task_start','sim_incoming'].includes(op)),false);
});

test('跟进页过滤已停联客户，取消待办和产品复盘分别提交',async t=>{
  const {ops,query,click,edit}=await desk(t,'followups');
  await click('新建跟进');
  await until(()=>query('.crm-form select'),'缺少客户选择');
  assert.equal(query('.crm-form select').textContent.includes('已停联客户'),false);
  edit('.crm-form select','9');
  await until(()=>query('.crm-evidence select'),'客户档案未载入');
  edit('.crm-create input[type=datetime-local]','2027-04-03T11:00');
  edit('.crm-create textarea','人工复查');
  query('.crm-create input[type=checkbox]').click();
  await click('确认安排');
  await click('取消','.crm-item');
  await click('确认取消','form.dialog');
  await until(()=>query('.crm-list .empty'),'取消待办未生效');
  assert.equal(ops.find(([op])=>op==='crm_close')[1].status,'cancelled');
  query('.crm-tabs button:last-child').click();
  await click('未成交','.crm-review');
  await click('确认未成交','form.dialog');
  await until(()=>query('.crm-list .empty'),'复盘结果未刷新');
  assert.deepEqual(ops.find(([op])=>op==='crm_review_product')[1],{call_id:83,reviewed:true});
});

test('批量核实仅包含本页待确认客户，要求明确范围并保留依据',async t=>{
  const {ops,query,click,edit}=await desk(t,'contacts','pending');
  await click('核实本页许可 · 1');
  await until(()=>query('form.dialog select'),'未显示用途');
  assert.equal(query('form.dialog select').value,'');
  edit('form.dialog select','notice');
  edit('form.dialog textarea','本机演练授权记录');
  query('form.dialog input[type=checkbox]').click();
  await click('确认登记','form.dialog');
  await until(()=>ops.some(([op])=>op==='grant_contacts'),'未提交核对');
  assert.deepEqual(ops.find(([op])=>op==='grant_contacts')[1],{
    contact_ids:[9],scope:'notice',evidence:'本机演练授权记录',verified:true
  });
  assert.ok(!ops.some(([op])=>op==='unattended_start'||op==='task_start'));
});
