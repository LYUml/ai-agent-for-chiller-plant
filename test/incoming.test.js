import {draftId} from '../src/request-id.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {createClarifier} from '../src/clarify.js';
import {handleIncoming} from '../src/incoming.js';

test('群聊回放：漏提及、本人引用澄清、状态回读、权限和操作隔离',async()=>{
  const replies=[];
  const prompts=[];
  const plant=createPlant();
  const interpret=async text=>text.includes('查')?'查询 2 号机':null;
  const clarify=createClarifier(interpret,async(sender,request)=>{
    prompts.push({sender,request});
    return {id:{_serialized:'prompt'}};
  });
  let seq=0;
  const send=(body,extra={})=>handleIncoming({
    id:{_serialized:String(++seq)},body,type:'chat',from:'test-group',author:'staff',...extra
  },{plant,group:'test-group',selfIds:['99@lid'],roleFor:id=>id==='staff'?'operator':'viewer',
    aiEnabled:true,clarify,interpret,deliver:msg=>replies.push(msg),sendGroup:msg=>replies.push(msg)});
  await send('帮我查下二号机');
  assert.deepEqual(prompts,[{sender:'staff',request:'查询 2 号机'}]);
  const quote={hasQuotedMsg:true,getQuotedMessage:async()=>({id:{_serialized:'prompt'},fromMe:true,body:'澄清'})};
  await send('需要',{...quote,author:'other'});
  assert.equal(replies.length,0);
  await send('需要',quote);
  assert.match(replies.pop(),/2 号机停机/);
  await send('@99 启动 2 号机',{mentionedIds:['99@lid'],author:'other'});
  assert.match(replies.pop(),/需要操作权限或审批权限/);
  await send('@99 报告',{mentionedIds:['99@lid']});
  assert.match(replies.pop(),/命令 0 条/);
});

test('询问加机和转述已执行动作均不触发设备操作',async()=>{
  const plant=createPlant(), replies=[];
  for(const [intent,text] of [['need','有無需要加機？'],['feedback','二號機已經手動開咗']]){
    await handleIncoming({type:'chat',from:'g',author:'staff',mentionedIds:['99@lid'],id:{_serialized:intent},body:'@99 '+text},
      {plant,group:'g',selfIds:['99@lid'],roleFor:id=>id==='staff'?'operator':'viewer',aiEnabled:true,
       interpret:async original=>({intent,unit:2,original}),deliver:reply=>replies.push(reply)});
  }
  assert.match(replies[0],/无法判断是否需要加机/);
  assert.match(replies[1],/已记录现场反馈.*2 号机停机/);
  assert.match(plant.handle({id:'report',text:'报告'}),/命令 0 条/);
});

test('模型超时会回应已寻址的请求，固定查询仍然可用',async()=>{
  const replies=[], plant=createPlant();
  const ctx={plant,group:'g',selfIds:['99@lid'],aiEnabled:true,
    interpret:async()=>{throw Error('model timeout');},sendGroup:x=>replies.push(x),deliver:x=>replies.push(x)};
  const m={type:'chat',from:'g',author:'staff',mentionedIds:['99@lid'],id:{_serialized:'one'},body:'@99 查查有冇開'};
  await handleIncoming(m,ctx);
  await handleIncoming({...m,id:{_serialized:'two'},body:'@99 查询 2 号机'},ctx);
  assert.match(replies[0],/暂时无法理解/);
  assert.match(replies[1],/2 号机停机/);
  assert.match(plant.handle({id:'r',text:'报告'}),/命令 0 条/);
});

test('礼貌询问进入分类器；先问原因再暂缓时保留引用和两种意图',async()=>{
  const plant=createPlant(), proposal=plant.strategy(), replies=[];
  const ctx={plant,group:'g',aiEnabled:true,
    interpret:async text=>{assert.equal(text,'可以帮我查一下二号机吗');return '查询 2 号机';},
    deliver:r=>replies.push(r)};
  const msg={from:'g',author:'member',type:'chat',id:{_serialized:'ask'},body:'@bot 可以帮我查一下二号机吗'};
  await handleIncoming(msg,ctx);
  await handleIncoming({...msg,id:{_serialized:'hold'},body:'@bot 點解要開？先唔好開',hasQuotedMsg:true,
    getQuotedMessage:async()=>({fromMe:true,body:proposal})},ctx);
  assert.match(replies[0],/2 号机停机/);
  assert.match(replies[1],/已暂缓.*记录依据/);
  assert.match(plant.handle({id:'counts',text:'报告'}),/命令 0 条/);
});

