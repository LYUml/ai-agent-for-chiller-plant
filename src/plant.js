import {fieldInput,family,planLabel} from './field-language.js';
import {openEvidence} from './request-evidence.js';
import {nextRequestId,requestIds,stripRequestIds,draftId,formatDraft} from './request-id.js';
import {normalizeCommand,shortEdit,switchRequest,switchAction,switchLabel,REQUEST_OPTIONS} from './mention.js';
import { DatabaseSync } from 'node:sqlite';
import {openHotelStrategies} from './hotel-icon/strategy.js';
import { randomUUID } from 'node:crypto';

export const MODES=['手动批准','自动批准','完全权限'];
export function modeRequest(text){
  const t=text.trim().replace(/[？?。]$/,'');
  if(/^(当前模式|查看模式|现在是什么模式|查询模式)$/.test(t)) return 'show';
  const phrase=t.replace(/\s+/gu,'').replace(/[。！？!?吧吗嗎呀啊啦]+$/u,'')
    .replace(/^(?:我想要?|我要|想要?|能不能|可以|可否|請問|请问|麻烦|麻煩|唔該|请|請|帮我|幫我|帮忙|幫忙)+/u,'');
  const changeMode=/^(?:更改|修改|切[换換]|調整|调整|改改|改|[换換])(?:一下子|一[下吓]|下|个|個)?(?:審批|审批|策略)?(?:模式|[权權]限)$/u;
  if(changeMode.test(phrase)) return 'pick';
  const target=phrase.match(/^(?:把|将|將)?(?:(?:审批|審批|策略)?模式|[权權]限)?(?:更改|修改|改|切[换換]|[换換]|[设設]置|[调調]整)(?:一下|下)?(?:到|刀|成|[为為])?(手[动動](?:批准|[审審]批)|自[动動](?:批准|[审審]批)|完全[权權]限)(?:模式)?$/u)?.[1];
  if(target?.startsWith('手')) return '手动批准';
  if(target?.startsWith('自')) return '自动批准';
  if(target) return '完全权限';
}
// Single test group per database. Every reply and simulated write is transactional.
export function createPlant(path = ':memory:', secondApproval = new Set(), {live = false,hotelIcon} = {}) {
  const db = new DatabaseSync(path);
  db.exec('PRAGMA busy_timeout=5000');
  db.exec(`CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS equipment_switches(op TEXT PRIMARY KEY,kind TEXT NOT NULL,origin INTEGER NOT NULL,target INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS operation_events(
      op TEXT NOT NULL, status TEXT NOT NULL, actor TEXT, role TEXT, created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS operation_event_time ON operation_events(op,created);
    CREATE TABLE IF NOT EXISTS ops(id TEXT PRIMARY KEY, unit INTEGER, action TEXT, status TEXT, reason TEXT);
    `);
  if(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tower_switches'").get()){
    db.exec("INSERT OR IGNORE INTO equipment_switches SELECT op,'CT',origin,target FROM tower_switches");
  }
  // Older databases can contain simulator history. Live routing never reads it.
  if(!live){
    db.exec(`CREATE TABLE IF NOT EXISTS points(unit INTEGER PRIMARY KEY, running INTEGER, sampled TEXT);
      CREATE TABLE IF NOT EXISTS commands(op TEXT PRIMARY KEY, submitted TEXT);
      INSERT OR IGNORE INTO points VALUES(1,0,CURRENT_TIMESTAMP),(2,0,CURRENT_TIMESTAMP),(3,0,CURRENT_TIMESTAMP),(4,0,CURRENT_TIMESTAMP);`);
  }
  db.exec('BEGIN IMMEDIATE');
  try {
    const columns=new Set(db.prepare('PRAGMA table_info(ops)').all().map(c=>c.name));
    for(const [name,type] of Object.entries({expires:'INTEGER',source_strategy:'TEXT',created:'INTEGER',replaces:'TEXT',details:'TEXT'})){
      if(!columns.has(name)) db.exec(`ALTER TABLE ops ADD COLUMN ${name} ${type}`);
    }
    db.exec('COMMIT');
  }catch(error){db.exec('ROLLBACK');throw error;}
  const run = (sql,...args) => db.prepare(sql).run(...args);
  const get = (sql,...args) => db.prepare(sql).get(...args);
  db.exec('CREATE TABLE IF NOT EXISTS request_policy(op TEXT PRIMARY KEY, authors TEXT NOT NULL, independent INTEGER NOT NULL)');
  // Disabling independent approval also releases pending requests created under the old rule.
  const requiresPeer=policy=>secondApproval.size>0 && Boolean(policy?.independent);
  const peerPrompt='请另一位具有审批权限的成员确认。';
  function mayDecide(op,actor,role){
    if(role==='viewer') return false;
    const policy=get('SELECT authors,independent FROM request_policy WHERE op=?',op);
    if(!policy) return role==='approver';
    const authors=JSON.parse(policy.authors);
    if(requiresPeer(policy)) return role==='approver' && Boolean(actor) && !authors.includes(actor);
    return role==='approver' || authors.includes(actor);
  }
  const switchFor=id=>get('SELECT kind,origin,target FROM equipment_switches WHERE op=?',id);
  const evidence=openEvidence(db);
  function operationLabel(op){
    if(op.details) return planLabel(JSON.parse(op.details));
    if(op.unit===null) return switchLabel(switchFor(op.id));
    return op.action+' '+op.unit+' 号机';
  }
  function draft(unit,action,reason,deadline=null,source=null,policy=null,move=null,previousId=null,plan=null) {
    const created=Math.floor(Date.now()/1000);
    const expires=previousId?deadline:Math.min(created+600,deadline??Infinity);
    const sameAction=previousId && get('SELECT action FROM ops WHERE id=?',previousId).action===action;
    const id=nextRequestId(db,created,action,move,sameAction?previousId:null);
    const details=plan?JSON.stringify(plan):null;
    run("INSERT INTO ops(id,unit,action,status,reason,expires,source_strategy,created,replaces,details) VALUES(?,?,?,'待确认',?,?,?,?,?,?)",
      id,unit,action,reason,expires,source,created,previousId,details);
    if(move) run('INSERT INTO equipment_switches VALUES(?,?,?,?)',id,move.kind,move.from,move.to);
    if(policy) run("INSERT INTO request_policy VALUES(?,?,?)",id,JSON.stringify(policy.authors),Number(policy.independent));
    const label=(live?'':'模拟 ')+operationLabel({id,unit,action,details});
    const basis=reason+(requiresPeer(policy)?'。'+peerPrompt:'');
    return formatDraft(id,label,basis,created,expires);
  }
  function draftPlan(plan,actor,previous,policy){
    const singleChiller=plan.code==='WCC-ON'||plan.code==='WCC-OFF';
    const step=plan.steps[0];
    const unit=singleChiller?Number(step.device.at(-1)):null;
    const action=singleChiller?(step.action==='ON'?'启动':'停止'):plan.code;
    const authors=policy?JSON.parse(policy.authors):[];
    if(actor && !authors.includes(actor)) authors.push(actor);
    const independent=requiresPeer(policy) || (singleChiller?secondApproval.has(action):secondApproval.size>0);
    return draft(unit,action,plan.reason??(previous?'工程师修改申请':'工程师直接要求'),
      previous?.expires,previous?.source_strategy,{authors,independent},null,previous?.id,singleChiller?null:plan);
  }
  db.exec("CREATE TABLE IF NOT EXISTS mode_setting(id INTEGER PRIMARY KEY, mode TEXT, revision INTEGER); INSERT OR IGNORE INTO mode_setting VALUES(1,'手动批准',0); CREATE TABLE IF NOT EXISTS mode_poll(message TEXT PRIMARY KEY, revision INTEGER, expires INTEGER)");
  const setting=()=>get('SELECT mode,revision FROM mode_setting WHERE id=1');
  function strategy(unit=2, messageId) {
    if(live) return "示例策略已停用。";
    if(![2,3].includes(unit)) throw Error('Unsupported simulated unit');
    db.exec('BEGIN IMMEDIATE');
    try {
      const fresh = messageId === undefined ||
        run('INSERT OR IGNORE INTO messages VALUES(?)',messageId).changes === 1;
      const result = fresh ? newStrategy(unit) : null;
      db.exec('COMMIT');
      return result;
    }catch(error){db.exec('ROLLBACK');throw error;}
  }
  function newStrategy(unit,action='启动',reason='样例预测显示下一小时负荷上升，当前 '+unit+' 号机停机', deadline=null, source=null) {
    const p=live?null:get('SELECT * FROM points WHERE unit=?',unit);
    if(p && p.running===Number(action==='启动')) return '模拟策略检查：'+unit+' 号机已达目标，无需'+action+'。';
    const {mode}=setting();
    const automatic=mode==='完全权限' || (mode==='自动批准' && unit===2 && action==='启动');
    const proposal=draft(unit,action,reason,deadline,source);
    if(!automatic) return proposal;
    const id=draftId(proposal);
    return (live?'策略（':'模拟策略（')+mode+'）：'+route({text:'确认 '+id,operator:true});

  }
  db.exec('CREATE TABLE IF NOT EXISTS intent_choices(actor TEXT PRIMARY KEY, request TEXT, unit INTEGER, expires INTEGER)');
  function route({id,text,observation,imageValue,quoted='',operator=false,actor=null,role=operator?'approver':'viewer',askUnit,intentChoice,quotedRequest}) {
    if(askUnit){
      run('INSERT OR REPLACE INTO intent_choices VALUES(?,?,?,unixepoch()+300)',actor,id,askUnit);
      return '你想查 '+askUnit+' 号机的状态，还是申请启动？请在 5 分钟内直接回复「查状态」或「申请启动」，也可以回复「取消」。';
    }
    if(intentChoice){
      const pending=get('SELECT * FROM intent_choices WHERE actor=? AND expires>unixepoch()',actor);
      if(!pending || (quotedRequest && quotedRequest!==pending.request)) return null;
      run('DELETE FROM intent_choices WHERE actor=?',actor);
      if(text==='取消') return '已取消这次询问。';
      text=(text.startsWith('查')?'查询 ':'启动 ')+pending.unit+' 号机';
    }
    if(hotel && !askUnit && !intentChoice && !requestIds(quoted).length){
      const result=hotel.handle({id,text:observation?.intent==='need'?'当前策略':text,quoted,role,actor,imageValue});
      if(result!==null) return result;
    }
    if(observation?.intent==='need'){
      return '当前没有实时负荷和可用容量数据，无法判断是否需要加机。可以查询机组状态或引用一条策略查看当次依据。';
    }
    if(observation?.intent==='feedback'){
      if(role==='viewer') return '你当前拥有只读权限，可以查询设备状态。记录现场反馈需要操作权限。';
      run('INSERT INTO feedback VALUES(?,?)',id,text+' '+quoted);
      if(live) return evidence.record({id,actor,role,text},null,{state:'现场报称',
        names:observation.unit?['WCC'+observation.unit]:[]});
      const point=get('SELECT running,sampled FROM points WHERE unit=?',observation.unit);
      return point
        ? '已记录现场反馈。模拟点位显示 '+observation.unit+' 号机'+(point.running?'运行':'停机')+'，采样时间 '+point.sampled+' UTC。'
        : '已记录现场反馈。当前没有对应设备的模拟点位可供核对。';
    }
    const t=normalizeCommand(text.trim());
    const request=modeRequest(t);
    if(request==='show') return '当前策略模式：'+setting().mode;
    if(MODES.includes(request)){
      if(role!=='approver') return '修改策略模式需要审批权限。';
      run('UPDATE mode_setting SET mode=?, revision=revision+1 WHERE id=1',request);
      return '模式更改已生效。当前策略模式：'+request+'。';
    }
    const ids=[...new Set(requestIds(t+' '+quoted))];
    if(ids.length>1) return '请引用对应操作消息或附上唯一操作编号。';
    const op=ids.length?get('SELECT * FROM ops WHERE id=?',ids[0]):null;
    if(ids.length && !op) return '请引用对应操作消息或附上唯一操作编号。';
    const previousMove=op?.unit===null?switchFor(op.id):null;
    let body=normalizeCommand(stripRequestIds(t));
    const input=fieldInput(body);
    if(input?.error) return input.error;
    if(input?.type==='definition') return input.answer;
    if(input?.type==='notice') return null;
    if(input?.type==='report') body='报告';
    if(input?.type==='why' || input?.type==='waterQuery'){
      if(!op){
        if(!hotel) return '请引用对应策略。';
        if(input.type==='why') return hotel.handle({text:'策略依据'});
        return '以下为全站设定记录。各机实际设定值待核实。\n'+hotel.handle({text:'最新策略'});
      }
      if(input.type==='waterQuery') return evidence.progress(op);
      body='为什么';
    }
    if(input?.type==='audit') return evidence.audit(input.names);
    if(input?.type==='progress') return op?evidence.progress(op):'请引用要查询的申请。';
    if(input?.type==='feedback' || imageValue!==undefined){
      const report=imageValue===undefined?input:{names:input?.names??[],value:imageValue,state:'仪表照片'};
      if(!live && !op && report.names.length===1 && family(report.names[0])==='WCC')
        return route({id,text,actor,role,observation:{intent:'feedback',unit:Number(report.names[0].at(-1))}});
      return evidence.record({id,actor,role,text},op,report);
    }
    if(input?.type==='need') return route({id,text:'当前策略',actor,role,observation:{intent:'need'}});
    if(input?.type==='read'){
      const name=input.names[0];
      if(input.names.length===1 && family(name)==='WCC' && !input.detail) body='查询 '+name.at(-1)+' 号机';
      else return 'equipment-read:'+input.names.join(',')+(input.detail?':detail':'');
    }
    const oldPlan=op?.details?JSON.parse(op.details):null;
    const revisedUnit=shortEdit(body);
    if(revisedUnit && !oldPlan){
      if(!op) return '请引用对应操作消息或附上唯一操作编号。';
      if(!previousMove && revisedUnit>4) return '冷机编号范围是 1–4，请核对机号。';
      body=previousMove?'改成 '+previousMove.kind+revisedUnit:'改成 '+revisedUnit+' 号机';
    }
    let plan=input?.type==='plan'?input:null;
    if(input?.type==='actionEdit' || input?.type==='setEdit' || (oldPlan && revisedUnit)){
      if(!op) return '请引用待修改的申请。';
      const oldStep=oldPlan?.steps[0]??{device:'WCC'+op.unit,action:op.action==='启动'?'ON':'OFF'};
      if(previousMove || oldPlan?.steps.length>1) return '请写出完整的新申请，保留各设备和步骤。';
      const kind=family(oldStep.device);
      const name=revisedUnit?kind+revisedUnit:oldStep.device;
      const next=input?.action??oldStep.action;
      if(!family(name) || (input?.type==='setEdit' && oldStep.action!=='SET') ||
        (input?.type==='actionEdit' && oldStep.action==='SET')) return '请核对设备和原申请的动作类型。';
      plan=fieldInput(next==='SET'?name+'设到'+(input?.value??oldStep.value)+'度':(next==='ON'?'启动':'停止')+name);
      if(plan?.type!=='plan') return '请核对机号和设定值。';
    }
    if(plan && !op){
      if(role==='viewer') return '提交操作申请需要操作权限或审批权限。';
      return draftPlan(plan,actor);
    }
    let move=plan?null:switchRequest(body,op?.unit===null);
    if(oldPlan && move?.revise && !move.from && oldPlan.steps.length===1){
      if(move.kind!==family(oldPlan.steps[0].device)) return '设备类型不一致，请核对原申请。';
      plan={...oldPlan,steps:[{...oldPlan.steps[0],device:move.kind+move.to}]};
      move=null;
    }

    if(move?.error) return move.error;
    if(move && !move.revise && !ids.length){
      if(role==='viewer') return '提交操作申请需要操作权限或审批权限。';
      if(move.from===move.to) return '转出和转入设备相同，请核对编号。';
      const action=switchAction(move.kind);
      const basis=/漏水/.test(body)?'现场报告水泵漏水':/[溫温]度[熱热]/.test(body)?'现场报告温度偏高':'工程师申请'+action;
      return draft(null,action,basis,null,null,
        {authors:actor?[actor]:[],independent:secondApproval.size>0},move);
    }
    const unit=body.match(/(?<!\d)([1-4])\s*号机/);
    if (/^(查询|状态|现在|.*开了吗)/.test(body) && unit) {
      if(live) return 'influx-read:'+unit[1];
      const p=get('SELECT * FROM points WHERE unit=?',+unit[1]);
      return `模拟点位：${p.unit} 号机${p.running?'运行':'停机'}，采样时间 ${p.sampled} UTC。`;
    }
    if(live && /^(报告|report)$/i.test(body)) return 'influx-read:report';
    if (/^(报告|report)$/i.test(body)) return '模拟运行报告：'+db.prepare('SELECT * FROM points ORDER BY unit').all().map(p=>p.unit+' 号机'+(p.running?'运行':'停机')).join('，')+'；累计模拟命令 '+get('SELECT count(*) n FROM commands').n+' 条。';
    if(!plan && !move && !/^(确认|拒绝|修改|改成|为什么|暂缓|先别|已经手动|收到|可以)/.test(body)) return null;
    if(body==='收到') return null;
    if(!op) return '请引用对应操作消息或附上唯一操作编号。';
    if(body.startsWith('为什么') && hotel){
      const kind=previousMove?.kind??(oldPlan?family(oldPlan.steps[0].device):'WCC');
      return hotel.explainOperation(op,operationLabel(op),kind);
    }
    if(body.startsWith('为什么')) return op.id+' 的记录依据：'+op.reason+(op.source_strategy?'（来源策略：'+op.source_strategy+'）':'');
    if(role==='viewer') return '处理此操作需要操作权限或审批权限。';
    if(['确认','拒绝'].includes(body) && !mayDecide(op.id,actor,role))
      return '这项申请需要由符合条件且具有审批权限的成员处理。';
    const policy=get('SELECT * FROM request_policy WHERE op=?',op.id);
    const authors=policy?JSON.parse(policy.authors):[];
    if(role==='operator' && !authors.includes(actor)) return '仅可调整自己提交的申请。';
    if(op.status!=='待确认' && op.status!=='暂缓') return op.id+' 当前状态：'+op.status;
    const status=s=>{
      run('UPDATE ops SET status=? WHERE id=?',s,op.id);
      run('INSERT INTO operation_events(op,status,actor,role,created) VALUES(?,?,?,?,unixepoch())',op.id,s,actor,role);
    };
    if (!op.expires || op.expires <= Date.now()/1000) {
      status('已过期');
      return '操作编号 '+op.id+' 已过期，请重新发起操作。';
    }
    if(/^(暂缓|先别)/.test(body)) {status('暂缓');return '已暂缓 '+op.id+(/为什么/.test(body)?'。记录依据：'+op.reason:'');}
    if(body==='拒绝') {status('已拒绝');return '已拒绝 '+op.id;}
    if(plan){
      const single=plan.code==='WCC-ON'||plan.code==='WCC-OFF';
      const singleDeviceEdit=oldPlan?.steps.length===1 && plan.steps.length===1 &&
        family(oldPlan.steps[0].device)===family(plan.steps[0].device) &&
        (oldPlan.steps[0].action==='SET')===(plan.steps[0].action==='SET');
      if(previousMove || (oldPlan?oldPlan.code!==plan.code && !singleDeviceEdit:!single))
        return '设备或动作类型不一致，请核对原申请。';
      status('已替换');
      return draftPlan(plan,actor,op,policy);
    }
    if(move || /^(修改为|改成)\s*[1-4]\s*号机$/.test(body)){
      if(oldPlan) return '请写出完整的新申请，保留各设备和步骤。';
      if(move?.kind!==previousMove?.kind) return '设备类型不一致，请核对原申请。';
      if(move){
        move.from??=previousMove.origin;
        if(move.from===move.to) return '转出和转入设备相同，请核对编号。';
        if(move.from===previousMove.origin && move.to===previousMove.target) return op.id+' 申请已是该组合。';
      }
      status('已替换');
      const independent=requiresPeer(policy) || (previousMove?secondApproval.size>0:secondApproval.has(op.action));
      const updatedPolicy=policy || independent ? {
        authors:[...new Set([...authors,actor].filter(Boolean))],independent
      } : null;
      return draft(move?null:+unit[1],op.action,'工程师修改了待确认操作的目标设备',op.expires,op.source_strategy,updatedPolicy,move,op.id);
    }
    const p=live?null:get('SELECT * FROM points WHERE unit=?',op.unit);
    if(body.startsWith('已经手动')) {run('INSERT INTO feedback VALUES(?,?)',id,text+' '+quoted);status('暂缓');if(live || previousMove || oldPlan) return '已暂缓并记录现场反馈。';return '已暂缓并记录现场反馈；模拟点位显示'+(p.running?'运行':'停机')+'，请核对。';}
    if(body!=='确认') return '请明确回复「确认 '+op.id+'」、拒绝、暂缓或'+(previousMove?'改成 '+previousMove.kind+' 加目标编号。':'改成 3 号机。');
    if(live || previousMove || oldPlan){status('已批准');return op.id+' · '+operationLabel(op)+'申请已批准。';}
    // A confirmed target supersedes earlier conflicting proposals, even when
    // the unit already has the requested state. A draft alone changes nothing.
    run(`UPDATE ops SET status='已被后续确认取代'
         WHERE unit=? AND action<>? AND status IN ('待确认','暂缓')
           AND rowid < (SELECT rowid FROM ops WHERE id=?)`, op.unit, op.action, op.id);
    const target=Number(op.action==='启动');
    if(p.running===target) {status('已达目标');return '模拟点位已达目标，无需发令。';}
    run('INSERT INTO commands VALUES(?,CURRENT_TIMESTAMP)',op.id);
    run('UPDATE points SET running=?, sampled=CURRENT_TIMESTAMP WHERE unit=?',target,op.unit);
    status('模拟执行完成');
    return op.id+' 模拟后台已接收；模拟点位回读：'+op.unit+' 号机'+(get('SELECT running FROM points WHERE unit=?',op.unit).running?'运行':'停机')+'。';
  }
  db.exec('CREATE TABLE IF NOT EXISTS feedback(message TEXT PRIMARY KEY, content TEXT)');
  db.exec('CREATE TABLE IF NOT EXISTS polls(message TEXT PRIMARY KEY, op TEXT NOT NULL)');
  db.exec('CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, body TEXT NOT NULL)');
  db.exec('CREATE TABLE IF NOT EXISTS decided_poll(message TEXT PRIMARY KEY, voter TEXT, accepted TEXT, seen TEXT, decided INTEGER)');
  db.exec('CREATE TABLE IF NOT EXISTS clarifications(sender TEXT PRIMARY KEY, prompt TEXT, request TEXT, until INTEGER)');
  const clarifications={
    active(prompt){return Boolean(get('SELECT 1 FROM clarifications WHERE prompt=? AND until>?',prompt,Date.now()));},
    read(){
      run('DELETE FROM clarifications WHERE until<=?',Date.now());
      return db.prepare('SELECT * FROM clarifications').all();
    },
    save(sender,entry){
      run('INSERT OR REPLACE INTO clarifications VALUES(?,?,?,?)',sender,entry.prompt,entry.request,entry.until);
    },
    remove(sender,prompt){
      return run('DELETE FROM clarifications WHERE sender=? AND prompt=?',sender,prompt).changes===1;
    }
  };
  db.exec('CREATE TABLE IF NOT EXISTS strategy_input(id TEXT PRIMARY KEY, payload TEXT NOT NULL)');
  function submitStrategy({id,unit,action,reason,expiresAt}){
    const deadline=Date.parse(expiresAt);
    if(typeof id!=='string' || !/^[A-Za-z0-9_-]{1,80}$/.test(id) ||
       ![2,3].includes(unit) || !['启动','停止'].includes(action) ||
       typeof reason!=='string' || !reason.trim() || reason.length>1000 || !Number.isFinite(deadline))
      throw Error('Invalid strategy: expected id, unit, action, reason and expiresAt');
    const payload=JSON.stringify([unit,action,reason,deadline]);
    db.exec('BEGIN IMMEDIATE');
    try{
      const prior=get('SELECT payload FROM strategy_input WHERE id=?',id);
      if(prior && prior.payload!==payload) throw Error('Strategy ID already used with different data');
      if(!prior){
        if(deadline<=Date.now()) throw Error('Strategy expired');
        run('INSERT INTO strategy_input VALUES(?,?)',id,payload);
        const result=newStrategy(unit,action,reason,Math.floor(deadline/1000),id);
        run('INSERT INTO outbox VALUES(?,?)','strategy:'+id,result);
      }
      db.exec('COMMIT');
      return prior?'duplicate':'accepted';
    }catch(error){db.exec('ROLLBACK');throw error;}
  }
  function proposalState(id){
    const op=get('SELECT status,expires FROM ops WHERE id=?',id);
    if(!op) return '未知';
    if(op.status==='待确认' && op.expires*1000<=Date.now()) return '已过期';
    return op.status;
  }
  db.exec(`CREATE TABLE IF NOT EXISTS outgoing_messages(id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS group_link(id INTEGER PRIMARY KEY, enabled INTEGER, checked INTEGER, state TEXT);
    CREATE TABLE IF NOT EXISTS sent_replies(message TEXT PRIMARY KEY, request TEXT, sent INTEGER);`);
  if(!db.prepare('PRAGMA table_info(sent_replies)').all().some(c=>c.name==='ack'))
    db.exec('ALTER TABLE sent_replies ADD COLUMN ack INTEGER');
  db.exec("CREATE TABLE IF NOT EXISTS request_menu(message TEXT PRIMARY KEY, sender TEXT NOT NULL, expires INTEGER)");
  if(!db.prepare('PRAGMA table_info(request_menu)').all().some(c=>c.name==='options'))
    db.exec('ALTER TABLE request_menu ADD COLUMN options TEXT');
  // Outstanding checks from the previous version require a fresh vote.
  if(live) db.exec(`BEGIN IMMEDIATE;
    INSERT OR IGNORE INTO outbox(id,body)
      SELECT 'resume:'||id, '[申请 · 操作编号：'||id||'] 启动 '||unit||' 号机。请在原有效期内确认或取消。'
      FROM ops WHERE status IN ('预检中','复核中') AND expires>unixepoch();
    UPDATE ops SET status=CASE WHEN expires>unixepoch() THEN '待确认' ELSE '已过期' END
      WHERE status IN ('预检中','复核中');
    COMMIT;`);
  const hotel=hotelIcon?openHotelStrategies(db,hotelIcon):null;
  return {
    async offerRequestMenu(id,sender,send,options=REQUEST_OPTIONS){
      if(!run('INSERT OR IGNORE INTO messages VALUES(?)',id).changes) return;
      try{
        const sent=await send(options);
        run('DELETE FROM request_menu WHERE expires<=unixepoch()');
        run('INSERT INTO request_menu(message,sender,expires,options) VALUES(?,?,unixepoch()+300,?)',sent.id._serialized,sender,JSON.stringify(options));
      }catch(error){
        run('DELETE FROM messages WHERE id=?',id);
        throw error;
      }
    },
    hotelEnabled:Boolean(hotel),
    waterSequence:()=>hotel?get('SELECT coalesce(max(rowid),0) n FROM water_reports').n:0,
    pendingFeedback:text=>hotel?.pendingFeedback(text),
    refreshHotel:()=>hotel?.refresh(),
    linkState(state){
      run(`INSERT INTO group_link VALUES(1,unixepoch(),unixepoch(),?)
        ON CONFLICT(id) DO UPDATE SET checked=excluded.checked,state=excluded.state`,state);
      return get('SELECT enabled FROM group_link WHERE id=1').enabled;
    },
    hasMessage(id){return Boolean(get('SELECT 1 FROM messages WHERE id=?',id));},
    rememberOutgoing(id,request){
      run('INSERT OR IGNORE INTO outgoing_messages VALUES(?)',id);
      if(request) run('INSERT OR IGNORE INTO sent_replies(message,request,sent) VALUES(?,?,unixepoch())',id,request);
    },
    updateReceipt(id,ack){
      if(Number.isInteger(ack)) run('UPDATE sent_replies SET ack=? WHERE message=? AND (ack IS NULL OR ack<?)',ack,id,ack);
    },
    isOutgoing(id){return Boolean(get("SELECT 1 FROM outgoing_messages WHERE id=?",id));},
    strategy,submitStrategy,setting,clarifications,proposalState,
    proposalLabel:id=>operationLabel(get('SELECT * FROM ops WHERE id=?',id)),
    bindIntentPrompt(actor,request,prompt){
      run('UPDATE intent_choices SET request=? WHERE actor=? AND request=?',prompt,actor,request);
    },
    bindModePoll(message,revision){run('INSERT INTO mode_poll VALUES(?,?,unixepoch()+600)',message,revision);},
    notifyExpiredModePolls(){
      db.exec('BEGIN IMMEDIATE');
      try {
        run("INSERT OR IGNORE INTO outbox SELECT 'expired-mode:'||message, '未改变策略模式。当前策略模式：'||mode||'。' FROM mode_poll JOIN mode_setting USING(revision) WHERE expires<=unixepoch()");
        run('DELETE FROM mode_poll WHERE expires<=unixepoch()');
        db.exec('COMMIT');
      }catch(error){db.exec('ROLLBACK');throw error;}
    },
    queueReply(body,quote){
      run('INSERT INTO outbox VALUES(?,?)','delivery:'+randomUUID()+(quote?':'+quote:''),body);
    },
    pendingReplies(){
      const replies=db.prepare('SELECT id, body FROM outbox ORDER BY rowid').all();
      if(!secondApproval.size){
        for(const reply of replies) reply.body=reply.body.replace(peerPrompt,'');
      }
      return replies;
    },
    markReplySent(id){run('DELETE FROM outbox WHERE id=?',id);},
    pendingPolls(){return db.prepare("SELECT message FROM polls JOIN ops ON polls.op=ops.id WHERE status IN ('待确认','暂缓') AND expires > unixepoch() UNION ALL SELECT message FROM mode_poll WHERE revision=(SELECT revision FROM mode_setting WHERE id=1) AND expires>unixepoch() UNION SELECT message FROM request_menu WHERE expires>unixepoch() UNION SELECT prompt AS message FROM clarifications WHERE until>unixepoch()*1000 UNION SELECT message FROM decided_poll WHERE decided>unixepoch()-86400 ORDER BY message").all();},
    bindPoll(message,op){run('INSERT INTO polls VALUES(?,?)',message,op);},
    vote(message,choice,voter,role='approver'){
      const menu=get('SELECT options FROM request_menu WHERE message=?',message);
      if(menu){
        if(!voter || !(menu.options?JSON.parse(menu.options):REQUEST_OPTIONS).includes(choice)) return null;
        return this.handle({id:'menu:'+message,menu:message,text:choice,actor:voter,role},'');
      }
      if(['需要助手处理','不用'].includes(choice)){
        return this.handle({id:'intervene:'+message,intervention:message,choice,actor:voter,role},'');
      }
      if(role==='viewer') return null;
      const previous=get('SELECT * FROM decided_poll WHERE message=?',message);
      if(previous){
        if(!voter || voter!==previous.voter || !choice || previous.seen===choice) return null;
        db.exec('BEGIN IMMEDIATE');
        try{
          run('UPDATE decided_poll SET seen=? WHERE message=?',choice,message);
          const notice=MODES.includes(previous.accepted)
            ? '当前使用「'+setting().mode+'」。这轮模式选择已经结束，想换个模式的话，发送「改模式」就能重新选择。'
            : '这项操作已经处理过了。如需调整，请重新发起操作。';
          run('INSERT INTO outbox VALUES(?,?)','revote:'+randomUUID(),notice);
          db.exec('COMMIT');
          return notice;
        }catch(error){db.exec('ROLLBACK');throw error;}
      }
      const decision=voter?{message,choice,voter}:null;
      if(MODES.includes(choice)){
        if(role!=='approver') return null;
        const active=get('SELECT message FROM mode_poll WHERE message=? AND expires>unixepoch() AND revision=?',message,setting().revision);
        if(!active) return null;
        return this.handle({id:'mode:'+message,text:'切换到'+choice,operator:true},'',decision);
      }
      const poll=get('SELECT op FROM polls WHERE message=?',message);
      if(!poll || !mayDecide(poll.op,voter,role) || !['确认','拒绝'].includes(choice)) return null;
      return this.handle({id:'poll:'+message,text:choice+' '+poll.op,role,actor:voter},'收到投票「'+(choice==='确认'?'确认操作':'取消操作')+'」。',decision);
    },
    handle(m, replyPrefix, decision){
    db.exec('BEGIN IMMEDIATE');
    try {
      if(m.menu && !run('DELETE FROM request_menu WHERE message=? AND sender=? AND expires>unixepoch()',m.menu,m.actor).changes){
        db.exec('COMMIT');return null;
      }
      if(m.intervention){
        const request=get('SELECT * FROM clarifications WHERE prompt=? AND sender=? AND until>?',m.intervention,m.actor,Date.now());
        if(!request){db.exec('COMMIT');return null;}
        run('DELETE FROM clarifications WHERE prompt=? AND sender=?',m.intervention,m.actor);
        m={...m,text:request.request};
      }
      const fresh=run('INSERT OR IGNORE INTO messages VALUES(?)',m.id).changes;
      const reply=fresh?(m.intervention && m.choice==='不用' ? null : route(m)):null;
      if(reply && m.enqueueReply)
        run('INSERT INTO outbox VALUES(?,?)','delivery:chat:'+m.id,reply);
      if(reply && decision) run('INSERT INTO decided_poll VALUES(?,?,?,?,unixepoch())',decision.message,decision.voter,decision.choice,decision.choice);
      if(reply && replyPrefix!==undefined) run('INSERT INTO outbox VALUES(?,?)',m.id,replyPrefix+reply);
      db.exec('COMMIT');return m.enqueueReply?null:reply;
    } catch(e){db.exec('ROLLBACK');throw e;}
  }};
}
