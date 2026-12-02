import test from 'node:test';
import assert from 'node:assert/strict';
import {addressedText,normalizeCommand} from '../src/mention.js';
test('only a native mention of this account admits group text',()=>{
  const self=['100@c.us','200@lid'];
  assert.equal(addressedText('@机器人 开机',[],self),null);
  assert.equal(addressedText('@300 开机',['300@lid'],self),null);
  assert.equal(addressedText('@200 查询 2 号机',['200@lid'],self),'查询 2 号机');
  assert.equal(addressedText('查询 2 号机 @100',['100@c.us'],self),'查询 2 号机');
  assert.equal(addressedText('@200',['200@lid'],self),'');
  assert.equal(addressedText('查询 2 号机@100',['200@lid'],self),'查询 2 号机');
  assert.equal(addressedText('@300 @100 查询',['300@lid','200@lid'],self),'@300  查询');
});

test('口语、繁体和设备别名按完整单机申请匹配',()=>{
  for(const text of ['加开一号机','麻煩幫我加開１號機！','唔該開一下 CH-1','再加开WCC1']){
    assert.equal(normalizeCommand(text),'启动 1 号机');
  }
  assert.equal(normalizeCommand('請關閉四號機'),'停止 4 号机');
  for(const text of ['不要加开一号机','一号机已开','加开一号机还是四号机？','加开11号机','加开CT1']){
    assert.equal(normalizeCommand(text),text);
  }
});
