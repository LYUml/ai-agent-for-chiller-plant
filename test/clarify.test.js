import test from 'node:test';
import assert from 'node:assert/strict';
import {createClarifier} from '../src/clarify.js';
test('漏提及须由原发送人引用确认，只恢复一次',async()=>{
  let guesses=0, prompts=0;
  const clarify=createClarifier(async()=>{guesses++;return '启动 2 号机';},async()=>{prompts++;return {id:{_serialized:'p'}};});
  const m={author:'a',body:'帮我开二号机'};
  await clarify({...m,mentionedIds:['b']});
  await clarify({...m,body:'午饭吃什么'});
  assert.equal(guesses,0);
  await Promise.all([clarify(m),clarify(m)]);
  assert.equal(prompts,1);
  const yes={...m,body:'需要',hasQuotedMsg:true,getQuotedMessage:async()=>({id:{_serialized:'p'}})};
  assert.equal(await clarify({...yes,author:'b'}),null);
  assert.equal(await clarify(yes),'启动 2 号机');
  assert.equal(await clarify(yes),null);
});

test('重启后可恢复澄清，旧进程和新进程不能同时消费',async()=>{
  const {createPlant}=await import('../src/plant.js');
  const store=createPlant().clarifications;
  const open=()=>createClarifier(async()=> '查询 2 号机',async()=>({id:{_serialized:'q'}}),store);
  const old=open();
  await old({author:'a',body:'帮我查下二号机'});
  const restored=open(), reply={author:'a',body:'需要',hasQuotedMsg:true,getQuotedMessage:async()=>({id:{_serialized:'q'}})};
  assert.equal(await restored(reply),'查询 2 号机');
  assert.equal(await old(reply),null);
});

test('漏提及投票核对发送人、时限和角色，只消费一次，回执进入发件箱',async()=>{
  const {createPlant}=await import('../src/plant.js');
  const p=createPlant(),store=p.clarifications;
  const prompt=(id,request,until=Date.now()+300000)=>store.save('alice',{prompt:id,request,until});
  prompt('start','启动 2 号机');
  assert.ok(p.pendingPolls().some(row=>row.message==='start'));
  assert.equal(p.vote('start','需要助手处理','other','approver'),null);
  assert.match(p.vote('start','需要助手处理','alice','operator'),/\[时效\] 10min/);
  assert.equal(p.vote('start','需要助手处理','alice','operator'),null);
  assert.equal(p.pendingReplies().length,1);
  assert.match(p.handle({id:'r',text:'报告'}),/命令 0 条/);
  prompt('read','查询 2 号机');
  assert.match(p.vote('read','需要助手处理','alice','viewer'),/2 号机停机/);
  prompt('deny','启动 2 号机');
  assert.match(p.vote('deny','需要助手处理','alice','viewer'),/权限/);
  prompt('cancel','报告');
  assert.equal(p.vote('cancel','不用','alice','viewer'),null);
  assert.equal(store.active('cancel'),false);
  prompt('expired','报告',Date.now()-1);
  assert.equal(p.vote('expired','需要助手处理','alice','viewer'),null);
});
