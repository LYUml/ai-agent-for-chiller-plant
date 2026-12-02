import {equipment,unitNumber,canonicalDevices,requestPhrase,transfer,switchRequest} from './mention.js';

const device=/^(WCC|CT|SCHWP|PCHWP|CWP)([1-6])$/;
const tokens=/(?<![a-z0-9])(?:WCC|CT|SCHWP|PCHWP|CWP)[1-6](?!\d)/gi;
const action=/^(?:加[开開]|[开開](?:[启啟起動]|返)?|[启啟起][动動]|起|投入[运運]行|停(?:止|低|[机機]|下[來来])?|[关關](?:[闭閉掉])?|退出[运運]行|切走|熄咗)$/u;
const verbOf=word=>/^(?:停|关|關|熄|退出|切走)/u.test(word)?'OFF':'ON';
const setVerb=/(?:[设設]定(?:值)?|[设設]|[调調](?:整)?|改(?:水[温溫])?|set)\s*(?:[返反]?做|[为為到至去成]|成[为為])?\s*(-?\d+(?:\.\d+)?|[四五六七八九])\s*(?:°?\s*C|度)?(?:出水)?$/iu;
const completed=/(?:已|己(?=set|ser|[开開停改調调]|relinquish)|手[动動].*了|已關|未關到|現手動|現時.*手動|調整了|[开開停熄]咗|行了|完成|跳[停掣]|故障|trip alarm|漏水|維修中|檢修中|大修|修理中|開唔到|修理工作|控制信号不稳定|relinquish)/iu;
const uncertain=/[?？]|是否|有[冇无無]|係咪|未|沒有|没有|不要|唔好|別|别|如果|可能|考慮|考虑|準備|准备|明天|明早|稍後|稍后|「|引述/u;

export function family(name){
  const m=device.exec(name);
  return m && Number(m[2])<=equipment[m[1]].max?m[1]:null;
}

function deviceList(text){
  const list=text.trim().replace(/(WCC[1-4])\s+(?=WCC)/g,'$1+').split(/\s*(?:\+|、|及|和|與|与|同|&|,)\s*/);
  const kind=family(list[0]);
  if(!kind) return null;
  const names=list.map(v=>/^[1-6]$/.test(v)?kind+v:v);
  if(names.some(v=>family(v)!==kind) || new Set(names).size!==names.length) return null;
  return names;
}

function oneAction(text){
  // Field shorthand can repeat the equipment suffix after CH1, or use +CH4號行機.
  text=text.replace(/(WCC[1-4])\s*(?:[號号]\s*)?[机機]$/u,'$1')
    .replace(/^\+?\s*(WCC[1-4])\s*[號号]?\s*行[機机]$/u,'启动 $1')
    .replace(/^\+\s*(WCC[1-4])$/u,'启动 $1');
  const name=text.match(tokens)?.[0];
  if(!name || !family(name)) return null;
  const word=text.replace(name,'').trim();
  if(!action.test(word) || !(text.startsWith(name)||text.endsWith(name))) return null;
  return {device:name,action:verbOf(word)};
}

function temperature(value){
  return Number.isNaN(Number(value))?'零一二三四五六七八九'.indexOf(value):Number(value);
}

function settings(text,inherited){
  const m=setVerb.exec(text);
  if(!m) return null;
  const head=text.slice(0,m.index).trim().replace(/^(把|[将將])/u,'').trim()
    .replace(/(?:的|嘅)?(?:冷[冻凍]水|供水|出水|水)?(?:[温溫]度?|[设設]定值?)?(?:[设設]定值?)?\s*$/u,'').trim();
  const names=head?deviceList(head):inherited;
  const value=temperature(m[1]);
  if(!names?.length || family(names[0])!=='WCC' || value<4 || value>15) return null;
  return names.map(device=>({device,action:'SET',value}));
}

export function stepLabel(step){
  if(step.action==='SET') return step.device+' 供水设定 '+step.value+'°C';
  return (step.action==='ON'?'启动 ':'停止 ')+step.device;
}

export function planLabel(plan){
  if(plan.before) return plan.before.join('＋')+' → '+plan.after.join('＋')+'（'+plan.steps.map(stepLabel).join('、')+'）';
  if(plan.waitForRun) return plan.steps.map(stepLabel).join(' → 确认运行后 ');
  return plan.steps.map(s=>(s.afterFeedback??'')+stepLabel(s)).join(plan.ordered?' → ':'、');
}

function plan(steps,details={}){
  const kind=family(steps[0].device);
  const code=steps.every(s=>s.action==='SET')?'SET':steps.length===1&&!details.before?steps[0].action:'SEQ';
  return {type:'plan',code:kind+'-'+code,steps,...details};
}

