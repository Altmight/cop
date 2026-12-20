"""Only AGY's current explicit user step may select a collaboration mode."""
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time

from store import Refused, digest, uid, encode

# Ignore quoted examples, Markdown quotes, code fences and inline code.
QUOTED = re.compile(r'(?m)^[ \t]*>[^\n]*|```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|'
                    r'`+[^`\n]*`+|“[^”]*”|「[^」]*」|「[^」]*$|"[^"\n]*"|(?<!\w)\'[^\'\n]*\'')
TOKEN = re.compile(r'(?<![^\s，。！？、；：])/(?:goal|cop(?:-dsh|-team|-off)?)(?=\s|$|[，。！？、；：])')


def command_request(prompt):
    """Parse the verified request separately from the raw string used for ticket binding."""
    if '/cop' not in prompt:
        return None
    # AGY CLI appends a synthetic /goal without a separator when the native
    # command occurs outside the initial command group. Keep the original hash.
    text = prompt
    if text.endswith('/goal') and len(text)>5 and not text[-6].isspace() and '/goal' in text[:-5]:
        text = text[:-5]
    visible = QUOTED.sub(lambda m:' '*len(m[0]),text)
    tokens = list(TOKEN.finditer(visible))
    selections = [m for m in tokens if m[0]!='/goal']
    if not selections:
        return None
    first = selections[0]
    goals = [m for m in tokens if m[0]=='/goal']
    combined = bool(goals and any(m[0]=='/cop-team' for m in selections))
    if first.start()!=0 and not combined and first[0]!='/cop-team':
        return None
    if first.start()==0 and not combined and first.end()<len(text) and not text[first.end()].isspace():
        return None
    rest = text
    for token in reversed(tokens):
        if combined or token[0]!='/goal':
            rest = rest[:token.start()]+' '+rest[token.end():]
    if first.start() and not combined and not rest.strip():
        return None
    initial = first.start()==0 or text[:first.start()].strip()=='/goal'
    return (first[0],rest.strip(' \t\r\n，。！？、；：'),combined,len(selections)>1 or len(goals)>1,initial)


LABEL = {'off':'关闭（AGY 独立）','dsh':'AGY＋DSH','team':'AGY＋Codex＋DSH'}
OPTIONS = '/cop 查看 · /cop-dsh 双人 · /cop-team 三方 · /cop-off 关闭'
CODEX = {'codex_start_task','codex_run_task','codex_ask'}
CODEX_AUX = {'codex_list_models','codex_manage_threads','codex_get_telemetry',
             'codex_open_monitor','codex_open_status','codex_app_health','codex_app_quota'}
CODEX_INBOX = {'codex_task_status','codex_cancel_task','codex_handoff_queue'}
GUARDED = CODEX | CODEX_AUX | {'cop_send','cop_answer'}
GUIDES = Path(__file__).resolve().parents[1]/'playbooks'
SKILLS = Path.home()/'.gemini/config/skills'
TAIL = 1024*1024
CHECKPOINT_LIMIT = 8*1024*1024
RESTART = re.compile(
    r'(?:^|\n)<SYSTEM_MESSAGE>\n\[Message\] timestamp=\S+ sender=system priority=\S+ '
    r'content=\[Notice\] All your subagents and background tasks have been stopped due to server restart\.')


def _codex_pending(owner):
    """Only inspect this conversation's queue. Do not claim work or start Codex."""
    scripts = GUIDES.parents[1]/'codex-orchestrator/scripts'
    if not (scripts/'codex_handoff.py').is_file():
        return None
    try:
        if str(scripts) not in sys.path:
            sys.path.insert(0,str(scripts))
        from codex_handoff import load_handoff_queue
        store_type,path = load_handoff_queue()
        if not path(None,owner).exists():
            return False
        status = store_type().status(owner)
        return any(status[key] for key in ('active_count','pending_count','delivered_count'))
    except (OSError,ValueError,KeyError,ImportError,TypeError,RuntimeError):
        return None


def guidance(s,owner,mode):
    # Supply only actionable routing and unresolved state, never task bodies.
    route = ('DSH 调查或授权开发用 cop_send。' if mode=='dsh' else
             'DSH 仅调查用 cop_send，开发及全新只读独立复核用 codex_start_task。')
    notes = []
    if s.pending(owner,True):
        notes.append('先 #cop cop_next {"recover":true}。')
    if s.one('SELECT 1 FROM tasks WHERE owner=? AND held=1 AND NOT old',owner) or s.active(owner):
        notes.append('先 #cop cop_status {}，核对写锁，勿重派。')
    if mode=='team' and _codex_pending(owner) is not False:
        notes.append('先 #cop codex_handoff_queue {"action":"status"} 核对旧任务。')
    return (f'COP 已确认 {LABEL[mode]}。{route}AGY 验收。'
            '用 run_command 单行 #cop 工具名 JSON，派前按需查 #cop help {"tool":"工具名"}。'
            + ''.join(notes))


