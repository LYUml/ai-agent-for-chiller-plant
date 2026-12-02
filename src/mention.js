import equipment from '../kb/equipment.json' with {type:'json'};
export {equipment};
export const smallAlias=new RegExp(equipment.WCC.smallAlias,'iu');
export const largeAlias=new RegExp(equipment.WCC.largeAlias,'iu');

// WhatsApp supplies actual mentions separately from the visible message text.
export function addressedText(body, mentionedIds, selfIds) {
  const mentions = mentionedIds.map(id => typeof id === 'string' ? id : id?._serialized);
  const target = mentions.find(id => id && selfIds.includes(id));
  if (!target) return null;
  const aliases = new Set(selfIds.filter(Boolean).map(id => id.split('@')[0]));
  return body.replace(/@(\d+)/gu, (mention, number) =>
    aliases.has(number) ? '' : mention
  ).trim();
}

export const REQUEST_OPTIONS=[1,2,3,4].flatMap(unit=>['启动 '+unit+' 号机','停止 '+unit+' 号机']).concat('报告');

export function unitNumber(label){
  return Number(label) || '一二三四五六'.indexOf(label)+1;
}

// Match a complete single-device request so negations and reports of completed
// work cannot become proposals merely by containing an action word.
const polite=/^(?:(?:发起申请|發起申請|申请|申請|请|請|麻烦|麻煩|唔[該该][曬晒]?|帮我|幫我|帮忙|幫忙|[幫帮]手|代我|替我|而家|依家|(?:please|pls|plz|kindly)\b|再)[,，\s]*)+/iu;
export function requestPhrase(text){
  let phrase=text.normalize('NFKC').replace(/[🙏\uFE0F]/gu,'').trim();
  // A polite request can end in a question mark. A status question must keep it.
  const request=/^(?:(?:可唔可以|可以|可否)(?:[幫帮](?:手|我|忙)|代我)|(?:can|could|would) you(?: mind)?\s+)/iu;
  phrase=phrase.replace(polite,'');
  if(request.test(phrase)) phrase=phrase.replace(request,'').replace(/[呀啊嗎吗?？]+$/u,'');
  return phrase.replace(polite,'')
    .replace(/(?:[,，\s]*(?:吧|啦|呀|吖|唔[該该][曬晒]?|谢谢|謝謝|多謝|多谢|thx|thxs|thanks|thank you|please|pls))[。！!.]*$/iu,'')
    .replace(/[。！!.]+$/u,'').trim();
}
const command=/^(加开|加開|开启|開啟|启动|啟動|开|開|停止|关闭|關閉|关|關|停|改成|改为|改為|修改为|修改為|换成|換成|改|换|換)\s*(?:一下|下|多一?部)?\s*(?:([一二三四1-4])\s*[号號]\s*[机機]|(?:WCC|CH)[-\s]*([1-4]))$/iu;
const deviceFirst=/^([一二三四1-4]\s*[号號]\s*[机機]|(?:WCC|CH)[-\s]*[1-4])\s*(加开|加開|启动|啟動|开|開|停止|关|關|停)(?:一下|下)?$/iu;

export function normalizeCommand(text){
  const phrase=requestPhrase(text).replace(deviceFirst,'$2 $1');
  const match=command.exec(phrase);
  if(!match) return text;
  const action=match[1];
  const verb=/改|换|換/.test(action)?'改成':/停|关|關/.test(action)?'停止':'启动';
  return verb+' '+unitNumber(match[2]??match[3])+' 号机';
}

const devices=Object.entries(equipment).map(([kind,{aliases,max}])=>{
  const name='(?:'+aliases+')';
  return {kind,max,
    token:new RegExp(`(?<![A-Za-z0-9])(?:${name}(?:[- ]*B4)?[-\\s]*(?:No\\.\\s*|#)?0?([1-6一二三四五六])(?![0-9])|([1-6一二三四五六])\\s*[号號]\\s*${name})`,'giu'),
    marker:new RegExp(name+'(?=[-\\s]*[0-9一二三四五六])|[号號]\\s*'+name,'iu'),
    id:new RegExp(`^(?:${name}[-\\s]*([1-6一二三四五六])|([1-6一二三四五六])\\s*[号號]\\s*${name})$`,'iu')
  };
});
export function canonicalDevices(text){
  let result=text.normalize('NFKC');
  for(const d of devices){
    result=result.replace(d.token,(raw,prefix,suffix)=>{
      const n=unitNumber(prefix??suffix);
      return n<=d.max?d.kind+n:raw;
    });
  }
  return result;
}