// Short requests carry no reliable device type. The requester chooses before approval.
function choices(phrase){
  const pump=phrase.match(/([1-6])[號号](?:[運运]水)?泵(?:漏水)?\s*(?:麻[烦煩])?[轉转](?:行)?([1-6])[號号]泵$/u);
  if(pump && !uncertain.test(phrase) && !/已|己/.test(phrase) && pump[1]!==pump[2])
    return {type:'menu',options:['CWP','PCHWP','SCHWP'].map(k=>k+pump[1]+'转'+k+pump[2])};
  const options=phrase.match(/((?:CWP|PCHWP|SCHWP)[1-6]).*?[转轉](?:行)?0?([1-6])或0?([1-6])$/su);
  if(options && !uncertain.test(phrase) && !/已|己/.test(phrase)){
    const targets=[...new Set(options.slice(2))].filter(n=>n!==options[1].at(-1));
    if(targets.length===2) return {type:'menu',options:targets.map(n=>options[1]+'转'+family(options[1])+n)};
  }
  const single=phrase.match(/^(加?[开開]|[启啟][动動]|停[止]?|[关關])\s*([一二三四五六1-6])[号號]$/u);
  const pair=phrase.match(/^([一二三四五六1-6])[号號]\s*[转轉换換](?:到|行)?\s*([一二三四五六1-6])[号號]$/u);
  if(single || pair){
    const a=unitNumber((single??pair)[2]);
    const b=pair?unitNumber(pair[1]):a;
    if(pair && a===b) return {error:'转出和转入编号相同，请核对。'};
    const options=Object.keys(equipment).filter(k=>equipment[k].max>=Math.max(a,b)).map(k=>
      pair?k+b+'转'+k+a:(verbOf(single[1])==='ON'?'启动 ':'停止 ')+k+a);
    return {type:'menu',options};
  }
  if(/^(?:加?[开開]|[启啟][动動])(?:[个個]|一[台部])?大[机機]$/.test(phrase))
    return {type:'menu',options:[1,2,3].map(i=>'启动 '+i+' 号机')};
  if(/^(?:加?[开開]|[启啟][动動])(?:[个個]|一[台部])?[小細细][机機]$/.test(phrase))
    return plan([{device:'WCC4',action:'ON'}]);
  const destination=phrase.match(/^(?:可否)?[轉转]行(WCC[1-4])$/u);
  if(destination) return {type:'menu',options:[1,2,3,4].filter(n=>'WCC'+n!==destination[1]).map(n=>'WCC'+n+'转'+destination[1])};
  if(/(?:由)?[小細细]機轉大機/.test(phrase) && !uncertain.test(phrase) && !completed.test(phrase))
    return {type:'menu',options:[1,2,3].map(n=>'WCC4转WCC'+n)};
  return null;
}

