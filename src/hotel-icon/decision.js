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
  const lines=[heading];
  const action=say(query.stop?'停机':'加开',mode);
  if(names.length && !changes.length)
    lines.push(say('该时段的记录未见'+action+'建议。','No '+action+' recommendation recorded in this period.'));
  const latest=decisions.at(-1);
  const relevant=changes.at(-1)??latest;
  if(relevant){
    const outcome=changes.length?say('最近一次'+action+'建议','Last recommendation to '+action):say('最近建议','Last recommendation');
    lines.push(outcome+' · '+stamp(relevant)+' · '+relevant.recommended_on.join('＋'),
      policyReason(relevant,english));
    const metric=(value,unit)=>Number.isFinite(value)?number(value,unit):say('缺测','unavailable');
    lines.push(say('当次负荷 ','Load ')+metric(relevant.load_kw,' kW')+say('，两小时预测峰值 ', ', forecast 2h peak ')+
      metric(relevant.forecast_2h_peak_kw,' kW')+say('，回水 ', ', return water ')+metric(relevant.chwr_c,'°C'));
    if(latest!==relevant && latest.recommended_on.join()!==relevant.recommended_on.join())
      lines.push(stamp(latest)+' '+say('后续目标 ','later target ')+latest.recommended_on.join('＋')+' · '+policyReason(latest,english));
  }else lines.push(say('此时段只有维持记录。','Only hold records in this period.'));
  lines.push(stamp(observed)+' '+say('现场组合 ','observed ')+observed.actual_on.join('＋')+
    (!fresh(observed.ts,now)?say('（历史快照）',' (historical)'):''));
  if(rows.at(-1)!==observed) lines.push(say('更晚记录的组合缺测。','Later records lack equipment combinations.'));
  for(const name of names){
    if(observed.chiller_fault?.[name]===1 || observed.chiller_available?.[name]===0)
      lines.push(name+say(' 当次记录为故障或不可用。',' marked faulty or unavailable at that time.'));
  }
  if(changes.length && !query.stop && names.some(n=>relevant.recommended_on.includes(n)&&!observed.actual_on.includes(n)))
    lines.push(say('现场未运行的原因，现有记录无法确认。','The records do not establish why the equipment was off.'));
  return lines.join('\n');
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
  return [conclusion,source+' · '+interval+say(' 预测冷负荷 ',' forecast load ')+
    Math.round(Math.min(...loads))+'–'+Math.round(peak)+' kW',
    target+say(' 配置制冷量 ',' configured capacity ')+cap+' kW',
    say('本次策略建议 ','Recommendation: ')+(record.recommended_on?.join('＋')||say('缺测','unavailable'))+
    say('，现场记录 ','. Observed: ')+(record.actual_on?.join('＋')||say('缺测','unavailable'))].join('\n');
}
