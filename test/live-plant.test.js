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
  for(const extra of [{fromMe:true,to:'elsewhere'},{from:'elsewhere'},{author:null},{isForwarded:true},{mentionedIds:['11@lid']}]){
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

test('原生提及加开一号机直接生成 WhatsApp 单选审批票，可改为四号机',async()=>{
  const {default:wa}=await import('whatsapp-web.js');
  const plant=createPlant(':memory:',new Set(),{live:true});
  const sent=[];
  const send=content=>{
    const message={id:{_serialized:'bot-'+sent.length},fromMe:true,content,pollName:content.pollName};
    plant.rememberOutgoing(message.id._serialized);
    sent.push(message);
    return message;
  };
  const ctx={plant,group:'g',selfIds:['99@lid'],aiEnabled:true,
    deliver:body=>deliverReply(plant,body,send,(title,choices)=>new wa.Poll(title,choices))};
  const message={type:'chat',from:'g',author:'operator@lid',mentionedIds:['99@lid'],
    body:'@99 加开一号机',id:{_serialized:'original'}};
  await handleIncoming(message,ctx);
  await handleIncoming(message,ctx);
  assert.equal(sent.length,2);
  const first=sent[1];
  assert.ok(first.content instanceof wa.Poll);
  assert.match(first.pollName,/启动 1 号机/);
  assert.equal(first.content.options.allowMultipleAnswers,false);
  assert.deepEqual(first.content.pollOptions.map(option=>option.name),['确认操作','取消操作']);
  await handleIncoming({...message,body:'改成四號機',mentionedIds:[],id:{_serialized:'edit'},
    hasQuotedMsg:true,getQuotedMessage:async()=>first},ctx);
  assert.match(sent.at(-1).pollName,/启动 4 号机/);
  assert.match(plant.vote(sent.at(-1).id._serialized,'确认',message.author),/4 号机申请已批准/);
});

test('ct1转ct2 是一张有方向的冷却塔审批票，修改和确认都保留塔号',async()=>{
  const {plant,ctx,sent}=await switchGroup();
  const message={type:'chat',from:'g',author:'member',mentionedIds:['99@lid'],id:{_serialized:'switch'},body:'@99 ct1转ct2'};
  await handleIncoming(message,ctx);
  await handleIncoming(message,ctx);
  assert.equal(sent.length,2);
  const original=sent.at(-1);
  assert.match(original.pollName,/切换冷却塔 CT1 → CT2/);
  assert.deepEqual(original.content.pollOptions.map(option=>option.name),['确认操作','取消操作']);
  assert.equal(original.content.options.allowMultipleAnswers,false);
  const reply={...message,mentionedIds:[],hasQuotedMsg:true,getQuotedMessage:async()=>original};
  await handleIncoming({...reply,body:'改成三号机',id:{_serialized:'wrong-kind'}},ctx);
  assert.match(sent.at(-1).content,/设备类型不一致/);
  await handleIncoming({...reply,body:'改成CT4',id:{_serialized:'revise'}},ctx);
  const replacement=sent.at(-1);
  assert.match(replacement.pollName,/CT1 → CT4/);
  assert.match(plant.vote(original.id._serialized,'确认','member'),/已替换/);
  assert.match(plant.vote(replacement.id._serialized,'确认','member'),/CT1 → CT4申请已批准/);
  assert.equal(plant.vote(replacement.id._serialized,'确认','member'),null);
  for(const body of ['不要CT1转CT2','CT1转CT2？','已从CT1转到CT2','CT1转CT1','CT1转CT5','CT1转CH2']){
    await handleIncoming({...message,id:{_serialized:body},body:'@99 '+body},ctx);
    assert.equal(typeof sent.at(-1).content,'string');
  }
  await handleIncoming({...message,body:'麻煩將ＣＴ２切換到 CT-1',mentionedIds:[],id:{_serialized:'reverse'}},ctx);
  assert.match(sent.at(-1).pollName,/CT2 → CT1/);
  assert.match(plant.vote(sent.at(-1).id._serialized,'拒绝','member'),/已拒绝/);
});

async function switchGroup(){
  const {default:wa}=await import('whatsapp-web.js');
  const plant=createPlant(':memory:',new Set(),{live:true});
  const sent=[];
  const send=content=>{
    const message={id:{_serialized:'out-'+sent.length},fromMe:true,content,pollName:content.pollName};
    plant.rememberOutgoing(message.id._serialized);
    sent.push(message);
    return message;
  };
  const ctx={group:'g',plant,selfIds:['99@lid'],aiEnabled:true,
    deliver:body=>deliverReply(plant,body,send,(title,choices)=>new wa.Poll(title,choices))};
  return {plant,ctx,sent};
}

test('三类水泵均可直接出票；引用改目标或整条切换只保留新票',async()=>{
  const {plant,ctx,sent}=await switchGroup();
  let sequence=0;
  const ask=async(body,quote,extra={})=>{
    const count=sent.length;
    await handleIncoming({type:'chat',from:'g',author:'member',id:{_serialized:'m'+sequence++},body,
      hasQuotedMsg:Boolean(quote),getQuotedMessage:async()=>quote,...extra},ctx);
    assert.ok(sent.length>count);
    return sent.at(-1);
  };
  const first=await ask('cwp1转cwp2');
  assert.match(first.pollName,/冷却水泵 CWP1 → CWP2/);
  assert.deepEqual(first.content.pollOptions.map(p=>p.name),['确认操作','取消操作']);
  const second=await ask('CWP1转3',first);
  assert.match(second.pollName,/CWP1 → CWP3/);
  assert.match(plant.vote(first.id._serialized,'确认','member'),/已替换/);
  const third=await ask('改成 CWP6',second);
  assert.match(third.pollName,/CWP1 → CWP6（跨组）/);
  assert.match(plant.vote(second.id._serialized,'确认','member'),/已替换/);
  assert.match((await ask('取消',third)).content,/已拒绝/);
  const primary=await ask('@99 PCHWP-5切換至PCHWP6',null,{mentionedIds:['99@lid']});
  assert.match(primary.pollName,/一次冷冻水泵 PCHWP5 → PCHWP6/);
  assert.match((await ask('確認。',primary)).content,/申请已批准/);
  const secondary=await ask('SCHWP6转5',null,{fromMe:true,to:'g',author:undefined});
  assert.match(secondary.pollName,/二次冷冻水泵 SCHWP6 → SCHWP5/);
  assert.match(plant.vote(secondary.id._serialized,'确认','99@lid'),/申请已批准/);
  assert.equal(plant.vote(secondary.id._serialized,'确认','99@lid'),null);
  assert.match((await ask('二次冷凍水泵三轉二次冷凍水泵四')).pollName,/SCHWP3 → SCHWP4（跨组）/);
  for(const body of ['CWP1转PCHWP2','CT1转CWP2','CWP1转1','CWP1转7','不要CWP1转2','已从CWP1转2','CWP1转2？']){
    assert.equal(typeof (await ask('@bot '+body)).content,'string');
  }
});

test('截图中的 wcc2转wcc1 有无提及均出票，切换和单机启动分别编号',async()=>{
  const {plant,ctx,sent}=await switchGroup();
  let seq=0;
  async function ask(body,extra={}){
    const count=sent.length;
    await handleIncoming({type:'chat',from:'g',author:'engineer',id:{_serialized:'msg'+seq++},body,...extra},ctx);
    return sent.slice(count);
  }
  const [card,first]=await ask('wcc2转wcc1');
  assert.match(card.content,/^\[编号\] WCC-SW-\d{6}-\d{4}\n\[申请\] 切换机组 WCC2 → WCC1\n\[依据\] 工程师申请切换机组\n\[时效\] 10min/);
  assert.equal(first.pollName,card.content.split('\n').slice(0,2).join('\n'));
  assert.deepEqual(first.content.pollOptions.map(option=>option.name),['确认操作','取消操作']);
  const [,revised]=await ask('改成WCC3',{hasQuotedMsg:true,getQuotedMessage:async()=>first});
  assert.match(revised.pollName,/-R2\n\[申请\] 切换机组 WCC2 → WCC3/);
  assert.match(plant.vote(first.id._serialized,'确认','engineer'),/已替换/);
  assert.match(plant.vote(revised.id._serialized,'确认','engineer'),/WCC2 → WCC3申请已批准/);
  for(const [body,extra] of [
    ['@99 wcc2转wcc1',{mentionedIds:['99@lid']}],
    ['@bot CH2轉CH1',{fromMe:true,to:'g',author:undefined}],
    ['二號機轉一號機',{}],['WCC2 → 1',{}]
  ]){
    const [,poll]=await ask(body,extra);
    assert.match(poll.pollName,/WCC2 → WCC1/);
    assert.match(plant.vote(poll.id._serialized,'拒绝','engineer'),/已拒绝/);
  }
  const [,start]=await ask('加开wcc4');
  assert.match(start.pollName,/WCC-ON-.*\n\[申请\] 启动 4 号机/);
  for(const body of ['WCC2转2','CH2转CT1','WCC2转5','不要WCC2转WCC1','已从WCC2转WCC1','WCC2转WCC1？']){
    const replies=await ask('@bot '+body);
    assert.equal(replies.length,1);
    assert.equal(typeof replies[0].content,'string');
  }
});

test('群内口语、倒装和引用简写均可出票；改单保留原设备类型',async()=>{
  const {plant,ctx,sent}=await switchGroup();
  let seq=0;
  async function ask(body,q){
    const before=sent.length;
    await handleIncoming({type:'chat',from:'g',author:'member',id:{_serialized:String(seq++)},
      body,hasQuotedMsg:Boolean(q),getQuotedMessage:async()=>q},ctx);
    assert.equal(sent.length,before+2);
    return sent.at(-1);
  }
  for(const text of ['3号机开一下','开多部三号机']){
    const poll=await ask(text);
    assert.match(poll.pollName,/启动 3 号机/);
    assert.match((await ask('改2号',poll)).pollName,/启动 2 号机/);
  }
  const tower=await ask('1号塔换2号塔');
  assert.match((await ask('转CT3',tower)).pollName,/CT1 → CT3/);
  assert.match(plant.vote(tower.id._serialized,'确认','member'),/已替换/);
  for(const kind of ['WCC','CT','CWP','PCHWP','SCHWP']){
    const poll=await ask(kind+'2换到'+kind+'1吧');
    const revision=await ask('改3号',poll);
    assert.ok(revision.pollName.includes(kind+'2 → '+kind+'3'));
    assert.match(plant.vote(poll.id._serialized,'确认','member'),/已替换/);
  }
});
