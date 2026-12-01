import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {resolvePlantReply} from '../src/influx.js';

test('live status and reports use telemetry; approvals record a decision without execution',async()=>{
  const plant=createPlant(':memory:',new Set(),{live:true});
  let i=0;
  const ask=(text,quoted)=>plant.handle({id:String(++i),text,quoted,operator:true});
  const read=async unit=>'real power '+unit;
  assert.match(await resolvePlantReply(ask('查询 3 号机'),read),/real power 3/);
  assert.match(await resolvePlantReply(ask('报告'),read),/real power 2\nreal power 3/);
  const proposal=ask('启动 2 号机');
  assert.match(ask('确认',proposal),/已批准.*未下发/);
  assert.match(ask('确认',proposal),/已批准（未执行）/);
});
