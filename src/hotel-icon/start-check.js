import {hkt} from './history.js';

const minOff=20*60000;
const maxAge=20*60000;
const maxIdleKw=10;

export function normalizeStart(text){
  const m=/^(?:开启|開啟|启动|啟動)\s*([二三23])\s*[号號][机機][。！!]?$/u.exec(text.trim());
  return m?'启动 '+('二2'.includes(m[1])?2:3)+' 号机':text;
}

export function startFields(unit){
  if(![2,3].includes(unit)) throw Error('Unsupported chiller');
  const name='WCC'+unit;
  return ['RF-'+name+'-S','RF-'+name+'-KW','RF-'+name+'-AMS',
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
  const [status,power,auto,...alarms]=startFields(unit);
  const latest=k=>points[k]?.[0].value;
  if(latest(status)===1) issues.push('已有运行反馈，拦截重复启动');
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
  const summary=[issues.length?issues.join('，'):'现有点位未见阻断项，停机样本覆盖至少 20 分钟。',
    ...readings,'时间为香港时间。水流、泵阀联锁和检修锁定仍须由现场或 BMS 核实。'].join('\n');
  return {ok:issues.length===0,points,summary};
}

// Keep the read outside the write transaction. A restart resumes pending checks.
export function openStartChecks(db){
  db.exec(`CREATE TABLE IF NOT EXISTS start_checks(
    op TEXT, phase TEXT, prompt TEXT, actor TEXT, requested INTEGER,
    checked INTEGER, evidence TEXT, PRIMARY KEY(op,phase))`);
  function schedule(id,phase,prompt,actor){
    db.prepare('UPDATE ops SET status=? WHERE id=?').run(phase,id);
    db.prepare('INSERT INTO start_checks(op,phase,prompt,actor,requested) VALUES(?,?,?,?,unixepoch())')
      .run(id,phase,prompt,actor);
    return '操作编号：'+id+'，启动申请'+phase+'，正在读取现场点位。';
  }
  async function process(read){
    const pending=db.prepare(`SELECT c.*,o.unit,o.expires FROM start_checks c JOIN ops o ON c.op=o.id
      WHERE o.status=c.phase AND c.checked IS NULL ORDER BY c.rowid`).all();
    for(const job of pending){
      let result;
      try{
        if(job.expires*1000>Date.now()) result=evaluateStart(job.unit,await read(job.unit));
      }catch{result={ok:false,summary:'现场点位读取失败，请核实连接。'};}
      db.exec('BEGIN IMMEDIATE');
      try{
        const expired=job.expires*1000<=Date.now();
        const status=expired?'已过期':!result?.ok?'预检拦截':job.prompt?'待确认':'已登记启动意向（联锁待核实）';
        const changed=db.prepare('UPDATE ops SET status=? WHERE id=? AND status=?').run(status,job.op,job.phase);
        if(changed.changes){
          db.prepare('UPDATE start_checks SET checked=unixepoch(), evidence=? WHERE op=? AND phase=?')
            .run(JSON.stringify(result??null),job.op,job.phase);
          const heading=status==='待确认'?job.prompt:`操作编号：${job.op} · WCC${job.unit} ${status}。未下发指令。`;
          const body=heading+(result?'\n'+result.summary:'');
          db.prepare('INSERT INTO outbox(id,body) VALUES(?,?)').run('start-check:'+job.op+':'+job.phase,body);
        }
        db.exec('COMMIT');
      }catch(e){db.exec('ROLLBACK');throw e;}
    }
  }
  function reason(id){
    const row=db.prepare('SELECT evidence FROM start_checks WHERE op=? AND checked IS NOT NULL ORDER BY rowid DESC LIMIT 1').get(id);
    return row?'\n'+(JSON.parse(row.evidence)?.summary??'申请过期'):'';
  }
  return {schedule,process,reason};
}
