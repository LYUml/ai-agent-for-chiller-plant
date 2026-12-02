import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {evaluateStart,startFields} from '../src/hotel-icon/start-check.js';
import {handleIncoming} from '../src/incoming.js';
import {deliverReply} from '../src/outbox.js';
import {loadAccess} from '../src/access.js';
import {resolvePlantReply} from '../src/influx.js';

test('live status and reports use telemetry; approvals record a decision without execution',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  let i=0;
  const ask=(text,quoted)=>plant.handle({id:String(++i),text,quoted,operator:true});
  const read=async unit=>'real power '+unit;
  assert.match(await resolvePlantReply(ask('查询 3 号机'),read),/real power 3/);
  assert.match(await resolvePlantReply(ask('报告'),read),/real power 2\nreal power 3/);
  const proposal=ask('开启二号机');
  assert.match(ask('确认',proposal),/启动 2 号机申请已批准/);
  assert.match(ask('确认',proposal),/当前状态：已批准/);
});

function idle(unit){
  const now=Date.now();
  return startFields(unit).flatMap(field=>[0,10,20].map(minutes=>({
    _time:new Date(now-minutes*60000).toISOString(),
    _field:field,_value:field.endsWith('-AMS')?1:0
  })));
}

test('缺测、过期、刚停机、故障和手动模式均在点位检查中显示',()=>{
  const rows=idle(2);
  assert.equal(evaluateStart(2,rows).ok,true);
  assert.equal(evaluateStart(2,rows.slice(3)).ok,false);
  assert.equal(evaluateStart(2,rows,Date.now()+20*60000).ok,false);
  for(const index of [1,6,9,12,15]){
    const changed=structuredClone(rows);
    changed[index]._value=1-changed[index]._value;
    assert.equal(evaluateStart(2,changed).ok,false);
  }
});

test('多账号群直接申请、原生提及、文字点名和修改都回审批票',async()=>{
  const access=loadAccess({});
  const plant=createPlant(':memory:',access.secondApproval,{live:true});
  const sent=[];
  function sendGroup(body){
    const message={body,fromMe:true,id:{_serialized:'reply-'+sent.length}};
    if(typeof body==='object') message.pollName=body.title;
    sent.push(message);
    plant.rememberOutgoing(message.id._serialized);
    return message;
  }
  const poll=(title,choices)=>({title,choices});
  const deliver=body=>deliverReply(plant,body,sendGroup,poll);
  const context={plant,group:'group',selfIds:['99@lid'],roleFor:access.roleFor,aiEnabled:true,deliver,sendGroup,
    sendRequestPoll:choices=>sendGroup(poll('选择',choices))};
  let seq=0;
  const ask=(body,extra={})=>handleIncoming({type:'chat',from:'group',author:'a',id:{_serialized:String(++seq)},body,...extra},context);
  for(const extra of [{fromMe:true},{author:'99@lid'},{from:'elsewhere'},{author:null},{isForwarded:true},{mentionedIds:['11@lid']}]){
    await ask('@bot 开启二号机',extra);
  }
  assert.equal(sent.length,0);
  for(const [body,extra] of [['发起申请',{}],['@99',{mentionedIds:['99@lid']}],['@bot',{}]]){
    const count=sent.length;
    const id={_serialized:'menu-'+count};
    await ask(body,{...extra,id});
    await ask(body,{...extra,id});
    assert.equal(sent.length,count+1);
  }
  const menu=sent.at(-1);
  assert.ok(menu.body.choices.includes('启动 2 号机'));
  assert.equal(plant.vote(menu.id._serialized,'启动 2 号机','b'),null);
  const draft=plant.vote(menu.id._serialized,'启动 2 号机','a');
  assert.equal(plant.vote(menu.id._serialized,'启动 2 号机','a'),null);
  await deliver(draft);
  assert.deepEqual(sent.at(-1).body.choices,['确认操作','取消操作']);
  for(const [body,extra] of [['申请开启二号机',{}],['@99 開啟二號機',{mentionedIds:['99@lid']}],['@bot 开启二号机',{}]]){
    const count=sent.length;
    await ask(body,extra);
    assert.equal(sent.length,count+2);
    assert.match(sent.at(-1).pollName,/启动 2 号机/);
  }
  const original=sent.at(-1);
  await ask('改成三号机',{author:'b',hasQuotedMsg:true,getQuotedMessage:async()=>original});
  const revision=sent.at(-1);
  assert.match(revision.pollName,/启动 3 号机/);
  assert.match(plant.vote(original.id._serialized,'确认','a'),/已替换/);
  assert.match(plant.vote(revision.id._serialized,'确认','b'),/启动 3 号机申请已批准/);
  assert.equal(plant.vote(revision.id._serialized,'确认','a'),null);
});
