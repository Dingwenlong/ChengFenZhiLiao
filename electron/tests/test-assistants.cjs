const test = require('node:test');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const esbuild = require('esbuild');

let bundle;
async function until(fn, label) {
  for (let n = 0; n < 120; n++) {
    if (fn()) return;
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.fail(label);
}

async function mount(t, stale=false) {
  bundle ??= esbuild.build({
    stdin:{resolveDir:require('node:path').dirname(__dirname),contents:
      "import React from 'react';import {createRoot} from 'react-dom/client';"+
      "import Assistants from './renderer/assistants.jsx';"+
      "const root=createRoot(document.getElementById('root'));"+
      "window.render=props=>root.render(React.createElement(Assistants,props));window.reset=()=>root.unmount();"},
    bundle:true,write:false,preserveSymlinks:true,loader:{'.css':'empty','.wgsl':'text'},
    banner:{js:'const fixtures=()=>({});'},
    define:{'process.env.NODE_ENV':'"production"','import.meta.glob':'fixtures'}
  });
  const dom = new JSDOM('<div id="root"></div>', {url:'https://desk.invalid',runScripts:'outside-only'});
  const w = dom.window;
  t.after(()=>{w.reset?.();w.close()});
  const articles = [
    {id:1,title:'随行杯',purpose:'product',version:2,enabled:true,fields:[]},
    {id:2,title:'清洗指引',purpose:'product',version:1,enabled:true,fields:[]},
    {id:3,title:'预约时间',purpose:'notice',version:1,enabled:true,fields:['时间']},
    {id:4,title:'已停用资料',purpose:'product',version:1,enabled:false,fields:[]},
  ];
  const initial = {id:1,template:'product',purpose:'product',name:'产品顾问',goal:'了解客户需求',strategy:'guided',
    style:'warm',handoff:['改价'],revision:1,article_ids:[1],stale,
    articles:[{id:1,version:stale?1:2,title:'随行杯'}]};
  const state = {articles,assistants:[initial],voices:[{id:'linlan',name:'林岚',local:false}]};
  const calls = [];
  const routes = [];
  function render(){w.render({s:state,go:route=>routes.push(route),notify:()=>{},refresh:async()=>render()})}
  w.desk = {request:async(op,raw)=>{
    const args = JSON.parse(JSON.stringify(raw));
    calls.push([op,args]);
    if (op==='assistant_save') {
      const saved = {...initial,...args,id:args.assistant_id||2,revision:args.assistant_id?2:1,stale:false,
        article_ids:args.articles.map(a=>a.id),purpose:args.template==='product'?'product':'notice',
        articles:args.articles.map(a=>({...a,title:articles.find(doc=>doc.id===a.id).title}))};
      state.assistants = [...state.assistants.filter(a=>a.id!==saved.id),saved];
      return saved;
    }
    if (op==='assistant_preview') return {turn_id:String(calls.length),question:args.question,kind:'answer',
      text:args.question?'用清水清洗。':'您好，想向您介绍随行杯。',
      citations:args.question?[{paragraph:5,text:'用清水清洗。',version:1,title:'清洗指引'}]:[]};
    throw Error('预演禁止调用 '+op);
  }};
  w.eval((await bundle).outputFiles[0].text);
  render();
  const query = selector=>w.document.querySelector(selector);
  const all = selector=>[...w.document.querySelectorAll(selector)];
  const button = text=>all('button').find(node=>node.textContent===text);
  async function click(label){
    await until(()=>button(label)&&!button(label).disabled, '缺少可用操作 '+label);
    button(label).click();
  }
  function edit(control,value){
    const select = control.tagName==='SELECT';
    const proto = select?w.HTMLSelectElement.prototype:w.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,'value').set.call(control,value);
    control.dispatchEvent(new w.Event(select?'change':'input',{bubbles:true}));
  }
  await until(()=>query('.assistant-fields'),'助手表单未打开');
  return {w,query,all,button,click,edit,calls,routes};
}

