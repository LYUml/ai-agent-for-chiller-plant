import {hkt} from './hotel-icon/history.js';

// The group database owns the namespace. Drafts are inserted in a write transaction.
export function nextRequestId(db,created,action,move){
  const timestamp=hkt(created).replace(' ','-').replaceAll(':','');
  const event=move?move.kind+'-SW':action==='启动'?'WCC-ON':'WCC-OFF';
  const base=timestamp+'-'+event;
  const exists=db.prepare('SELECT 1 FROM ops WHERE id=?');
  let id=base;
  for(let count=2;exists.get(id);count++){
    id=base+'-'+String(count).padStart(2,'0');
  }
  return id;
}

// Reject partial matches, including a bad sequence suffix on a valid first ID.
const pattern=/(?<![\w-])(?:\d{4}-\d{2}-\d{2}-\d{6}-(?:WCC-(?:ON|OFF)|(?:CT|CWP|PCHWP|SCHWP)-SW)(?:-\d{2,})?|S[0-9a-f]{8})(?![\w-])/gi;
export function requestIds(text){
  return (text.match(pattern)??[]).map(id=>/^s/i.test(id)?'S'+id.slice(1).toLowerCase():id.toUpperCase());
}
export function stripRequestIds(text){
  return text.replace(pattern,'').trim();
}
export function draftId(text){
  if(!/^\[(?:编号\]|(?:模拟|申请|仅审批) · 操作编号：)/.test(text)) return null;
  return requestIds(text.split('\n',1)[0])[0]??null;
}

export function formatDraft(id,label,reason,seconds){
  const minutes=Math.floor(seconds/60);
  const duration=(minutes?minutes+'min':'')+(seconds%60?seconds%60+'s':'');
  return ['[编号] '+id,'[申请] '+label,'[依据] '+reason.replace(/\s+/gu,' ').trim(),'[时效] '+(duration||'0s')].join('\n');
}
