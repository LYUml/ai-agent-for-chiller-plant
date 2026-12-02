import test from 'node:test';
import assert from 'node:assert/strict';
import {createPlant} from '../src/plant.js';
import {handleIncoming,handleGroupVote} from '../src/incoming.js';
import {deliverReply} from '../src/outbox.js';
import {draftId} from '../src/request-id.js';
import {createClarifier} from '../src/clarify.js';
import {matchesModelTarget} from '../src/field-language.js';

function dialogue(){
  const plant=createPlant(':memory:',new Set(),{live:true});
  const messages=[];
  let sequence=0;
  function send(body){
    const msg={fromMe:true,id:{_serialized:'reply'+ ++sequence},...(typeof body==='string'?{body}:body)};
    plant.rememberOutgoing(msg.id._serialized);
    messages.push(msg);
    return msg;
  }
  const ctx={plant,group:'g',selfIds:['9@lid'],actorFor:s=>s,roleFor:()=> 'approver',
    sendGroup:send,sendRequestPoll:options=>send({options}),
    clarify:createClarifier(null,(_,request)=>send({intervention:request}),plant.clarifications),
    deliver:body=>deliverReply(plant,body,send,(pollName,options)=>({pollName,options}))};
  return {
    async ask(text,mode='plain',quote){
      const start=messages.length;
      const m={id:{_serialized:'msg'+ ++sequence},type:'chat',from:'g',author:'member',body:text,
        hasQuotedMsg:Boolean(quote),getQuotedMessage:async()=>quote};
      if(mode==='native'){m.mentionedIds=['9@lid'];m.body='@9 '+text;}
      if(mode==='phone'){m.fromMe=true;m.to='g';delete m.author;}
      await handleIncoming(m,ctx);
      return messages.slice(start);
    },
    vote:(poll,name,voter='member')=>handleGroupVote({voter,selectedOptions:[{name}]},poll.id._serialized,ctx)
  };
}

const offOn='停止 WCC1 → 确认停机后 启动 WCC4';
const onOff='启动 WCC4 → 确认运行后 停止 WCC1';
const stable='启动 WCC4 → 确认运行稳定后 停止 WCC1';
const examples=[
  ['而家幫手開返三號冷機啦','启动 3 号机'],
  ['唔該晒，熄咗部CH2先','停止 2 号机'],
  ['三號機開返佢吖','启动 3 号机'],
  ['可唔可以幫我開多部CH4呀？','启动 4 号机'],
  ['幫我停低 CT2 先，唔該','停止 CT2'],
  ['麻煩由CT1轉去CT3行，唔該晒','CT1 → CT3'],
  ['而家將SCHWP6轉返5號泵','SCHWP6 → SCHWP5'],
  ['唔該幫我由二號冷機轉返一號機','WCC2 → WCC1'],
  ['先停CH1，等佢停定先開CH4',offOn],
  ['停咗CH1先，等CH1停晒再開CH4',offOn],
  ['唔該CH1停機先，停咗之後再加開CH4',offOn],
  ['開返CH4先，等佢行穩咗先至停CH1',stable],
  ['先開CH4，收到運行反饋後再停CH1',onOff],
  ['先熄一號機，跟住開四號機','停止 WCC1 → 启动 WCC4'],
  ['唔該將CH2嘅水溫較返七度半','WCC2 供水设定 7.5°C'],
  ['二號機同四號機出水調返去8度','WCC2 供水设定 8°C、WCC4 供水设定 8°C'],
  ['CH2開咗未呀？','read'],
  ['CT2行緊未？','read'],
  ['CH2有冇開返？','read'],
  ['CH2開咗喇','feedback'],
  ['CT2已經停咗','feedback'],
  ['CH2開唔著','feedback'],
  ['已落咗開CH2嘅指令','dispatch'],
  ['唔好開CH2住','no'],
  ['CH2咪開住','no'],
  ['聽朝先開CH2','no'],
  ['如果客房熱先開CH2','no'],
  ['CH2開唔開好？','no'],
  ['師傅話「開CH2」','no'],
  ['先停CH1，等CH2停定先開CH4','no'],
  ['先開CH4，等佢停定先停CH1','no'],
  ['唔該開多部大機','menu'],
  ['幫我開返3號先','menu'],
];

