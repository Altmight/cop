"""Local MCP + Antigravity hooks + non-daemon wake command. Stdlib only."""
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Engine, preflight, bridge
from store import Store, Refused, digest, encode, exclusive
import policy
import modes
import local_tools

STR = {'type':'string'}
INT = {'type':'integer'}
BOOL = {'type':'boolean'}


def enum(*items):
    return {'type':'string','enum':list(items)}


def tool(name, description, props, required=()):
    return {'name':'cop_'+name,'description':description,
            'inputSchema':{'type':'object','properties':{**props,'ticket':{
                'type':'string','description':'仅供宿主注入，调用者省略'}},
                'required':list(required),'additionalProperties':False}}


TOOLS = [
    tool('mode','只读查看本对话协作模式和命令，不派发也不恢复监听。',{}),
    tool('send','原会话派发单项任务。相同项目、任务、版本、尝试幂等。默认调查，仅显式双人模式开发。请执行返回的 watch 命令。',
         dict(cwd=STR,task=STR,goal=STR,mode=enum('investigate','develop'),
              authority=STR,rev=INT,attempt=INT,strict_readonly=BOOL,duo=BOOL),('cwd','task','goal')),
    tool('next','领取一条直派简报。recover 仅在中断时找回已领取但未处理的事件。',dict(recover=BOOL)),
    tool('ack','received 确认收到。业务处置后再确认 accepted、rework 或 noted。',
         dict(eid=STR,action=enum('received','accepted','rework','noted')),('eid','action')),
    tool('status','只查原会话的指定任务或恢复当前会话后台监听。',dict(req=STR)),
    tool('question','仅在简报不全时按问题版本读取尚未回答的题目。',dict(req=STR,version=STR),('req','version')),
    tool('answer','仅回答业务问题。优先依据现有要求由 AGY 判断。不得批准权限。reuse 仅复用相同授权和题目选项。',
         dict(req=STR,version=STR,source=enum('agy','user'),reuse=BOOL,answers={'type':'array','items':{
             'type':'object','properties':dict(id=STR,choose={'type':'array','items':INT},text=STR),
             'required':['id'],'additionalProperties':False}}),('req','version','source','answers')),
    tool('cancel','只在用户明确要求停止本次直派时调用，停止该 Harness 会话。',dict(req=STR),('req',)),
]
NAMES = {tool['name']:tool['inputSchema'] for tool in TOOLS}
SIGNAL = '直派 DSH 有待处理事件，用 run_command 单行 #cop cop_next {} 领取。关闭时只收件，不推进。'


def validate(schema, val):
    typ = {'integer':int,'boolean':bool,'string':str,'object':dict,'array':list}
    if type(val)!=typ[schema['type']] or ('enum' in schema and val not in schema['enum']):
        raise Refused('参数类型或取值不符')
    if isinstance(val,dict):
        if set(val)-schema['properties'].keys() or set(schema['required'])-val.keys():
            raise Refused('参数缺失或含未定义字段')
        for k, v in val.items():
            validate(schema['properties'][k],v)
    elif isinstance(val,list):
        for item in val:
            validate(schema['items'],item)


def deny(reason):
    return {'decision':'deny','reason':reason}


# Catch ordinary CLI fallbacks. This is not an OS sandbox.
FALLBACK = re.compile(
    r"""(?:^|[;&|(\n]|(?:start-process|cmd /c|pwsh -command|npx)\s+)\s*"""
    r"""(?:-FilePath\s+)?(?:['"](?:[^'"\n;&|]*[\\/])?|[^\s'";&|()]*[\\/])?(?:codex|agy|dsh|dsh-baton)"""
    r"""(?:\.(?:cmd|exe|ps1|bat))?['"]?(?=\s|$|[;&|])"""
    r"""|(?:python(?:3)?|py|node|npx)(?:\.exe)?['"]?\s+[^\n;&|]*"""
    r"""(?:bridge\.mjs|run_server\.py|codex_gate\.py|cop\.py['"]?\s+(?:invoke|pre)|"""
    r"""dsh_send|codex_(?:start_task|ask|run_task))\b""",re.I)


