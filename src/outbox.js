import {draftId} from './request-id.js';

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
  const id=draftId(reply);
  if (id) {
    const status = plant.proposalState(id);
    if (status !== '待确认') {
      await send('操作编号 '+id+' 当前状态：'+status+'。');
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
  if (!id) return;
  try {
    const simulation=reply.startsWith('[模拟') || reply.includes('\n[申请] 模拟 ');
    const title='[编号] '+id+'\n[申请] '+(simulation?'模拟 ':'')+plant.proposalLabel(id);
    const sent = await send(makePoll(title, ['确认操作','取消操作']));
    plant.bindPoll(sent.id._serialized, id);
    console.log(id, 'Poll sent.', sent.id._serialized);
  } catch (error) {
    plant.queueReply('操作编号 '+id+' 的投票未能核实。可在原有效期内回复「确认 '+id+'」或「拒绝 '+id+'」。',quotedMessageId);
    console.error(id, 'Failed to send or register poll.', error.message);
  }
}
