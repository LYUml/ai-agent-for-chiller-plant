import {hkt} from './hotel-icon/history.js';
import {stepLabel,planLabel} from './field-language.js';

export function openEvidence(db){
  db.exec(`CREATE TABLE IF NOT EXISTS field_events(
    message TEXT PRIMARY KEY,op TEXT,actor TEXT,created INTEGER,report TEXT,original TEXT);
    CREATE INDEX IF NOT EXISTS events_by_op ON field_events(op);`);
  function steps(op){
    if(op.details) return JSON.parse(op.details).steps;
    if(op.unit!==null) return [{device:'WCC'+op.unit,action:op.action==='启动'?'ON':'OFF'}];
    const sw=db.prepare('SELECT * FROM equipment_switches WHERE op=?').get(op.id);
    return [{device:sw.kind+sw.target,action:'ON'},{device:sw.kind+sw.origin,action:'OFF'}];
  }
  function status(op){
    return ['待确认','暂缓'].includes(op.status)&&op.expires<=Date.now()/1000?'已过期':op.status;
  }
  function record({id,actor,role,text},op,report){
    if(role==='viewer') return '记录现场反馈需要操作权限。';
    if(report.value!=null && (!Number.isFinite(report.value) || report.value<4 || report.value>15))
      return '读数超出可识别范围，请核对设定值和单位。';
    // A value alone can be assigned only to a uniquely scoped temperature request.
    const targets=op?steps(op):[];
    if(!report.names.length && targets.length===1){
      const step=targets[0];
      if(step.action==='SET'?report.value!=null:Boolean(report.command)) report.names=[step.device];
    }
    const outside=op && report.names.some(name=>!targets.some(step=>step.device===name));
    if(outside) return '反馈的设备与申请不符，请核对编号。';
    const mismatch=report.value!=null && targets.some(s=>s.action==='SET' && report.names.includes(s.device) && report.value!==s.value);
    db.prepare('INSERT INTO field_events VALUES(?,?,?,unixepoch(),?,?)')
      .run(id,op?.id??null,actor,JSON.stringify(report),text);
    const command=report.command==='ON'?'启动':report.command==='OFF'?'停止':null;
    const details=[report.names.join('、'),command,report.note,report.value!=null?report.value+'°C':null].filter(Boolean).join(' ');
    const missing=(!report.command && report.value==null && report.state==='现场报称') || (!report.names.length && report.state!=='现场状态') ||
      (targets.some(s=>s.action==='SET') && !report.command && report.value==null);
    return (op?op.id+' · ':'')+'已记录'+report.state+' '+details+(mismatch?'，与申请值不符':'')+'。'+
      (missing?'请补充设备编号和实际动作或设定值。':'实际状态待点位核实。');
  }
  function progress(op){
    const events=db.prepare('SELECT report FROM field_events WHERE op=? ORDER BY rowid').all(op.id)
      .map(r=>JSON.parse(r.report));
    const state=status(op);
    return [op.id+' · '+state,...steps(op).map(s=>{
      const report=events.filter(e=>e.names.includes(s.device) && e.state!=='现场状态' &&
        (s.action==='SET'?e.value!=null:Boolean(e.command))).at(-1);
      if(!report) return stepLabel(s)+' · 待反馈';
      const matches=s.action==='SET'?s.value===report.value:s.action===report.command;
      return stepLabel(s)+' · '+report.state+(matches?'':'与目标不符')+
        (report.value==null?'':' '+report.value+'°C');
    }),'现场执行结果和顺序待核实。'].join('\n');
  }
  function audit(names){
    const recent=[];
    for(const op of db.prepare('SELECT * FROM ops ORDER BY rowid DESC').iterate()){
      const targets=steps(op);
      if(targets.some(s=>names.includes(s.device))){
        recent.push(op.id+' · '+planLabel({steps:targets})+' · '+status(op));
        if(recent.length===3) break;
      }
    }
    const last=db.prepare(`SELECT created,report FROM field_events e WHERE EXISTS (
      SELECT 1 FROM json_each(e.report,'$.names') a JOIN json_each(?) b ON a.value=b.value
    ) ORDER BY e.rowid DESC LIMIT 1`).get(JSON.stringify(names));
    const report=last?JSON.parse(last.report):null;
    return ['设备操作来源未核实。群助手只记录申请和反馈。',...recent,
      recent.length?'以上是最近相关申请。':'本群未找到对应申请。',
      report?'最近反馈 '+hkt(last.created)+' HKT · '+report.state+' '+report.names.join('、'):'本群暂无相关设备反馈。'].join('\n');
  }
  return {record,progress,audit};
}
