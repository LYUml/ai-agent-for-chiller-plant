import {allocateId} from '../request-id.js';

const ref=/(?<![\w-])(?:WCC-(?:WHY|CAP|ADV)|CHW-ADV|(?:CT|CWP|PCHWP|SCHWP)-WHY|LOAD-24H|LOAD-ERR|ROOM-STATUS|PUMP-ROT|CHW-LOOP|CT-STATUS|SITE-ALERT|ENERGY-DAY)-\d{6}-\d{4}(?:-\d{2,})?(?![\w-])/gi;
export const cardIds=text=>(text.match(ref)??[]).map(id=>id.toUpperCase());
export const stripCards=text=>text.replace(ref,'').trim();
export const sourceQuestion=text=>/来源|來源|哪[里裡裏儿].*[來来]|哪來|邊度|點[來嚟]|怎么[来算]|怎麼[來算]|[怎點点].*預測|\b(?:where|source|forecast inputs)\b/iu.test(text);

export function openCards(db,now){
  db.exec(`CREATE TABLE IF NOT EXISTS icon_cards(
    id TEXT PRIMARY KEY, code TEXT NOT NULL, created INTEGER NOT NULL,
    plan TEXT, body TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS icon_card_plan ON icon_cards(plan,code);`);
  const exists=db.prepare('SELECT 1 FROM icon_cards WHERE id=?');
  function save(code,lines,detail={},plan=null){
    const created=now();
    const id=allocateId(created,code,exists);
    const body=['[编号] '+id,...lines.map(line=>line.replace(/\s+/gu,' ').trim())].join('\n');
    db.prepare('INSERT INTO icon_cards VALUES(?,?,?,?,?,?)').run(id,code,created,plan,body,JSON.stringify(detail));
    return {id,body};
  }
  function explain(code,result,english){
    const {conclusion,basis,source,detail}=typeof result==='string'
      ?{conclusion:result,basis:english?'Insufficient evidence.':'现有资料不足。',source:'Hotel ICON'}:result;
    return save(code,['[结论] '+conclusion,'[依据] '+basis,'[来源] '+source],detail).body;
  }
  function recall(card,text){
    if(!sourceQuestion(text)) return card.body;
    const {inputs}=JSON.parse(card.detail);
    return card.body+(inputs?' · '+inputs:'');
  }
  return {save,explain,recall,get:id=>db.prepare('SELECT * FROM icon_cards WHERE id=?').get(id)};
}
