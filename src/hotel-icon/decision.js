import {readFileSync} from 'node:fs';
import {join} from 'node:path';
import {equipment,smallAlias,largeAlias,canonicalDevices} from '../mention.js';
import {transition,hkt,fresh,hour,number} from './history.js';

const question=/怎[么麼]|點會|点会|乜解|[开開]唔[开開]好|[为為][啥何]|[为為][什甚]麼|为什么|[点點]解|[咩乜]原因|原因|要唔要|使唔使|需唔需要|可唔可以(?![幫帮])|有[冇无無]需要|要不要|有必要|應唔應該|\b(?:why|how come|do we need|should we)\b/iu;
const demand=/[开開停加減减起轉转]|投[入用]|行|冷量|[负負]荷|\b(?:add(?:ed|ing)?|start(?:ed|ing)?|run|running|stop(?:ped)?|switch|bring|use|on|off|online)\b/iu;

export function decisionQuestion(text){
  const phrase=canonicalDevices(text);
  const feasibility=/(?:可以|能不能|能否|可否|得唔得|可唔可以|\b(?:can we|could we|is it possible)\b)/iu.test(phrase) &&
    /(?:[转轉换換]|[单單][开開]|只[开開]|[运運]行|\b(?:switch|swap|run)\b)/iu.test(phrase) &&
    /[嗎吗?？]|能不能|能否|得唔得|可唔可以|\b(?:can we|could we|is it possible)\b/iu.test(phrase);
  const general=/(?:推荐|推薦|建[议議]|策略|咁[样樣]行|[这這][样樣][运運]行|recommend|strategy)/iu.test(phrase);
  if(!feasibility && !question.test(phrase)) return null;
  if(!general && !feasibility && !demand.test(phrase) && !smallAlias.test(phrase) && !largeAlias.test(phrase)) return null;
  if(/(?:CT|CWP|SCHWP|PCHWP)\d/i.test(phrase)) return null;
  const small=smallAlias.test(phrase),large=largeAlias.test(phrase);
  const specified=phrase.match(/WCC[1-4](?!\d)/g)??[];
  if(!general && !small && !large && !specified.length) return null;
  const day=phrase.match(/\d{4}-\d{2}-\d{2}/)?.[0];
  const time=phrase.match(/\b([0-2]?\d):([0-5]\d)\b/);
  if((small && large) || (specified.length && (small || large) &&
     specified.some(n=>!(small?equipment.WCC.small:equipment.WCC.large).includes(n))))
    return {error:'请明确要问哪台机组。小机是 WCC4，大机是 WCC1–3。'};
  const names=specified.length?[...new Set(specified)]:small?equipment.WCC.small:large?equipment.WCC.large:[];
  const english=!/\p{Script=Han}/u.test(phrase);
  if(feasibility){
    if(day || time || /明天|聽日|听日|明晚|tomorrow/i.test(phrase))
      return {error:english?'Please specify now or tonight for a capacity comparison.':'当前冷量比较支持现在或今晚，请明确时段。'};
    const tonight=/今晚|今天晚上|今日晚上|夜晚|tonight|this evening/i.test(phrase);
    const target=specified.at(-1)??(small?equipment.WCC.small[0]:null);
    return {feasibility:true,english,tonight,target};
  }
  const stop=/停|[关關]|熄|\bstop(?:ped)?\b/iu.test(phrase);
  return {names,stop,small,large,english,day,minute:time?Number(time[1])*60+Number(time[2]):null,
    offset:/昨日|昨天|琴日|尋日|寻日|yesterday/i.test(phrase)?-1:/聽日|听日|明天|tomorrow/i.test(phrase)?1:0};
}