def message(text):
    return {'injectSteps':[{'systemMessage':{'systemMessage':text}}]}


def status(s,owner):
    state = s.mode(owner)
    mode = state['mode']
    return dict(mode=mode,version=state['version'],label=LABEL[mode],commands=OPTIONS)


def _transcript_path(payload,owner,root):
    path = Path(payload['transcriptPath']).resolve()
    if path.parents[3] not in {
            (root.parent/app/'brain').resolve() for app in ('antigravity','antigravity-cli','antigravity-ide')}:
        raise Refused('不是本机 AGY 会话目录')
    if (path.name not in ('transcript.jsonl','transcript_full.jsonl') or path.parents[2].name!=owner
            or path.parents[2]!=Path(payload['artifactDirectoryPath']).resolve()
            or path.parent!=path.parents[2]/'.system_generated'/'logs'):
        raise Refused('无法核实原会话记录')
    return path


def _recent_lines(f):
    """Yield complete records newest first, even across block boundaries."""
    end = f.seek(0,2)
    limit = max(0,end-CHECKPOINT_LIMIT)
    carry = b''
    while end>limit:
        start = max(limit,end-TAIL)
        f.seek(start)
        lines = (f.read(end-start)+carry).split(b'\n')
        carry = lines.pop(0) if start else b''
        for raw in reversed(lines):
            if raw.strip():
                yield raw
        end = start


def _user(item):
    return (item.get('source')=='USER_EXPLICIT' and item.get('type')=='USER_INPUT'
            and item.get('status')=='DONE')


def _boundary(item):
    return (item.get('source')=='SYSTEM' and item.get('status')=='DONE'
            and (item.get('type')=='CHECKPOINT' or
                 (item.get('type')=='SYSTEM_MESSAGE' and RESTART.search(item.get('content','')))))


def _recent(payload,owner,root,after,*,sync=False):
    """Only the tail can select a mode. Earlier records can invalidate guidance."""
    path = _transcript_path(payload,owner,root)
    with path.open('rb') as f:
        records = _recent_lines(f)
        tail = json.loads(next(records,b''))
        index = tail['step_index']
        if type(index) is not int or index<0:
            raise Refused('会话步数不一致')
        user = tail if _user(tail) else None
        boundary = -1
        if after is not None and index>after:
            if _boundary(tail):
                boundary = index
            for raw in records:
                if boundary>=0 and (not sync or user):
                    break
                if not any(tag in raw for tag in (b'"CHECKPOINT"',b'"SYSTEM_MESSAGE"',b'"USER_INPUT"')):
                    continue
                item = json.loads(raw)
                step = item['step_index']
                if type(step) is not int or step<=after:
                    break
                if boundary<0 and _boundary(item):
                    boundary = step
                if sync and user is None and _user(item):
                    user = item
        return index,user,boundary


def _verify_input(step,prompt):
    content = step['content'].replace('\r\n','\n')
    prefix = '<USER_REQUEST>\n'+prompt.replace('\r\n','\n')+'\n</USER_REQUEST>'
    if not content.startswith(prefix):
        raise Refused('用户输入与会话记录不一致')
    return datetime.fromisoformat(step['created_at']).timestamp(),content[len(prefix):]


def _guide(s,owner,mode,version,index,boundary,*,retry=False):
    """Called in the same transaction as mode checks. Never change permissions."""
    last = s.one('SELECT version,step FROM guidance WHERE owner=?',owner)
    if (last and last['version']==version and last['step']>=boundary
            and not (retry and index<=last['step'])):
        return {}
    s.db.execute('INSERT OR REPLACE INTO guidance(owner,version,step) VALUES(?,?,?)',
                 (owner,version,index))
    return message(guidance(s,owner,mode))


def slash_skill(command,metadata):
    """Check host-generated metadata, never a skill mention in the prompt."""
    if not metadata.startswith('\n<ADDITIONAL_METADATA>\n'):
        return False
    block,closed,_ = metadata.partition('</ADDITIONAL_METADATA>')
    header = f'\n{command} is a [Slash Command]:\n<SKILL>'
    if not closed or block.count(header)!=1:
        return False
    body,end,_ = block.partition(header)[2].partition('</SKILL>')
    if not end:
        return False
    name = command[1:]
    first,_,rest = body.partition('\n')
    # Desktop supplies a reference instead of inlining the skill. Match its
    # name and installed path without depending on the surrounding prose.
    if f'"{name}"' in first:
        return Path(rest.strip()) == SKILLS/name/'SKILL.md'
    return first.startswith(f'The user has explicitly invoked the ({name}) skill.')


