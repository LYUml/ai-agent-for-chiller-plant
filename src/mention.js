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
