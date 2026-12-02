import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {createPlant} from '../src/plant.js';
import {handleIncoming} from '../src/incoming.js';

test('无 @ 的小机原因问题查香港当天策略，不生成操作，重启可补发',async t=>{
  const runtime=mkdtempSync(join(tmpdir(),'decision-test-'));
  t.after(()=>rmSync(runtime,{recursive:true,force:true}));
  const file=join(runtime,'group.sqlite');
  const ts=s=>Date.parse('2026-12-02T'+s+'+08:00')/1000;
  const now=ts('15:55:00');
  const hourly={ts:ts('15:06:17'),actual_on:['WCC2'],recommended_on:['WCC2','WCC4'],load_kw:2468,
    chwr_c:13.17,forecast_2h_peak_kw:2544,staging_reason:'upshift_mild_weather_immediate'};
  const hold={...hourly,ts:ts('15:52:06'),recommended_on:['WCC2'],decision_kind:'hold'};
  writeFileSync(join(runtime,'recommendation_history.jsonl'),[hourly,hold,{...hourly,ts:now+600}]
    .map(r=>JSON.stringify(r)+'\n').join(''));
  const open=()=>createPlant(file,new Set(),{live:true,hotelIcon:{runtime,now:()=>now}});
  let plant=open();
  plant.refreshHotel();
  const ctx={plant,group:'g',enqueueReply:true,aiEnabled:true};
  let i=0;
  for(const body of ['今天为啥不加开小机','今日點解冇加開細機？',"Why didn't we start the small chiller today?"]){
    const msg={type:'chat',from:'g',author:'a',body,id:{_serialized:String(++i)}};
    await handleIncoming(msg,ctx);
    await handleIncoming(msg,ctx);
  }
  plant=open();
  const replies=plant.pendingReplies();
  assert.equal(replies.length,3);
  for(const {body} of replies){
    assert.match(body,/WCC4/);
    assert.match(body,/15:06:17/);
    assert.match(body,/15:52:06/);
    assert.match(body,/13.17°C/);
    assert.doesNotMatch(body,/16:05:00/);
  }
  assert.match(replies[0].body,/现场未运行的原因，现有记录无法确认/);
  assert.match(replies[2].body,/Last recommendation to start/);
  const ask=text=>plant.handle({id:String(++i),text,role:'approver'});
  assert.match(ask('琴日點解唔開細機'),/没有策略记录/);
  assert.match(ask('最新策略'),/15:06:17/);
  const db=new DatabaseSync(file,{readOnly:true});
  assert.equal(db.prepare('SELECT count(*) n FROM ops').get().n,0);
  db.close();
});

test('在线启动保留旧模拟历史；确认和回执同事务落库，重复消息不重复登记',t=>{
  const dir=mkdtempSync(join(tmpdir(),'audit-test-'));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const file=join(dir,'group.sqlite');
  const old=createPlant(file);
  old.handle({id:'demo',text:'确认',quoted:old.strategy(),role:'approver'});
  const plant=createPlant(file,new Set(),{live:true});
  const card=plant.handle({id:'m',actor:'a',role:'approver',text:'開返細機'});
  const confirm={id:'approve',quoted:card,text:'确认',role:'approver',actor:'a',enqueueReply:true};
  plant.handle(confirm);plant.handle(confirm);
  const db=new DatabaseSync(file,{readOnly:true});
  assert.equal(db.prepare('SELECT count(*) n FROM commands').get().n,1);
  assert.equal(db.prepare("SELECT count(*) n FROM operation_events WHERE actor='a' AND status='已批准'").get().n,1);
  assert.match(plant.pendingReplies()[0].body,/4 号机申请已批准/);
  db.close();
});

test('网络短断后只补答新问题，重复同步只发送一次',async t=>{
  const {recoverQuestions}=await import('../src/group-messages.js');
  const dir=mkdtempSync(join(tmpdir(),'recovery-'));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const plant=createPlant(':memory:',new Set(),{live:true,hotelIcon:{runtime:dir}});
  const since=plant.linkState('CONNECTED');
  const question={id:{_serialized:'new'},timestamp:since,from:'g',author:'member',type:'chat',body:'今日點解冇開細機？'};
  const messages=[question,{...question,id:{_serialized:'old'},timestamp:since-5},
    {...question,id:{_serialized:'cmd'},body:'開細機'},
    {...question,id:{_serialized:'quote'},hasQuotedMsg:true}];
  const handle=m=>handleIncoming(m,{plant,group:'g',enqueueReply:true});
  await recoverQuestions(plant,messages,since,handle,since+30);
  await recoverQuestions(plant,messages,since,handle,since+60);
  assert.equal(plant.pendingReplies().length,1);
  assert.equal(plant.pendingReplies()[0].id,'delivery:chat:new');
  assert.match(plant.pendingReplies()[0].body,/WCC4.*\n.*没有策略记录/);
});

test('现场未写机号的原因提问和晚间可行性询问直接回依据',async t=>{
  const runtime=mkdtempSync(join(tmpdir(),'night-plan-'));
  t.after(()=>rmSync(runtime,{recursive:true,force:true}));
  const now=Date.parse('2026-12-02T16:02:06+08:00')/1000;
  const row={ts:now,actual_on:['WCC2'],recommended_on:['WCC2','WCC4'],staging_reason:'upshift_mild_weather_immediate'};
  const forecast={...row,
    load_pred_24h_times_utc:Array.from({length:96},(_,i)=>new Date((now+(i+1)*900)*1000).toISOString()),
    load_pred_24h_seq_kw:Array(96).fill(2100)};
  const path=join(runtime,'last_command.json');
  writeFileSync(path,JSON.stringify(forecast));
  writeFileSync(join(runtime,'recommendation_history.jsonl'),JSON.stringify(row)+'\n');
  const plant=createPlant(':memory:',new Set(),{live:true,hotelIcon:{runtime,now:()=>now}});
  plant.refreshHotel();
  let n=0;
  async function ask(body){
    const id=String(++n);
    await handleIncoming({type:'chat',from:'g',author:'a',id:{_serialized:id},body},
      {plant,group:'g',aiEnabled:true,enqueueReply:true});
    return plant.pendingReplies().find(r=>r.id==='delivery:chat:'+id)?.body;
  }
  assert.match(await ask('为什么你推荐今天这样运行'),/WCC2＋WCC4/);
  for(const q of ['今天晚上可以转成wcc4运行吗','今天晚上可以由wcc2转成wcc4运行吗','今晚可唔可以由CH2轉CH4行？']){
    const answer=await ask(q);
    assert.match(answer,/只运行 WCC4，预计冷量不足/);
    assert.match(answer,/18:00–24:00/);
  }
  assert.match(await ask('Can we switch from CH2 to CH4 tonight?'),/WCC4 alone/);
  forecast.load_pred_24h_seq_kw[10]=null;
  writeFileSync(path,JSON.stringify(forecast));
  assert.match(await ask('今晚可以转成WCC4运行吗'),/未完整覆盖/);
});
