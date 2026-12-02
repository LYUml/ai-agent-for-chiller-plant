export async function flushReplies(plant, send) {
  for (const {id, body} of plant.pendingReplies()) {
    try {
      await send(body,id);
      plant.markReplySent(id);
      console.log('Receipt sent.', id);
    } catch (error) {
      console.error('Receipt delivery pending retry.', id, error.message);
      break;
    }
  }
}

export async function deliverReply(plant, reply, send, makePoll, quotedMessageId) {
  const draft = reply.match(/^\[(?:模拟|申请|仅审批) · 操作编号：(S[0-9a-f]{8})\] (启动|停止) ([1-4]) 号机/);
  if (draft) {
    const status = plant.proposalState(draft[1]);
    if (status !== '待确认') {
      await send('操作编号 '+draft[1]+' 当前状态：'+status+'。');
      return;
    }
  }
  try {
    await send(reply);
  } catch (error) {
    plant.queueReply(reply,quotedMessageId);
    console.error('Reply queued for retry.', error.message);
    return;
  }
  if (!draft) return;
  const [, id, action, unit] = draft;
  try {
    const title = (reply.startsWith('[模拟')?'模拟：':'审批申请：')+action+' '+unit+' 号机？（操作编号：'+id+'）';
    const sent = await send(makePoll(title, ['确认操作','取消操作']));
    plant.bindPoll(sent.id._serialized, id);
    console.log(id, 'Poll sent.', sent.id._serialized);
  } catch (error) {
    plant.queueReply('操作编号 '+id+' 的投票未能核实。可在原有效期内回复「确认 '+id+'」或「拒绝 '+id+'」。',quotedMessageId);
    console.error(id, 'Failed to send or register poll.', error.message);
  }
}
