const test=require('node:test');
const assert=require('node:assert/strict');
const esbuild=require('esbuild');
const {JSDOM}=require('jsdom');

test('operator must choose a result and verify the phone before a dispatch can be resolved',async t=>{
  const built=await esbuild.build({stdin:{resolveDir:require('node:path').dirname(__dirname),contents:`
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import {flushSync} from 'react-dom';
    import {FormDialog} from './renderer/shared';
    import {dispatchDialog} from './renderer/dispatch-review';
    const root=createRoot(document.querySelector('#root'));
    window.show=(row,edit)=>dispatchDialog(spec=>flushSync(()=>root.render(
      React.createElement(FormDialog,{spec,close:()=>{},key:row.call_id}))),row,edit);
  `},write:false,bundle:true,define:{'process.env.NODE_ENV':'"production"'}});
  const dom=new JSDOM('<div id="root"></div>',{runScripts:'outside-only'});
  const w=dom.window,calls=[];
  t.after(()=>w.close());
  w.desk={request:(op,args)=>calls.push([op,args])};
  w.eval(built.outputFiles[0].text);
  const find=s=>w.document.querySelector(s);
  const row={call_id:7,phone:'13800000001',started_at:'2026-12-15T22:33:04'};
  w.show(row,false);
  assert.ok(!w.document.body.textContent.includes(row.phone));
  assert.ok(find('option[value=not_dispatched]'));
  assert.equal(find('form').checkValidity(),false);
  find('select').value='not_dispatched';
  find('select').dispatchEvent(new w.Event('change',{bubbles:true}));
  find('button[type=submit]').click();
  assert.equal(calls.length,0);
  find('input[type=checkbox]').click();
  find('button[type=submit]').click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[['resolve_dispatch',
    {call_id:7,outcome:'not_dispatched',phone_checked:true,correct_end:false}]]);
  w.show({...row,call_id:8,dialed:true,connected:true},false);
  assert.equal(find('option[value=not_dispatched]'),null);
  assert.equal(find('option[value=no_answer]'),null);
  assert.ok(find('option[value=remote_hangup]'));
  w.show({...row,call_id:9},true);
  assert.equal(find('option[value=not_dispatched]'),null);
  assert.equal(find('option[value=unknown_end]'),null);
});