def native_goal(metadata):
    """Require the built-in AGY command in host metadata, never in task text."""
    if not metadata.startswith('\n<ADDITIONAL_METADATA>\n'):
        return False
    block,closed,_ = metadata.partition('</ADDITIONAL_METADATA>')
    header = '\n/goal is a [Slash Command]:\n'
    if not closed or block.count(header)!=1:
        return False
    body = block.partition(header)[2].partition('\n')[0].strip()
    return bool(body and not body.startswith('<SKILL>') and '/goal' in body)


def invoke(s,payload):
    owner = payload.get('conversationId')
    event = payload.get('hookEventName')
    if (not owner or owner!=payload.get('rootConversationId')
            or event not in ('SessionStart','PreInvocation')):
        return {}
    prompt = payload.get('lastUserInput') or ''
    first = event=='PreInvocation' and payload.get('invocationNum')==0
    request = command_request(prompt)
    match = request if first else None
    prior = s.mode(owner)
    active = prior['mode']!='off'
    if not active and not match:
        return {}
    try:
        if event=='SessionStart':
            # Defer until the next task so a query or /cop-off wins on reopen.
            if active:
                _transcript_path(payload,owner,s.root)
                with s.tx() as db:
                    db.execute('DELETE FROM guidance WHERE owner=? AND version=?',(owner,prior['version']))
            return {}
        look_for_task = active and prior['blocked'] and not request
        index,user,boundary = _recent(payload,owner,s.root,prior['step'] if active else None,
                                      sync=look_for_task)
        tail_user = user and user['step_index']==index
        if not first or not tail_user:
            # Auto-compaction can happen between two calls in the same task.
            # A repeated lastUserInput is never a new command or a new grant.
            if match and prior['prompt_hash']!=digest(prompt):
                raise Refused('未核实当前命令')
            if not active or tail_user or index<prior['step'] or prompt.strip()=='/compact':
                return {}
            if prior['blocked']:
                # A checkpoint may already follow the first task after a standalone
                # switch. Restore its guide, leaving authorization to PreToolUse.
                if not look_for_task or not user or user['step_index']<=prior['step']:
                    return {}
                _verify_input(user,prompt)
            if not request or prior['prompt_hash']==digest(prompt):
                with s.tx():
                    if s.mode(owner)==prior:
                        return _guide(s,owner,prior['mode'],prior['version'],index,boundary)
            return {}
        if index+1!=payload.get('initialNumSteps'):
            raise Refused('会话步数不一致')
        created_ts,metadata = _verify_input(user,prompt)
        if match:
            command,rest,combined,conflict,initial = match
            marked = slash_skill(command,metadata)
            # CLI print mode does not expand skills after ordinary task text.
            # Accept literal standalone tokens only in the current explicit step.
            inline = (not initial and command=='/cop-team' and
                      metadata.startswith('\n<ADDITIONAL_METADATA>\n') and '</ADDITIONAL_METADATA>' in metadata
                      and '/cop-team is a [Slash Command]' not in metadata and '<SKILL>' not in metadata)
            if not combined and inline and re.search(r'(?:讨论|提及|引用|示例|举例|解释)\s*/cop-team',prompt):
                inline = False
            if not initial and not combined and not marked and not inline:
                match = None
                if not active:
                    return {}
    except (OSError,ValueError,IndexError,KeyError,TypeError):
        return message('未核实本次 COP 命令，禁止派单。请单独重新选择。') if match else {}
    now = time.time()
    with s.tx() as db:
        old = s.mode(owner)
        rollback = index<=old['step']
        if rollback:
            fresh_retry = -10 <= now-created_ts <= 300
            if not (created_ts>old['created_at'] and fresh_retry):
                return {}
        mode,version,switch_step = old['mode'],old['version'],old['switch_step']
        if rollback and not match and mode!='off' and index<=switch_step:
            mode = 'off'
            version += 1
            switch_step = index
        blocked = prompt.strip()=='/compact'
        result = {}
        if match:
            blocked = True
            fresh = -10 <= now-created_ts <= 300
            if conflict:
                result = message('本次未切换，禁止执行任务。请用户一次只选一个 COP 命令。')
            elif combined and not rest:
                result = message('未切换或派单。请用 /goal /cop-team 加一个明确目标。')
            elif combined and not native_goal(metadata):
                result = message('未核实 AGY 原生 /goal，未切换，禁止派单。请从斜杠菜单选择两个命令。')
            elif command=='/cop':
                result = message(f'只回复一行，不执行任务。当前协作模式为 {LABEL[mode]}。{OPTIONS}')
            elif not fresh:
                result = message('COP 命令已过期，未切换，禁止外派。请重新提交。')
            elif not marked and not inline:
                result = message('COP 未能核实斜杠技能标记或路径，未切换，禁止外派。请核对技能安装。')
            else:
                mode = command.removeprefix('/cop-')
                version += 1
                switch_step = index
                blocked = not rest
                if rest:
                    follow = '先核对在途任务和待复核事件，再按新模式处理同行任务。'
                else:
                    follow = '只回复这一行状态，不执行任务。'
                result = message(f'COP 已切换为 {LABEL[mode]}。{follow}')
        if mode!='off' and not blocked:
            result = _guide(s,owner,mode,version,index,boundary,retry=rollback)
        elif boundary>old['step']:
            # A status query may be the first input after compaction.
            db.execute('DELETE FROM guidance WHERE owner=? AND step<?',(owner,boundary))
        db.execute(
            'INSERT OR REPLACE INTO modes(owner,mode,version,step,prompt_hash,blocked,created_at,switch_step) '
            'VALUES(?,?,?,?,?,?,?,?)',
            (owner,mode,version,index,digest(prompt),blocked,max(old['created_at'],created_ts),switch_step))
        return result


