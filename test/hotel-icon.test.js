import {draftId} from '../src/request-id.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {appendFileSync,mkdtempSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createPlant} from '../src/plant.js';
import {loadAccess} from '../src/access.js';
import {handleIncoming} from '../src/incoming.js';
import {readSetpoint} from '../src/hotel-icon/photo.js';
import {summarizeSite} from '../src/influx.js';

test('进群默认审批，同一账号能修改并确认自己的停机申请',async()=>{
  const access=loadAccess({});
  const plant=createPlant(':memory:',access.secondApproval);
  const lookup=async()=>[{lid:'7@lid'}];
  const actor=await access.identify('7@c.us',lookup);
  assert.equal(access.roleFor(actor),'approver');
  assert.equal(access.roleFor(null),'viewer');
  const draft=plant.handle({id:'a',text:'停止 3 号机',actor,role:access.roleFor(actor)});
  assert.doesNotMatch(draft,/另一位/);
  const revised=plant.handle({id:'b',text:'改成 2 号机',quoted:draft,actor,role:access.roleFor(actor)});
  assert.match(plant.handle({id:'c',text:'确认',quoted:revised,actor:'7@lid',role:'approver'}),/已达目标/);
});

test('重启后，同一人可用旧投票确认此前要求独立审批的申请',t=>{
  const runtime=mkdtempSync(join(tmpdir(),'approval-test-'));
  t.after(()=>rmSync(runtime,{recursive:true,force:true}));
  const path=join(runtime,'group.sqlite');
  const old=createPlant(path,new Set(['停止']),{live:true});
  const draft=old.handle({id:'a',text:'停止 3 号机',actor:'member',role:'approver'});
  const op=draftId(draft);
  old.bindPoll('poll',op);
  old.queueReply(draft);
  const plant=createPlant(path,loadAccess({}).secondApproval,{live:true});
  assert.doesNotMatch(plant.pendingReplies()[0].body,/另一位/);
  assert.equal(plant.proposalState(op),'待确认');
  assert.match(plant.vote('poll','确认','member','approver'),/申请已批准/);
  assert.equal(plant.vote('poll','确认','member','approver'),null);
});

test('实际群聊入口回放、现场证据、审批、提醒、增量读取与重启',async t=>{
  const runtime=mkdtempSync(join(tmpdir(),'chiller-test-'));
  t.after(()=>rmSync(runtime,{recursive:true,force:true}));
  let now=1794020522;
  const hz={runtime,notify:true,now:()=>now};
  const open=()=>createPlant(join(runtime,'operations.sqlite'),new Set(),{live:true,hotelIcon:hz});
  let plant=open();
  const file=join(runtime,'recommendation_history.jsonl');
  const row={ts:now,actual_on:['WCC3','WCC4'],recommended_on:['WCC1','WCC3'],load_kw:3062.48,
    field_chws_sp_c:8,recommended_chws_sp_c:7.5};
  const line=r=>JSON.stringify(r)+'\n';
  writeFileSync(file,line(row));
  plant.refreshHotel();
  assert.equal(plant.pendingReplies().length,0);
  let count=0;
  async function ask(text,quote,role='approver'){
    let response;
    await handleIncoming({body:'@9 '+text,author:'member',id:{_serialized:String(++count)},mentionedIds:['9@lid'],
      type:'chat',from:'g',hasQuotedMsg:Boolean(quote),getQuotedMessage:async()=>({fromMe:true,id:{_serialized:'group-msg'},body:quote})},{
      plant,roleFor:()=>role,selfIds:['9@lid'],group:'g',deliver:msg=>{response=msg;}
    });
    return response;
  }
  const record=await ask('历史策略 2026-11-07 11:02');
  assert.match(record,/增加容量.*\n待开 WCC1\n待停 WCC4/);
  plant.rememberOutgoing('group-msg');
  assert.match(await ask('已改到 8 度？',record),/疑问句/);
  assert.match(await ask('已改到 8 度',record),/与建议设定不符/);
  assert.match(await ask('已改到 7.5 度',record),/现场报称/);
  assert.match(await ask('WCC1 7度，搞掂',record),/WCC1 水温 7/);
  assert.match(await ask('策略进度',record),/WCC1 水温：现场报称 7°C/);
  assert.match(await ask('已启动 WCC1',record),/已记录/);
  assert.match(await ask('确认',record,'viewer'),/权限/);
  assert.match(await ask('批准',record),/已批准/);
  assert.match(await ask('拒绝',record),/已批准/);
  plant=open();
  assert.match(await ask('换好了吗',record),/启动 WCC1：现场已报.*\n停止 WCC4：现场未报/);
  const next={...row,ts:++now,actual_on:row.recommended_on};
  const partial=line(next);
  appendFileSync(file,'{broken}\n'+partial.slice(0,-2));plant.refreshHotel();
  assert.equal(await ask('最新策略'),record);
  appendFileSync(file,partial.slice(-2));plant.refreshHotel();
  assert.equal(plant.pendingReplies().length,0);
  appendFileSync(file,line({...next,ts:++now}));plant.refreshHotel();
  assert.equal(plant.pendingReplies().length,0);
  appendFileSync(file,line({...next,ts:++now,recommended_chws_sp_c:7}));plant.refreshHotel();
  assert.equal(plant.pendingReplies().length,1);
  assert.match(await ask('已改到 7.5 度',record),/仅可回放/);
  assert.match(await ask('策略进度',record),/组合记录符合目标/);
  now+=3600;
  plant.refreshHotel();
  assert.equal(plant.pendingReplies().length,0);
  assert.match(await ask('有無需要加機？'),/历史快照/);
});