// Only explain a recorded policy when the final combination supports its direction.
const reasons={
  downshift_large_small_confirmed:['已确认符合一大一小组合的减机条件','Confirmed downshift from large plus small'],
  downshift_two_large_confirmed:['已确认符合两台大机的减机条件','Confirmed downshift from two large chillers'],
  downshift_two_large_night_immediate:['夜间已满足两台大机的即时减机条件','Nighttime conditions allow an immediate downshift'],
  hold_cool_soft_capacity_water_pressure_required:['凉爽天气下仍需水温信号确认供冷压力，维持当前组合','Awaiting water-temperature confirmation of capacity pressure'],
  hold_hot_large_small:['炎热天气下维持一大一小运行','Keep one large and one small chiller in hot weather'],
  hold_morning_two_large:['早间策略要求维持两台大机','Keep two large chillers during the morning period'],
  hold_one_large_capacity_waiting_temperature_pressure:['等待水温读数确认单台大机的供冷压力','Waiting for water-temperature confirmation of single-chiller capacity pressure'],
  hold_tier_replace_unavailable_unit:['有机组不可用，更换机组并维持原容量档','Replace an unavailable unit while maintaining capacity'],
  upshift_cool_soft_capacity_chwr:['凉爽天气下超过软容量阈值，回水温度也显示供冷压力','Soft capacity threshold and return-water conditions support an upshift'],
  upshift_cool_soft_capacity_rapid_rise:['凉爽天气下超过软容量阈值，回水温度快速上升','Soft capacity threshold exceeded and return temperature rising rapidly'],
  upshift_hot_direct_chwr:['炎热天气下回水温度触发加机条件','Hot-weather return temperature triggered an upshift'],
  upshift_hot_early_warning:['炎热天气下触发供冷预警，提前增加容量','Hot-weather early warning triggered an upshift'],
  upshift_large_small_night_load_and_chwr:['夜间负荷与回水温度均达到一大一小组合的加机条件','Night load and return temperature triggered an upshift'],
  upshift_large_small_period_threshold:['负荷达到当前时段一大一小组合的加机阈值','Load reached the staging threshold for this period'],
  upshift_one_large_temperature_pressure:['水温显示单台大机供冷有压力，需要增加容量','Water temperatures indicate single-chiller capacity pressure'],
  upshift_mild_weather_immediate:['温和天气下，风险负荷超出一台大机的容量档，回水偏高或升温过快','Mild-weather rule: risk load exceeded the one-large tier and return water was high or rising quickly'],
  upshift_mild_weather_lower_unavailable:['回水偏高，无法先降低供水设定','Return water was high and lowering the setpoint was unavailable'],
  hold_mild_weather_lower_chwst_first:['先降低供水设定再复核','Lower the setpoint and reassess'],
  hold_mild_weather_one_large:['维持一台大机的容量档','Keep the one-large tier'],
  hold_tier_minimum_4h:['仍在四小时容量档保持期','Four-hour tier hold'],
  hold_degraded_chwr_blocks_downshift:['回水数据质量不足，暂缓降档','Return-water quality blocked a downshift'],
  hold_terminal_temperature_near_upper_limit:['末端温度接近上限','Room temperature near upper limit'],
  hold_missing_downshift_input:['缺少降档所需的输入','Missing inputs for a downshift'],
  hold_current_tier:['维持当前容量档','Keep current tier']
};
export function policyReason(row,english=false){
  const reason=row.staging_reason;
  const change=transition(row);
  if(!reason && row.decision_kind!=='hold') return english?'Reason unavailable':'未保存分档原因';
  if(row.decision_kind==='hold') return english?'Between hourly decisions':'本次为整点间维持记录';
  if(reason?.startsWith('upshift_') && change.label!=='增加容量' ||
     reason?.startsWith('downshift_') && !reason.startsWith('downshift_confirm') && change.label!=='减少容量')
    return english?'Tier reason and final target differ':'分档原因与最终组合不一致';
  const votes=/^downshift_confirm_(\d+)_of_(\d+)$/.exec(reason??'');
  if(votes) return english?'Downshift confirmation '+votes[1]+'/'+votes[2]:'正在确认减机条件，已满足 '+votes[1]+'／'+votes[2]+' 次';
  return reasons[reason]?.[Number(english)] ?? reason ?? (english?'Reason unavailable':'未保存分档原因');
}

