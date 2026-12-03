import {fresh,hkt,hour,number,transition} from './history.js';
import {waterReason} from './water-reasons.js';
import {policyReason} from './decision.js';
import {fieldInput} from '../field-language.js';

export function reminderSetting(text){
  const m=text.trim().match(/^(开[启啓]|開啟|打开|關閉|关闭|查看)(?:(转机|轉機|调温|調溫|水温|水溫|全部))?提醒[。！!]?$/u);
  if(!m) return null;
  const topics=!m[2]||m[2]==='全部'?['WCC','CHW']:[/机|機/.test(m[2])?'WCC':'CHW'];
  return {topics,value:m[1]==='查看'?null:!/关|關/.test(m[1])};
}

const transferDone=/^(?:[转轉换換][机機](?:已)?完成|已(?:[经經])?[转轉](?:[机機]|了|好)?|changeover complete(?:d)?)$/iu;
const genericDone=/^(?:搞掂|完成了?|done|已改|改好了|已set|set咗)$/iu;
const clean=text=>text.trim().replace(/[。！!]+$/u,'');
export function feedbackTopic(text){
  if(transferDone.test(clean(text))) return 'WCC';
  if(genericDone.test(clean(text))) return /改|set/i.test(text)?'CHW':'any';
  const report=fieldInput(text);
  if(report?.type==='feedback' && report.state==='现场报称'){
    if(report.value!=null) return 'CHW';
    if(report.command && report.names.length===1 && report.names[0].startsWith('WCC')) return 'WCC';
  }
}
export const changeoverReported=text=>transferDone.test(clean(text)) || genericDone.test(clean(text));
export const deferred=row=>row.chwst_action_deferred_for_chiller || /defer|hold_chwst_target_for/i.test(row.chws_sp_action??'');
const temp=v=>Number.isFinite(v)&&v>=4&&v<=15;
const same=(a,b)=>temp(a)&&temp(b)&&Math.abs(a-b)<0.1;
const combination=units=>[...units].sort().join('＋');

export function adviceFor(row,topic){
  const change=transition(row);
  const valid=change.label!=='组合缺失，需核实';
  const actual=valid?combination(row.actual_on):'待核实';
  const target=valid?combination(row.recommended_on):'待核实';
  const time=hkt(row.ts)+' HKT';
  if(topic==='WCC'){
    const tasks=[change.start.length?'待开 '+change.start.join('、'):null,change.stop.length?'待停 '+change.stop.join('、'):null].filter(Boolean);
    const reason=policyReason(row);
    const why=reason===row.staging_reason?'该次记录未提供可解释的转机原因':reason;
    return {signature:actual+'>'+target,needed:valid&&tasks.length>0,
      advice:!valid?change.label:'目前 '+actual+' → 建议 '+target+'（'+(tasks.join('，')||'维持不变')+'）',
      basis:why+' · 负荷 '+number(row.load_kw,' kW')+' · '+time,
      detail:policyReason(row)+' · '+actual+' → '+target+' · 负荷 '+number(row.load_kw,' kW')+' · '+time,
      feedback:!valid?'组合缺测，请先核对机组。':tasks.length?'请核对后回复机号及已开或已停':'无需转机。'};
  }
  const value=row.recommended_chws_sp_c,field=row.field_chws_sp_c;
  const actualSource=['configured_point','manual_current_config'].includes(row.field_chws_sp_source);
  const estimated=!temp(field)||!actualSource;
  let current='现场设定缺测';
  if(temp(field)) current=(actualSource?'现场实际值 ':'策略参考值 ')+number(field,'°C');
  const pending=deferred(row),needed=valid && temp(value) && !pending && (!same(value,field) || estimated);
  const feedback=pending?'转机期间暂缓调温，等待下一次建议。':!valid||!temp(value)?'缺少有效机组或温度，请先核对。':
    needed?'请核对各机设定，完成后回复机号和实际值':
    '设定一致，无需更改或回复。';
  return {signature:target+':'+value,needed,
    conflict:row.field_chws_sp_source==='configured_point' && temp(field) && !same(field,value),
    advice:target+' 冷冻水供水设定：'+current+' → 建议 '+(temp(value)?number(value,'°C'):'待核实')+
      (estimated?'（各机实际设定待核实）':''),
    basis:waterReason(row)+' · '+(pending?'转机期间暂缓调温':!valid||!temp(value)?'数据不足，请先核对':
      estimated?'现场设定待核实，与目标一致就不用调':
      same(value,field)?'现场设定与目标一致':
      '现场设定比目标'+(field>value?'高 ':'低 ')+number(Math.abs(field-value),'°C'))+' · '+(Number.isFinite(row.chwr_c)?'回水 '+number(row.chwr_c,'°C')+' · ':'')+'负荷 '+number(row.load_kw,' kW')+' · '+time,feedback};
}

