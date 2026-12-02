import {openCards,cardIds,stripCards,sourceQuestion} from './cards.js';
import {reminderSetting,openAdvice,adviceFor,feedbackTopic,changeoverReported,deferred} from './advice.js';
import {decisionQuestion,explainDecision,explainRow,policyReason} from './decision.js';
import {proposalReply} from '../operating-language.js';
import {fieldInput,reportAlias} from '../field-language.js';
import {canonicalDevices} from '../mention.js';
import {refreshHistory,describe,transition,hkt,hour,fresh,number} from './history.js';
import {operationalReport,pumpReport} from './reports.js';

const reference=/\bH\d+-[0-9a-f]{10}\b/gi;
const historical=/^历史策略\s+(\d{4}-\d\d-\d\d)\s+(\d\d:\d\d)$/u;
const query=/^(?:[转轉][机機]建[议議]|水[温溫]建[议議]|调温建议|最新策略|当前策略|當前策略|有[无無]需要加[机機]|(?:现在|現在)?要不要加[机機]|历史策略.*|策略进度|换好了吗|換好了嗎|泵轮换|回路水温|负荷预测|预测误差|舒适度|策略依据|告警(?:状态)?|冷却塔(?:状态)?|节能日报(?:\s.*)?)$/u;
const completed=/^(?:(WCC[1-4])\s*)?(?:已(?:经|經)?(?:改|调|調|调整|調整|设|設|set)(?:到|至|成|为|為|咗)?|set咗|changed to)\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:°?C|度)?(?:了)?$/iu;
const finished=/^(?:(WCC[1-4])\s*)?(\d{1,2}(?:[.,]\d+)?)\s*(?:度|°C)[，,\s]*(?:搞掂|已改好|完成了)$/iu;
const unitDone=/^(?:已(?:经|經)?(?:手动|手動)?)(启动|啟動|开|開|停|停止)\s*(WCC[1-4])$/iu;
export const hasPlanRef=text=>cardIds(text).length>0 || new RegExp(reference.source,'i').test(text);
export function isHotelInput(text,quoted=''){
  const body=reportAlias(text.replace(reference,'').trim().replace(/[？?。！!]+$/u,''));
  return Boolean(reminderSetting(text)||decisionQuestion(text)) || query.test(body) || hasPlanRef(text) || hasPlanRef(quoted);
}
const unpack=r=>r?{...JSON.parse(r.payload),id:r.id}:null;
const title=r=>'策略 '+r.id+' · '+hkt(r.ts)+' HKT';
const tolerance=0.1;