export function explainDecision(db,query,now,runtime){
  if(query.feasibility) return assessFeasibility(query,now,runtime);
  const {english,names,offset,minute}=query;
  const say=(zh,en)=>english?en:zh;
  const date=query.day??hkt(now+offset*24*hour).slice(0,10);
  const start=Date.parse(date+'T00:00:00+08:00')/1000;
  if(!Number.isFinite(start) || hkt(start).slice(0,10)!==date || minute>=1440)
    return say('请核对香港日期和时间。','Check the Hong Kong date and time.');
  const end=Math.min(now,start+(minute==null?24*hour:(minute+1)*60)-1);
  const rows=db.prepare('SELECT payload,id FROM icon_records WHERE ts BETWEEN ? AND ? ORDER BY ts,rowid')
    .all(start,end).map(r=>({...JSON.parse(r.payload),id:r.id}));
  const subject=(query.small?say('小机 ','Small chiller '):query.large?say('大机 ','Large chillers '):'')+names.join('/');
  const heading=[date,'HKT',subject].filter(Boolean).join(' · ');
  if(!rows.length) return heading+'\n'+say('此时段没有策略记录，无法判断原因。','No decision records for this period.');
  const stamp=r=>hkt(r.ts).slice(11);
  const valid=rows.filter(r=>transition(r).label!=='组合缺失，需核实');
  const observed=valid.at(-1);
  if(!observed) return heading+'\n'+say('组合缺测，无法判断。','No valid equipment combinations.');
  const decisions=valid.filter(r=>r.decision_kind!=='hold');
  const mode=query.stop?'stop':'start';
  const changes=decisions.filter(r=>transition(r)[mode].some(name=>names.includes(name)));
  const latest=decisions.at(-1);
  const relevant=changes.at(-1)??latest;
  if(!relevant) return heading+' · '+say('此时段只有维持记录。','Only hold records in this period.');
  const result=explainRow(relevant,observed,english);
  if(names.length && !changes.length)
    result.conclusion=subject+say(' 未见'+(query.stop?'停机':'加开')+'建议。',' · No '+mode+' recommendation. ')+result.conclusion;
  if(changes.length && english) result.conclusion='Last recommendation to '+mode+': '+result.conclusion;
  if(latest!==relevant && latest.recommended_on.join()!==relevant.recommended_on.join())
    result.basis+=' · '+stamp(latest)+say(' 后续目标 ',' later target ')+latest.recommended_on.join('＋')+' · '+policyReason(latest,english);
  if(rows.at(-1)!==observed) result.basis+=say(' 更晚记录的组合缺测。',' Later combinations missing.');
  if(!fresh(observed.ts,now)) result.source+=say('（历史快照）',' (historical)');
  for(const name of names){
    if(observed.chiller_fault?.[name]===1 || observed.chiller_available?.[name]===0)
      result.basis+=' '+name+say(' 当次记录为故障或不可用。',' marked faulty or unavailable.');
  }
  if(changes.length && !query.stop && names.some(n=>relevant.recommended_on.includes(n)&&!observed.actual_on.includes(n)))
    result.conclusion+=say('现场未运行的原因，现有记录无法确认。',' The records do not establish why the equipment was off.');
  return result;
}

const kw=n=>Math.round(n).toLocaleString('en-US');
export function explainRow(row,observed=row,english=false){
  const say=(zh,en)=>english?en:zh;
  const goal=row.recommended_on?.join('＋')||say('缺测','unknown');
  const actual=observed.actual_on?.join('＋')||say('缺测','unknown');
  const change=transition(row);
  const additions=change.start.map(name=>equipment.WCC.small.includes(name)?'小机 '+name:name);
  const actions=[additions.length?'加开 '+additions.join('、'):null,change.stop.length?'停用 '+change.stop.join('、'):null].filter(Boolean);
  const stamp=observed.ts===row.ts?'':hkt(observed.ts)+' ';
  const conclusion=say('建议组合 '+goal+(actions.length?'（'+actions.join('，')+'）':'')+'。'+stamp+'现场记录 '+actual+'。',
    'Recommended '+goal+'. '+stamp+'Observed '+actual+'.');
  const power=value=>Number.isFinite(value)?kw(value)+' kW':say('缺测','unavailable');
  const basis=[say('冷负荷 ','Load ')+power(row.load_kw),say('未来两小时预测峰值 ','2h forecast peak ')+power(row.forecast_2h_peak_kw),
    say('回水 ','Return water ')+(Number.isFinite(row.chwr_c)?number(row.chwr_c,'°C'):say('缺测','unavailable')),
    policyReason(row,english)].join(' · ');
  const source=say('Hotel ICON 现场点位、负荷预测及机组分档规则','Hotel ICON telemetry, forecast and staging policy')+' · '+hkt(row.ts)+' HKT';
  const inputs=say('峰值取自该次策略保存的两小时预测。冷负荷和回水取自当次现场记录。','The two-hour peak comes from the saved decision. Load and return water come from site readings.');
  return {conclusion,basis,source,detail:{inputs,plan:row.id,observation:observed.id,model:row.prediction_source}};
}

