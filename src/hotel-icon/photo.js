import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {fileURLToPath} from 'node:url';

const exec=promisify(execFile);
const script=fileURLToPath(new URL('../../scripts/hotel-icon/apple_vision_ocr.swift',import.meta.url));
export function readSetpoint(rows){
  const values=new Set();
  for(const [i,row] of rows.entries()){
    const label=/\b(?:LCW|CHWST|LEAVING CHILLED WATER)\s*(?:SET\s*POINT|SP)\b/i.exec(row.text);
    if(!label || row.confidence<0.65) continue;
    let candidate=row.text.slice(label.index+label[0].length).trim();
    if(!candidate){
      const nearby=rows.filter((other,j)=>j!==i && other.x>row.x && Math.abs(other.y-row.y)<0.07 && other.confidence>=0.65);
      if(nearby.length!==1) continue;
      candidate=nearby[0].text;
    }
    const match=candidate.match(/^\s*[:=]?\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:°\s*C|C|°)?\s*$/i);
    if(match){
      const value=Number(match[1].replace(',','.'));
      if(value>=4 && value<=15) values.add(value);
    }
  }
  return values.size===1?[...values][0]:null;
}
export async function photoSetpoint(message){
  if(process.platform!=='darwin') return null;
  const media=await message.downloadMedia();
  if(!media?.mimetype?.startsWith('image/') || !media.data || media.data.length>16*1024*1024) return null;
  const dir=await mkdtemp(join(tmpdir(),'hotel-icon-'));
  try{
    const file=join(dir,'panel');
    await writeFile(file,Buffer.from(media.data,'base64'),{mode:0o600});
    const {stdout}=await exec('/usr/bin/swift',[script,file],{timeout:60000,maxBuffer:1024*1024});
    return readSetpoint(JSON.parse(stdout));
  }finally{await rm(dir,{recursive:true,force:true});}
}
