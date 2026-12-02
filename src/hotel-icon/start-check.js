import {hkt} from './history.js';

const minOff=20*60000;
const maxAge=20*60000;
const maxIdleKw=10;

export function startFields(unit){
  if(![1,2,3,4].includes(unit)) throw Error('Unsupported chiller');
  const name='WCC'+unit;
  const power=unit===4?['RF-WCC4A-KW','RF-WCC4B-KW']:['RF-'+name+'-KW'];
  return ['RF-'+name+'-S',...power,'RF-'+name+'-AMS',
    'B4F-'+name+'-CE','RF-'+name+'-TFALM','B4F-'+name+'-TFALM'];
}

export function evaluateStart(unit,rows,now=Date.now()){
  const issues=[],points={};
  for(const field of startFields(unit)){
    const samples=rows.filter(r=>r._field===field);
    if(!samples.length){issues.push(field+' 缺测');continue;}
    if(new Set(samples.map(r=>r.table)).size!==1){issues.push(field+' 多个序列');continue;}
    const series=samples.map(r=>({
      time:Date.parse(r._time),
      value:typeof r._value==='number' || (typeof r._value==='string' && r._value.trim()) ? Number(r._value) : NaN
    })).sort((a,b)=>b.time-a.time);
    const power=field.endsWith('-KW');
    if(series.some(({time,value},i)=>!Number.isFinite(time) || time>now ||
       (i>0 && series[i-1].time===time) || !Number.isFinite(value) ||
       (power?value<0:![0,1].includes(value)))){
      issues.push(field+' 数据异常');continue;
    }
    if(now-series[0].time>=maxAge){issues.push(field+' 采样过期');continue;}
    points[field]=series;
  }
  const fields=startFields(unit);
  const powers=fields.filter(f=>f.endsWith('-KW'));
  const [status,auto,...alarms]=fields.filter(f=>!powers.includes(f));
  const power=powers.length===1?powers[0]:'WCC4合计功率';
  if(unit===4 && powers.every(k=>points[k])){
    // Sum only simultaneous samples. A missing half is never treated as zero.
    const a=points[powers[0]], b=points[powers[1]];
    if(a.length!==b.length || a.some((s,i)=>s.time!==b[i].time)) issues.push('两路功率采样时间不一致');
    else points[power]=a.map((s,i)=>({time:s.time,value:s.value+b[i].value}));
  }
  const latest=k=>points[k]?.[0].value;
  if(latest(status)===1) issues.push('已有运行反馈');
  if(points[status] && points[power] && Boolean(latest(status))!==(latest(power)>maxIdleKw))
    issues.push('运行反馈与功率不一致');
  if(latest(auto)===0) issues.push('未处于自动模式');
  for(const field of alarms) if(latest(field)===1) issues.push(field+' 故障或告警');
  // Require both series to span the off interval, measured back from their last sample.
  if(latest(status)===0){
    for(const field of [status,power]){
      const series=points[field];
      if(!series) continue;
      const end=series.findIndex(s=>series[0].time-s.time>=minOff);
      if(end<0 || series.slice(0,end+1).some((s,i)=>s.value>(field===power?maxIdleKw:0) ||
         (i>0 && series[i-1].time-s.time>=maxAge))){
        issues.push(field+' 缺少连续覆盖 20 分钟的停机样本');
      }
    }
  }
  const readings=Object.entries(points).map(([key,[sample]])=>
    key+'='+Number(sample.value.toFixed(2))+' @ '+hkt(sample.time/1000));
  const summary=[issues.length?issues.join('，'):'停机样本覆盖至少 20 分钟。',
    ...readings,'时间为香港时间。'].join('\n');
  return {ok:issues.length===0,points,summary};
}
