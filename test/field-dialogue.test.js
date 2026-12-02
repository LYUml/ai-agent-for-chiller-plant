import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {handleIncoming,handleGroupVote} from '../src/incoming.js';
import {deliverReply} from '../src/outbox.js';
import {readSetpoint} from '../src/hotel-icon/photo.js';
import {draftId} from '../src/request-id.js';
import {startFields} from '../src/hotel-icon/start-check.js';

function group(){
  const plant=createPlant(':memory:',new Set(),{live:true});
  let seq=0, messages=[];
  const send=content=>{
    const msg={id:{_serialized:'out'+ ++seq},fromMe:true,body:typeof content==='string'?content:'',...typeof content==='object'?content:{}};
    messages.push(msg);
    plant.rememberOutgoing(msg.id._serialized);
    return msg;
  };
  const poll=(pollName,options)=>({pollName,options});
  const ctx={plant,group:'g',selfIds:['99@lid'],aiEnabled:true,actorFor:id=>id,roleFor:()=> 'approver',
    sendRequestPoll:options=>send(poll('选择',options)),sendGroup:send,
    deliver:body=>deliverReply(plant,body,send,poll)};
  return {
    plant,
    async ask(body,quoted){
      messages=[];
      await handleIncoming({type:'chat',from:'g',author:'a',id:{_serialized:String(++seq)},body,
        hasQuotedMsg:Boolean(quoted),getQuotedMessage:async()=>quoted},ctx);
      return messages;
    },
    vote:(msg,name,voter='a')=>handleGroupVote({voter,selectedOptions:[{name}]},msg.id._serialized,ctx)
  };
}

test('短编号由原发言人选设备，再出一张审批票',async()=>{
  const {ask,vote}=group();
  const [menu]=await ask('2号转1号');
  assert.ok(menu.options.includes('CT2转CT1'));
  assert.equal(await vote(menu,'WCC2转WCC1','other'),null);
  assert.match(await vote(menu,'CT2转CT1'),/CT-SW-.*\n.*CT2 → CT1/);
  const [start]=await ask('开3号');
  assert.match(await vote(start,'启动 CT3'),/CT-ON-/);
  const [big]=await ask('开个大机');
  assert.equal(big.options.length,3);
});

test('查塔、开塔、改成停机、现场已开和操作来源独立处理',async()=>{
  const {ask,vote}=group();
  assert.equal((await ask('查CT1'))[0].body,'equipment-read:CT1');
  const [,start]=await ask('开CT2');
  assert.match(start.pollName,/CT-ON-.*\n.*启动 CT2/);
  const [,stop]=await ask('改成停机',start);
  assert.match(stop.pollName,/CT-OFF-.*\n.*停止 CT2/);
  assert.match(await vote(start,'确认操作'),/已替换/);
  assert.match(await vote(stop,'确认操作'),/停止 CT2申请已批准/);
  assert.match((await ask('已开CT1'))[0].body,/现场报称 CT1/);
  assert.match((await ask('想問下Ct2 Ct3是否你們操作？'))[0].body,/操作来源未核实[\s\S]*CT-OFF/);
  assert.match((await ask('@bot 检查四号机'))[0].body,/equipment-read:WCC4:detail/);
  assert.ok(startFields(4).includes('RF-WCC4B-KW'));
});

test('序列操作只发一票，下发、运行、未反馈逐项显示',async()=>{
  const {ask,vote}=group();
  const [,poll]=await ask('先开CH2，确认运行后再停CH4');
  assert.match(poll.pollName,/WCC-SEQ-.*\n.*启动 WCC2 → 确认运行后 停止 WCC4/);
  await vote(poll,'确认操作');
  await ask('已下发开启 CH2 信号',poll);
  let status=(await ask('换好了吗？',poll))[0].body;
  assert.match(status,/启动 WCC2 · 下发报称/);
  assert.match(status,/停止 WCC4 · 待反馈/);
  await ask('CH2運行了',poll);
  status=(await ask('进度',poll))[0].body;
  assert.match(status,/启动 WCC2 · 现场报称/);
  assert.match(status,/停止 WCC4 · 待反馈/);
});

