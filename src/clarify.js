import {simplified} from './chinese.js';
import {fieldInput} from './field-language.js';
import {normalizeCommand} from './mention.js';
import language from '../kb/language.json' with {type:'json'};
// At most one outstanding clarification per sender in the configured group.
export function createClarifier(interpret, ask, store) {
  const pending = new Map((store?.read() ?? []).map(entry=>[entry.sender,entry]));
  return async function clarify(m, sender=m.author) {
    if (!sender) return null;
    for (const [id, item] of pending) if (item.until <= Date.now()) {
      pending.delete(id);
      if (item.prompt) store?.remove(id,item.prompt);
    }
    if(store?.active && pending.get(sender)?.prompt && !store.active(pending.get(sender).prompt)) pending.delete(sender);
    const item = pending.get(sender);
    if (m.hasQuotedMsg) {
      if (!item?.prompt) return null;
      const quoted = await m.getQuotedMessage();
      if (quoted?.id._serialized !== item.prompt || pending.get(sender)!==item) return null;
      const answer = simplified(m.body).trim();
      if (!['需要','不用'].includes(answer)) return null;
      pending.delete(sender);
      if (store && !store.remove(sender,item.prompt)) return null;
      return item.until>Date.now() && answer === '需要' ? item.request : null;
    }
    if (item || m.mentionedIds?.length || m.isForwarded || /[@＠]/u.test(m.body)) return null;
    let body=normalizeCommand(simplified(m.body).trim());
    const input=fieldInput(body);
    if(input?.type==='read' && input.names.length===1 && input.names[0].startsWith('WCC'))
      body='查询 '+input.names[0].at(-1)+' 号机';
    if(input?.error || input?.type==='notice') return null;
    const fixed=/^(?:(?:查询|启动|停止)\s*[1-4]\s*号机|报告)$/u.test(body);
    if (!fixed && (!interpret || !language.cues.some(cue=>body.toLowerCase().includes(cue)))) return null;
    const entry = {until: Date.now()+300000};
    pending.set(sender,entry);
    try {
      const request = fixed ? body.replace(/([1-4])\s*号机/u,'$1 号机').replace(/(查询|启动|停止)\s*/u,'$1 ') : await interpret(body);
      if (typeof request!=='string' || !/^(查询|启动|停止) [1-4] 号机$|^报告$/u.test(request)) {
        pending.delete(sender);
        return null;
      }
      entry.request = request;
      const sent = await ask(sender,request,m.id?._serialized);
      entry.prompt = sent.id._serialized;
      store?.save(sender,entry);
    } catch(error) {
      pending.delete(sender);
      throw error;
    }
    return null;
  };
}
