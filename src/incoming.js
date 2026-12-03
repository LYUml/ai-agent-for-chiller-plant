import {simplified} from './chinese.js';
import {decisionQuestion} from './hotel-icon/decision.js';
import {proposalReply} from './operating-language.js';
import {requestIds,stripRequestIds} from './request-id.js';
import {fieldInput,reportAlias} from './field-language.js';
import {hasPlanRef,isHotelInput} from './hotel-icon/strategy.js';
import {photoSetpoint} from './hotel-icon/photo.js';
import {readInflux,readSite} from './influx.js';
import {addressedText,normalizeCommand,shortEdit,switchRequest,unitNumber,smallAlias,largeAlias} from './mention.js';
import {modeRequest} from './plant.js';

// Keep identifiers intact when a single reply both pauses and questions a proposal.
function pendingFollowup(text) {
  const hold = /先别(?:开|执行|操作)|暫緩|暂缓|先唔好(?:开|执行)/u.test(text);
  const reason = /为什么|為什麼|点解|點解/u.test(text);
  if (!hold || !reason) return text;
  return ['暂缓，为什么', ...requestIds(text)].join(' ');
}

function isDirectInput(text) {
  text=stripRequestIds(text);
  if (shortEdit(text) || switchRequest(text,true)) return true;
  if (/^(确认|拒绝|修改|改成|为什么|暂缓|先别|已经手动)/u.test(text)) return true;
  if (/^(收到|可以)$|^(报告|report)$/iu.test(text)) return true;
  return /^(查询|状态|启动|开启|关闭|停止)\s*[1-4]\s*号机$/u.test(text);
}

// Called only for polls tracked by the configured group's plant.
export async function handleGroupVote(vote,messageId,{plant,actorFor,roleFor}){
  if(vote.selectedOptions?.length!==1) return;
  const raw=vote.voter;
  const voter=typeof raw==='string'?raw:raw?._serialized || raw?.$1;
  if(!voter) return;
  const option=simplified(vote.selectedOptions[0].name??'');
  const choice=option==='确认操作'?'确认':option==='取消操作'?'拒绝':option;
  if(typeof choice!=='string') return;
  const actor=await actorFor(voter);
  if(actor) return plant.vote(messageId,choice,actor,roleFor(actor));
}

