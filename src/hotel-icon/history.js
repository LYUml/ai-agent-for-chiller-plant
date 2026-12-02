import equipment from '../../kb/equipment.json' with {type:'json'};
import {createHash} from 'node:crypto';
import {openSync,closeSync,readSync,fstatSync} from 'node:fs';
import {join} from 'node:path';

export const hour=3600;
export const hkt=ts=>new Date((ts+8*hour)*1000).toISOString().slice(0,19).replace('T',' ');
export const fresh=(ts,now)=>ts<=now && now-ts<hour;
const units=[...equipment.WCC.large,...equipment.WCC.small];
export const number=(value,suffix='')=>Number.isFinite(value)?Number(value.toFixed(2))+suffix:'缺测';

function normalize(value){
  if(!Array.isArray(value) || !value.every(u=>units.includes(u)) || new Set(value).size!==value.length) return null;
  return [...value].sort();
}
export function transition(row){
  const actual=normalize(row.actual_on), target=normalize(row.recommended_on);
  if(!actual?.length || !target?.length) return {label:'组合缺失，需核实',start:[],stop:[]};
  const start=target.filter(u=>!actual.includes(u)),stop=actual.filter(u=>!target.includes(u));
  // At Hotel ICON WCC1–3 are large and WCC4 is small. Compare the two tiers explicitly.
  const large=list=>list.filter(u=>equipment.WCC.large.includes(u)).length;
  const delta=large(target)-large(actual) || target.length-actual.length;
  const label=delta>0?'增加容量':delta<0?'减少容量':start.length?'同容量轮换':'维持组合';
  return {label,start,stop};
}
export function describe(row){
  const change=transition(row);
  const list=v=>normalize(v)?.join('＋') || '待核实';
  return [`现场 ${list(row.actual_on)} → 建议 ${list(row.recommended_on)}（${change.label}）。`,
    ...[change.start.length?'待开 '+change.start.join('、'):null,change.stop.length?'待停 '+change.stop.join('、'):null].filter(Boolean),
    '实测负荷 '+number(row.load_kw,' kW')+'。供水设定：现场记录 '+number(row.field_chws_sp_c,'°C')+'，建议 '+number(row.recommended_chws_sp_c,'°C')+'。'].join('\n');
}

// The cursor and the rows it indexes commit together. A partial final line is retried.
export function refreshHistory(db,runtime,onNew){
  const path=join(runtime,'recommendation_history.jsonl');
  let fd;
  try{fd=openSync(path,'r');} catch(e){if(e.code==='ENOENT') return; throw e;}
  try{
    const stat=fstatSync(fd);
    const cursor=db.prepare('SELECT inode,offset FROM icon_cursor WHERE path=?').get(path);
    if(cursor?.inode===stat.ino && cursor.offset===stat.size) return;
    db.exec('BEGIN IMMEDIATE');
    try{
      const previous=db.prepare('SELECT * FROM icon_cursor WHERE path=?').get(path);
      const same=previous && previous.inode===stat.ino && stat.size>=previous.offset;
      let offset=same?previous.offset:0;
      const insert=db.prepare('INSERT OR IGNORE INTO icon_records(id,ts,payload) VALUES(?,?,?)');
      let newest;
      let invalid=0;
      while(offset<stat.size){
        const buffer=Buffer.alloc(Math.min(stat.size-offset,1024*1024));
        const count=readSync(fd,buffer,0,buffer.length,offset);
        const end=buffer.subarray(0,count).lastIndexOf(10);
        if(end<0){if(count===1024*1024) throw Error('Hotel ICON history line exceeds 1 MB');break;}
        for(const line of buffer.subarray(0,end).toString('utf8').split('\n')){
          if(!line.trim()) continue;
          let row;
          try{row=JSON.parse(line);}catch{invalid++;continue;}
          if(!Number.isSafeInteger(row?.ts) || row.ts<=0 || row.ts>=1e11){
            invalid++;continue;
          }
          const id='H'+row.ts+'-'+createHash('sha256').update(line.trim()).digest('hex').slice(0,10);
          if(insert.run(id,row.ts,line).changes && row.decision_kind!=='hold' && (!newest || row.ts>=newest.ts)) newest={...row,id};
        }
        offset+=end+1;
      }
      db.prepare('INSERT OR REPLACE INTO icon_cursor VALUES(?,?,?)').run(path,stat.ino,offset);
      if(invalid) console.warn('Skipped '+invalid+' invalid recommendation records.');
      if(previous && newest) onNew(newest);
      db.exec('COMMIT');
    }catch(e){db.exec('ROLLBACK');throw e;}
  }finally{closeSync(fd);}
}
