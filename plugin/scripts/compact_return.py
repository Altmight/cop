"""COP-only return adapter. The existing queue still owns delivery and acknowledgement."""
import json
import re

from store import encode


def _unique(pairs):
    obj = dict(pairs)
    if len(obj)!=len(pairs):
        raise ValueError('duplicate key')
    return obj


def _fields(raw,brief):
    text = raw.strip()
    fenced = re.fullmatch(r'```(?:json)?\s*\n(.*?)\n```',text,re.S)
    data = json.loads(fenced[1] if fenced else text,object_pairs_hook=_unique)
    if not isinstance(data,dict) or set(data)-{
            'outcome','checks','scope','brief','remaining_rework','decision','details'}:
        raise ValueError('unexpected fields')
    for key,values in [('outcome',('COMPLETED','PARTIAL','BLOCKED')),
                       ('scope',('clean','violation','unknown')),
                       ('checks',('passed','failed','not_run','partial'))]:
        if data.get(key) not in values:
            raise ValueError(key)
    for key in ('brief','decision','details'):
        if key in data:
            if not isinstance(data[key],str) or not data[key].strip():
                raise ValueError(key)
            data[key] = ' '.join(data[key].split())
    if not data.get('brief'):
        raise ValueError('missing evidence')
    data.setdefault('decision','none')
    balance = int(brief['remaining_rework'])
    if brief['task_role']=='review':
        data.setdefault('remaining_rework',balance)
    left = data.get('remaining_rework')
    if (type(left) is not int or not 0<=left<=balance
            or (brief['task_role']=='review' and left!=balance)):
        raise ValueError('invalid rework balance')
    return data


def expand(raw,brief,job):
    """Reconstruct the flat v1 header from the dispatch and bounded result.

    Keep malformed reports visible for manual inspection, never invent a pass.
    """
    if not raw or raw.lstrip().startswith('```yaml'):
        return raw
    try:
        data = _fields(raw,brief)
    except (ValueError,TypeError,RecursionError):
        return 'BLOCKED: 无法校验精简回传，保留原文待核对。\n'+raw
    identity = {k:brief[k] for k in ('task_id','revision','attempt','task_role','review_of') if k in brief}
    details = data.pop('details','')
    def render():
        values = {'schema_version':1,'protocol':'task-return',**identity,**data}
        lines = [f'{k}: {encode(v) if k in ("brief","decision") and v!="none" else v}'
                 for k,v in values.items()]
        return '```yaml\n'+'\n'.join(lines)+'\n```'+('\n'+details if details else '')
    # Never let a clean headline hide a failed check or a review that wrote files.
    if data['outcome']=='COMPLETED':
        from codex_mcp.handoff_view import brief_event
        card = brief_event({**job,'dispatch':brief,'summary':render()})
        if (data['checks']!='passed' or data['scope']!='clean' or data['decision']!='none'
                or card.get('warning_count') or card.get('review_workspace_changed')
                or job.get('head_changed') or job.get('dirty_overlap')
                or job.get('error') or job.get('status')!='completed'):
            data['outcome'] = 'PARTIAL'
    return render()


class ReturnQueue:
    """One client per COP tool call. Bind the original brief to its specific job."""
    def __init__(self,queue,owner,brief):
        self.queue,self.owner,self.brief = queue,owner,brief
        self.job_id = None

    def __getattr__(self,key):
        return getattr(self.queue,key)

    def register_active(self,owner,job_id,**kw):
        result = self.queue.register_active(owner,job_id,**kw)
        if owner==self.owner and kw.get('brief')==self.brief:
            self.job_id = job_id
        return result

    def enqueue_completion(self,owner,**kw):
        if self.job_id and kw.get('job_id')==self.job_id and owner==self.owner:
            kw['summary'] = expand(kw.get('summary'),self.brief,kw)
        return self.queue.enqueue_completion(owner,**kw)

    def deliver(self,*,current=True):
        # Claim only this job. Never acknowledge, launch a review, or consume another job.
        if not self.job_id:
            return None
        from codex_mcp.handoff_view import brief_event
        claim = self.queue.claim_next(self.owner,[self.job_id])
        if not claim['event']:
            return None
        card = brief_event(claim['event'])
        for key in ('agent_label','model','reasoning_effort','state'):
            card.pop(key,None)
        if 'attention' in card:
            # The legacy parser also flags the very same status lines as evidence.
            repeated = {f'{k}: {card.get(k)}' for k in ('outcome','checks')}
            extra = [line for line in card.pop('attention') if line not in repeated]
            if extra:
                card['attention'] = extra
        if claim['remaining_pending']:
            card['remaining_pending'] = claim['remaining_pending']
        card['next'] = ('模式或任务已变更，只收件，勿推进' if not current else
                        '核对异常，勿自动验收' if card.get('details_required') else
                        'AGY 核验后再确认收件' if card.get('task_role')=='review' else
                        '保留开发事件，派全新只读独立复核')
        return {'text':encode(card),'isError':False}


def attach(client,args,owner):
    """Negotiate compact output only for canonical v1 callback tasks."""
    queue = getattr(client,'handoff_queue',None)
    if not queue or args.get('handoff_callback',True) is not True:
        return None
    prompt = args.get('prompt','')
    brief = queue.leading_brief(prompt)
    role = brief.get('task_role')
    if (role not in ('implement','review') or brief.get('remaining_rework') not in ('0','1','2')
            or not re.fullmatch(r'[\w.-]{1,96}',brief.get('task_id',''))
            or not all(re.fullmatch(r'[1-9]\d{0,8}',brief.get(k,'')) for k in ('revision','attempt'))
            or (role=='review' and not re.fullmatch(r'evt_[\w-]+',brief.get('review_of','')))
            or (role=='implement' and 'review_of' in brief)
            or 'return_format' in brief):
        return None
    # Change the contract only in the dispatched copy, never in the stored ticket.
    at = prompt.index('\n',prompt.index('```yaml'))+1
    prompt = prompt[:at]+'return_format: cop-mini\n'+prompt[at:]
    args['prompt'] = prompt.rstrip()+'\n\n本单回传以 cop-mini 为准，按 dsh-orchestrator 的 cop-return.md 仅回一个 JSON 对象，省略旧六段和升级单。'
    client.handoff_queue = ReturnQueue(queue,owner,queue.leading_brief(args['prompt']))
    return client.handoff_queue
