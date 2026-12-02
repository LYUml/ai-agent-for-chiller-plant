// WhatsApp can deliver the echo before sendMessage returns its ID.
// Wait for sends already in flight, then compare IDs, never message text.
export function groupMessages(plant, send) {
  const pending = new Set();
  return {
    async send(content, options) {
      const task = Promise.resolve().then(async () => {
        const message = await send(content, options);
        plant.rememberOutgoing(message.id._serialized);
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
