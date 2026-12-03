import {Converter} from 'opencc-js';

export const simplified=Converter({from:'hk',to:'cn'});
const toHK=Converter({from:'cn',to:'hk'});
export const traditional=text=>toHK(text.replaceAll('回复','回覆')).replaceAll('啓','啟').replaceAll('温','溫');

// Keep the WhatsApp Poll prototype, option IDs and metadata intact.
export function outgoing(content){
  if(typeof content==='string') return traditional(content);
  if(typeof content?.pollName!=='string' || !Array.isArray(content.pollOptions)) return content;
  return Object.assign(Object.create(Object.getPrototypeOf(content)),content,{
    pollName:traditional(content.pollName),
    pollOptions:content.pollOptions.map(option=>({...option,name:traditional(option.name)}))
  });
}
