import {readFileSync} from 'node:fs';
import {join} from 'node:path';
import {hkt,number} from './history.js';

function read(runtime,name){
  try{return JSON.parse(readFileSync(join(runtime,name),'utf8'));}
  catch(e){if(e.code==='ENOENT') return null; throw Error('Unable to read '+name);}
}
export function operationalReport(runtime,text){
  if(text.startsWith('节能日报')){
    const date=text.match(/^节能日报\s+(\d{4}-\d\d-\d\d)$/)?.[1];
    if(!date) return '请指定香港日期，例如「节能日报 2026-11-07」。';
    const report=read(runtime,'savings-'+date+'.json');
    if(!report) return date+' 尚无经审核的节能报告。';
    if(report.date_key!==date || report.status!=='valid' || report.self_check_status!=='pass') return date+' 报告仍待复核。';
    return [report.controlled_window+' · '+report.energy_basis,'参考窗口 '+report.reference_window,
      '基线 '+number(report.baseline_kwh,' kWh')+'，当日 '+number(report.current_kwh,' kWh'),
      '节能 '+number(report.saving_kwh,' kWh')+'（'+number(report.saving_pct,'%')+'）；数据完整率 '+number(report.completeness_ratio*100,'%')].join('\n');
  }
  if(text==='预测误差'){
    const stats=read(runtime,'forecast_accuracy.json');
    return stats?.available?'预测签发时间 '+stats.issue_time_utc+'；平均绝对误差 '+number(stats.mae_kw,' kW')+
      '，MAPE '+number(stats.mape_pct,'%')+'，覆盖 '+number(stats.coverage_pct,'%'):'尚无覆盖足够实测负荷的到期预测。';
  }
  if(/^告警(?:状态)?$/.test(text)){
    const snapshot=read(runtime,'warning_state.json');
    const warnings=snapshot?.warnings;
    if(!warnings) return '缺少告警状态快照。';
    const active=Object.values(warnings).filter(w=>w.status==='active');
    return '告警快照 '+(snapshot.checked_utc??'（最后观测时间随条目列出）')+'\n'+(active.map(w=>
      [w.event?.name,w.event?.message,w.last_seen_utc].filter(Boolean).join(' · ')).join('\n') || '快照内无活动告警。');
  }
  if(/^冷却塔(?:状态)?$/.test(text)){
    const state=read(runtime,'cooling_tower_monitor_state.json');
    return state?'冷却塔快照 '+(state._last_observed_at_hkt??'时间未知')+'\n待处理目标：'+
      [state.pending_target_tower,state.pending_target_state].filter(Boolean).join(' ')+'；趋势 '+(state.active_direction??'无'):'缺少冷却塔监测快照。';
  }
  if(!['负荷预测','舒适度','策略依据'].includes(text)) return null;
  const row=read(runtime,'last_command.json');
  if(!Number.isSafeInteger(row?.ts)) return '缺少带采样时间的 last_command.json。历史负荷不能代替预测或室温。';
  const title='策略计算快照 '+hkt(row.ts)+' HKT\n';
  if(text==='舒适度'){
    const c=row.terminal_comfort;
    return title+(c?.valid?'大堂 '+number(c.lobby_c,'°C')+'，休息室 '+number(c.lounge_c,'°C')+'，判定 '+c.status:'缺少两个区域的有效室温序列。');
  }
  const policy=row.chiller_staging_policy;
  return title+'下一小时预测序列（kW）：'+(Array.isArray(row.load_pred_seq_kw)?row.load_pred_seq_kw.map(v=>number(v)).join('、'):'缺测')+'（'+(row.prediction_source??'来源未知')+'）\n实测 '+number(row.load_kw,' kW')+'，未来两小时峰值 '+number(policy?.forecast_2h_peak_kw,' kW')+
    '，24 小时预测峰值 '+number(row.load_pred_24h_peak_kw,' kW')+'。'+
    (text==='策略依据'?' 分档原因：'+(policy?.reason??policy?.period??'未记录'):'');
}
export function pumpReport(row){
  return [['二次冷冻水泵',row.pump_rotation_status],['冷却水泵',row.cwp_rotation_status]].map(([name,state])=>{
    const task=state?.outstanding_display??state?.outstanding;
    return name+'：'+(task?.from_pump && task?.to_pump?task.from_pump+' → '+task.to_pump+'（待现场轮换）':state?.status??'缺测');
  }).join('\n');
}