export function openAdvice(db,cards,now,defaultEnabled){
  db.exec(`CREATE TABLE IF NOT EXISTS icon_notice(
    topic TEXT PRIMARY KEY,signature TEXT,card TEXT,slot INTEGER,observed INTEGER,status TEXT)`);
  db.exec('CREATE TABLE IF NOT EXISTS advice_settings(topic TEXT PRIMARY KEY,enabled INTEGER,actor TEXT,changed INTEGER)');
  const enabled=topic=>Boolean(db.prepare('SELECT enabled FROM advice_settings WHERE topic=?').get(topic)?.enabled??defaultEnabled);
  function configure(setting,role,actor){
    if(setting.value!==null){
      if(role!=='approver'||!actor) return '修改群提醒需要审批权限。';
      for(const topic of setting.topics){
        db.prepare('INSERT OR REPLACE INTO advice_settings VALUES(?,?,?,?)').run(topic,Number(setting.value),actor,now());
        if(!setting.value){
          const notice=current(topic);
          if(notice) remove(notice.card);
          db.prepare('DELETE FROM icon_notice WHERE topic=?').run(topic);
        }
      }
    }
    return '转机提醒 '+(enabled('WCC')?'已开启':'已关闭')+' · 水温提醒 '+(enabled('CHW')?'已开启':'已关闭');
  }
  const current=topic=>db.prepare('SELECT * FROM icon_notice WHERE topic=?').get(topic);
  const remove=card=>db.prepare('DELETE FROM outbox WHERE id=?').run('notice:'+card);
  function offer(row,topic,confirmed){
    if(!enabled(topic)) return;
    const info=adviceFor(row,topic);
    const old=current(topic);
    const slot=Math.floor(row.ts/hour);
    const sameGoal=old?.signature===info.signature;
    if(!info.needed || (confirmed && !info.conflict)){
      if(old) remove(old.card);
      db.prepare('DELETE FROM icon_notice WHERE topic=?').run(topic);
      return;
    }
    const conflict=(topic==='WCC'||info.conflict) && sameGoal && old.status==='reported' && old.slot!==slot;
    if(sameGoal && !conflict && (old.slot===slot || old.status!=='pending')){
      db.prepare('UPDATE icon_notice SET observed=? WHERE topic=?').run(row.ts,topic);
      return;
    }
    if(old) remove(old.card);
    const prefix=conflict?'已报完成，记录不符，请复核。':'';
    const lines=['[建议] '+info.advice,'[依据] '+prefix+info.basis,'[反馈] '+info.feedback];
    const saved=cards.save(topic+'-ADV',lines,{inputs:info.detail??info.basis},row.id);
    db.prepare('INSERT OR REPLACE INTO icon_notice VALUES(?,?,?,?,?,?)')
      .run(topic,info.signature,saved.id,slot,row.ts,'pending');
    db.prepare('INSERT INTO outbox VALUES(?,?)').run('notice:'+saved.id,saved.body);
  }
  function active(card){
    const status=current(card.code.split('-')[0]);
    return status?.card===card.id && fresh(status.observed,now());
  }
  function finish(plan,topic,status){
    const notice=current(topic);
    if(notice && cards.get(notice.card).plan===plan){
      db.prepare('UPDATE icon_notice SET status=? WHERE topic=?').run(status,topic);
      if(status!=='pending') remove(notice.card);
    }
  }
  function candidates(topic){
    return ['WCC','CHW'].filter(t=>enabled(t)&&(topic==='any'||t===topic)).map(current)
      .filter(r=>r?.status==='pending' && fresh(r.observed,now()) &&
        !db.prepare('SELECT 1 FROM outbox WHERE id=?').get('notice:'+r.card))
      .map(r=>cards.get(r.card));
  }
  function prune(){
    db.prepare(`DELETE FROM outbox WHERE id LIKE 'notice:%' AND substr(id,8) NOT IN
      (SELECT card FROM icon_notice WHERE ((topic='WCC' AND ?) OR (topic='CHW' AND ?)) AND status='pending' AND observed>? AND observed<=?)`)
      .run(Number(enabled('WCC')),Number(enabled('CHW')),now()-hour,now());
  }
  return {offer,active,finish,candidates,prune,configure};
}
