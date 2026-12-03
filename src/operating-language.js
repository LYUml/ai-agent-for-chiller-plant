// These functions work on canonical device names. Never remove a negation
// or an unrecognised clause to obtain a match.
const prohibition=/唔好|唔使|唔係|唔系|唔需要|唔准|咪(?:住|[开開停关關閂熄郁搞轉转])|不要|不用|別|别|勿|禁止|如果|假如|可能|考慮|考虑|聽朝|听朝|聽日|听日|明天|明早|遲啲|迟啲|稍後|稍后|引述|「|\b(?:not|never|don['’]t|no need|if|unless|maybe|tomorrow|later|consider|might)\b/iu;
const question=/[?？]|是否|有[冇無无]|係咪|未|[开開]唔[开開]|停唔停|要唔要|\b(?:should|whether|yet)\b/iu;
const fault=/[开開著着起停關关]唔(?:到|著|着)|未(?:能|[开開關关]到)|\b(?:failed to|unable to|won['’]t) (?:start|stop|run)\b/iu;
const dispatch=/(?:已|正在).*(?:下[发發]|落.*(?:指令|信[號号]|signal)|[發发]出.*(?:指令|信[號号]))|正在远控|\b(?:command|signal)\b.*\b(?:sent|issued)\b|\b(?:sent|issued)\b.*\b(?:command|signal)\b/iu;
const running=/[开開]|[启啟起][动動]|[运運]行|著咗|着咗|行[緊紧]|\b(?:on|online|running|start(?:ed)?)\b/iu;
const stopped=/停|[关關閂闩]|熄|\b(?:off|offline|stop(?:ped)?)\b/iu;

export function nonCommand(text){
  return prohibition.test(text)||question.test(text)||fault.test(text)||dispatch.test(text)||
    /\b(?:already|started|stopped|running|completed|done)\b/iu.test(text);
}

export function observationIntent(text,names){
  if(/\b(?:do we need|should we add)\b.*\b(?:chiller|WCC\d)/iu.test(text)) return {type:'need'};
  if(!names.length) return null;
  if(/\bwho\b.*\b(?:started|stopped|switched|operated)\b/iu.test(text)) return {type:'audit',names};
  if(/(?:行|著|着|熄|停|[开開]|running|stopped).{0,6}未(?![开開停])|^(?:is|are|has|have|status|show status|check)\b|\bstatus[?？]?$/iu.test(text) ||
    (/[?？]$/.test(text) && /\b(?:running|started|stopped|on|off)\b/i.test(text)))
    return {type:'read',names,detail:/^check\b/iu.test(text)};
  if(/^等.*(?:停|行).*(?:先|再)/.test(text)) return {error:'请写明第一台要启停，还是等待状态变化。',clarify:true};
  if(/^(?:once|after)\b.*(?:stops?|runs?|starts?).*[,;]/i.test(text))
    return {error:'Please specify whether to request a change on the first unit or just wait for its status.',clarify:true};
  if(fault.test(text)) return {type:'feedback',names,state:'现场状态',note:'操作受阻'};
  if(/^(?:WCC|CT|CWP|PCHWP|SCHWP)\d (?:is )?not running(?: yet)?$/iu.test(text))
    return {type:'feedback',names,state:'现场状态',note:'报告未运行'};
  if(prohibition.test(text) || question.test(text))
    return {error:'请说明是查状态还是申请操作，申请时写明设备和动作。'};
  if(/[起停][緊紧]|^(?:WCC|CT|CWP|PCHWP|SCHWP)\d\s+(?:is\s+)?(?:starting|stopping)$/iu.test(text))
    return {type:'feedback',names,state:'现场状态',note:'切换中'};
  const sent=dispatch.test(text);
  if(sent || /^(?:WCC|CT|CWP|PCHWP|SCHWP)\d\s+(?:on|off|running|online|offline)$/iu.test(text) || /\b(?:already|started|stopped|is running|is on|is off|now running)\b|[著着閂闩]咗|行[緊紧]/iu.test(text)){
    const on=running.test(text),off=stopped.test(text);
    return {type:'feedback',names,state:sent?'下发报称':'现场报称',
      command:names.length===1 && on!==off?(on?'ON':'OFF'):null};
  }
  return null;
}

export function actionPhrase(text){
  return text.trim().replace(/^(?:[现現]在可以|可以|將|将|把|先)\s*/u,'')
    .replace(/([开開停熄閂闩])咗先$/u,'$1')
    .replace(/(?:\s+first|先|佢)$/iu,'').trim()
    .replace(/^(?:bring|take)\s+(\w+\d)\s+(online|offline)$/iu,'$2 $1')
    .replace(/^(?:turn|switch)\s+(\w+\d)\s+(?:back\s+)?(on|off)$/iu,'$2 $1')
    .replace(/^(?:turn|switch)\s+(on|off)\s+/iu,'$1 ')
    .replace(/\b(?:start(?:ing)?|on|online|power up)\b/giu,'启动')
    .replace(/\b(?:stop(?:ping)?|off|offline|shut down)\b/giu,'停止')
    .replace(/(?:加?[开開]|起返|行返|著|着)(?:多一?|返|番)?\s*(?:部|台)?/gu,'开')
    .replace(/(?:停低|熄|閂|闩|關掉|关掉)(?:返|番)?\s*(?:部|台)?/gu,'停')
    .trim();
}

export function temperaturePhrase(text){
  return text.replace(/^(?:set|adjust|change|raise|lower|reduce)\s+(.+?)\s+(?:(?:chwst|(?:supply(?: water)? )?temp(?:erature)?|setpoint)\s+)?to\s+/iu,'$1设到')
    .replace(/\band\b/giu,'和').replace(/\s*degrees?(?:\s*(?:c|celsius))?$/iu,'度')
    .replace(/[較较]/gu,'调').replace(/([调調设設])(?:返|番)(?:去|到|做)?/gu,'$1到')
    .replace(/([4-9四五六七八九])度半/gu,(_,n)=>(Number(n)||'零一二三四五六七八九'.indexOf(n))+'.5度');
}

// Capture the waiting clause separately so "wait for CH3" cannot be
// silently attached to a step about CH1.
const waitState=/(?:[运運]行|停[机機]|[行停][定穩稳晒曬緊紧]|[开開停著着]咗|run(?:ning|s)?|start(?:ed|s)?|stop(?:ped|s)?)/.source;
const waitPrefix=/(?:(?:等(?:到)?|[确確][认認]|收到|wait (?:for|until)|once|after)\s*)?(?:(佢|部[機机]|WCC[1-4]|it)\s*(?:to\s+|is\s+|has\s+)?)?/.source;
const waitEnd=/(?:咗|反[馈饋]|\s+feedback)?(?:(?:之?[后後]|先至?|至|再)\s*|(?=[,;\s]))[,;\s]*(?:先至?|再|then\b)?/.source;
const connector=new RegExp(String.raw`[,;\s]*(?:${waitPrefix}(${waitState})${waitEnd}|(之[后後]先至?)|再|跟住|然[后後]|\b(?:and\s+then|then|before)\b)[,;\s]*`,'giu');

export function orderedClauses(text){
  if(!/(?:再|跟住|然[后後]|先|等|\b(?:then|before|once|after|wait)\b)/iu.test(text)) return null;
  const clauses=[];
  let start=0,wait=null,afterPrevious=false;
  for(const match of text.matchAll(connector)){
    const value=text.slice(start,match.index).replace(/[,;\s]+$/u,'').trim();
    if(!value) continue;
    clauses.push({text:value,wait,afterPrevious});
    afterPrevious=Boolean(match[3]);
    const [,device,state]=match;
    wait=state?{stable:/行[穩稳]/u.test(state),device:device?.startsWith('WCC')?device:null,action:/^停|^stop/i.test(state)?'OFF':'ON'}:null;
    start=match.index+match[0].length;
  }
  if(!clauses.length) return null;
  clauses.push({text:text.slice(start).trim(),wait,afterPrevious});
  return clauses;
}

// Called only when a proposal number or a recorded bot message supplies context.
export function proposalReply(text){
  const reply=text.normalize('NFKC').trim().replace(/[。!.]+$/u,'').trim();
  if(/^(?:confirm|approve|確認|确认|同意|批准)(?:\s+(?:it|this request))?$/iu.test(reply)) return '确认';
  if(/^(?:cancel|reject|decline|拒绝|拒絕|取消|唔批|取消佢)(?:\s+(?:it|this request))?$/iu.test(reply)) return '拒绝';
  if(/^(?:hold(?: on)?|pause|on hold|等[阵陣]先?|暂缓|暫緩|唔好(?:开|開|停|做|执行|執行)住)$/iu.test(reply)) return '暂缓';
  if(/^(?:why|點解|点解)[?？]?$/iu.test(reply)) return '为什么';
  if(/^(?:progress|status|done yet|搞掂未|做咗未)[?？]?$/iu.test(reply)) return '策略进度';
  if(/^(?:ok|noted|received|收到|知道|👌)$/iu.test(reply)) return '收到';
  const edit=reply.match(/^(?:(?:change|switch|revise)(?:\s+(?:it|target|the target))?\s+to\s+|(?:改|轉|換)(?:返|番|做|去)\s*)(.+)$/iu);
  if(!edit) return null;
  const target=temperaturePhrase(edit[1]).replace(/(?:\s+instead|啦|吖)$/iu,'').trim();
  if(/^(?:stop|off)$/i.test(target)) return '改成停机';
  if(/^(?:start|on)$/i.test(target)) return '改成开机';
  return '改成'+target;
}
