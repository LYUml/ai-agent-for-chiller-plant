// Local-only replay of a WhatsApp text export. No model, equipment or chat connection.
import {readFileSync} from 'node:fs';
import {join} from 'node:path';
import {dataDirectory} from '../src/storage.js';
import {createPlant} from '../src/plant.js';
import {handleIncoming} from '../src/incoming.js';
import {draftId} from '../src/request-id.js';
import {deliverReply} from '../src/outbox.js';
import {reportAlias} from '../src/field-language.js';

function parseExport(raw){
  const rows=[];
  for(const line of raw.replace(/[\u200e\u200f\ufeff]/g,'').split(/\r?\n/)){
    const match=line.match(/^\[([^\]]+\d:\d{2}:\d{2})\]\s*(.*)$/);
    if(match){
      const separator=match[2].indexOf(':');
      rows.push({body:separator<0?'':match[2].slice(separator+1).trim()});
    }else if(rows.length) rows.at(-1).body+='\n'+line;
  }
  return rows;
}

const input=process.argv[2];
if(!input) throw Error('Provide an exported _chat.txt or a local array of messages.');
const raw=readFileSync(input,'utf8');
const rows=input.endsWith('.json')?JSON.parse(raw):parseExport(raw);
if(!rows.length) throw Error('No matching WhatsApp timestamps.');
const runtime=process.env.HOTEL_ICON_RUNTIME||join(dataDirectory,'hotel-icon');
const plant=createPlant(':memory:',new Set(),{live:true,hotelIcon:{runtime}});
plant.refreshHotel();
const summary={records:rows.length,approvalPolls:0,selectionPolls:0,textReplies:0,legacyIds:0,matchedCombinations:0,errors:0};
const legacy=new Set();
let counter=0;
const log=console.log;
console.log=()=>{};
console.error=()=>{summary.errors++;};
for(const row of rows){
  const body=row.body.replace(/图像已忽略|<这条消息已经过编辑>|<附加：.*?\.jpg>/gu,'').trim();
  const id=body.match(/#CHILLER-\d{8}-\d{4}/)?.[0];
  if(id && !legacy.has(id)){
    const before=body.match(/(?:当前运行|當前冷機運行組合)[：:]([^\n]+)/);
    const target=body.match(/(?:建议运行|AI推薦冷機組合)[：:]([^\n]+)/);
    if(before && target){
      legacy.add(id);
      const units=text=>(text.match(/WCC[1-4]/g)??[]).sort().join('＋');
      const history=plant.handle({id:'archive:'+id,text:reportAlias(id),role:'viewer'});
      if(history?.includes('现场 '+units(before[1])+' → 建议 '+units(target[1])+'（')) summary.matchedCombinations++;
    }
  }
  if(!body||row.bot || (row.type && row.type!=='chat')) continue;
  // Avoid any live point reads. Their deferred replies are checked separately.
  if(/influxdb|现场点位|現場點位/iu.test(body)) continue;
  const outputs=[];
  const send=content=>{
    outputs.push(content);
    const msg={id:{_serialized:'reply'+ ++counter}};
    plant.rememberOutgoing(msg.id._serialized);
    return msg;
  };
  await handleIncoming({type:'chat',from:'g',author:'member',id:{_serialized:'input'+ ++counter},body},{
    plant,group:'g',aiEnabled:false,sendGroup:send,
    sendModePoll:()=>send({menu:true}),sendRequestPoll:()=>send({menu:true}),
    deliver:reply=>deliverReply(plant,reply,send,title=>({title}))
  });
  const approvals=outputs.filter(o=>o.title);
  if(approvals.length){
    summary.approvalPolls++;
    if(approvals.length!==1 || draftId(approvals[0].title)!==draftId(outputs[0]) || id) summary.errors++;
  }else if(outputs.some(o=>o.menu)) summary.selectionPolls++;
  else if(outputs.length) summary.textReplies++;
}
summary.legacyIds=legacy.size;
log(summary);
if(summary.errors || summary.legacyIds!==summary.matchedCombinations) process.exitCode=1;