// Compare the requested single-unit scenario with a bounded, complete forecast.
// This is a capacity comparison, never a command or dispatch approval.
function assessFeasibility(query,now,runtime){
  const say=(zh,en)=>query.english?en:zh;
  if(!query.target) return say('请写明目标机组编号。','Which chiller is the target?');
  let record;
  try{record=JSON.parse(readFileSync(join(runtime,'last_command.json'),'utf8'));}
  catch{return say('缺少预测记录，无法判断。','Forecast unavailable.');}
  if(!Number.isSafeInteger(record?.ts) || !Array.isArray(record.load_pred_24h_times_utc) ||
     !Array.isArray(record.load_pred_24h_seq_kw)) return say('预测数据不完整。','Incomplete forecast data.');
  const source=hkt(record.ts)+' HKT';
  if(!fresh(record.ts,now)) return source+say(' 的预测已过期，需重新核对。',' forecast is stale.');
  const midnight=Date.parse(hkt(now).slice(0,10)+'T00:00:00+08:00')/1000;
  const start=query.tonight?Math.max(now,midnight+18*hour):now;
  const end=query.tonight?midnight+24*hour:now+2*hour;
  const times=record.load_pred_24h_times_utc??[];
  const values=record.load_pred_24h_seq_kw??[];
  const samples=times.map((t,i)=>({ts:Date.parse(t)/1000,kw:values[i]})).filter(p=>p.ts>=start && p.ts<end);
  if(!samples.length || samples[0].ts-start>901 || end-samples.at(-1).ts>901 ||
     samples.some((p,i)=>!Number.isFinite(p.kw)||p.kw<=0||(i && Math.abs(p.ts-samples[i-1].ts-900)>1)))
    return source+say(' 的预测未完整覆盖所问时段，无法判断。',' forecast does not cover this interval.');
  const target=query.target;
  const cap=equipment.WCC.nominalKw[target];
  const loads=samples.map(s=>s.kw);
  const peak=Math.max(...loads);
  const interval=hkt(start).slice(11,16)+'–'+(end===midnight+24*hour?'24:00':hkt(end).slice(11,16));
  const conclusion=peak>cap
    ?say('若只运行 '+target+'，预计冷量不足。','Running '+target+' alone would not cover the forecast peak.')
    :say('若只运行 '+target+'，预测峰值在配置容量内，实际可用冷量仍待核实。',
      'The forecast fits the configured capacity of '+target+' alone. Actual availability needs verification.');
  const basis=interval+say(' 预测冷负荷 ',' forecast load ')+kw(Math.min(...loads))+'–'+kw(peak)+' kW · '+
    target+say(' 配置制冷量 ',' configured capacity ')+kw(cap)+' kW';
  const features=record.load_pred_24h_input?.feature_columns??[];
  const load=features.some(k=>k.startsWith('load_lag_'));
  const weather=record.weather_source==='hko_ocf_forecast' && features.some(k=>k.startsWith('temp_'));
  const inputs=(load?say('输入包括现场历史冷负荷。','Inputs include historical site load. '):'')+
    (weather?say('天气输入来自香港天文台预报。','Weather inputs came from the Hong Kong Observatory. '):'')+
    say('取该次 24 小时预测中 '+interval+' 的 '+samples.length+' 个 15 分钟样本，与机组容量表对比。',
    'Compared '+samples.length+' quarter-hour samples in '+interval+' with configured capacity.');
  return {conclusion,basis,
    source:say('Hotel ICON 24 小时负荷预测及机组容量表','Hotel ICON 24h forecast and capacity table')+' · '+source,
    detail:{inputs,samples,target,cap,model:record.prediction_24h_source,weather:record.weather_source,ts:record.ts}};
}
