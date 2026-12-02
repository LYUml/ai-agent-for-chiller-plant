import {copyFileSync, readdirSync, existsSync, mkdirSync, linkSync, mkdtempSync, rmSync} from 'node:fs';
import {resolve, join} from 'node:path';
import {dataDirectory} from '../src/storage.js';

const supplied=resolve(process.argv[2]??'.');
const state=join(supplied,'hotel_icon_state_no_whatsapp_login_20261201','control_online_recommend_email','runtime');
const source=existsSync(state)?state:supplied;
const program=join(supplied,'hotel_icon_program_20261201','control_online_recommend_email');
if(!source || !existsSync(join(source,'recommendation_history.jsonl')))
  throw Error('Provide the source runtime directory containing recommendation_history.jsonl');
const destination=join(dataDirectory,'hotel-icon');
mkdirSync(destination,{recursive:true,mode:0o700});
if(existsSync(program)){
  const assets=join(dataDirectory,'hotel-icon-assets');
  mkdirSync(assets,{recursive:true,mode:0o700});
  // Archive earlier model versions privately for rollback without activating them.
  const models=join(program,'models');
  for(const name of readdirSync(models,{recursive:true})){
    if(!name.includes('.pkl') || /^XGB_(1h_4pts|24h_96pts)_Load_Forecast_HK\.pkl$/.test(name)) continue;
    const copy=join(assets,'model-archive',name);
    mkdirSync(join(copy,'..'),{recursive:true,mode:0o700});
    if(!existsSync(copy)) copyFileSync(join(models,name),copy,1);
  }
  for(const [name,input] of [
    ['control_period_log.xlsx',join(source,'../../control_effect_analysis/control_period_log.xlsx')],
    ['online_config.json',join(source,'online_config.json')]
  ]){
    if(existsSync(input) && !existsSync(join(assets,name))) copyFileSync(input,join(assets,name),1);
  }
  for(const name of ['required_point.xlsx','models/XGB_1h_4pts_Load_Forecast_HK.pkl','models/XGB_24h_96pts_Load_Forecast_HK.pkl']){
    const output=join(assets,name.split('/').at(-1));
    if(existsSync(output)) continue;
    const staging=mkdtempSync(join(assets,'.import-'));
    try{copyFileSync(join(program,name),join(staging,'asset'));linkSync(join(staging,'asset'),output);}
    catch(error){if(error.code!=='EEXIST') throw error;}
    finally{rmSync(staging,{recursive:true,force:true});}
  }
}
for(const name of ['recommendation_history.jsonl','warning_state.json','cooling_tower_monitor_state.json','pump_rotation_state.json','cwp_rotation_state.json','last_command.json']){
  if(!existsSync(join(destination,name)) && existsSync(join(source,name))){
    // Publish complete snapshots even when a reader is refreshing concurrently.
    const staging=mkdtempSync(join(destination,'.import-'));
    try {
      copyFileSync(join(resolve(source),name),join(staging,name));
      linkSync(join(staging,name),join(destination,name));
    } catch(error){if(error.code!=='EEXIST') throw error;} finally {rmSync(staging,{recursive:true,force:true});}
  }
}
console.log('已导入 Hotel ICON 运行快照：'+destination);