def pre(s,payload,*,local=False):
    call = payload.get('toolCall',{})
    args = call.get('args',{})
    direct = call.get('name','')
    wrapped = direct=='call_mcp_tool'
    name = args.get('ToolName','') if wrapped else direct
    server = args.get('ServerName','') if wrapped else ''
    if 'dsh_baton' in name.replace('-','_') or server.replace('-','_')=='dsh_baton':
        return deny('直派仅使用 COP，禁止原始 Baton 入口')
    if direct=='run_command':
        key = 'CommandLine' if 'CommandLine' in args else 'command'
        command = args.get(key,'').strip()
        if command.startswith(local_tools.PREFIX):
            try:
                return local_tools.prepare(s,payload,key,command,NAMES,pre)
            except (ValueError,TypeError,KeyError) as e:
                return deny(str(e) if isinstance(e,Refused) else 'COP 参数格式错误')
        if FALLBACK.search(command):
            return deny('不得通过命令行绕过 COP 派发检查')
        return {}
    owner = payload.get('conversationId')
    if direct in ('invoke_subagent','send_message','manage_subagents'):
        if direct=='manage_subagents' and str(args.get('Action',args.get('action',''))).lower() in (
                'list','get','status','inspect','wait','stop','cancel','terminate','close','delete'):
            return {}
        root = payload.get('rootConversationId')
        if direct=='send_message' and root and root!=owner and args.get('Recipient',args.get('recipient'))==root:
            return {}
        state = s.mode(owner)
        if (not owner or root!=owner or state['mode']!='team' or state['blocked']
                or state['prompt_hash']!=digest(payload.get('lastUserInput'))):
            return deny('当前模式不启用原生子代理')
        return {}  # dsh-routing still requires explicit user consent for each call.
    name = next((n for n in (*NAMES,*modes.CODEX) if name==n or name.endswith('_'+n)),None)
    if not name:
        return {}
    if not owner or payload.get('rootConversationId') not in (None,'',owner):
        return deny('需要原始主会话')
    if server and server not in (('codex',) if name in modes.CODEX else ('cop','dsh-cop')):
        return deny('派发工具与服务不匹配')
    values = args.get('Arguments',{}) if wrapped else args
    if not isinstance(values,dict) or 'ticket' in values:
        return deny('参数异常或包含外部凭证')
    update = {}
    if name=='codex_start_task':
        # A single overwrite preserves the existing callback, label and timeout.
        scripts = Path(__file__).resolve().parents[2]/'codex-orchestrator/scripts'
        if (scripts/'codex_handoff_hook.py').is_file():
            sys.path.insert(0,str(scripts))
            from codex_handoff_hook import _pre_tool
            original = _pre_tool(payload).get('overwrite',{})
            update = original.get('Arguments',original) if wrapped else original
        update.setdefault('parent_conversation_id',values.get('parent_conversation_id',owner))
    try:
        update['ticket'] = modes.issue(s,payload,name,{**values,**update},local=local)
    except Refused as e:
        return deny(str(e))
    if wrapped:
        update = {'Arguments':{**values,**update}}
    return {'decision':'allow','overwrite':update}


def watch_hint(s, owner):
    channel = s.channel(owner)
    if not channel or channel['watching']>time.time() or channel['signalled']>time.time():
        return {}
    if not s.pending(owner) and not s.active(owner):
        return {}
    return {'watch':f'python -I -B "{Path(__file__).resolve().as_posix()}" watch {channel["token"]}'}


def stop(s,payload):
    owner = payload.get('conversationId')
    if (not owner or payload.get('rootConversationId') not in (None,'',owner)
            or payload.get('terminationReason')!='NO_TOOL_CALL' or payload.get('fullyIdle') is not True
            or payload.get('continuationActive') is not False or int(payload.get('executionNum') or 0)>3):
        return {}
    with s.tx() as db:
        hint = watch_hint(s,owner)
        if not hint:
            return {}
        if s.pending(owner):
            db.execute('UPDATE channels SET signalled=? WHERE owner=?',(time.time()+120,owner))
            return {'decision':'continue','reason':SIGNAL}
        return {'decision':'continue','reason':'用 run_command 后台等待一次，WaitMsBeforeAsync=500，IsDaemon=false。'+hint['watch']}


def watch(s,token):
    row = s.one('SELECT owner FROM channels WHERE token=?',token)
    if not row:
        raise Refused('无效等待凭据')
    owner = row['owner']
    with exclusive(s.root/('watch-'+token+'.lock')) as free:
        if not free:
            return
        try:
            check = 0
            while True:
                with s.tx() as db:
                    now = time.time()
                    if s.pending(owner) and s.channel(owner)['signalled']<=now:
                        db.execute('UPDATE channels SET signalled=? WHERE owner=?',(now+120,owner))
                        print(SIGNAL,flush=True)
                        return
                    tasks = s.active(owner)
                    if not tasks or s.channel(owner)['signalled']>now:
                        return
                    db.execute('UPDATE channels SET watching=? WHERE owner=?',(now+8,owner))
                if now>check:
                    for task in tasks:
                        Engine(s).ensure(task)
                    check = now+15
                time.sleep(1)
        finally:
            s.db.execute('UPDATE channels SET watching=0 WHERE owner=?',(owner,))


