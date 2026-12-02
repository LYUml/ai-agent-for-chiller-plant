import {decisionQuestion,explainDecision,policyReason} from './decision.js';
import {proposalReply} from '../operating-language.js';
import {fieldInput,reportAlias} from '../field-language.js';
import {canonicalDevices} from '../mention.js';
import {refreshHistory,describe,transition,hkt,hour,fresh,number} from './history.js';
import {operationalReport,pumpReport} from './reports.js';

const reference=/\bH\d+-[0-9a-f]{10}\b/gi;
const historical=/^历史策略\s+(\d{4}-\d\d-\d\d)\s+(\d\d:\d\d)$/u;
const query=/^(?:最新策略|当前策略|當前策略|有[无無]需要加[机機]|(?:现在|現在)?要不要加[机機]|历史策略.*|策略进度|换好了吗|換好了嗎|泵轮换|回路水温|负荷预测|预测误差|舒适度|策略依据|告警(?:状态)?|冷却塔(?:状态)?|节能日报(?:\s.*)?)$/u;
const completed=/^(?:(WCC[1-4])\s*)?(?:已(?:经|經)?(?:改|调|調|调整|調整|设|設|set)(?:到|至|成|为|為|咗)?|set咗|changed to)\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:°?C|度)?(?:了)?$/iu;
const finished=/^(?:(WCC[1-4])\s*)?(\d{1,2}(?:[.,]\d+)?)\s*(?:度|°C)[，,\s]*(?:搞掂|已改好|完成了)$/iu;
const unitDone=/^(?:已(?:经|經)?(?:手动|手動)?)(启动|啟動|开|開|停|停止)\s*(WCC[1-4])$/iu;
export const hasPlanRef=text=>new RegExp(reference.source,'i').test(text);
export function isHotelInput(text,quoted=''){
  const body=reportAlias(text.replace(reference,'').trim().replace(/[？?。！!]+$/u,''));
  return Boolean(decisionQuestion(text)) || query.test(body) || hasPlanRef(text) || hasPlanRef(quoted);
}
const unpack=r=>r?{...JSON.parse(r.payload),id:r.id}:null;
const title=r=>'策略 '+r.id+' · '+hkt(r.ts)+' HKT';
const tolerance=0.1;