export async function handleIncoming(m,{plant,group,selfIds=[],enqueueReply=false,isAutomatic,actorFor,roleFor,aiEnabled,clarify,interpret,sendGroup,deliver,sendModePoll,sendRequestPoll}){
  if(!plant || !['chat','image'].includes(m.type)) return;
  const remote=m.id?.remote;
  const target=typeof remote==='string'?remote:remote?._serialized ?? remote?.$1;
  const chat=m.fromMe?(target ?? m.to):m.from;
  if(chat!==group || !m.id?._serialized || m.isForwarded) return;
  // Synced phone messages can have no author. Use the linked account's real identity.
  const sender=m.fromMe?(selfIds.find(id=>id?.endsWith('@lid')) ?? selfIds[0] ?? m.author):m.author;
  if(!sender) return;
  try{
    if(m.fromMe || selfIds.includes(sender)){
      if(await (isAutomatic?isAutomatic(m.id._serialized):plant.isOutgoing(m.id._serialized))) return;
    }
    const mentioned=m.mentionedIds ?? [];
    const body=simplified(m.body??'').trim();
    const nativeAddress=addressedText(body,mentioned,selfIds ?? []);
    if(mentioned.length && nativeAddress===null) return;
    const prefix=body.match(/^[@＠]bot(?=$|[\s:：,，]|\p{Script=Han})[\s:：,，]*/iu);
    let text=nativeAddress ?? (prefix?body.slice(prefix[0].length):null);
    const explicitlyCalled=text!==null;
    const actor=actorFor?await actorFor(sender):sender;
    if(!actor) return;
    const role=roleFor?.(actor)??'approver';
    // The live adapter commits the decision and the outgoing reply in one transaction.
    const respond=async fields=>{
      const reply=plant.handle({id:m.id._serialized,actor,role,enqueueReply,...fields});
      if(reply) await deliver(reply);
    };
    if(m.type==='image'){
      if(role==='viewer' || !m.hasQuotedMsg) return;
      const quote=await m.getQuotedMessage();
      if(!quote?.fromMe || !quote.id?._serialized || !plant.isOutgoing(quote.id?._serialized)) return;
      const reference=simplified(quote.pollName || quote.body || '');
      if(!hasPlanRef(reference) && !requestIds(reference).length) return;
      let value;
      try {value=await photoSetpoint(m);} catch {value=null;}
      if(value===null){await deliver('图片中的供水设定无法核实，请引用策略回复「已改到 7.5 度」等实际值。');return;}
      const caption=fieldInput(text??body);
      if(caption?.value!=null && caption.value!==value){await deliver('图片与文字读数不同，请核对。');return;}
      const names=caption?.type==='feedback'?caption.names:[];
      const report=names.length?names.join('及')+'已調'+value+'度':'照片读数';
      await respond({text:report,quoted:reference,imageValue:value});
      return;
    }
    const raw=m.hasQuotedMsg?await m.getQuotedMessage():null;
    const q=raw && {...raw,body:simplified(raw.body??''),pollName:simplified(raw.pollName??'')};
    const fromBot=q?.fromMe && q.id?._serialized && plant.isOutgoing(q.id._serialized);
    const proposalQuote=fromBot && requestIds(q.pollName || q.body || '').length>0;
    const choice=(text ?? body).trim().replace(/[。！!]+$/u,'');
    if(!proposalQuote && !hasPlanRef(q?.body??'') && /^(?:查(?:看|询|詢)?[状狀][态態]|申请启动|申請啟動|启动|啟動|开机|開機|取消)$/u.test(choice)){
      await respond({text:choice,intentChoice:true,quotedRequest:q?.id?._serialized});
      return;
    }
    const vague=text?.match(/^(?:(?:请|請|麻烦|麻煩)?(?:帮我|幫我)?)?(?:处理|處理)(?:一下|下)?\s*([1-4一二三四])\s*[号號][机機][。！!？?]?$/u);
    if(vague && actor){
      const unit=unitNumber(vague[1]);
      const reply=plant.handle({id:m.id._serialized,text,actor,role,askUnit:unit});
      if(reply){
        const sent=await sendGroup(reply);
        if(sent?.id?._serialized) plant.bindIntentPrompt(actor,m.id._serialized,sent.id._serialized);
      }
      return;
    }
    const planQuote=fromBot?q.body??'':'';
    if(text===null && !/[@＠]/u.test(body) && (proposalQuote || hasPlanRef(planQuote))){
      text=body;
    }
    if(text===null && plant.hotelEnabled && !/[@＠]/u.test(body) && (isHotelInput(body) || (!q && plant.pendingFeedback(body)))) text=body;
    if(text===null && !q && !/[@＠]/u.test(body)){
      const command=normalizeCommand(body);
      const input=fieldInput(command);
      if(input?.clarify || ['plan','menu','feedback','audit','need','definition'].includes(input?.type) ||
         (input?.type==='read' && (input.detail || smallAlias.test(body) || largeAlias.test(body) || !input.names[0].startsWith('WCC')))) text=command;
      const move=switchRequest(command);
      if(move?.from && !move.revise) text=command;
      if(/^(启动|停止) [1-4] 号机$|^(申请|申請|发起申请|發起申請)$/u.test(command)) text=command;
    }
    if(text===null && clarify) text=await clarify(m,actor);
    if(text===null) return;
    if(!text || /^(申请|申請|发起申请|發起申請)$/.test(text)){
      await plant.offerRequestMenu(m.id._serialized,actor,sendRequestPoll);
      return;
    }
    text=reportAlias(text);
    if(/^(现场点位|現場點位)$/.test(text)){await sendGroup(await readSite());return;}
    const telemetry=text.trim().match(/^(?:查(?:询|詢)?\s*)?influxdb\s*([23])\s*[号號][机機]$/iu);
    if(telemetry){
      let reply;
      try {reply=await readInflux(Number(telemetry[1]));}
      catch(error){reply=error.message;}
      await sendGroup(reply);
      return;
    }
    if(plant.hotelEnabled && decisionQuestion(text) && !hasPlanRef(planQuote)){
      await respond({text});
      return;
    }
    if(plant.hotelEnabled && !proposalQuote && (isHotelInput(text,planQuote) || (!q && plant.pendingFeedback(text)))){
      await respond({text,quoted:planQuote});
      return;
    }
    const refs=requestIds(text);
    const response=stripRequestIds(text);
    if(proposalQuote || refs.length){
      const reply=proposalReply(response);
      if(reply) text=[reply,...refs].join(' ');
    }
    text=normalizeCommand(pendingFollowup(text));
    const request=modeRequest(text);
    console.log('Group message',m.id._serialized,'from',actor);
    if(request==='pick'){
      if(role!=='approver'){await deliver('修改策略模式需要审批权限。');return;}
      await sendModePoll();
      return;
    }
    const field=fieldInput(stripRequestIds(text));
    if(field?.type==='menu'){
      if(proposalQuote || refs.length){await deliver('请写明要修改的设备类型和编号。');return;}
      await plant.offerRequestMenu(m.id._serialized,actor,sendRequestPoll,field.options);
      return;
    }
    const originalText=text;
    if(!request && !field && aiEnabled && !isDirectInput(text.trim())){
      try {
        text=await interpret(text);
      } catch (error) {
        console.error('Intent classification failed.',error.message);
        await sendGroup('暂时无法理解这条请求。可以使用明确指令，例如「查询 2 号机」。');
        return;
      }
      if(!text){
        if(explicitlyCalled) await sendGroup('这条消息没有识别成可处理的请求。可以说「查询 2 号机」或「启动 2 号机」。');
        return;
      }
    }
    if(text==='为什么'){
      const ids=requestIds(originalText);
      text=['为什么',...ids].join(' ');
    }
    const observation=typeof text==='object'?text:null;
    await respond({text:observation?.original ?? text,observation,quoted:q?.fromMe?(q.pollName || q.body || ''):''});
  }catch(e){console.error('Failed to process message.',e.message);}
}
