import {simplified,traditional,outgoing} from './chinese.js';
import {decisionQuestion} from "./hotel-icon/decision.js";

// WhatsApp can deliver the echo before sendMessage returns its ID.
// Wait for sends already in flight, then compare IDs, never message text.
export function groupMessages(plant, send) {
  const pending = new Set();
  return {
    async send(content, options) {
      const task = Promise.resolve().then(async () => {
        const message = await send(outgoing(content), options?.caption ? {...options,caption:traditional(options.caption)} : options);
        plant.rememberOutgoing(message.id._serialized,options?.quotedMessageId);
        return message;
      });
      pending.add(task);
      try { return await task; }
      finally { pending.delete(task); }
    },
    async isAutomatic(id) {
      if (pending.size) await Promise.allSettled([...pending]);
      return plant.isOutgoing(id);
    }
  };
}

// Recover only recent, unquoted decision questions. Never replay operations or votes.
export async function recoverQuestions(plant,messages,since,handle,now=Math.floor(Date.now()/1000)){
  for(const m of messages){
    if(m.type!=='chat' || m.hasQuotedMsg || m.isForwarded || !m.id?._serialized ||
       !Number.isFinite(m.timestamp) || m.timestamp<Math.max(since,now-600) || m.timestamp>now ||
       plant.hasMessage(m.id._serialized) || plant.isOutgoing(m.id._serialized)) continue;
    if(decisionQuestion(simplified(m.body??""))) await handle(m);
  }
}
