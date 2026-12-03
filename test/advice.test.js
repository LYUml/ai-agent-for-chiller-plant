import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,appendFileSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {createPlant} from '../src/plant.js';
import {handleIncoming} from '../src/incoming.js';
import {draftId} from '../src/request-id.js';

function fixture(t){
  const dir=mkdtempSync(join(tmpdir(),'notices-'));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const file=join(dir,'group.sqlite');
  let ts=Date.parse('2026-12-02T16:18:07+08:00')/1000,n=0;
  const base={actual_on:['WCC2'],recommended_on:['WCC2','WCC4'],recommended_chws_sp_c:7.5,
    field_chws_sp_c:8,field_chws_sp_source:'manual_current_config',load_kw:2431,forecast_2h_peak_kw:2475,chwr_c:13.17,staging_reason:'upshift_mild_weather_immediate'};
  const open=()=>createPlant(file,new Set(),{live:true,hotelIcon:{runtime:dir,notify:true,now:()=>ts}});
  let p=open();
  function add(changes={},elapsed=3600){
    ts+=elapsed;
    appendFileSync(join(dir,'recommendation_history.jsonl'),JSON.stringify({...base,...changes,ts})+'\n');
    p.refreshHotel();
  }
  add({},0);
  return {
    file,dir,add,ts,
    restart(){p=open();p.refreshHotel();},
    sent(){
      const notices=p.pendingReplies();
      for(const r of notices)p.markReplySent(r.id);
      return notices.map(r=>r.body);
    },
    async ask(body,quote='',role='approver'){
      let answer;
      if(quote)p.rememberOutgoing('known');
      await handleIncoming({type:'chat',from:'g',author:'a',id:{_serialized:String(++n)},body,
        hasQuotedMsg:!!quote,getQuotedMessage:async()=>({fromMe:true,id:{_serialized:'known'},body:quote})},
        {plant:p,group:'g',roleFor:()=>role,aiEnabled:true,deliver:text=>{answer=text;}});
      return answer;
    }
  };
}

test('编号解释和来源追问锁定最初预测，重启和新预测都不改写原结论',async t=>{
  const {ask,ts,dir,restart}=fixture(t);
  const forecast={ts:ts-961,prediction_24h_source:'xgboost_24h_model',weather_source:'hko_ocf_forecast',
    load_pred_24h_input:{feature_columns:['temp_t+15','load_lag_1']},
    load_pred_24h_times_utc:Array.from({length:96},(_,i)=>new Date((ts-961+(i+1)*900)*1000).toISOString()),
    load_pred_24h_seq_kw:Array(96).fill(2400)};
  const path=join(dir,'last_command.json');
  writeFileSync(path,JSON.stringify(forecast));
  const first=await ask('今天晚上可以由wcc2转成wcc4运行吗');
  assert.match(first,/^\[编号\] WCC-CAP-261202-1618\n\[结论\].+\n\[依据\].+\n\[来源\].+16:02:06 HKT$/);
  assert.equal(draftId(first),null);
  assert.match(await ask('为什么你推荐今天这样运行'),/WCC-WHY-261202-1618/);
  restart();
  forecast.load_pred_24h_seq_kw.fill(800);
  writeFileSync(path,JSON.stringify(forecast));
  assert.match(await ask('今天晚上可以转成wcc4运行吗'),/CAP-261202-1618-02/);
  const answer=await ask('预测哪里来的',first);
  assert.match(answer,/2,400/);
  assert.match(answer,/香港天文台/);
  assert.doesNotMatch(answer,/XGBoost|800 kw/i);
  assert.equal(answer.split('\n').length,4);
  assert.match(await ask('确认',first),/请引用/);
});

