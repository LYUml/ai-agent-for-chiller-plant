import {hkt} from './hotel-icon/history.js';

// Each group allocates IDs inside the same write transaction as the draft.
export function nextRequestId(db,created,action,move,previousId){
  if(previousId){
    // Only the active version can be replaced. Keep its original minute and sequence.
    const revision=/-R(\d+)$/.exec(previousId);
    return revision
      ? previousId.slice(0,revision.index)+'-R'+(Number(revision[1])+1)
      : previousId+'-R2';
  }
  const event=move?move.kind+'-SW':action==='启动'?'WCC-ON':action==='停止'?'WCC-OFF':action;
  return allocateId(created,event,db.prepare('SELECT 1 FROM ops WHERE id=?'));
}

// Callers hold the group write transaction until the new record has been saved.
export function allocateId(created,event,exists){
  const local=hkt(created);
  const date=local.slice(2,10).replaceAll('-','');
  const minute=local.slice(11,16).replace(':','');
  const base=[event,date,minute].join('-');
  let id=base;
  for(let count=2;exists.get(id);count++){
    id=base+'-'+String(count).padStart(2,'0');
  }
  return id;
}

// Keep legacy IDs addressable, including edits to outstanding legacy requests.
const event=/(?:WCC-(?:ON|OFF|SW|SET|SEQ)|(?:CT|CWP|PCHWP|SCHWP)-(?:SW|ON|OFF))/.source;
const minuteId=event+/-\d{6}-\d{4}/.source;
const secondId=/\d{4}-\d{2}-\d{2}-\d{6}-/.source+event;
const pattern=new RegExp(
  String.raw`(?<![\w-])(?:(?:${minuteId}|${secondId})(?:-\d{2,})?|S[0-9a-f]{8})(?:-R(?:[2-9]|[1-9]\d+))?(?![\w-])`, 'gi'
);
export function requestIds(text){
  return (text.match(pattern)??[]).map(id=>
    id.toUpperCase().replace(/^S([0-9A-F]{8})(?=-|$)/,(_,hex)=>'S'+hex.toLowerCase())
  );
}
export function stripRequestIds(text){
  return text.replace(pattern,'').trim();
}
export function draftId(text){
  if(!/^\[(?:编号\]|(?:模拟|申请|仅审批) · 操作编号：)/.test(text)) return null;
  return requestIds(text.split('\n',1)[0])[0]??null;
}

export function formatDraft(id,label,reason,created,expires){
  const seconds=Math.max(0,expires-created);
  const minutes=Math.floor(seconds/60);
  const duration=(minutes?minutes+'min':'')+(seconds%60?seconds%60+'s':'');
  const end=hkt(expires);
  // A revision made after midnight still carries the original request's date.
  const dateInId=id.match(/^[A-Z]+-[A-Z]+-(\d{6})-/)?.[1];
  const sameDay=dateInId?dateInId===end.slice(2,10).replaceAll('-',''):hkt(created).slice(0,10)===end.slice(0,10);
  const deadline=sameDay?end.slice(11):end;
  return ['[编号] '+id,'[申请] '+label,'[依据] '+reason.replace(/\s+/gu,' ').trim(),
    '[时效] '+(duration||'0s')+' · '+deadline+' 截止'].join('\n');
}
