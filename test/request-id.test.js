import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createPlant} from '../src/plant.js';
import {draftId,requestIds} from '../src/request-id.js';
import {deliverReply} from '../src/outbox.js';

test('香港时间、四行正文、同分钟申请与改单有效期',t=>{
  let now=Date.parse('2026-12-02T04:49:17Z');
  t.mock.method(Date,'now',()=>now);
  const plant=createPlant(':memory:',new Set(),{live:true});
  let i=0;
  const ask=(text,quoted)=>plant.handle({id:String(i++),text,quoted,actor:'member',role:'approver'});
  const first=ask('ct1转ct2');
  const base='CT-SW-261202-1249';
  assert.equal(first,['[编号] '+base,'[申请] 切换冷却塔 CT1 → CT2','[依据] 工程师申请切换冷却塔','[时效] 10min · 12:59:17 截止'].join('\n'));
  now+=28000;
  const second=ask('CT3转CT4');
  assert.equal(draftId(second),base+'-02');
  const editSecond=ask('改成CT2',second);
  assert.equal(draftId(editSecond),base+'-02-R2');
  assert.equal(draftId(ask('改成CT1',editSecond)),base+'-02-R3');
  assert.match(ask('确认 '+base+'-02-R2'),/已替换/);
  const third=draftId(ask('CT4转CT2'));
  assert.equal(third,base+'-03');
  for(const suffix of ['-2','-R1','-R0','-02-R','-R2-X']){
    assert.deepEqual(requestIds(base+suffix),[]);
  }
  assert.match(ask('确认 '+third,first),/唯一/);
  assert.match(ask('确认 '+third.toLowerCase()),/已批准/);
  now+=97000;
  const edit=ask('改成CT3',first);
  assert.equal(draftId(edit),base+'-R2');
  assert.match(edit,/\[时效\] 7min55s · 12:59:17 截止$/);
  assert.equal(plant.proposalState(base),'已替换');
  now+=475000;
  assert.match(ask('确认',edit),/已过期/);
  now=Date.parse('2026-12-02T15:59:55Z');
  const late=ask('CT1转3');
  assert.match(late,/2026-12-03 00:09:55 截止/);
  now=Date.parse('2026-12-02T16:00:00Z');
  const overnight=ask('改成CT4',late);
  assert.equal(draftId(overnight),'CT-SW-261202-2359-R2');
  assert.match(overnight,/2026-12-03 00:09:55 截止/);
  for(const [text,code] of [['开一号机','WCC-ON'],['停3号机','WCC-OFF'],['CWP1转2','CWP-SW'],
    ['PCHWP5转6','PCHWP-SW'],['SCHWP2转3','SCHWP-SW']]){
    assert.equal(draftId(ask(text)),code+'-261203-0000');
  }
});

test('重启后同分钟仍有唯一编号，旧版待发申请仍可绑定投票',async t=>{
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
  const old='2026-12-02-124917-WCC-ON-02';
  db.prepare("INSERT INTO ops(id,unit,action,status,expires,reason) VALUES(?,1,'启动','待确认',?,'旧申请')").run(old,Math.floor(now/1000)+250);
  const revised=two.handle({id:'edit',text:'改成三号机 '+old,role:'approver'});
  assert.equal(draftId(revised),old+'-R2');
  const row=db.prepare('SELECT created,expires,replaces FROM ops WHERE id=?').get(draftId(revised));
  assert.equal(row.created,Math.floor(now/1000));
  assert.equal(row.expires,row.created+250);
  assert.equal(row.replaces,old);
  assert.match(two.handle({id:'yes',text:'确认 '+old+'-r2',role:'approver'}),/已批准/);
  db.close();
  const sent=[];
  const send=body=>{sent.push(body);return {id:{_serialized:'legacy'}};};
  await deliverReply(two,'[申请 · 操作编号：Sabcd1234] 停止 2 号机。',send,title=>title);
  assert.match(sent[1],/Sabcd1234/);
  assert.match(two.vote('legacy','确认','member'),/Sabcd1234.*已批准/);
});
