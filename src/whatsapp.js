import {startHotelAnalytics} from './hotel-icon/scheduler.js';
import {join} from 'node:path';
import {groupMessages,recoverQuestions} from './group-messages.js';
import {resolvePlantReply} from './influx.js';
import {loadAccess} from './access.js';
import {authDirectory, dataDirectory, groupDatabasePath} from './storage.js';
import {createClarifier} from './clarify.js';
import {deliverReply,flushReplies} from './outbox.js';
import {handleIncoming,handleGroupVote} from './incoming.js';
import { interpret } from './ai.js';
import wa from 'whatsapp-web.js';
import qr from 'qrcode-terminal';
import { mkdirSync,existsSync,writeSync } from 'node:fs';
import { createPlant, MODES } from './plant.js';

let group=process.env.TEST_GROUP_ID;
const groupName=process.env.TEST_GROUP_NAME;
const access=loadAccess(process.env);
const identify=id=>access.identify(id,account=>client.getContactLidAndPhone(account));
if(group && !group.endsWith('@g.us')) throw Error('TEST_GROUP_ID must be a WhatsApp group ID.');
const chrome='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const client=new wa.Client({webVersionCache:{type:'none'},authStrategy:new wa.LocalAuth({dataPath:authDirectory}),puppeteer:{
  executablePath:process.env.CHROME_PATH || (existsSync(chrome)?chrome:undefined),headless:process.env.WA_SHOW_BROWSER!=='1'
}});
mkdirSync(dataDirectory,{recursive:true});
let plant;
let sendGroup;
let isAutomatic;
let stopAnalytics;
let clarify;
let selfIds=[];
let retried=false;
let readyStarted=false;
client.on('authenticated',()=>{
  if(retried) return;
  retried=true;
  setTimeout(async()=>{
    if(readyStarted) return;
    try {
      await client.pupPage.evaluate(()=>window.onAppStateHasSyncedEvent());
    } catch(e){ console.error('WhatsApp initialization:',e.message); }
  },8000);
});
client.on('auth_failure',()=>console.error('WhatsApp authentication failed'));
client.on('qr',code=>qr.generate(code,{small:true},image=>{
  if(process.env.WA_QR_FD==='3') writeSync(3,image+'\n');
  else console.log(image);
}));
client.on('ready',async()=>{
  if(readyStarted) return;
  readyStarted=true;
  client.pupBrowser.once('disconnected',()=>void shutdown(75));
  client.pupPage.once('close',()=>void shutdown(75));
  if(group && groupName){
    const target=await client.getChatById(group);
    if(!target?.isGroup || target.name!==groupName){console.error('The configured group name does not match.');return;}
  }
  if(!group && groupName){
    const matches=(await client.getChats()).filter(c=>c.isGroup && c.name===groupName);
    if(matches.length!==1){console.error('The group name must match exactly one group.');return;}
    group=matches[0].id._serialized;
  }
  if(!group){
    for(const chat of await client.getChats()) if(chat.isGroup) console.log(chat.name,chat.id._serialized);
    console.log('Group discovery mode. Set TEST_GROUP_ID and restart.');return;
  }
  const ownId=client.info?.wid?._serialized || await client.pupPage.evaluate(()=>window.require('WAWebUserPrefsMeUser').getMaybeMePnUser()?._serialized);
  if(ownId){
    selfIds=[ownId];
    try{
      const [ids]=await client.getContactLidAndPhone(ownId);
      selfIds.push(ids.lid,ids.pn);
    }catch{console.warn('Account aliases unavailable. Matching mentions by the primary ID.');}
  }
  await access.resolveAccounts(id=>client.getContactLidAndPhone(id));
  plant=createPlant(groupDatabasePath(group),access.secondApproval,{live:true,hotelIcon:{
    runtime:process.env.HOTEL_ICON_RUNTIME || join(dataDirectory,'hotel-icon'),
    notify:process.env.HOTEL_ICON_NOTIFY==='1'
  }});
  ({send:sendGroup,isAutomatic}=groupMessages(plant,(content,options)=>client.sendMessage(group,content,options)));
  clarify=createClarifier(process.env.DEEPSEEK_API_KEY?interpret:null,(sender,request,quotedMessageId)=>sendGroup(
    new wa.Poll('需要助手处理「'+request+'」吗？仅原发言人可决定，5 分钟有效。',
      ['需要助手处理','不用'],{allowMultipleAnswers:false}),{quotedMessageId}),plant.clarifications);
  await client.pupPage.exposeFunction('onConfiguredGroupText',data=>onChat(new wa.Message(client,data)));
  await client.pupPage.evaluate(target=>{
    const forward=msg=>{
      if(msg.isNewMsg && ['chat','image'].includes(msg.type) && msg.id.remote.toString()===target)
        void window.onConfiguredGroupText(window.WWebJS.getMessageModel(msg));
    };
    const {Msg}=window.require('WAWebCollections');
    Msg.on('add',msg=>{
      if(msg.type==='ciphertext') msg.once('change:type',()=>forward(msg));
      else forward(msg);
    });
  },group);
  void reconcilePolls();
  client.on('message_ack',(msg,ack)=>plant.updateReceipt(msg.id._serialized,ack));
  void checkConnection();
  const localAnalytics=!process.env.HOTEL_ICON_RUNTIME && existsSync(join(dataDirectory,'hotel-icon-assets','required_point.xlsx')) &&
    existsSync(new URL('../.influx.env',import.meta.url)) && (process.env.HOTEL_ICON_PYTHON || existsSync(new URL('../.venv/bin/python',import.meta.url)));
  if((process.env.HOTEL_ICON_ANALYTICS??(localAnalytics?'1':'0'))==='1') stopAnalytics=startHotelAnalytics(group,plant);
});
// WhatsApp can sync a phone message without a new-message event after a network gap.
async function checkConnection(){
  try{
    const state=await client.getState();
    const since=plant.linkState(state??'UNKNOWN');
    if(state==='CONNECTED'){
      const chat=await client.getChatById(group);
      const recent=await chat.fetchMessages({limit:30});
      for(const msg of recent){
        if(msg.fromMe && msg.timestamp>=since && plant.isOutgoing(msg.id._serialized))
          plant.updateReceipt(msg.id._serialized,msg.ack);
      }
      await recoverQuestions(plant,recent,since,onChat);
    }
  }catch(error){console.error('Group connection check failed.',error.message);}
  if(!stopping) setTimeout(checkConnection,30000);
}
function sendStrategy(content){
  return sendGroup(typeof content==='string' && !content.startsWith('[编号]')?'*冷站策略建议*\n'+content:content);
}
async function onChat(m){
  const reply=(content,options)=>sendGroup(content,{...options,quotedMessageId:m.id._serialized,ignoreQuoteErrors:Boolean(m.fromMe)});
  await handleIncoming(m,{
    plant,group,selfIds,enqueueReply:true,actorFor:identify,roleFor:access.roleFor,aiEnabled:Boolean(process.env.DEEPSEEK_API_KEY),
    clarify,isAutomatic,interpret,sendGroup:reply,
    sendRequestPoll:options=>reply(new wa.Poll('要处理什么？请发起人在 5 分钟内选择。',options,{allowMultipleAnswers:false})),
    deliver:body=>deliver(body,reply,m.id._serialized),sendModePoll:()=>sendModePoll(reply)
  });
  // Do not wait on the send that produced an echo.
  void drainReplies();
}
async function sendModePoll(send=sendGroup){
      const {mode,revision}=plant.setting();
      const sent=await send(new wa.Poll('切换策略模式（当前：'+mode+'）',MODES,{allowMultipleAnswers:false}));
      plant.bindModePoll(sent.id._serialized,revision);
  console.log('Mode poll sent and registered.');
}
async function deliver(reply,send=sendGroup,quotedMessageId){
  return deliverReply(plant,await resolvePlantReply(reply),send,(title,options)=>
    new wa.Poll(title,options,{allowMultipleAnswers:false}),quotedMessageId);
}

