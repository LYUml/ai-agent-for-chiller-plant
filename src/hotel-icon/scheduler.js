import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const project=fileURLToPath(new URL('../../',import.meta.url));
export function startHotelAnalytics(){
  const children=new Map();
  const run=()=>{
    for(const task of ['recommend','warnings','towers']){
      if(children.has(task)) continue;
      const child=spawn(process.execPath,['--env-file-if-exists=.env','--env-file-if-exists=.influx.env','scripts/hotel-icon.js',task,'--scheduled'],{
        cwd:project,stdio:['ignore','inherit','inherit'],detached:true
      });
      children.set(task,child);
      child.on('error',e=>console.error('Hotel ICON '+task,e.message));
      child.on('close',()=>children.delete(task));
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