test('两种建议分别确认，逐台核对、次小时提醒，整组现场实值才进入控制时段记录',async t=>{
  const {ask,add,sent,restart,file}=fixture(t);
  assert.deepEqual(sent(),[]);
  add();
  const [chiller,water]=sent();
  assert.match(chiller,/WCC-ADV-.*\n.*待开 WCC4/);
  assert.match(water,/现场设定比目标高 0.5°C/);
  assert.match(water,/CHW-ADV-.*\n.*现场实际值 8°C → 建议 7.5°C/);
  assert.match(await ask('done'),/引用对应/);
  assert.match(await ask('轉機完成'),/现场报称转机完成/);
  assert.match(await ask('已改7.5',water),/补充机号/);
  assert.doesNotMatch(await ask('改成7.5度',water),/已记录/);
  assert.match(await ask('WCC2 已改7.5，WCC4 已改8',water),/多个温度/);
  assert.match(await ask('WCC4 已改8',water),/不符/);
  restart();
  add({actual_on:['WCC2','WCC4']});
  const [again,...others]=sent();
  assert.equal(others.length,0);
  assert.match(again,/CHW-ADV-.*\n.*供水设定/);
  assert.doesNotMatch(again,/提醒 ·/);
  assert.match(await ask('已改8',water),/已过期/);
  assert.match(await ask('全部已改7.5',again),/已记录/);
  add({actual_on:['WCC2','WCC4']});
  assert.deepEqual(sent(),[]);
  add({chwst_action_deferred_for_chiller:true});
  assert.equal(sent().length,1);
  assert.match(await ask('水温建议'),/暂缓调温/);
  const db=new DatabaseSync(file,{readOnly:true});
  assert.deepEqual(db.prepare('select value from water_reports').all().map(r=>r.value),[7.5]);
  assert.equal(db.prepare('select count(*) n from ops').get().n,0);
  db.close();
});

test('提醒设置按群和类型保存，关闭时清理待发消息',async t=>{
  const {ask,add,sent,restart}=fixture(t);
  assert.match(await ask('关闭全部提醒','','viewer'),/权限/);
  assert.match(await ask('关闭全部提醒'),/转机提醒 已关闭.*水温提醒 已关闭/);
  add();assert.deepEqual(sent(),[]);
  await ask('开启水温提醒');
  restart();
  add();
  assert.match(sent()[0],/CHW-ADV-/);
  await ask('开启全部提醒');
  add();
  await ask('关闭转机提醒');
  const rest=sent();
  assert.equal(rest.length,1);
  assert.match(rest[0],/CHW-ADV-/);
});

test('参考值与建议相同时仍按四行水温模板核实现场设定',t=>{
  const {add,sent,ts}=fixture(t);
  add({recommended_on:['WCC2'],field_chws_sp_source:'fallback',
    field_chws_sp_c:8.5,recommended_chws_sp_c:8.5,chws_sp_action:'locked_existing_window'},Date.parse('2026-12-03T07:51:57+08:00')/1000-ts);
  const [id,...lines]=sent().find(body=>body.includes('CHW-ADV-')).split('\n');
  assert.match(id,/^\[编号\] CHW-ADV-\d{6}-\d{4}$/);
  assert.deepEqual(lines,[
    '[建议] WCC2 冷冻水供水设定：策略参考值 8.5°C → 建议 8.5°C（各机实际设定待核实）',
    '[依据] 仍在当前控制时段，维持该时段的供水目标 · 现场设定待核实，与目标一致就不用调 · 回水 13.17°C · 负荷 2431 kW · 2026-12-03 07:51:57 HKT',
    '[反馈] 请核对各机设定，完成后回复机号和实际值'
  ]);
});

test('群訊息支援簡繁混寫及引用繁體策略',async t=>{
  const {traditional}=await import('../src/chinese.js');
  const {ask,add,sent}=fixture(t);
  add();
  const water=traditional(sent()[1]);
  assert.match(water,/\[編號\] CHW-ADV-/);
  assert.match(water,/請核對各機設定，完成後回覆機號和實際值/);
  assert.match(await ask('全部已調7.5',water),/已记录/);
  assert.match(await ask('關闭全部提醒'),/水温提醒 已关闭/);
});

test('重复通知保留现况、目标和原因',t=>{
  const {add,sent}=fixture(t);
  const row={field_chws_sp_source:'fallback',field_chws_sp_c:8.5,recommended_chws_sp_c:8.5,load_kw:2177.83};
  add(row);sent();add(row);
  const [wcc,chw]=sent();
  assert.equal(wcc.split('\n')[1],'[建议] 目前 WCC2 → 建议 WCC2＋WCC4（待开 WCC4）');
  assert.match(wcc,/风险负荷超出一台大机的容量档/);
  assert.match(wcc,/负荷 2177.83 kW/);
  assert.equal(chw.split('\n')[1],'[建议] WCC2＋WCC4 冷冻水供水设定：策略参考值 8.5°C → 建议 8.5°C（各机实际设定待核实）');
  assert.match(chw,/现场设定待核实/);
});
