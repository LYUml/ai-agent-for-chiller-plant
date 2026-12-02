import {draftId} from '../src/request-id.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadAccess} from '../src/access.js';
import {createPlant} from '../src/plant.js';
import {handleIncoming} from '../src/incoming.js';

test('三个模拟群账号：查看、申请、独立审批和重复票',async()=>{
  const access=loadAccess({SECOND_APPROVAL_ACTIONS:'stop',VIEWER_IDS:'reader',OPERATOR_IDS:'operator',APPROVER_IDS:'lead'});
  const plant=createPlant(':memory:',access.secondApproval);
  let seq=0;
  async function chat(author,body){
    let reply;
    await handleIncoming({type:'chat',from:'group',author,body:'@99 '+body,
      mentionedIds:['99@lid'],id:{_serialized:String(++seq)}},{
      plant,group:'group',roleFor:access.roleFor,selfIds:['99@lid'],deliver:text=>{reply=text;}
    });
    return reply;
  }
  const vote=(poll,actor)=>plant.vote(poll,'确认',actor,access.roleFor(actor));
  const id=draftId;
  assert.match(await chat('reader','查询 3 号机'),/停机/);
  assert.match(await chat('reader','启动 3 号机'),/需要操作权限或审批权限/);
  assert.match(await chat('operator','改到完全权限'),/审批权限/);
  await chat('lead','改到完全权限');
  const start=id(await chat('operator','启动 3 号机'));
  assert.match(await chat('operator','确认 '+start),/模拟后台已接收/);
  const stop=id(await chat('operator','停止 3 号机'));
  plant.bindPoll('stop',stop);
  assert.match(await chat('operator','确认 '+stop),/需要/);
  assert.equal(vote('stop','reader'),null);
  assert.equal(vote('stop','operator'),null);
  assert.match(await chat('reader','查询 3 号机'),/运行/);
  assert.match(vote('stop','lead'),/模拟后台已接收/);
  assert.equal(vote('stop','lead'),null);
  assert.match(await chat('reader','报告'),/3 号机停机.*命令 2 条/);
  const own=id(await chat('lead','停止 2 号机'));
  assert.match(await chat('lead','确认 '+own),/需要/);
});

test('工作规则可反转，申请与修改人均不可自批；账号别名共享身份',async()=>{
  const access=loadAccess({APPROVER_IDS:'1@c.us,2@lid',SECOND_APPROVAL_ACTIONS:'start'});
  await access.resolveAccounts(async()=>[{lid:'1@lid'}]);
  assert.equal(access.canonical('1@c.us'),'1@lid');
  assert.equal(access.roleFor('1@lid'),'approver');
  const plant=createPlant(':memory:',access.secondApproval);
  let i=0;
  const ask=(actor,text,quoted)=>plant.handle({id:String(++i),actor:access.canonical(actor),role:access.roleFor(actor),text,quoted});
  const proposal=ask('1@c.us','启动 2 号机');
  assert.match(ask('1@lid','确认',proposal),/需要/);
  const modified=ask('2@lid','改成 3 号机',proposal);
  for(const actor of ['1@lid','2@lid']) assert.match(ask(actor,'确认',modified),/需要/);
  assert.equal(loadAccess({SECOND_APPROVAL_ACTIONS:''}).secondApproval.size,0);
  assert.throws(()=>loadAccess({SECOND_APPROVAL_ACTIONS:'typo'}));
});
