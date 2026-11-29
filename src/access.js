// The demo policy is deliberately local. Only account IDs in the deployment
// configuration can grant a role; chat text and model output cannot.
export function loadAccess(env) {
  const list=value=>(value??'').split(',').map(s=>s.trim()).filter(Boolean);
  const operators=new Set(list(env.OPERATOR_IDS));
  const approvers=new Set(list(env.APPROVER_IDS));
  const actions=list(env.SECOND_APPROVAL_ACTIONS??'stop');
  if(actions.some(action=>!['start','stop'].includes(action))) {
    throw Error('SECOND_APPROVAL_ACTIONS accepts start, stop, or an empty list');
  }
  const aliases=new Map();
  const canonical=id=>aliases.get(id)??id;
  return {
    async resolveAccounts(lookup){
      for(const id of new Set([...operators,...approvers])){
        if(!id.endsWith('@c.us')) continue;
        const [account]=await lookup(id);
        if(!account?.lid || !account.lid.endsWith('@lid')) throw Error('Cannot resolve configured WhatsApp account');
        aliases.set(id,account.lid);
        if(operators.has(id)) operators.add(account.lid);
        if(approvers.has(id)) approvers.add(account.lid);
      }
    },
    canonical,
    roleFor:id=>approvers.has(canonical(id))?'approver':operators.has(canonical(id))?'operator':'viewer',
    secondApproval:new Set(actions.map(action=>action==='start'?'启动':'停止'))
  };
}
