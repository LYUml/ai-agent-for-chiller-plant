import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {groupMessages} from '../src/group-messages.js';
import {handleIncoming,handleGroupVote} from '../src/incoming.js';
import {loadAccess} from '../src/access.js';
import {createPlant} from '../src/plant.js';
import {deliverReply} from '../src/outbox.js';

const group='field@g.us';
const selfIds=['91@c.us','42@lid'];
const phone=(id,body)=>({type:'chat',fromMe:true,to:group,id:{_serialized:id,remote:group},body});

test('手机与其他成员共用群内申请、修改和投票；账号别名映射到同一个发起人',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  const access=loadAccess({});
  const actorFor=id=>access.identify(id,async()=>[{lid:'42@lid'}]);
  const sent=[];
  const poll=(title,options)=>({title,options});
  const transport=groupMessages(plant,async body=>{
    const msg={fromMe:true,id:{_serialized:'out-'+sent.length},body:body.title??body,pollName:body.title};
    sent.push(msg);
    return msg;
  });
  const deliver=body=>deliverReply(plant,body,transport.send,poll);
  const ctx={plant,group,selfIds,actorFor,roleFor:access.roleFor,deliver,
    isAutomatic:transport.isAutomatic,sendRequestPoll:options=>transport.send(poll('选择',options))};
  const vote=(message,name,voter='91@c.us')=>handleGroupVote({voter,selectedOptions:[{name}]},message.id._serialized,ctx);

  await handleIncoming(phone('short-command','开3号机'),ctx);
  assert.match(sent.at(-1).pollName,/启动 3 号机/);
  await handleIncoming(phone('menu','@bot'),ctx);
  const menu=sent.at(-1);
  assert.equal(await vote(menu,'启动 2 号机','other@lid'),null);
  assert.match(await vote(menu,'启动 2 号机'),/启动 2 号机/);

  await handleIncoming(phone('command','@bot 开启二号机'),ctx);
  const first=sent.at(-1);
  assert.match(first.pollName,/启动 2 号机/);
  await handleIncoming({...phone('modify','改成三号机'),hasQuotedMsg:true,getQuotedMessage:async()=>first},ctx);
  const revised=sent.at(-1);
  assert.match(revised.pollName,/启动 3 号机/);
  assert.match(await vote(first,'确认操作'),/已替换/);
  assert.match(await vote(revised,'确认操作',{_serialized:'42@lid'}),/申请已批准/);
  assert.equal(await vote(revised,'确认操作'),null);

  await handleIncoming({type:'chat',from:group,author:'other@lid',body:'停止二号机',id:{_serialized:'other'}},ctx);
  assert.match(await vote(sent.at(-1),'取消操作'),/已拒绝/);
});

test('两次自动发送交错回传，保留同文手机指令，重启后仍过滤自动消息',async t=>{
  const directory=mkdtempSync(join(tmpdir(),'bot-echo-'));
  t.after(()=>rmSync(directory,{recursive:true,force:true}));
  const path=join(directory,'group.sqlite');
  const plant=createPlant(path,new Set(),{live:true});
  const replies=[];
  const releases=[];
  const transport=groupMessages(plant,()=>new Promise(resolve=>releases.push(resolve)));
  const ctx={plant,group,selfIds,deliver:body=>replies.push(body),isAutomatic:transport.isAutomatic};
  const body='开启二号机';
  const sends=[transport.send(body),transport.send(body)];
  await Promise.resolve();
  const incoming=['out-a','manual','out-b'].map(id=>handleIncoming(phone(id,body),ctx));
  releases[1]({id:{_serialized:'out-b'}});
  releases[0]({id:{_serialized:'out-a'}});
  await Promise.all([...sends,...incoming]);
  assert.equal(replies.length,1);
  const reopened=createPlant(path,new Set(),{live:true});
  await handleIncoming(phone('out-a',body),{...ctx,plant:reopened,isAutomatic:undefined});
  assert.equal(replies.length,1);
});