const holdout=[
  ['依家唔該幫手開返部 WCC-01 呀','启动 1 号机'],
  ['幫我熄返二號冷機先啦','停止 2 号机'],
  ['可唔可以幫手停低三號機呀？','停止 3 号机'],
  ['CT4轉返CT1行啦','CT4 → CT1'],
  ['幫手將 PCHWP-B4-06 轉去 5 號泵','PCHWP6 → PCHWP5'],
  ['停低一號冷機先，\n等佢停穩咗先至開返四號冷機，唔該晒🙏',offOn],
  ['而家停CH-01機，確認停機之後先 +CH4號行機',offOn],
  ['開四號機先，等四號機行定先熄返一號機',onOff],
  ['先起CH4，確認運行之後再關CH1',onOff],
  ['唔該將三號冷機供水較返八度半啦','WCC3 供水设定 8.5°C'],
  ['四號機行緊未呀','read'],
  ['SCHWP5 停咗未？','read'],
  ['四號冷機已經開返喇','feedback'],
  ['WCC3 著唔到','feedback'],
  ['唔使開返部CH1','no'],
  ['遲啲先至開CH4','no'],
  ['要唔要開多部CH4？','no'],
  ['CH1已經停咗，CH4未開','no'],
  ['先開CH4，等CH3行穩再停CH1','no'],
  ['三樓好熱，開多部','no']
];

const english=[
  ['Please start chiller 1','启动 1 号机'],
  ['Turn off CH3 please','停止 3 号机'],
  ['Switch on CT2','启动 CT2'],
  ['Shut down CWP 3','停止 CWP3'],
  ['Switch from CT1 to CT4','CT1 → CT4'],
  ['Please change over from SCHWP6 to SCHWP5','SCHWP6 → SCHWP5'],
  ['stop CH1 then start CH4','停止 WCC1 → 启动 WCC4'],
  ['Stop CH1, wait until it stops, then start CH4',offOn],
  ['start CH4, once running stop CH1',onOff],
  ['Set WCC2 to 7.5°C','WCC2 供水设定 7.5°C'],
  ['Set CH1 and CH4 CHWST to 8 C','WCC1 供水设定 8°C、WCC4 供水设定 8°C'],
  ['Is CH2 running?','read'],['Check CT4','read'],['CH4 is running','feedback'],
  ['Already stopped CH1','feedback'],['Start command sent to CH2','dispatch'],
  ['Do not start CH3','no'],['Do we need another chiller?','no'],
  ['If it gets hot, start CH2','no'],['Start chiller 11','no'],
  ['唔該 start CH4 先，等佢行穩再 stop CH1',stable],
  ['Please 由CT1轉返CT2','CT1 → CT2'],['CH3 running 未？','read']
];
const englishHoldout=[
  ['Could you turn on WCC-03, please?','启动 3 号机'],
  ['Bring CH2 online','启动 2 号机'],['Take CH1 offline','停止 1 号机'],
  ['Swap CWP-05 to CWP6','CWP5 → CWP6'],
  ['Start WCC4 first, wait for CH4 to run, then stop WCC1',onOff],
  ['Stop WCC-1 first; once stopped, turn on CH-4',offOn],
  ['Please set chiller 3 supply temperature to 8.5 degrees','WCC3 供水设定 8.5°C'],
  ['Has CT2 started yet?','read'],['WCC1 has stopped','feedback'],
  ['CH2 failed to start','feedback'],['Stop signal issued to WCC1','dispatch'],
  ["Don't switch on CT2",'no'],['Should we stop CH1?','no'],
  ['Maybe start CH3 tomorrow','no'],['CH1 not running yet','no'],
  ['幫手 turn off CH1，停定先至 start WCC4',offOn],
  ['Start 三號冷機，唔該晒','启动 3 号机']
];
const variants=[
  ['幫我將CH1停咗先，等佢停晒先至開CH4',offOn],
  ['停CH1，等部機停咗至開CH4',offOn],
  ['開CH4，等CH4行緊先停CH1',onOff],
  ['唔該起返二號機','启动 2 号机'],
  ['麻煩幫手閂咗CT2先','停止 CT2'],
  ['Start CH4 before stopping CH1','启动 WCC4 → 停止 WCC1'],
  ['Stop chiller 1 and then turn on chiller 4','停止 WCC1 → 启动 WCC4'],
  ['Start CH4, wait for run feedback, then stop CH1',onOff],
  ['Once CH1 stops, start CH4','no'],
  ['Turn CT1 back on','启动 CT1'],
  ['Change CH2 setpoint to 7.5°C','WCC2 供水设定 7.5°C'],
  ['Lower CH2 supply temp to 7.5','WCC2 供水设定 7.5°C'],
  ['Would you mind starting chiller 3?','启动 3 号机'],
  ['CH2唔係開咗','no']
];

