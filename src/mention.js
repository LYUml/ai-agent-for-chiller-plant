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
  return Number(label) || '一二三四'.indexOf(label)+1;
}

// Match a complete single-device request so negations and reports of completed
// work cannot become proposals merely by containing an action word.
const polite=/^(?:(?:发起申请|發起申請|申请|申請|请|請|麻烦|麻煩|唔該|帮我|幫我|帮忙|幫忙|再)[,，\s]*)+/u;
const command=/^(加开|加開|开启|開啟|启动|啟動|开|開|停止|关闭|關閉|关|關|停|改成|改为|改為|修改为|修改為|换成|換成)\s*(?:一下|下)?\s*(?:([一二三四1-4])\s*[号號]\s*[机機]|(?:WCC|CH)[-\s]*([1-4]))\s*(?:吧|啦|唔該|谢谢|謝謝)?[。！!.]*$/iu;

export function normalizeCommand(text){
  const phrase=text.normalize('NFKC').trim().replace(polite,'');
  const match=command.exec(phrase);
  if(!match) return text;
  const action=match[1];
  const verb=/改|换|換/.test(action)?'改成':/停|关|關/.test(action)?'停止':'启动';
  return verb+' '+unitNumber(match[2]??match[3])+' 号机';
}

const towerName='(?:CT|冷却塔|冷卻塔|散热塔|散熱塔|水塔)';
const towerId=new RegExp(`^(?:${towerName}[-\\s]*([1-4一二三四])|([1-4一二三四])\\s*[号號]\\s*${towerName})$`, 'iu');
const towerMarker=new RegExp(towerName+'(?=[-\\s]*[0-9一二三四])|[号號]\\s*'+towerName,'iu');
const transfer=/(?:切[换換]|[转轉][换換]?|[换換])(?:去|到|至|成|为|為)?|→|->|=>/u;

function towerNumber(text){
  const match=towerId.exec(text.trim());
  return match?unitNumber(match[1]??match[2]):null;
}

export function towerRequest(text){
  const phrase=text.normalize('NFKC').trim().replace(polite,'').replace(/[。！!.]+$/u,'');
  if(!towerMarker.test(phrase)) return null;
  const edit=/^(?:修改[为為]|改[成为為]|[换換]成)/u;
  const revise=edit.test(phrase);
  const parts=phrase.replace(edit,'').trim().replace(/^(?:把|将|將|从|從)/u,'').split(transfer);
  if(revise && parts.length===1 && towerNumber(parts[0])){
    return {revise,to:towerNumber(parts[0])};
  }
  if(parts.length===2){
    const from=towerNumber(parts[0]);
    const to=towerNumber(parts[1]);
    if(from && to) return {revise,from,to};
  }
  return {error:'请明确转出塔和转入塔，例如「CT1 转 CT2」。可选 CT1–CT4。'};
}