test('粤语追问保留操作编号，引用另一张投票时先澄清',async()=>{
  const plant=createPlant(), replies=[];
  const a=draftId(plant.strategy());
  const b=draftId(plant.strategy(3));
  const ctx={plant,group:'g',aiEnabled:true,
    interpret:async()=> '为什么',deliver:r=>replies.push(r)};
  const msg={type:'chat',from:'g',author:'member',body:'@bot '+a.toLowerCase()+' 點解要咁做？',id:{_serialized:'why'}};
  await handleIncoming(msg,ctx);
  assert.ok(replies[0].startsWith(a+' 的记录依据'));
  const quote={hasQuotedMsg:true,getQuotedMessage:async()=>({fromMe:true,type:'poll_creation',body:'',pollName:'操作编号：'+b})};
  await handleIncoming({...msg,...quote,id:{_serialized:'conflict'}},ctx);
  assert.match(replies[1],/唯一操作编号/);
  await handleIncoming({...msg,...quote,body:'@bot 點解？',id:{_serialized:'poll-why'}},ctx);
  assert.ok(replies[2].startsWith(b+' 的记录依据'));
});

test('文字点名、成员提及和点名他人分别路由',async()=>{
  const replies=[],calls=[];
  const ctx={plant:createPlant(),group:'g',selfIds:['99@lid'],aiEnabled:true,
    interpret:async text=>{calls.push(text);return null;},deliver:x=>replies.push(x),sendGroup:x=>replies.push(x)};
  let seq=0;
  const send=(body,mentionedIds=[])=>handleIncoming({from:'g',author:'member',type:'chat',body,mentionedIds,id:{_serialized:String(++seq)}},ctx);
  await send('@小王 查询 2 号机');
  for(const alias of ['@助手','@机器人','@botany']) await send(alias+' 查询 2 号机');
  await send('帮我看二号机 @88',['88@lid']);
  assert.deepEqual(replies,[]);
  assert.deepEqual(calls,[]);
  for(const body of ['@bot 查询 2 号机','＠BOT：查询 2 号机']){
    await send(body);
    assert.match(replies.pop(),/2 号机停机/);
  }
  await send('@99 查询 2 号机',['99@lid']);
  assert.match(replies.pop(),/2 号机停机/);
  await send('@bot 帮我看看');
  assert.deepEqual(calls,['帮我看看']);
  assert.match(replies.pop(),/没有识别/);
});

test('模糊请求由原发送人补全意图，选择启动仅生成提议',async()=>{
  const plant=createPlant(), replies=[];
  let seq=0;
  const send=(body,author)=>handleIncoming({type:'chat',from:'g',body,author,
    mentionedIds:body.startsWith('@99')?['99@lid']:[],id:{_serialized:String(++seq)}},
    {plant,group:'g',selfIds:['99@lid'],sendGroup:x=>replies.push(x),deliver:x=>replies.push(x)});
  await send('@bot 处理一下 2 号机','member');
  assert.match(replies.pop(),/查 2 号机的状态/);
  await send('查状态','member');
  assert.match(replies.pop(),/2 号机停机/);
  await send('@99 处理一下三号机','a');
  assert.match(replies.pop(),/查 3 号机/);
  await send('申请启动','b');
  assert.deepEqual(replies,[]);
  await send('申请启动','a');
  assert.match(replies.pop(),/启动 3 号机.*\[时效\] 10min/s);
  await send('申请启动','a');
  assert.deepEqual(replies,[]);
  assert.match(plant.handle({id:'end',text:'报告'}),/命令 0 条/);
});

test('现场引用机器人发出的提议可直接追问，其他成员消息和点名他人不会触发',async()=>{
  const plant=createPlant(), proposal=plant.strategy(), replies=[];
  plant.rememberOutgoing('proposal');
  const ctx={plant,group:'g',selfIds:['99@lid'],deliver:x=>replies.push(x)};
  const send=(id,quote,extra={})=>handleIncoming({type:'chat',from:'g',author:'staff',id:{_serialized:id},
    body:'为什么',hasQuotedMsg:true,getQuotedMessage:async()=>quote,...extra},ctx);
  const quote={id:{_serialized:'proposal'},fromMe:true,body:proposal};
  await send('other',{...quote,fromMe:false});
  await send('unknown',{...quote,id:{_serialized:'unknown'}});
  await send('mention',quote,{mentionedIds:['88@lid']});
  assert.deepEqual(replies,[]);
  await send('valid',quote);
  assert.match(replies.pop(),/记录依据/);
});