export function openHotelStrategies(db,{runtime,notify=false,now=()=>Math.floor(Date.now()/1000)}){
  db.exec(`CREATE TABLE IF NOT EXISTS icon_records(id TEXT PRIMARY KEY,ts INTEGER NOT NULL,payload TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS icon_time ON icon_records(ts);
    CREATE TABLE IF NOT EXISTS icon_cursor(path TEXT PRIMARY KEY,inode INTEGER,offset INTEGER);
    CREATE TABLE IF NOT EXISTS icon_evidence(message TEXT PRIMARY KEY,plan TEXT,actor TEXT,item TEXT,value TEXT,source TEXT,ts INTEGER);
    CREATE TABLE IF NOT EXISTS advice_decisions(card TEXT PRIMARY KEY,status TEXT,actor TEXT,ts INTEGER);
    CREATE TABLE IF NOT EXISTS water_reports(event TEXT PRIMARY KEY,plan TEXT,ts INTEGER,value REAL);
    CREATE TABLE IF NOT EXISTS icon_decisions(plan TEXT PRIMARY KEY,status TEXT,actor TEXT,ts INTEGER);`);
  const cards=openCards(db,now);
  const advice=openAdvice(db,cards,now,notify);
  const latest=()=>unpack(db.prepare(`SELECT * FROM icon_records WHERE ts<=?
    AND json_extract(payload,'$.decision_kind') IS NOT 'hold' ORDER BY ts DESC,rowid DESC LIMIT 1`).get(now()));
  const evidence=(plan)=>db.prepare('SELECT * FROM icon_evidence WHERE plan=? ORDER BY rowid').all(plan);
  function progress(row,card){
    const changes=transition(row);
    const actions=[...changes.start.map(u=>'启动 '+u),...changes.stop.map(u=>'停止 '+u)];
    const reports=evidence(row.id);
    const next=unpack(db.prepare('SELECT * FROM icon_records WHERE ts>? AND ts<=? ORDER BY ts,rowid LIMIT 1').get(row.ts,row.ts+hour*2));
    const specific=card && db.prepare('SELECT status FROM advice_decisions WHERE card=?').get(card.id);
    return [card?'[编号] '+card.id:title(row), '审批：'+(specific?.status??db.prepare('SELECT status FROM icon_decisions WHERE plan=?').get(row.id)?.status??'尚无记录'),
      ...reports.filter(r=>['转机完成','调温完成报称','下发报称','现场状态'].includes(r.item)).slice(-3)
        .map(r=>r.item+' · '+r.value+' · '+hkt(r.ts)),
      ...actions.map(action=>{
        const [verb,unit]=action.split(' ');
        const report=reports.filter(e=>e.item===action).at(-1);
        const observed=next?.actual_on?.length?next.actual_on.includes(unit):null;
        return action+'：'+(report?'现场已报':'现场未报')+'；'+(observed===null?'缺少后续运行反馈':hkt(next.ts)+' 组合记录'+(observed===(verb==='启动')?'符合':'未达')+'目标');
      }),
      ...(Array.isArray(row.recommended_on)?row.recommended_on:[]).map(unit=>reports.filter(e=>e.item===unit+' 水温').at(-1)).filter(Boolean)
        .map(e=>e.item+'：现场报称 '+e.value+'°C'),
      '建议设定 '+number(row.recommended_chws_sp_c,'°C')+'；现场报称 '+(reports.filter(e=>e.item==='水温').at(-1)?.value??'待报')+
        '；后续记录设定 '+number(next?.field_chws_sp_c,'°C')+'。',
      '组合与设定记录仅供核对，操作来源和实际执行顺序须查设备回执。'].join('\n');
  }
  function refresh(){
    refreshHistory(db,runtime,row=>{
      if(row.decision_kind==='hold' || !fresh(row.ts,now()) || latest()?.id!==row.id) return;
      const last=db.prepare(`SELECT e.value,r.ts,r.payload FROM icon_evidence e JOIN icon_records r ON r.id=e.plan
        WHERE e.item='水温' AND r.ts<=? ORDER BY e.rowid DESC LIMIT 1`).get(row.ts);
      const confirmed=last && Number(last.value)===row.recommended_chws_sp_c &&
        JSON.stringify(JSON.parse(last.payload).recommended_on)===JSON.stringify(row.recommended_on) &&
        !db.prepare(`SELECT 1 FROM icon_records WHERE ts>? AND ts<=?
          AND json_extract(payload,'$.recommended_chws_sp_c') IS NOT ? LIMIT 1`).get(last.ts,row.ts,row.recommended_chws_sp_c);
      advice.offer(row,'WCC');
      advice.offer(row,'CHW',confirmed);
    });
    advice.prune();
    db.prepare(`DELETE FROM outbox WHERE id LIKE 'hotel:%' AND substr(id,7) NOT IN
      (SELECT id FROM icon_records WHERE ts>? AND ts<=? AND json_extract(payload,'$.decision_kind') IS NOT 'hold' ORDER BY ts DESC,rowid DESC LIMIT 1)`).run(now()-hour,now());
  }
  function handle({text,quoted='',role,actor,id,imageValue}){
    const setting=reminderSetting(text);
    if(setting) return advice.configure(setting,role,actor);
    const refs=[...new Set(cardIds(text+' '+quoted))];
    const ids=[...new Set((text+' '+quoted).match(reference)??[])];
    if(refs.length+ids.length>1) return '请引用唯一一条 Hotel ICON 消息。';
    let card=refs.length?cards.get(refs[0]):null;
    if(refs.length && !card) return '本群未找到对应编号。';
    const message=stripCards(text.replace(reference,''));
    if(card && !card.plan){
      if(/^(?:确认|確認|批准|approve|confirm|拒绝|取消)$/iu.test(message))
        return '[编号] '+card.id+'\n[反馈] 请引用需要审批的申请或建议。';
      return cards.recall(card,message);
    }
    if(card && !message) return card.body;
    if(!card && !ids.length && !quoted){
      const topic=feedbackTopic(text);
      const pending=topic?advice.candidates(topic):[];
      if(pending.length>1) return '转机和调温都在等反馈，请引用对应建议。';
      card=pending[0];
    }
    if(card) ids.push(card.plan);
    const inquiry=decisionQuestion(message);
    if(inquiry && !ids.length){
      const result=inquiry.error??explainDecision(db,inquiry,now(),runtime);
      return cards.explain(inquiry.feasibility?'WCC-CAP':'WCC-WHY',result,inquiry.english);
    }
    if(!card && !isHotelInput(text,quoted)) return null;
    const response=ids.length?proposalReply(message):null;
    const body=response??reportAlias(message.replace(/[？?。！!]+$/u,''));
    const operational=body==='策略依据'?null:operationalReport(runtime,body);
    if(operational){
      const code=body.startsWith('节能日报')?'ENERGY-DAY':body==='负荷预测'?'LOAD-24H':
        body==='预测误差'?'LOAD-ERR':body==='舒适度'?'ROOM-STATUS':body.startsWith('告警')?'SITE-ALERT':'CT-STATUS';
      const [first,...lines]=operational.split('\n');
      const hasHeader=/快照/.test(first) && lines.length;
      return cards.explain(code,{conclusion:hasHeader?lines.join(' · '):first,
        basis:hasHeader?body:lines.join(' · ')||body,source:hasHeader?'Hotel ICON · '+first:'Hotel ICON · '+body});
    }
    const when=body.match(historical);
    let row;
    if(when){
      const timestamp=Date.parse(when[1]+'T'+when[2]+':00+08:00')/1000;
      if(!Number.isFinite(timestamp) || hkt(timestamp).slice(0,16)!==when[1]+' '+when[2]) return '无效香港日期或时间。';
      row=unpack(db.prepare('SELECT * FROM icon_records WHERE ts BETWEEN ? AND ? ORDER BY ts DESC,rowid DESC LIMIT 1').get(timestamp,timestamp+59));
    }else if(body.startsWith('历史策略')) return '示例：历史策略 2026-11-07 11:02（香港时间）。';
    else if(ids.length) row=unpack(db.prepare('SELECT * FROM icon_records WHERE id=? COLLATE NOCASE').get(ids[0]));
    else row=latest();
    if(!row) return '未找到对应的 Hotel ICON 策略记录。';
    const old=!fresh(row.ts,now());
    const reason=inquiry || ['策略依据','为什么','為什麼','点解','點解'].includes(body) || sourceQuestion(body);
    if(reason){
      const english=inquiry?.english??/^why/i.test(message);
      return cards.explain('WCC-WHY',explainRow(row,row,english),english);
    }
    if(/^[转轉][机機]建[议議]$|^水[温溫]建[议議]$|^调温建议$/.test(body)){
      const topic=/^[转轉]/.test(body)?'WCC':'CHW';
      const info=adviceFor(row,topic);
      return cards.save(topic+'-ADV',['[建议] '+info.advice,'[依据] '+info.basis,
        '[反馈] '+(old?'历史记录，仅供回放。':info.feedback)],{},row.id).body;
    }
    if(body==='泵轮换' || body==='回路水温'){
      const conclusion=body==='泵轮换'?pumpReport(row):[['客房','guest'],['酒店','hotel'],['学校','school']].map(([label,k])=>
        label+'供／回水 '+number(row[k+'_supply_c'],'°C')+'／'+number(row[k+'_return_c'],'°C')).join(' · ');
      return cards.explain(body==='泵轮换'?'PUMP-ROT':'CHW-LOOP',{conclusion,basis:body,
        source:'Hotel ICON · '+hkt(row.ts)+' HKT'+(old?'（历史快照）':'')});
    }
    if(['策略进度','换好了吗','換好了嗎'].includes(body)) return progress(row,card);
    if(query.test(body) || !body)
      return ['[编号] '+row.id,'[建议] '+describe(row).replaceAll('\n',' · '),
        '[依据] '+policyReason(row)+' · '+hkt(row.ts)+' HKT',
        '[反馈] '+(old?'历史快照，仅供回放。':'可引用本条查询原因、报告转机或调温进度。')].join('\n');
    if(/[？?]/u.test(text)) return '疑问句未记为执行反馈。请明确说明已执行的动作和值。';
    if(!ids.length || !actor || role==='viewer') return '请由有操作权限的群成员引用对应策略。';
    if(old || (latest()?.id!==row.id && !(card && advice.active(card)))) return '该策略已过期或被更新，仅可回放。';
    if(['批准','确认','確認','拒绝','拒絕','取消'].includes(body)){
      if(role!=='approver') return '处理策略需要审批权限。';
      if(!['拒绝','拒絕','取消'].includes(body) && transition(row).label==='组合缺失，需核实') return '策略组合缺失，请先核实。';
      if(card && !adviceFor(row,card.code.split('-')[0]).needed) return '该策略没有待处理的动作。';
      const status=['拒绝','拒絕','取消'].includes(body)?'已拒绝':'已批准';
      if(card){
        // Advice topics are independent even when they share an hourly source.
        const key=card.id;
        db.prepare('INSERT OR IGNORE INTO advice_decisions VALUES(?,?,?,?)').run(key,status,actor,now());
        const decision=db.prepare('SELECT status FROM advice_decisions WHERE card=?').get(key);
        if(decision.status==='已拒绝') advice.finish(row.id,card.code.split('-')[0],'rejected');
        return '[编号] '+key+'\n[审批] '+decision.status;
      }
      db.prepare('INSERT OR IGNORE INTO icon_decisions VALUES(?,?,?,?)').run(row.id,status,actor,now());
      return title(row)+' '+db.prepare('SELECT status FROM icon_decisions WHERE plan=?').get(row.id).status;
    }
    const topic=card?.code.split('-')[0];
    const ack=card?'[编号] '+card.id+'\n[反馈] ':title(row)+'\n';
    if(changeoverReported(body) && (feedbackTopic(body)==='WCC' || (topic==='WCC' && feedbackTopic(body)==='any'))){
      if(topic==='CHW' || !adviceFor(row,'WCC').needed) return '请引用需要转机的建议。';
      db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)')
        .run(id,row.id,actor,'转机完成','现场报称','文字',now());
      advice.finish(row.id,'WCC','reported');
      return ack+'现场报称转机完成。目标 '+row.recommended_on.join('＋')+'，运行反馈待核对。';
    }
    if(changeoverReported(body) && topic==='CHW'){
      db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)')
        .run(id,row.id,actor,'调温完成报称','实际值待核对','文字',now());
      return ack+'已记录完成报称。建议值 '+number(row.recommended_chws_sp_c,'°C')+'，请补充机号和实际设定值。';
    }
    if(changeoverReported(body)) return ack+'请补充机号和实际供水设定值，或引用建议发送仪表照片。';
    const allUnits=topic==='CHW' && /^(?:全部|所有[機机][組组])已(?:改|調|调|set)/iu.test(body);
    const labeled=allUnits?body.replace(/^(?:全部|所有[機机][組组])/u,row.recommended_on.join('及')):body;
    const canonical=canonicalDevices(labeled).replace(/^己/,'已');
    const spoken=fieldInput(canonical);
    if(spoken?.type==='feedback' && spoken.state!=='现场报称'){
      db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)')
        .run(id,row.id,actor,spoken.state,spoken.names.join('、')||'设备待核对','文字',now());
      return title(row)+' 已记录'+spoken.state+'，请补充实际运行反馈。';
    }
    const water=canonical.match(completed)??canonical.match(finished);
    const unit=canonical.match(unitDone)??(spoken?.command && spoken.names.length===1?
      [null,spoken.command==='ON'?'启动':'停止',spoken.names[0]]:null);
    let item,value;
    if(water || (spoken?.type==='feedback' && spoken.value!=null) || imageValue!==undefined){
      const rawValues=canonical.replace(/WCC[1-4](?:\s*[及和同、&]\s*[1-4](?![\d.]))*/gi,'').match(/\d+(?:[.,]\d+)?/g)??[];
      if(new Set(rawValues.map(v=>Number(v.replace(',','.')))).size>1)
        return ack+'读到多个温度，请按机号逐条回复。';
      if(topic==='WCC') return '请引用调温建议报告设定值。';
      value=imageValue??spoken?.value??Number(water[2].replace(',','.'));
      if(!Number.isFinite(value) || value<4 || value>15 || !Number.isFinite(row.recommended_chws_sp_c)) return '无法核实该策略的供水设定值。';
      if(spoken?.names?.length>1){
        if(spoken.names.some(name=>!row.recommended_on?.includes(name))) return '反馈设备与建议组合不符，请核对。';
        for(const name of spoken.names){
          db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)')
            .run(id+':'+name,row.id,actor,name+' 水温',String(value),imageValue===undefined?'文字':'照片',now());
        }
        updateWater(row,id);
        return ack+'已记录 '+spoken.names.join('、')+' 报称 '+value+'°C'+
          (Math.abs(value-row.recommended_chws_sp_c)>tolerance?'，与建议设定不符':'')+'。待点位核实。';
      }
      const target=water?.[1]?.toUpperCase()??spoken?.names?.[0];
      if(topic==='CHW' && !target && row.recommended_on?.length>1)
        return ack+'读数 '+value+'°C。请补充机号，或写明全部机组，如「'+row.recommended_on.join('及')+'已改'+value+'度」。';
      if(target && !row.recommended_on?.includes(target)) return '该机组不在建议组合内，请核对机号。';
      item=target?target+' 水温':'水温';
    }else if(unit){
      if(topic==='CHW') return '请引用转机建议报告启停。';
      const start=['启动','啟動','开','開'].includes(unit[1]);
      const target=unit[2].toUpperCase();
      if(!transition(row)[start?'start':'stop'].includes(target)) return '此设备动作与该策略不符，请核对。';
      item=(start?'启动 ':'停止 ')+target;
      value='现场已报';
    }else return '请回复「策略进度」、明确的已执行动作或「已改到 7.5 度」。';
    db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)').run(id,row.id,actor,item,String(value),imageValue!==undefined?'照片':'文字',now());
    if(item.endsWith('水温')) updateWater(row,id);
    else {
      const {start,stop}=transition(row);
      const reported=new Set(evidence(row.id).map(e=>e.item));
      if(start.every(n=>reported.has('启动 '+n)) && stop.every(n=>reported.has('停止 '+n)))
        advice.finish(row.id,'WCC','reported');
    }
    return ack+'已记录'+(imageValue!==undefined?'照片读数':'现场报称')+'：'+item+' '+value+
      (item.endsWith('水温') && Math.abs(value-row.recommended_chws_sp_c)>tolerance?'，与建议设定不符':'')+'。待点位核实。';
  }
  function updateWater(row,id){
    const reports=evidence(row.id);
    const confirmed=row.recommended_on.every(unit=>{
      const last=reports.filter(e=>e.item==='水温'||e.item===unit+' 水温').at(-1);
      return last && Math.abs(Number(last.value)-row.recommended_chws_sp_c)<=tolerance;
    });
    const units=row.recommended_on;
    const values=units.map(unit=>reports.filter(e=>e.item===unit+' 水温' ||
      (units.length===1 && e.item==='水温')).at(-1)?.value);
    const complete=values.length && values[0]!==undefined && values.every(v=>v===values[0]);
    if(complete && !deferred(row) && transition(row).label==='维持组合'){
      db.prepare('INSERT OR IGNORE INTO water_reports VALUES(?,?,?,?)').run(id,row.id,now(),Number(values[0]));
    }
    advice.finish(row.id,'CHW',confirmed?'reported':'pending');
  }
  function pendingFeedback(text){
    const topic=feedbackTopic(text);
    return Boolean(topic && advice.candidates(topic).length);
  }
  function explainOperation(op,label,kind){
    const source=(op.source_strategy?'后台策略':'群内申请')+' · '+(op.created?hkt(op.created)+' HKT':'时间未记录');
    return cards.explain(kind+'-WHY',{conclusion:label,basis:op.reason,source,detail:{request:op.id}});
  }
  return {refresh,handle,pendingFeedback,explainOperation};
}
