import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {evaluateStart,startFields} from '../src/hotel-icon/start-check.js';
import {handleIncoming} from '../src/incoming.js';
import {resolvePlantReply} from '../src/influx.js';

test('live status and reports use telemetry; approvals record a decision without execution',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  let i=0;
  const ask=(text,quoted)=>plant.handle({id:String(++i),text,quoted,operator:true});
  const read=async unit=>'real power '+unit;
  assert.match(await resolvePlantReply(ask('查询 3 号机'),read),/real power 3/);
  assert.match(await resolvePlantReply(ask('报告'),read),/real power 2\nreal power 3/);
  const proposal=ask('开启二号机');
  assert.match(ask('确认',proposal),/预检中/);
  await plant.processStartChecks(idle);
  assert.match(plant.pendingReplies()[0].body,/仅审批.*启动 2 号机/);
  assert.match(ask('确认',proposal),/复核中/);
  await plant.processStartChecks(idle);
  assert.match(plant.pendingReplies().at(-1).body,/已登记启动意向.*未下发/);
  assert.match(ask('确认',proposal),/联锁待核实/);
});

function idle(unit){
  const now=Date.now();
  return startFields(unit).flatMap(field=>[0,10,20].map(minutes=>({
    _time:new Date(now-minutes*60000).toISOString(),
    _field:field,_value:field.endsWith('-AMS')?1:0
  })));
}

test('缺测、过期、刚停机、故障和手动模式均拦截',()=>{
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

test('群聊原句无需模型；投票时状态已变，阻断并可追问',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  let reply;
  await handleIncoming({type:'chat',from:'group',author:'member',mentionedIds:['99@lid'],
    id:{_serialized:'msg'},body:'@99 开启二号机'},
    {plant,group:'group',selfIds:['99@lid'],roleFor:()=> 'approver',aiEnabled:true,deliver:r=>{reply=r;}});
  const id=reply.match(/S[0-9a-f]{8}/)[0];
  await plant.processStartChecks(idle);
  plant.bindPoll('poll',id);
  assert.match(plant.vote('poll','确认','member'),/复核中/);
  await plant.processStartChecks(unit=>{
    const readings=idle(unit);
    readings[0]._value=1;
    return readings;
  });
  assert.equal(plant.proposalState(id),'预检拦截');
  assert.match(plant.handle({id:'why',text:'为什么 '+id}),/运行反馈与功率不一致/);
});

test('读取失败时自动策略也无权放行；取消中的申请不会被异步结果覆盖',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  plant.handle({id:'mode',text:'改到自动批准',role:'approver'});
  plant.submitStrategy({id:'test',action:'启动',unit:2,reason:'test',expiresAt:new Date(Date.now()+60000).toISOString()});
  await plant.processStartChecks(()=>{throw Error('offline');});
  assert.match(plant.pendingReplies().at(-1).body,/预检拦截/);
  const prompt=plant.handle({id:'start',text:'启动 3 号机',role:'approver'});
  await plant.processStartChecks(unit=>{
    plant.handle({id:'cancel',text:'拒绝',quoted:prompt,role:'approver'});
    return idle(unit);
  });
  assert.equal(plant.proposalState(prompt.match(/S[0-9a-f]{8}/)[0]),'已取消');
});