const reportNames={'該模式':'改模式','该模式':'改模式','負荷預測':'负荷预测','預測誤差':'预测误差','冷卻塔狀態':'冷却塔状态','冷卻塔':'冷却塔','泵輪換':'泵轮换','策略依據':'策略依据','回路水溫':'回路水温','告警狀態':'告警状态','策略進度':'策略进度'};
export function reportAlias(text){
  const key=text.trim().replace(/[？?。!！]+$/u,'');
  const legacy=key.match(/^(?:查(?:询|詢)?\s*|[历歷]史策略\s*)?#?CHILLER-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)$/i);
  if(legacy) return '历史策略 '+legacy.slice(1,4).join('-')+' '+legacy.slice(4).join(':');
  return Object.hasOwn(reportNames,key)?reportNames[key]:text.replace(/^歷史策略/u,'历史策略').replace(/^節能日報/u,'节能日报');
}

export function matchesModelTarget(text,unit){
  const phrase=canonicalDevices(text);
  const names=new Set(phrase.match(tokens));
  return names.size===1 && names.has('WCC'+unit) && !completed.test(phrase) &&
    !/setpoint|°C|度|未|不要|別|别|唔好|不用|唔使|如果|明天|明早|稍後|稍后|可能|引述|考慮|考虑|同時|同时|然後|然后/u.test(phrase);
}

export function fieldInput(text){
  const phrase=canonicalDevices(requestPhrase(text));
  const names=[...new Set(phrase.match(tokens)??[])].filter(family);
  if(/#CHILLER-\d|^\[(?:编号|申请)\]|^🤖/iu.test(phrase)) return {type:'notice'};
  if(/^(?:[换換]好了[嗎吗]|(?:申[请請]|策略)?[进進]度|完成了[嗎吗])[?？]?$/u.test(phrase)) return {type:'progress'};
  if(/^AI\s*(?:优化|優化)?(?:推荐|推薦|今日.*建议)/iu.test(phrase)) return {type:'notice'};
  if(names.length && switchRequest(text)?.from) return null;
  if(/(?:冷站|運行|运行|整體|整体).*(?:報表|报表|摘要|概況|概况|報告|报告|summary)/iu.test(phrase))
    return {type:'report'};
  if(/(?:策略|建議|建议).*(?:基於|根据|根據|依据|理由)|(?:點解|点解|为什么).*(?:策略|建议|建議)/u.test(phrase))
    return {type:'why'};
  if(/(?:setpoint|set|供水[温溫]度).*(?:幾度|几度|多少|有否需要|是否.*修改|是否.*更改)/iu.test(phrase))
    return {type:'waterQuery',names};
  if(!names.length && /冷[机機].*(?:[开開]住未|有没有在运行|轉唔轉)/.test(phrase))
    return {type:'read',names:['WCC1','WCC2','WCC3','WCC4']};
  if(names.length && /[谁誰]|邊個|(?:你[们們]|AI|bot|助手).*(?:操作|下[发發])/iu.test(phrase) && /[?？]|是否|[谁誰]|邊個/u.test(phrase))
    return {type:'audit',names};
  if(/(?:需要|必要|要唔要|要不要|夠唔夠).*(?:加|[开開]|投入|多行)/u.test(phrase)) return {type:'need'};
  if(names.length && /查下|查吓|查一下|睇吓|睇下|check|(?:[开開停關关]|[运運]行).*(?:了[吗嗎]|[没沒].*[开開停關关]|咗未)|[风風]扇.*[?？嗎吗]|^(?:查|查[询詢]|[检檢]查|[状狀][态態])|(?:有冇|係咪|是否|有[无無]|有没有|仲).*(?:[运運][行转轉]|[开開]|行|[转轉]起|故障)|(?:停定|停低咗|開住|转起来|轉起來).*(?:没有|未)|[状狀][态態]$|想睇下|只查/iu.test(phrase))
    return {type:'read',names,detail:/^[检檢]查/u.test(phrase)};
  const menu=choices(phrase);
  if(menu) return menu;
  const simpleStatus=/^(?:已是|現已更改為|現已更改为|己ser|setpoint at)\s*(\d+(?:\.\d+)?)\s*(?:度|°C|C)?(?:出水)?$/iu.exec(phrase);
  const pictureValue=phrase.match(/^(?:(WCC[1-4](?:\s*(?:&|及|和|同|、)\s*(?:WCC)?[1-4])*)\s*)?(?:已|己)?(?:set|調|调)\s*(\d+(?:\.\d+)?)\s*(?:C|°C|度)?$/iu);
  if(pictureValue && !/^(?:请|請|麻煩|麻烦|申請|申请)/.test(text.trim())){
    const scoped=pictureValue[1]?deviceList(pictureValue[1]):[];
    if(!scoped) return {error:'请核对机号。'};
    return {type:'feedback',names:scoped,state:'现场报称',value:Number(pictureValue[2]),command:null};
  }
  if((completed.test(phrase) || simpleStatus || /正在.*(?:远控|下发)|暂停.*下发/.test(phrase)) &&
      !uncertain.test(phrase) && !/^幫手熄咗/.test(phrase)){

    const sent=/(?:已|正在).*下[发發]|正在远控/u.test(phrase);
    const m=setVerb.exec(phrase);
    const value=simpleStatus?Number(simpleStatus[1]):m?temperature(m[1]):null;
    const state=sent?'下发报称':/故障|trip alarm|跳[停掣]|漏水|維修|检修|修理|大修|開唔到|不稳定|relinquish|暂停|還原|还原|reset/iu.test(phrase)?'现场状态':'现场报称';
    const stopped=/停|[关關]|熄咗/u.test(phrase);
    const started=/已[转轉].*[运運]行|[开開]|[启啟起][动動]|[运運]行了|已(?:經|经)?[运運]行/u.test(phrase);
    const command=stopped===started?null:stopped?'OFF':'ON';
    if(names.length || value!==null || sent || /^全部已[停開开]/.test(phrase) || /relinquish|^(?:現|现)?(?:已|己)(?:經|经)?(?:改|set|轉|转|運行|运行|完成|停|關|开|開|調|调|還原|reset)|^[转轉][机機]完成/iu.test(phrase)){
      return {type:'feedback',names,value,state,command:names.length<=1?command:null,
        note:/只[运運]水/.test(phrase)?'只运水':/relinquish/iu.test(phrase)?'报告释放控制权':''};
    }
  }
  if(names.length && /(?:未關到|未开到|未開到|未能|不能|無法|无法).*(?:開|开|关|關|启|啟|行機)|未關到|未開到/.test(phrase))
    return {type:'feedback',names,state:'现场状态',note:'操作受阻'};
  const edit=phrase.match(/^(?:改成|改[为為]|修改[为為])\s*(停[机機]|停止|[开開][机機]|[启啟][动動])$/u);
  if(edit) return {type:'actionEdit',action:verbOf(edit[1])};
  const setEdit=phrase.match(/^改(?:成|[为為]|到)\s*(\d+(?:\.\d+)?)\s*(?:度|°?C)$/iu);
  if(setEdit) return {type:'setEdit',value:Number(setEdit[1])};
  if(!names.length){
    if(/(?:大堂|套房|客房|ballroom|休息室).*(?:過熱|过热|偏熱|偏热|太冷|太熱|太热)/iu.test(phrase))
      return {type:'feedback',names,state:'现场状态',note:'局部舒适度反馈'};
    return null;
  }
  // An explicit request may include the event that prompted it.
  const event=phrase.match(/^([^,，\n]{1,50}(?:[会會]|活動|活动|event))[,，]\s*可否(.+)$/iu);
  const schedule=phrase.match(/^现场师傅喺 ([0-9]+ 点下班前)[,，](.+)$/u);
  const reason=event?.[1]??schedule?.[1];
  let request=event?.[2]??schedule?.[2]??phrase;
  request=request.replace(/[,，]\s*(?:先提個停止操作|會場就嚟入人)$/u,'')
    .replace(/^幫手熄咗/u,'停').replace(/^用AI開(WCC[1-4])行机$/iu,'开$1');
  if(/可以幫手|可以幫我|可否代我|可唔可以代我/.test(request)) request=request.replace(/[嗎吗][?？]?$/u,'');
  request=request.replace(/^(?:[現现]在可以|而家可以(?=停|開|开)|可以幫手|可否代我|可唔可以代我|替我|安排|依家幫手|而家|幫手|同我落實|將|把)/u,'')
    .replace(/而家可以幫我/u,'').trim();
  if(uncertain.test(request) || completed.test(request)){
    if(names.length && /不要|唔好|別|别|如果|可能|考慮|考虑|準備|准备|明天|明早|稍後|稍后|「|引述/.test(request))
      return {error:'这条消息包含条件、转述或未来安排。要申请操作，请单独写明设备和动作。'};
    return null;
  }
  const sequence=request.replace(/^先/u,'').split(/\s*[,，;；]?\s*(?:(?:[确確][认認])?([运運]行|停[机機])[后後]\s*)?(?:再|然[后後])\s*/u);
  if(sequence.length>1){
    // Captured conditions sit between the clauses they connect.
    const steps=[];
    for(let i=0;i<sequence.length;i+=2){
      const clause=sequence[i].trim();
      const step=oneAction(clause)??settings(clause)?.[0];
      if(!step || family(step.device)!=='WCC' || clause.match(tokens)?.length!==1)
        return {error:'请为每一步写明机号和动作。'};
      const condition=sequence[i-1];
      if(condition){
        const stop=condition.startsWith('停');
        if(steps.at(-1).action!==(stop?'OFF':'ON')) return {error:'前一步动作和等待条件不一致，请核对顺序。'};
        step.afterFeedback=stop?'确认停机后 ':'确认运行后 ';
      }
      steps.push(step);
    }
    if(new Set(steps.map(s=>s.device+':'+(s.action==='SET'?'SET':'RUN'))).size!==steps.length)
      return {error:'同一台设备有重复或冲突的步骤，请核对。'};
    return plan(steps,{ordered:true});
  }
  const parts=request.replace(/^(?:由|从|從)/u,'').split(transfer);
  if(parts.length===2 && /[+&、,]|同|及|WCC[1-4]\s+WCC/u.test(request)){
    const [end,water,...rest]=parts[1].split(/\s*(?:并|並|同时|同時)\s*/u);
    const before=deviceList(parts[0]),after=deviceList(end.trim().replace(/[,，]$/,''));
    if(!before || !after || rest.length || family(before[0])!=='WCC' || family(after[0])!=='WCC')
      return {error:'请分别列出完整的原机组和目标机组。'};
    const steps=[...after.filter(d=>!before.includes(d)).map(device=>({device,action:'ON'})),
      ...before.filter(d=>!after.includes(d)).map(device=>({device,action:'OFF'}))];
    if(water){
      const targets=settings(water,after);
      if(!targets || targets.some(s=>!after.includes(s.device))) return {error:'请核对目标机组和供水设定值。'};
      steps.push(...targets);
    }
    return steps.length?plan(steps,{before,after}):{error:'原组合和目标组合相同。'};
  }
  const temps=settings(request);
  if(temps) return plan(temps,{reason});
  if(setVerb.test(request) || /(?:°C|度|setpoint)/iu.test(request))
    return {error:'请核对机号和供水设定，支持解析 4–15°C，例如「WCC2 设到 7.5 度」。'};
  const single=oneAction(request);
  if(single) return plan([single],{reason:reason??(/會場就嚟入人/.test(phrase)?'會場就嚟入人':undefined)});
  return null;
}