def _sync_user_step(s,payload,owner,prompt,state):
    """Sync a follow-up non-slash user step when PreInvocation ran before USER_INPUT flush."""
    try:
        _,user,boundary = _recent(payload,owner,s.root,state['step'],sync=True)
        if not user or user['step_index']<=state['step'] or prompt.strip()=='/compact':
            return
        created_ts,_ = _verify_input(user,prompt)
    except (OSError,ValueError,IndexError,KeyError,TypeError):
        return
    with s.tx() as db:
        if s.mode(owner)!=state:
            return
        # PreToolUse cannot inject steps. Leave a pending guide for PreInvocation.
        if boundary>state['step']:
            db.execute('DELETE FROM guidance WHERE owner=? AND step<?',(owner,boundary))
        db.execute('UPDATE modes SET step=?,prompt_hash=?,blocked=0,created_at=? WHERE owner=?',
                   (user['step_index'],digest(prompt),max(state['created_at'],created_ts),owner))


def issue(s,payload,name,args,*,local=False):
    owner = payload['conversationId']
    if name in GUARDED and payload.get('rootConversationId')==owner:
        prompt = payload.get('lastUserInput') or ''
        state = s.mode(owner)
        if prompt and state['mode']!='off' and state['prompt_hash']!=digest(prompt) and not command_request(prompt):
            _sync_user_step(s,payload,owner,prompt,state)
    ticket = uid()
    with s.tx() as db:
        db.execute('DELETE FROM tickets WHERE expires<?',(time.time(),))
        db.execute('INSERT INTO tickets VALUES(?,?,?,?)',(ticket,owner,name,time.time()+300))
        if name in GUARDED:
            if (payload.get('rootConversationId')!=owner or not payload.get('lastUserInput')
                    or s.mode(owner)['prompt_hash']!=digest(payload['lastUserInput'])):
                raise Refused('无法核实本轮主会话输入')
            if name in CODEX | CODEX_AUX:
                if args.get('parent_conversation_id',owner)!=owner:
                    raise Refused('不能派到其他主会话')
                operation = 'codex'
            elif name=='cop_answer':
                operation = s.owned(owner,args['req'])['mode']
            else:
                operation = args.get('mode','investigate')
            version,step = s.authorize(owner,operation)
            db.execute('INSERT INTO grants VALUES(?,?,?,?)',(ticket,version,step,digest(args)))
        if local:
            db.execute('INSERT INTO local_calls VALUES(?,?)',(ticket,encode(args)))
    return ticket


def consume(s,name,args,meta):
    source = meta.get('antigravity.google/conversation_id')
    root = meta.get('antigravity.google/root_conversation_id')
    ticket = args.pop('ticket',None)
    grant = None
    if ticket:
        with s.tx() as db:
            row = s.one('SELECT t.owner,g.* FROM tickets t LEFT JOIN grants g ON g.ticket=t.ticket '
                        'WHERE t.ticket=? AND t.tool=? AND t.expires>?',ticket,name,time.time())
            db.execute('DELETE FROM tickets WHERE ticket=?',(ticket,))
        if not row or (source and source!=row['owner']):
            raise Refused('会话凭证不匹配')
        source = row['owner']
        if row['fingerprint']==digest(args):
            grant = row['version'],row['step']
    if not isinstance(source,str) or not source.strip() or (root and source!=root):
        raise Refused('缺少可信的原始主会话，禁止指定或推测会话')
    if name in GUARDED and not grant:
        raise Refused('缺少有效的本轮派发凭证')
    return source,grant
