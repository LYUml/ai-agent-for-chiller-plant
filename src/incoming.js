import {normalizeStart} from './hotel-icon/start-check.js';
import {hasPlanRef,isHotelInput} from './hotel-icon/strategy.js';
import {photoSetpoint} from './hotel-icon/photo.js';
import {readInflux,readSite} from './influx.js';
import {addressedText} from './mention.js';
import {modeRequest} from './plant.js';

// Keep identifiers intact when a single reply both pauses and questions a proposal.
function pendingFollowup(text) {
  const hold = /先别(?:开|执行|操作)|暫緩|暂缓|先唔好(?:開|執行)/u.test(text);
  const reason = /为什么|為什麼|点解|點解/u.test(text);
  if (!hold || !reason) return text;
  return ['暂缓，为什么', ...(text.match(/S[0-9a-f]{8}\b/gi) ?? [])].join(' ');
}

function isDirectInput(text) {
  if (/^(确认|拒绝|修改|改成|为什么|暂缓|先别|已经手动)/u.test(text)) return true;
  if (/^(收到|可以)(?:\s+S[0-9a-f]{8})?$|^(报告|report)$/iu.test(text)) return true;
  return /^(查询|状态|启动|开启|关闭|停止)\s*[23]\s*号机$/u.test(text);
}