export const transfer=/(?:切[换換]?|[转轉][换換]?|[换換])(?:返|番|去|到|至|成|为|為|行)?|→|->|=>|\b(?:to|over to)\b/iu;
const edit=/^(?:修改[为為]|改[成为為]?|[换換转轉](?:到|至|成)?)/u;

// A bare number inherits its equipment family only from an identified proposal.
export function shortEdit(text){
  const phrase=requestPhrase(text);
  if(!edit.test(phrase)) return null;
  const number=phrase.replace(edit,'').trim().match(/^([1-6一二三四五六])\s*[号號]$/u);
  return number?unitNumber(number[1]):null;
}

export function switchAction(kind){
  return '切换'+equipment[kind].name;
}

export function switchLabel({kind,origin,target}){
  const {groupEnd}=equipment[kind];
  const cross=groupEnd && (origin<=groupEnd)!==(target<=groupEnd);
  return `${switchAction(kind)} ${kind}${origin} → ${kind}${target}`+(cross?'（跨组）':'');
}

export function switchRequest(text,editingSwitch=false){
  let phrase=canonicalDevices(requestPhrase(text))
    .replace(/^(?:(?:switch|swap|transfer|change)(?:\s*over)?\s+(?:from\s+)?|from\s+)(?=\w+\d+\s+(?:over\s+)?to\s)/iu,'')
    .replace(/^(?:(?:Hi\s*)?[溫温]度[熱热]\s*|現在可以\s*|现在可以\s*)?由/u,'')
    .replace(/^(WCC[1-4])可([轉转]行)/u,'$1$2')
    .replace(/^(?:你好[!！✋\s]*)?因((?:SCHWP|PCHWP|CWP)[1-6])\s*漏水[請请]([轉转]行)([1-6])[號号]泵$/u,'$1$2$3');
  if(!largeAlias.test(phrase)) phrase=phrase.replace(smallAlias,equipment.WCC.small[0]);
  const matches=devices.filter(d=>d.marker.test(phrase));
  if(!matches.length) return null;
  if(matches.length>1) return {error:'转出和转入设备类型不同，请核对设备缩写。'};
  const {id,kind,max}=matches[0];
  const revise=edit.test(phrase);
  const parts=phrase.replace(edit,'').trim().replace(/^(?:把|将|將|从|從)/u,'').split(transfer);
  // Single-chiller commands use the start/stop handler. A target-only edit
  // belongs to a transfer only when the referenced request is itself a transfer.
  if(kind==='WCC' && !(editingSwitch && revise)){
    if(parts.length===1) return null;
    // In status questions such as “二号机转起来没有”, 转 means running.
    if(parts.length===2 && /(?:[运運][转轉]|[转轉](?:起|緊|着|著|了|咗))/.test(phrase)) return null;
  }
  function parse(value){
    const match=id.exec(value.trim());
    return match?unitNumber(match[1]??match[2]):null;
  }
  const originShort=parts[0].trim().match(/^([1-6一二三四五六])[号號]$/u);
  const first=originShort?unitNumber(originShort[1]):parse(parts[0]);
  if(first && first<=max){
    if(revise && parts.length===1) return {revise,kind,to:first};
    if(parts.length===2){
      const target=parts[1].trim().replace(/(?:行|[运運]行)$/u,'').trim();
      const numbered=kind.endsWith('P')?target.replace(/([号號])\s*泵$/u,'$1'):target;
      const short=numbered.match(/^0?([1-6一二三四五六])\s*(?:[号號])?$/u);
      const to=short?unitNumber(short[1]):parse(target);
      if(to && to<=max) return {revise,kind,from:first,to};
    }
  }
  const noun=equipment[kind].name;
  return {error:`请明确转出${noun}和转入${noun}，例如「${kind}1 转 ${kind}2」。可选 ${kind}1–${kind}${max}。`};
}