test('设定值照片与现场点位质量',()=>{
  const read=(...labels)=>readSetpoint(labels.map(text=>({text,x:0,y:0,confidence:.95})));
  assert.equal(read('LCW Setpoint 7.5 C'),7.5);
  assert.equal(read('LCW Setpoint 8 F'),null);
  assert.equal(read('CHWST SP 7','LCW Setpoint 8'),null);
  const stamp='2026-11-07T03:02:00Z';
  const row={_field:'RF-WCC1-S',_value:1,_time:stamp};
  assert.match(summarizeSite([row],Date.parse(stamp)),/运行反馈/);
  assert.match(summarizeSite([row],Date.parse(stamp)+1200000),/过期/);
  assert.match(summarizeSite([row,row],Date.parse(stamp)),/多个序列/);
});

test('报告入口区分预测、缺测、经审核的节能报告',t=>{
  const runtime=mkdtempSync(join(tmpdir(),'hotel-reports-'));
  t.after(()=>rmSync(runtime,{force:true,recursive:true}));
  const plant=createPlant(':memory:',new Set(),{hotelIcon:{runtime}});
  let sequence=0;
  const query=text=>plant.handle({id:String(++sequence),text,role:'viewer'});
  writeFileSync(join(runtime,'last_command.json'),JSON.stringify({
    ts:1794020522,load_kw:3062,load_pred_seq_kw:[2000,2100],prediction_source:'model',
    chiller_staging_policy:{forecast_2h_peak_kw:2300},load_pred_24h_peak_kw:2900
  }));
  assert.match(query('负荷预测'),/2026-11-07 11:02:02 HKT[\s\S]*2300 kW[\s\S]*2900 kW/);
  assert.match(query('舒适度'),/缺少/);
  assert.match(query('节能日报 2026-11-07'),/尚无/);
  const report={date_key:'2026-11-07',status:'needs_review',self_check_status:'fail',saving_kwh:999};
  const file=join(runtime,'savings-2026-11-07.json');
  writeFileSync(file,JSON.stringify(report));
  assert.match(query('节能日报 2026-11-07'),/待复核/);
  assert.doesNotMatch(query('节能日报 2026-11-07'),/999/);
});