export async function handleIncoming(m,{plant,group,solo,selfIds,operators,actorFor,roleFor,aiEnabled,clarify,interpret,sendGroup,deliver,sendModePoll,isOutgoing}){
  if(!plant || !['chat','image'].includes(m.type)) return;
  if(solo){
    if(!m.fromMe || (m.id.remote!==group && m.to!==group) || await isOutgoing?.(m.id._serialized)) return;
  }else if(m.fromMe || m.from!==group) return;
  try{
    const mentioned=m.mentionedIds ?? [];
    const nativeAddress=addressedText(m.body,mentioned,selfIds ?? []);
    const body=(m.body??'').trim();
    const prefix=solo && body.match(/^(?:[/／]test|[@＠]bot)(?=$|[\s:：,，])[\s:：,，]*/iu);
    if(solo && nativeAddress===null && (mentioned.length || (/^[@＠]/u.test(body) && !prefix))) return;
    const explicitlyCalled=solo && (Boolean(prefix) || nativeAddress!==null);
    let text=nativeAddress;
    if(solo && text===null) text=prefix ? body.slice(prefix[0].length) : body;
    const actor=solo?'self':((await actorFor?.(m.author))??m.author);
    const role=solo?'approver':roleFor?roleFor(actor):operators.has(actor)?'operator':'viewer';
    if(m.type==='image'){
      if(m.isForwarded || !actor || role==='viewer' || !m.hasQuotedMsg || (mentioned.length && nativeAddress===null)) return;
      const quote=await m.getQuotedMessage();
      if(!quote?.fromMe || !quote.id?._serialized || !plant.isOutgoing(quote.id?._serialized) || !hasPlanRef(quote.body??'')) return;
      let value;
      try {value=await photoSetpoint(m);} catch {value=null;}
      if(value===null){await deliver('图片中的供水设定无法核实，请引用策略回复「已改到 7.5 度」等实际值。');return;}
      const reply=plant.handle({id:m.id._serialized,text:'照片读数',quoted:quote.body,actor,role,imageValue:value});
      if(reply) await deliver(reply);
      return;
    }
    const choice=(text ?? body).trim().replace(/[。！!]+$/u,'');
    if(actor && !m.isForwarded && (!mentioned.length || nativeAddress!==null) &&
       /^(?:查(?:看|询|詢)?[状狀][态態]|申请启动|申請啟動|启动|啟動|开机|開機|取消)$/u.test(choice)){
      const reply=plant.handle({id:m.id._serialized,actor,role,text:choice,intentChoice:true,
        quotedRequest:m.hasQuotedMsg?(await m.getQuotedMessage())?.id?._serialized:undefined});
      if(reply) await deliver(reply);
      return;
    }
    const vague=text?.match(/^(?:(?:请|請|麻烦|麻煩)?(?:帮我|幫我)?)?(?:处理|處理)(?:一下|下)?\s*([23二三])\s*[号號][机機][。！!？?]?$/u);
    if(vague && actor){
      const unit=['2','二'].includes(vague[1])?2:3;
      const reply=plant.handle({id:m.id._serialized,text,actor,role,askUnit:unit});
      if(reply){
        const sent=await sendGroup(reply);
        if(sent?.id?._serialized) plant.bindIntentPrompt(actor,m.id._serialized,sent.id._serialized);
      }
      return;
    }
    const q=m.hasQuotedMsg?await m.getQuotedMessage():null;
    if(text===null && !m.isForwarded && !mentioned.length && !/[@＠]/u.test(body) &&
       q?.fromMe && q.id?._serialized && plant.isOutgoing(q.id._serialized) &&
       (/操作编号[：:]\s*S[0-9a-f]{8}\b/iu.test(q.pollName || q.body || '') || hasPlanRef(q.body||''))){
      text=body;
    }
    if(text===null && clarify) text=await clarify(m);
    if(text===null) return;
    if(!text){await sendGroup('请告诉我想查询的设备或要处理的操作。');return;}
    const site=text.trim().match(/^(?:现场点位|現場點位|(?:查(?:询|詢)?|状态|狀態)\s*(?:WCC\s*([1-4])|([14])\s*[号號][机機]))$/iu);
    if(site){await sendGroup(await readSite(Number(site[1]??site[2])||undefined));return;}
    const telemetry=text.trim().match(/^(?:查(?:询|詢)?\s*)?influxdb\s*([23])\s*[号號][机機]$/iu);
    if(telemetry){
      let reply;
      try {reply=await readInflux(Number(telemetry[1]));}
      catch(error){reply=error.message;}
      await sendGroup(reply);
      return;
    }
    const planQuote=q?.fromMe && q.id?._serialized && plant.isOutgoing(q.id._serialized)?q.body??'':'';
    if(plant.hotelEnabled && isHotelInput(text,planQuote)){
      if(m.isForwarded) return;
      const reply=plant.handle({id:m.id._serialized,text,quoted:planQuote,actor,role});
      if(reply) await deliver(reply);
      return;
    }
    text=normalizeStart(pendingFollowup(text));
    const request=modeRequest(text);
    // In self-test mode the operator and the bot share an account.
    // Message ownership alone gives no indication who the operator is addressing.
    if(solo && !explicitlyCalled && !request){
      const quotedProposal=q?.fromMe && /S[0-9a-f]{8}\b/iu.test(q.pollName || q.body || '');
      const social=/^(?:哈+|呵呵+|谢谢|謝謝|多谢|多謝|thanks|lol|[\p{Extended_Pictographic}\p{Emoji_Modifier}\uFE0F\u200D])+[！!。.～~\s]*$/iu;
      const plantTopic=/(?:冷[站机機冻凍卻却]|[号號][机機]|[机機][组組]|[加開开停轉转][机機]|水[温溫泵塔]|[负負]荷|策略|[审審]批|运行报告|運行報告|(?:WCC|CH|CT|PCHWP|CWP)[-\s]*\d|S[0-9a-f]{8}\b)/iu;
      if(social.test(text)) return;
      if(!quotedProposal && !plantTopic.test(text) && !/^(?:报告|report|strategy(?: [23])?)$/iu.test(text)) return;
    }
    console.log('收到测试群消息',m.id._serialized,'发送人',m.author);
    if(request==='pick'){
      if(role!=='approver'){await deliver('修改策略模式需要审批权限。');return;}
      await sendModePoll();
      return;
    }
    if(solo && /^strategy(?: [23])?$/.test(text)){
      const result=plant.strategy(Number(text.split(' ')[1]||2),m.id._serialized);
      if(result) await deliver(result);
      return;
    }
    const originalText=text;
    if(!request && aiEnabled && !isDirectInput(text.trim())){
      try {
        text=await interpret(text);
      } catch (error) {
        console.error('意图识别失败',error.message);
        if(!solo || explicitlyCalled) await sendGroup('暂时无法理解这条请求。可以使用明确指令，例如「查询 2 号机」。');
        return;
      }
      if(!text){
        if(explicitlyCalled) await sendGroup('这条消息没有识别成可处理的请求。可以说「查询 2 号机」或「启动 2 号机」。');
        return;
      }
    }
    if(text==='为什么'){
      const ids=originalText.match(/S[0-9a-f]{8}\b/gi) ?? [];
      text=['为什么',...ids].join(' ');
    }
    const observation=typeof text==='object'?text:null;
    const reply=plant.handle({id:m.id._serialized,text:observation?.original ?? text,observation,quoted:q?.fromMe?(q.pollName || q.body || ''):'',actor,role});
    if(reply) await deliver(reply);
  }catch(e){console.error('消息处理失败',e.message);}
}
