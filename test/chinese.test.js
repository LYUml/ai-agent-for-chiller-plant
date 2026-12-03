import test from 'node:test';
import assert from 'node:assert/strict';
import {groupMessages} from '../src/group-messages.js';
import {handleGroupVote} from '../src/incoming.js';

test('群組發送繁體投票並接受新舊選項',async()=>{
  class Poll {
    pollName='确认申请 WCC2';
    pollOptions=[{name:'确认操作',localId:0}];
  }
  const plant={rememberOutgoing(){},vote:(_,choice)=>choice};
  const group=groupMessages(plant,async poll=>{
    assert.ok(poll instanceof Poll);
    assert.equal(poll.pollName,'確認申請 WCC2');
    assert.deepEqual(poll.pollOptions,[{name:'確認操作',localId:0}]);
    return {id:{_serialized:'p'}};
  });
  await group.send(new Poll());
  for(const name of ['確認操作','确认操作']){
    assert.equal(await handleGroupVote({voter:'a',selectedOptions:[{name}]},'p',
      {plant,actorFor:x=>x,roleFor:()=> 'approver'}),'确认');
  }
});
