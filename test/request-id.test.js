import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createPlant} from '../src/plant.js';
import {draftId,requestIds} from '../src/request-id.js';
import {deliverReply} from '../src/outbox.js';

test('香港时间、四行正文、同秒并发申请与改单有效期',t=>{
  let now=Date.parse('2026-12-02T04:49:17Z');
  t.mock.method(Date,'now',()=>now);
  const plant=createPlant(':memory:',new Set(),{live:true});
  let i=0;
  const ask=(text,quoted)=>plant.handle({id:String(i++),text,quoted,actor:'member',role:'approver'});
  const first=ask('ct1转ct2');
  const base='2026-12-02-124917-CT-SW';
  assert.equal(first,['[编号] '+base,'[申请] 切换冷却塔 CT1 → CT2','[依据] 工程师申请切换冷却塔','[时效] 10min'].join('\n'));
  assert.equal(draftId(ask('CT3转CT4')),base+'-02');
  const third=draftId(ask('CT4转CT2'));
  assert.equal(third,base+'-03');
  assert.deepEqual(requestIds(base+'-2'),[]);
  assert.match(ask('确认 '+third,first),/唯一/);
  assert.match(ask('确认 '+third.toLowerCase()),/已批准/);
  now+=125000;
  const edit=ask('改成CT3',first);
  assert.equal(draftId(edit),'2026-12-02-125122-CT-SW');
  assert.match(edit,/\[时效\] 7min55s$/);
  assert.equal(plant.proposalState(base),'已替换');
  now+=475000;
  assert.match(ask('确认',edit),/已过期/);
  now=Date.parse('2026-12-02T16:00:00Z');
  for(const [text,code] of [['开一号机','WCC-ON'],['停3号机','WCC-OFF'],['CWP1转2','CWP-SW'],
    ['PCHWP5转6','PCHWP-SW'],['SCHWP2转3','SCHWP-SW']]){
    assert.equal(draftId(ask(text)),'2026-12-03-000000-'+code);
  }
});

test('重启后同秒仍有唯一编号，旧版待发申请仍可绑定投票',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'request-id-'));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const file=join(dir,'group.sqlite');
  const now=Date.now();
  t.mock.method(Date,'now',()=>now);
  const open=()=>createPlant(file,new Set(),{live:true});
  const one=open();
  const id=draftId(one.handle({id:'a',text:'开2号机',role:'approver'}));
  const two=open();
  assert.equal(draftId(two.handle({id:'b',text:'开1号机',role:'approver'})),id+'-02');
  const db=new DatabaseSync(file);
  db.exec("INSERT INTO ops(id,unit,action,status,expires,reason) VALUES('Sabcd1234',2,'停止','待确认',unixepoch()+600,'旧申请')");
  db.close();
  const sent=[];
  const send=body=>{sent.push(body);return {id:{_serialized:'legacy'}};};
  await deliverReply(two,'[申请 · 操作编号：Sabcd1234] 停止 2 号机。',send,title=>title);
  assert.match(sent[1],/Sabcd1234/);
  assert.match(two.vote('legacy','确认','member'),/Sabcd1234.*已批准/);
});