// Read the current selection rather than accepting a delayed vote event.
// A selection already processed is final even if it is later withdrawn.
async function handleVote(vote,messageId){
  try{
    const result=await handleGroupVote(vote,messageId,{plant,actorFor:identify,roleFor:access.roleFor});
    if(result) console.log('Vote recorded.',messageId);
  }catch(e){console.error('Failed to process vote.',e.message);}
}
async function reconcilePolls(){
  try{
    try {plant.refreshHotel();} catch(e){console.error('Failed to sync recommendation history.',e.message);}
    plant.notifyExpiredModePolls();
    for(const {message} of plant.pendingPolls()){
      try {
        const votes=await client.getPollVotes(message);
        for(const vote of votes) await handleVote(vote,message);
      } catch(error){
        console.error('Failed to read votes.',String(error));
      }
    }
  }catch(e){console.error('Failed to read pending polls.',String(e));}
  await drainReplies();
  setTimeout(reconcilePolls,5000);
}
let activeDelivery;
function drainReplies(){
  if(activeDelivery) return activeDelivery;
  activeDelivery=flushReplies(plant,(body,id)=>{
    if(id.startsWith('intervene:') || id.startsWith('menu:')){
      const quote=id.slice(id.indexOf(':')+1);
      return deliver(body,(content,options)=>sendGroup(content,{...options,quotedMessageId:quote}),quote);
    }
    if(id.startsWith('resume:') || id.startsWith('start-check:')) return deliver(body);
    if(id.startsWith('notice:')){
      return sendGroup(body).then(sent=>{
        plant.rememberOutgoing(sent.id._serialized,id);
        plant.updateReceipt(sent.id._serialized,sent.ack);
      });
    }
    if(id.startsWith('strategy:')) return deliver(body,sendStrategy);
    const quote=id.match(/^(?:poll|mode|expired-mode|delivery:[^:]+):(.+)$/)?.[1];
    const send=content=>sendGroup(content,quote?{quotedMessageId:quote,ignoreQuoteErrors:true}:undefined);
    if(id.startsWith('delivery:')) return deliver(body,send,quote);
    return send(body);
  }).catch(e=>console.error('Outbox processing failed.',e.message))
    .finally(()=>{activeDelivery=null;});
  return activeDelivery;
}
let stopping=false;
async function shutdown(code){
  if(stopping) return;
  stopping=true;
  stopAnalytics?.();
  const timeout=setTimeout(()=>process.exit(code),5000);
  timeout.unref();
  try {await client.destroy();} catch(error){console.error('Failed to close session.',error.message);} finally {process.exit(code);}
}
process.once('SIGINT',()=>void shutdown(0));
process.once('SIGTERM',()=>void shutdown(0));
client.on('disconnected',reason=>{
  console.error('Disconnected. Restart and check the login status.',reason);
  void shutdown(1);
});
await client.initialize();