def call(engine,params):
    s, name, args = engine.s,params['name'],dict(params.get('arguments',{}))
    if name not in NAMES:
        raise Refused('未开放此工具')
    validate(NAMES[name],args)
    owner,grant = modes.consume(s,name,args,params.get('_meta',{}))
    if name=='cop_mode':
        return modes.status(s,owner)
    if name=='cop_send':
        result = engine.send(owner,args,grant)
    elif name=='cop_next':
        result = s.take(owner,args.get('recover',False))
        if result:
            return result
        result = {'empty':True}
    elif name=='cop_ack':
        result = s.acknowledge(owner,**args)
    elif name=='cop_status':
        rows = s.active(owner)
        for row in rows:
            engine.ensure(row)
        result = engine.status(owner,args['req']) if args.get('req') else {
            'active':[engine.status(owner,t['id']) for t in rows if not t['old']],
            'pending':bool(s.pending(owner,True))}
    elif name=='cop_question':
        row = s.owned(owner,args['req'])
        q = json.loads(row['question'] or 'null')
        if row['old'] or row['state']!='waiting' or policy.restricted(q) or q['question_id']!=args['version']:
            raise Refused('问题已变更或需在 Harness 处理')
        return q
    elif name=='cop_answer':
        result = engine.answer(owner,grant=grant,**args)
    elif name=='cop_cancel':
        result = engine.cancel(owner,**args)
    return {**result,**watch_hint(s,owner)}


def mcp(engine,packet):
    if 'id' not in packet:
        return None
    out = {'jsonrpc':'2.0','id':packet['id']}
    method = packet.get('method')
    params = packet.get('params',{})
    if method=='initialize':
        proto = params.get('protocolVersion')
        result = {'protocolVersion':proto if proto in ('2024-11-05','2025-03-26','2025-06-18','2025-11-25') else '2025-06-18',
                  'capabilities':{'tools':{}},'serverInfo':{'name':'dsh-cop','version':'0.4.0'}}
    elif method=='ping':
        result = {}
    elif method=='tools/list':
        result = {'tools':TOOLS}
    elif method=='tools/call':
        try:
            result = {'content':[{'type':'text','text':encode(call(engine,params))}]}
        except Exception as e:
            result = {'isError':True,'content':[{'type':'text','text':str(e) if isinstance(e,Refused)
                      else '无法确认状态，仅核对原任务，勿重复派单'}]}
    else:
        return {**out,'error':{'code':-32601,'message':'Method not found'}}
    return {**out,'result':result}


def main():
    sys.stdout.reconfigure(encoding='utf8')
    cmd = sys.argv[1]
    if cmd in ('pre','stop','invoke'):
        try:
            handler = {'pre':pre,'stop':stop,'invoke':modes.invoke}[cmd]
            result = handler(Store(),json.load(sys.stdin.buffer))
        except Exception:
            result = deny('COP 无法校验主会话') if cmd=='pre' else {}
            if cmd=='invoke':
                result = modes.message('COP 状态不可用。请独立处理，不外派，不声称已切换。')
        print(encode(result))
        return
    s = Store()
    engine = Engine(s)
    if cmd=='worker' and re.fullmatch('[a-f0-9]{32}',sys.argv[2]):
        engine.work(sys.argv[2])
    elif cmd=='watch':
        watch(s,sys.argv[2])
    elif cmd=='use' and len(sys.argv)==4 and re.fullmatch('[a-f0-9]{32}',sys.argv[2]):
        try:
            print(encode(local_tools.execute(engine,sys.argv[2],sys.argv[3],TOOLS,call)))
        except Exception as e:
            print(encode({'error':str(e) if isinstance(e,Refused) else '请核对原任务，勿重复派发'}))
            raise SystemExit(1)
    elif cmd=='serve':
        for row in s.active():
            engine.ensure(row)
        for line in sys.stdin.buffer:
            try:
                result = mcp(engine,json.loads(line))
            except Exception:
                result = {'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Invalid JSON-RPC'}}
            if result is not None:
                print(encode(result),flush=True)
    elif cmd=='probe':
        print(encode(preflight(bridge)))
    else:
        raise SystemExit(2)


if __name__=='__main__':
    main()