export function openHotelStrategies(db,{runtime,notify=false,now=()=>Math.floor(Date.now()/1000)}){
  db.exec(`CREATE TABLE IF NOT EXISTS icon_records(id TEXT PRIMARY KEY,ts INTEGER NOT NULL,payload TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS icon_time ON icon_records(ts);
    CREATE TABLE IF NOT EXISTS icon_cursor(path TEXT PRIMARY KEY,inode INTEGER,offset INTEGER);
    CREATE TABLE IF NOT EXISTS icon_evidence(message TEXT PRIMARY KEY,plan TEXT,actor TEXT,item TEXT,value TEXT,source TEXT,ts INTEGER);
    CREATE TABLE IF NOT EXISTS icon_decisions(plan TEXT PRIMARY KEY,status TEXT,actor TEXT,ts INTEGER);`);
  const latest=()=>unpack(db.prepare(`SELECT * FROM icon_records WHERE ts<=?
    AND json_extract(payload,'$.decision_kind') IS NOT 'hold' ORDER BY ts DESC,rowid DESC LIMIT 1`).get(now()));
  const evidence=(plan)=>db.prepare('SELECT * FROM icon_evidence WHERE plan=? ORDER BY rowid').all(plan);
  function progress(row){
    const changes=transition(row);
    const actions=[...changes.start.map(u=>'启动 '+u),...changes.stop.map(u=>'停止 '+u)];
    const reports=evidence(row.id);
    const next=unpack(db.prepare('SELECT * FROM icon_records WHERE ts>? AND ts<=? ORDER BY ts,rowid LIMIT 1').get(row.ts,row.ts+hour*2));
    return [title(row), '审批：'+(db.prepare('SELECT status FROM icon_decisions WHERE plan=?').get(row.id)?.status??'尚无记录'),
      ...reports.filter(r=>['下发报称','现场状态'].includes(r.item)).slice(-3)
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
      if(row.decision_kind==='hold' || !notify || !fresh(row.ts,now()) || latest()?.id!==row.id) return;
      const change=transition(row);
      const last=db.prepare(`SELECT e.value,r.ts FROM icon_evidence e JOIN icon_records r ON r.id=e.plan
        WHERE e.item='水温' AND r.ts<=? ORDER BY e.rowid DESC LIMIT 1`).get(row.ts);
      const confirmed=last && Number(last.value)===row.recommended_chws_sp_c &&
        !db.prepare(`SELECT 1 FROM icon_records WHERE ts>? AND ts<=?
          AND json_extract(payload,'$.recommended_chws_sp_c') IS NOT ? LIMIT 1`).get(last.ts,row.ts,row.recommended_chws_sp_c);
      if(change.label==='组合缺失，需核实') return;
      if(!change.start.length && !change.stop.length &&
          (confirmed || row.field_chws_sp_c===row.recommended_chws_sp_c)) return;
      db.prepare('INSERT OR IGNORE INTO outbox VALUES(?,?)').run('hotel:'+row.id,title(row)+'\n'+describe(row));
    });
    db.prepare(`DELETE FROM outbox WHERE id LIKE 'hotel:%' AND substr(id,7) NOT IN
      (SELECT id FROM icon_records WHERE ts>? AND ts<=? AND json_extract(payload,'$.decision_kind') IS NOT 'hold' ORDER BY ts DESC,rowid DESC LIMIT 1)`).run(now()-hour,now());
  }
  function handle({text,quoted='',role,actor,id,imageValue}){
    const inquiry=decisionQuestion(text);
    if(inquiry && !hasPlanRef(quoted) && !hasPlanRef(text)) return inquiry.error??explainDecision(db,inquiry,now(),runtime);
    if(!isHotelInput(text,quoted)) return null;
    const ids=[...new Set((text+' '+quoted).match(reference)??[])];
    if(ids.length>1) return '请引用唯一一条 Hotel ICON 策略。';
    const message=text.replace(reference,'').trim();
    const response=ids.length?proposalReply(message):null;
    const body=response??reportAlias(message.replace(/[？?。！!]+$/u,''));
    const operational=ids.length && body==='策略依据'?null:operationalReport(runtime,body);
    if(operational) return operational;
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
    const heading=(old?'历史快照 · ':'')+title(row);
    if(body==='泵轮换') return heading+'\n'+pumpReport(row);
    if(body==='回路水温') return heading+'\n'+[['客房','guest'],['酒店','hotel'],['学校','school']].map(([label,k])=>
      label+'供／回水 '+number(row[k+'_supply_c'],'°C')+'／'+number(row[k+'_return_c'],'°C')).join('\n');
    if(['策略进度','换好了吗','換好了嗎'].includes(body)) return progress(row);
    if(inquiry || query.test(body) || ['', '为什么','為什麼','点解','點解'].includes(body))
      return heading+'\n'+describe(row)+
        (row.staging_reason?'\n分档依据 '+policyReason(row)+'，预测两小时峰值 '+number(row.forecast_2h_peak_kw,' kW')+'。':
          /为什么|點解|点解|策略依据/.test(body)?'\n此条历史未保存分档原因。':'')+(old?'\n这条记录用于回放，当前运行需求待新数据核实。':'');
    if(/[？?]/u.test(text)) return '疑问句未记为执行反馈。请明确说明已执行的动作和值。';
    if(!ids.length || !actor || role==='viewer') return '请由有操作权限的群成员引用对应策略。';
    if(old || latest()?.id!==row.id) return '该策略已过期或被更新，仅可回放。';
    if(['批准','确认','確認','拒绝','拒絕','取消'].includes(body)){
      if(role!=='approver') return '处理策略需要审批权限。';
      if(!['拒绝','拒絕','取消'].includes(body) && transition(row).label==='组合缺失，需核实') return '策略组合缺失，请先核实。';
      const status=['拒绝','拒絕','取消'].includes(body)?'已拒绝':'已批准';
      db.prepare('INSERT OR IGNORE INTO icon_decisions VALUES(?,?,?,?)').run(row.id,status,actor,now());
      return title(row)+' '+db.prepare('SELECT status FROM icon_decisions WHERE plan=?').get(row.id).status;
    }
    const canonical=canonicalDevices(body).replace(/^己/,'已');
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
    if(water || spoken?.value!=null || imageValue!==undefined){
      value=imageValue??spoken?.value??Number(water[2].replace(',','.'));
      if(!Number.isFinite(value) || value<4 || value>15 || !Number.isFinite(row.recommended_chws_sp_c)) return '无法核实该策略的供水设定值。';
      if(spoken?.names?.length>1){
        if(spoken.names.some(name=>!row.recommended_on?.includes(name))) return '反馈设备与建议组合不符，请核对。';
        for(const name of spoken.names){
          db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)')
            .run(id+':'+name,row.id,actor,name+' 水温',String(value),imageValue===undefined?'文字':'照片',now());
        }
        return title(row)+' 已记录 '+spoken.names.join('、')+' 报称 '+value+'°C'+
          (Math.abs(value-row.recommended_chws_sp_c)>tolerance?'，与建议设定不符':'')+'。待点位核实。';
      }
      const target=water?.[1]?.toUpperCase()??spoken?.names?.[0];
      if(target && !row.recommended_on?.includes(target)) return '该机组不在建议组合内，请核对机号。';
      item=target?target+' 水温':'水温';
    }else if(unit){
      const start=['启动','啟動','开','開'].includes(unit[1]);
      const target=unit[2].toUpperCase();
      if(!transition(row)[start?'start':'stop'].includes(target)) return '此设备动作与该策略不符，请核对。';
      item=(start?'启动 ':'停止 ')+target;
      value='现场已报';
    }else return '请回复「策略进度」、明确的已执行动作或「已改到 7.5 度」。';
    db.prepare('INSERT INTO icon_evidence VALUES(?,?,?,?,?,?,?)').run(id,row.id,actor,item,String(value),imageValue!==undefined?'照片':'文字',now());
    return title(row)+'\n已记录'+(imageValue!==undefined?'照片读数':'现场报称')+'：'+item+' '+value+
      (item.endsWith('水温') && Math.abs(value-row.recommended_chws_sp_c)>tolerance?'，与建议设定不符':'')+'。待点位核实。';
  }
  return {refresh,handle};
}
