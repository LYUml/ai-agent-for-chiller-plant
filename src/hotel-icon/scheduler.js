import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const project=fileURLToPath(new URL('../../',import.meta.url));
export function startHotelAnalytics(group,plant){
  let syncedWater=0;
  const children=new Map();
  const run=()=>{
    const jobs=['recommend','warnings','towers'];
    const water=plant.waterSequence();
    if(water>syncedWater) jobs.push('water-log');
    for(const task of jobs){
      if(children.has(task)) continue;
      const args=task==='water-log'?['tools',task]:[task,'--scheduled'];
      const child=spawn(process.execPath,['--env-file-if-exists=.env','--env-file-if-exists=.influx.env','scripts/hotel-icon.js',...args],{
        cwd:project,env:{...process.env,TEST_GROUP_ID:group},stdio:['ignore','inherit','inherit'],detached:true
      });
      children.set(task,child);
      child.on('error',e=>console.error('Hotel ICON '+task,e.message));
      child.on('close',code=>{
        if(task==='water-log' && code===0) syncedWater=water;
        children.delete(task);
      });
    }
  };
  run();
  const timer=setInterval(run,5*60000);
  return ()=>{
    clearInterval(timer);
    for(const child of children.values()){
      try{process.kill(-child.pid,'SIGTERM');}catch(e){if(e.code!=='ESRCH') console.error(e.message);}
    }
  };
}
