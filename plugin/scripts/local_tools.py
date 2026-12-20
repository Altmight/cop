"""AGY run_command adapter. Parameter text is data, never evaluated by the shell."""
import json
from pathlib import Path
import re
import sys
import time

import modes
from store import Refused

PREFIX = '#cop '
CODEX_TOOLS = modes.CODEX | modes.CODEX_AUX | modes.CODEX_INBOX


def prepare(s,payload,key,command,schemas,authorize):
    owner = payload.get('conversationId')
    if not owner or payload.get('rootConversationId')!=owner:
        raise Refused('仅限当前主会话')
    match = re.fullmatch(r'#cop ([a-z_]+) (\{[^\r\n]*\})',command)
    if not match:
        raise Refused('使用单行 #cop 工具名 {JSON对象}')
    name,raw = match.groups()
    args = json.loads(raw)
    if not isinstance(args,dict) or 'ticket' in args:
        raise Refused('参数异常')
    if name=='help':
        target = args.get('tool')
        if set(args)!={'tool'} or target not in schemas.keys() | CODEX_TOOLS:
            raise Refused('请指定一个有效工具')
        if target in modes.CODEX | modes.CODEX_AUX:
            s.authorize(owner,'codex')
        elif target in ('cop_send','cop_answer'):
            s.authorize(owner,'investigate')
        ticket = modes.issue(s,payload,name,args,local=True)
    elif name in modes.CODEX_AUX | modes.CODEX_INBOX:
        if name=='codex_handoff_queue':
            if args.get('action') not in ('status','next','ack','requeue','show'):
                raise Refused('保留交付队列，只允许核对和收件')
            if args['action']=='show' and (not isinstance(args.get('event_id'),str)
                    or not args['event_id'] or args.get('view','brief') not in ('brief','full')):
                raise Refused('按 event_id 查询单条事件，view 可用 brief 或 full')
            if args.get('parent_conversation_id',owner)!=owner:
                raise Refused('不能访问其他对话的队列')
            args['parent_conversation_id'] = owner
        ticket = modes.issue(s,payload,name,args,local=True)
    elif name in schemas or name in modes.CODEX:
        # Reuse the same checks and handoff defaults as direct MCP calls.
        if name=='codex_start_task':
            args.setdefault('handoff_callback',True)
        result = authorize(s,{**payload,'toolCall':{'name':name,'args':args}},local=True)
        if result.get('decision')!='allow':
            return result
        ticket = result['overwrite']['ticket']
    else:
        raise Refused('未开放此工具')
    script = Path(__file__).with_name('cop.py').as_posix()
    update = {key:f'python -I -B "{script}" use {ticket} {name}'}
    if key=='CommandLine' and name=='codex_start_task':
        update.update(WaitMsBeforeAsync=500,IsDaemon=False)
    return {'decision':'allow','reason':'COP '+name,'overwrite':update}


def request(s,ticket,name):
    row = s.one('SELECT owner,tool,args FROM tickets JOIN local_calls USING(ticket) '
                'WHERE ticket=? AND expires>?',ticket,time.time())
    if not row or row['tool']!=name:
        raise Refused('本轮调用已失效，先核对原任务')
    return row['owner'],{'name':name,'arguments':{**json.loads(row['args']),'ticket':ticket}}


def execute(engine,ticket,name,tools,call):
    s = engine.s
    owner,params = request(s,ticket,name)
    if name=='help':
        args = params['arguments']
        modes.consume(s,name,args,{})
        target = args['tool']
        if target in CODEX_TOOLS:
            if target not in modes.CODEX_INBOX:
                s.authorize(owner,'codex')
            tools = codex_server().TOOLS
        elif target in ('cop_send','cop_answer'):
            s.authorize(owner,'investigate')
        tool = next(t for t in tools if t['name']==target)
        schema = tool['inputSchema']
        result = {**schema,'properties':{k:v for k,v in schema['properties'].items() if k!='ticket'}}
        if target=='cop_send':
            if s.mode(owner)['mode']=='team':
                for key in ('duo','authority'):
                    result['properties'].pop(key,None)
                result['properties']['mode']={'enum':['investigate']}
            result['usage'] = ('cwd 用绝对路径，task 为稳定短名。goal 仅写本次子任务，/goal 由 AGY 跟踪。'
                               '先核对范围，收到 watch 后按原命令后台执行一次，不轮询。'
                               f'开发、收件或异常见 {(modes.GUIDES/"direct.md").as_posix()}。')
        elif target=='codex_handoff_queue':
            result['properties']['action']={'enum':['status','next','show','ack','requeue']}
            result['usage']='已领取的事件用 show 加 event_id 查看。默认简报，仅在证据不足时指定 view=full。'
        elif target=='codex_start_task':
            result['usage'] = ('按 v1 任务单授权，先核对基线、独占范围和验收条件。复核另开只读线程，禁止下派。'
                               '程序绑定原会话、注入精简回传格式，默认回调并后台等待。收到事件卡后直接核验，勿再 next 或 wait。'
                               f'阶段模板见 {(modes.GUIDES/"codex.md").as_posix()}。')
        return result
    if name in CODEX_TOOLS:
        if name not in modes.CODEX_INBOX:
            grant = s.one('SELECT version,step FROM grants WHERE ticket=?',ticket)
            try:
                if not grant:
                    raise Refused('缺少当前模式授权')
                s.authorize(owner,'codex',tuple(grant))
            except Refused as exc:
                s.db.execute('DELETE FROM tickets WHERE ticket=?',(ticket,))
                return {'error':str(exc)}
        from codex_session import invoke
        return invoke(owner,ticket,name,store=s)
    return call(engine,params)


def codex_server():
    runtime = json.loads(Path(__file__).with_name('runtime.json').read_text(encoding='utf8'))
    sys.path.insert(0,str(Path(runtime['codex']).parent))
    import run_server
    return run_server
