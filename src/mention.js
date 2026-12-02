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

export const REQUEST_OPTIONS=['启动 2 号机','停止 2 号机','启动 3 号机','停止 3 号机','报告'];

export function normalizeCommand(text){
  const m=/^(?:(?:发起申请|發起申請|申请|申請)\s*)?(开启|開啟|启动|啟動|停止|关闭|關閉|改成|改为|改為|修改为|修改為)\s*([二三23])\s*[号號][机機][。！!]?$/u.exec(text.trim());
  if(!m) return text;
  const verb=/改/.test(m[1])?'改成':/停|闭|閉/.test(m[1])?'停止':'启动';
  return verb+' '+('二2'.includes(m[2])?2:3)+' 号机';
}