test('组合切换和多台水温设置逐台关联，单机调温可以改单',async()=>{
  const {ask,vote}=group();
  const [,move]=await ask('WCC1+WCC4转WCC1+WCC2，并改水温为7.5度');
  assert.match(move.pollName,/WCC1＋WCC4 → WCC1＋WCC2/);
  await vote(move,'确认操作');
  assert.match((await ask('已set',move))[0].body,/补充/);
  await ask('WCC1已改7.5',move);
  const progress=(await ask('进度',move))[0].body;
  assert.match(progress,/WCC1 供水设定 7.5°C · 现场报称/);
  assert.match(progress,/WCC2 供水设定 7.5°C · 待反馈/);
  const [,temp]=await ask('WCC2设到7.5度');
  const [,revision]=await ask('改成8度',temp);
  assert.equal(draftId(revision.pollName),draftId(temp.pollName)+'-R2');
  assert.match((await ask('已改7.5',revision))[0].body,/与申请值不符/);
});

test('现场活动、泵漏水和繁体操作回报',async()=>{
  const {ask}=group();
  const [card,poll]=await ask('今早ballroom早會,可否加開WCC4🙏');
  assert.match(card.body,/\[依据\] 今早ballroom早會/);
  assert.match(poll.pollName,/启动 4 号机/);
  const [,pump]=await ask('你好!✋因PCHWP-B4-06 漏水請轉行5號泵');
  assert.match(pump.pollName,/PCHWP6 → PCHWP5/);
  for(const body of ['現在己Relinquish','手動停了二号機只運水','Wcc1及4已調9度','CT2手動開啟了']){
    const [response,...extra]=await ask(body);
    assert.match(response.body,/已记录/);
    assert.equal(extra.length,0);
  }
});

test('倾斜面板必须匹配四行标签和数值',()=>{
  const row=(text,x,y)=>({text,x,y,confidence:.95});
  const labels=['LCW Setpoint','ECW Setpoint','Ice Build Setpoint','Tower Fan High Setpoint'];
  const rows=labels.flatMap((label,i)=>[row(label,.42,.55-i*.015),row([8,12,4.4,24][i]+' °C',.77,.515-i*.015)]);
  assert.equal(readSetpoint(rows),8);
  assert.equal(readSetpoint(rows.slice(0,-1)),null);
});

test('B4 泵编号与多个候选泵需要明确选择，历史下发通知不出票',async()=>{
  const {ask,vote}=group();
  const [pump]=await ask('SCHWP-B4-01啤呤响，需要轉泵，麻煩幫忙轉02或03');
  assert.deepEqual(pump.options,['SCHWP1转SCHWP2','SCHWP1转SCHWP3']);
  assert.match(await vote(pump,'SCHWP1转SCHWP3'),/SCHWP1 → SCHWP3/);
  for(const body of ['轉機完成','已下发开启 CH2 信号','CT3 風扇可以停嗎','不要加开一号机',
    '先开CH2再停CH2','明天停CT1','WCC2设到30度','🤖 AI冷機序列控制 #CHILLER-20261118-0002']){
    const replies=await ask('@bot '+body);
    assert.ok(replies.every(m=>!m.pollName),body);
  }
  const [,seq]=await ask('先起 WCC1，再切走 CH2');
  assert.match(seq.pollName,/启动 WCC1 → 停止 WCC2/);
});

test('未提及机器人的粤语换机保留先停后开及停机条件',async()=>{
  const {ask,vote}=group();
  const [card,poll]=await ask('現在可以停CH1机，\n停機後再+CH4號行機， 唔該曬');
  assert.match(card.body,/WCC-SEQ-.*\n\[申请\] 停止 WCC1 → 确认停机后 启动 WCC4/);
  assert.deepEqual(poll.options,['确认操作','取消操作']);
  assert.match(await vote(poll,'取消操作'),/已拒绝/);
  for(const body of ['先开CH1，停机后再开CH4','不要停CH1机，停機後再+CH4號行機']){
    assert.ok((await ask('@bot '+body)).every(m=>!m.pollName));
  }
});