test('assistant editing pins only enabled articles of the same purpose and sends the expected revision', async t=>{
  const {query,all,button,click,edit,calls} = await mount(t);
  assert.equal(button('保存助手').disabled,true);
  edit(all('.assistant-fields input')[2], '报价调整、投诉，改约');
  await click('知识库');
  await until(()=>all('.assistant-source').length===2, '应只列出同用途且启用的文章');
  const boxes=all('.assistant-source input');
  assert.equal(boxes[0].checked,true);
  boxes[1].click();
  await until(()=>query('.assistant-knowledge small:last-child')&&query('.assistant-knowledge').textContent.includes('已关联 2'), '文章选择未更新');
  await click('保存助手');
  await until(()=>calls.length===1&&query('.assistant-fields'),'保存后未更新');
  assert.equal(calls[0][0],'assistant_save');
  assert.equal(calls[0][1].expected_revision,1);
  assert.deepEqual(calls[0][1].articles,[{id:1,version:2},{id:2,version:1}]);
  assert.deepEqual(calls[0][1].handoff,['报价调整','投诉','改约']);
});

test('assistant model and voice preferences are optional, persisted and clearable',async t=>{
  const {query,edit,click,calls}=await mount(t);
  const model=()=>query('[aria-label="首选模型"]');
  const voice=()=>query('[aria-label="首选音色"]');
  assert.equal(model().value,'');
  assert.equal(voice().value,'');
  assert.match(query('.assistant-fields').textContent,/仅方舟正式通话使用，Gemini 和演练不使用/);
  edit(model(),'gemini_live');
  await until(()=>model().value==='gemini_live','模型未更新');
  edit(voice(),'linlan');
  await click('保存助手');
  await until(()=>calls.length===1&&query('.assistant-editor header').textContent.includes('v2'),'偏好未保存');
  assert.equal(calls[0][1].dialogue_provider,'gemini_live');
  assert.equal(calls[0][1].voice_id,'linlan');
  edit(model(),'');
  await until(()=>model().value==='','模型未恢复');
  edit(voice(),'');
  await click('保存助手');
  await until(()=>calls.length===2,'偏好未清空');
  assert.equal(calls[1][1].dialogue_provider,'');
  assert.equal(calls[1][1].voice_id,'');
});

test('stale assistant requires deliberate re-confirmation of the new version', async t=>{
  const {query,all,button,click,calls}=await mount(t,true);
  await click('知识库');
  await until(()=>query('.assistant-stale'),'没有过期提示');
  assert.equal(button('保存助手').disabled,true);
  assert.equal(all('.assistant-source').length,1);
  await click('确认使用 v2');
  await click('保存助手');
  await until(()=>calls.length===1,'重新确认后未保存');
  assert.deepEqual(calls[0][1].articles,[{id:1,version:2}]);
});

test('new assistant selects a business template and leaves the knowledge scope open',async t=>{
  const {query,all,click,edit,calls}=await mount(t);
  await click('新建助手');
  await until(()=>query('.assistant-fields input').value==='','新建助手未清空名称');
  edit(query('.assistant-fields select'),'appointment');
  await until(()=>all('.assistant-fields input')[1].value.includes('预约时间'),'目标未同步');
  edit(query('.assistant-fields input'),'预约提醒');
  await click('保存助手');
  await until(()=>calls.length===1,'新建助手未保存');
  assert.equal(calls[0][1].template,'appointment');
  assert.equal(calls[0][1].assistant_id,undefined);
  assert.deepEqual(calls[0][1].articles,[]);
});

test('offline preview uses versioned local requests and renders source title, version and paragraph',async t=>{
  const {query,click,edit,calls}=await mount(t);
  await click('本地预演');
  await click('预演开场');
  await until(()=>query('[aria-label=模拟客户发言]'),'预演开场失败');
  edit(query('[aria-label=模拟客户发言]'),'怎么清洗？');
  await click('发送');
  await until(()=>query('.assistant-thread summary'),'未显示引用');
  assert.match(query('.assistant-thread summary').textContent,/清洗指引.*v1.*第 5 段/);
  assert.deepEqual(calls.map(row=>row[0]),['assistant_preview','assistant_preview']);
  assert.deepEqual(calls[1][1],{assistant_id:1,expected_revision:1,article_id:1,article_version:2,
    question:'怎么清洗？',params:{},history:[]});
  await click('重新预演');
  await until(()=>query('.assistant-params'),'未重置预演');
});
