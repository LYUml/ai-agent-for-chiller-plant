import {spawnSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {dataDirectory} from '../src/storage.js';
import {createPlant} from '../src/plant.js';

const runtime=process.env.HOTEL_ICON_RUNTIME || join(dataDirectory,'hotel-icon');
const [task,...args]=process.argv.slice(2);
if(task==='replay'){
  const plant=createPlant(':memory:',new Set(),{hotelIcon:{runtime}});
  plant.refreshHotel();
  const reply=plant.handle({id:'replay',text:args.join(' ') || '最新策略',role:'viewer'});
  console.log(reply??'未识别查询。');
}else{
  const script=fileURLToPath(new URL('./hotel-icon/backend.py',import.meta.url));
  const venv=fileURLToPath(new URL('../.venv/bin/python',import.meta.url));
  const python=process.env.HOTEL_ICON_PYTHON || (existsSync(venv)?venv:'python3');
  const program=process.env.HOTEL_ICON_PROGRAM || fileURLToPath(new URL('../integrations/hotel_icon/control_online_recommend_email',import.meta.url));
  const entry=task==='tools'
    ? [fileURLToPath(new URL('./hotel-icon/tools.py',import.meta.url)),...args]
    : [script,task,'--runtime',runtime,'--program',program,'--assets',join(dataDirectory,'hotel-icon-assets'),...args];
  const child=spawnSync(python,entry,{stdio:'inherit',
    env:{...process.env,DYLD_FALLBACK_LIBRARY_PATH:[join(venv,'../../lib'),process.env.DYLD_FALLBACK_LIBRARY_PATH].filter(Boolean).join(':')} });
  if(child.error) throw child.error;
  process.exitCode=child.status??1;
}