for(const [set,cases] of Object.entries({examples,holdout,english,englishHoldout,variants})){
  test('Group language '+set,async()=>{
    const {ask,vote}=dialogue();
    const missed=[];
    for(const [text,expected] of cases){
      for(const mode of ['native','plain','phone']){
        const replies=await ask(text,mode);
        const polls=replies.filter(m=>m.pollName);
        const answer=replies.at(-1);
        let ok;
        switch(expected){
          case 'menu':ok=!polls.length && answer?.options?.length>1;break;
          case 'no':ok=!polls.length;break;
          case 'read':ok=!polls.length && (answer?.intervention?.startsWith('查询') || /^(influx|equipment)-read:/.test(answer?.body));break;
          case 'feedback':ok=!polls.length && /已记录现场/.test(answer?.body);break;
          case 'dispatch':ok=!polls.length && /已记录下发报称/.test(answer?.body);break;
          default:
            ok=polls.length===1 && answer.pollName.includes(expected);
            if(ok){
              assert.equal(draftId(replies[0].body),draftId(answer.pollName));
              assert.match(await vote(answer,'确认操作',mode==='phone'?'9@lid':'member'),/申请已批准/);
            }
        }
        if(answer?.intervention) await vote(answer,'不用',mode==='phone'?'9@lid':'member');
        if(!ok) missed.push([text,mode,answer?.pollName??answer?.body??'silent']);
      }
    }
    assert.equal(missed.length,0,JSON.stringify(missed.filter(m=>m[1]==='native')));
  });
}

test('Cantonese negatives cannot become model-suggested starts',()=>{
  for(const text of ['咪開CH2住','聽朝開CH2','CH2開咗未','CH2著唔到','已落咗開CH2嘅指令','開唔開CH2好？'])
    assert.equal(matchesModelTarget(text,2),false,text);
});

test('English and Cantonese follow-ups share the same proposal and revision chain',async()=>{
  const {ask,vote}=dialogue();
  const [,first]=await ask('Switch from CT1 to CT2');
  const [,second]=await ask('Change it to CT3','phone',first);
  assert.match(second.pollName,/-R2\n.*CT1 → CT3/);
  const [,third]=await ask('改返四號','plain',second);
  assert.match(third.pollName,/-R3\n.*CT1 → CT4/);
  assert.match(await vote(second,'确认操作'),/已替换/);
  assert.match((await ask('等陣先','phone',third))[0].body,/已暂缓/);
  assert.match((await ask('Confirm','plain',third))[0].body,/申请已批准/);
  const [,temp]=await ask('Set chiller 1 to 7.5 C');
  const [,edit]=await ask('change to 8 degrees','plain',temp);
  assert.match(edit.pollName,/8°C/);
  assert.match((await ask('WCC1 has been set to 7.5°C','plain',edit))[0].body,/与申请值不符/);
  assert.match((await ask('搞掂未？','plain',edit))[0].body,/与目标不符/);
  assert.match((await ask('Cancel it','plain',edit))[0].body,/已拒绝/);
  const [,stop]=await ask('幫手熄咗 一號冷機 唔該');
  assert.match(stop.pollName,/停止 1 号机/);
});
