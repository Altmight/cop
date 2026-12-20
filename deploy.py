"""Local installer. Host and AGY activation are deliberately separate."""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from baton.patch import build

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'plugin/scripts'))
from store import DATA, Store, exclusive, encode, Refused
from engine import preflight, Engine

HOME = Path.home()
HOST = HOME/'.dsh/profiles/desktop/node_modules/dsh-baton-host/lib/index.js'
CONFIG = HOME/'.gemini/config'
DEST = CONFIG/'plugins/dsh-cop'
MCP = CONFIG/'mcp_config.json'
NODE = shutil.which('node')
AGY = shutil.which('agy')
STATE = DATA/'installation.json'
PAUSED = DATA/'paused'
DSH = HOME/'.dsh/skills/codex-handoff-reply/SKILL.md'
CODEX = HOME/'.codex/plugins/cache/local-plugins/dsh-orchestrator/1.0.1/skills/dsh-orchestrator/SKILL.md'


def read(file):
    return file.read_text(encoding='utf-8-sig')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, content):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(f.name,path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def probe(op,**params):
    out = subprocess.run([NODE,str(ROOT/'plugin/scripts/bridge.mjs')],input=encode({'op':op,'params':params}),
                         encoding='utf8',capture_output=True,check=True,timeout=12)
    reply = json.loads(out.stdout)
    if reply.get('fault'):
        raise Refused('Baton '+reply['fault']+'，请启动或重新加载 Harness 后核对')
    return reply


def stage_payload(folder):
    for f in (ROOT/'plugin').rglob('*'):
        if f.is_file() and f.suffix in ('.json','.md','.py','.mjs','.svg'):
            target = folder/f.relative_to(ROOT/'plugin')
            target.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(f,target)
    atomic(folder/'scripts/runtime.json',encode({'node':NODE}).encode())
    subprocess.run([AGY,'plugin','validate',str(folder),'--strict'],check=True)


def codex_and_dsh():
    for path,policy,anchor in [(DSH,'dsh','## Antigravity 直派'),(CODEX,'codex','## 2. 分工')]:
        text = read(path)
        note = read(ROOT/f'skills/{policy}-policy.md').strip()
        if text.count(anchor)!=1:
            raise Refused('技能版本不兼容 '+str(path))
        if path == DSH:
            text = text.replace('遇到范围或决策问题先停下并报告，不自行追加返工轮次。',
                                '超过授权或自行查证后仍无法决定时暂停并向直接派单者报告，不自行追加返工轮次。')
        else:
            # This skill is shared with standalone Codex. Keep its legacy return
            # contract intact unless the active dispatch negotiated COP output.
            ref = path.parent/'references/cop-return.md'
            if ref.exists() and str(ref) not in get_state()['files']:
                raise Refused('已有未托管的精简回传规则 '+str(ref))
            yield ref,(ROOT/'skills/cop-return.md').read_bytes()
            if 'return_format: cop-mini' not in text:
                if 'review 直接读' not in text or '委派模式先读' not in text:
                    raise Refused('请核对 Codex 交付规则版本')
                text = text.replace('review 直接读','review 按第 4 节选择回传文件，读取其中复核要求。旧协议读')
                text = text.replace('委派模式先读',
                    '当前任务单含 `return_format: cop-mini` 时只读 `references/cop-return.md`，'
                    '按精简协议交付。其他委派模式先读')
        yield path, (text if note in text else text.replace(anchor,note+'\n\n'+anchor)).encode()


def agy_routes():
    """Keep the Codex queue and Stop handler. COP owns the combined PreToolUse overwrite."""
    plugins = CONFIG/'plugins'
    codex = plugins/'codex-orchestrator'
    state = get_state()

    def original(path):
        record = state['files'].get(str(path))
        return read(Path(record['backup']) if record else path)

    config = codex/'mcp_config.json'
    data = json.loads(original(config))
    server = data['mcpServers']['codex']
    if server.get('enabled') is True:
        del server['enabled']  # Redundant in AGY and rejected by strict validation.
    args = server['args']
    if (len(args)!=1 or Path(args[0]).name!='run_server.py' or
            sha(Path(args[0]).read_bytes())!='8d18f36550c10a6d665ffc025f9d047abc18efb5a6c9a2021b4aa60e731bc43b'):
        raise Refused('请先核对 AGY 的 Codex MCP 入口版本')
    if set(data['mcpServers'])!={'codex'}:
        raise Refused('Codex 插件包含其他 MCP 服务，保留现有配置')
    yield config, None
    yield DEST/'scripts/runtime.json', encode({'node':NODE,'codex':args[0]}).encode()

    hooks = codex/'hooks.json'
    handlers = json.loads(original(hooks))
    pre = handlers['codex-handoff-bridge'].pop('PreToolUse')
    if (len(pre)!=1 or len(pre[0]['hooks'])!=1 or
            pre[0]['hooks'][0]['command']!='python scripts/codex_handoff_hook.py pre-tool' or
            not (codex/'scripts/codex_handoff_hook.py').is_file()):
        raise Refused('Codex 派发钩子版本不兼容')
    yield hooks, (json.dumps(handlers,ensure_ascii=False,indent=2)+'\n').encode()

    # Files that AGY normally discovers at startup are backed up and moved
    # out of discovery. Their stage references stay next to the original skill.
    routing = plugins/'dsh-routing/rules/AGENTS.md'
    rules = codex/'rules/AGENTS.md'
    skill = codex/'skills/codex-orchestration/SKILL.md'
    for path,heading in [(routing,'# Antigravity 子代理授权'),(rules,'# Antigravity orchestration'),
                         (skill,'# Antigravity 主控')]:
        if original(path).count(heading)!=1:
            raise Refused('AGY 路由版本不兼容 '+str(path))
        yield path,None
    guide = original(skill).split('# Antigravity 主控',1)[1]
    guide = guide.replace('`dsh-direct`','`direct.md`')
    guide = guide.replace('明确“你和 DSH 一起做”、Antigravity + DSH 或 `/dsh-direct` 且未要求 Codex 时，按双人直派完成。','')
    base = skill.parent.as_posix()
    note = (f'只限三方。直派仅限调查。下文 references/ 与 templates/ 均相对于 {base}/。'
            '通过 #cop codex_start_task 派发时直接传 WaitMsBeforeAsync=500、IsDaemon=false，'
            '由后台命令等待并写入交付队列。程序注入精简回传协议，省略模板中的旧回传格式。'
            '已收到事件卡时直接核验，不重复 next 或 wait。异常仅补查缺失证据。')
    yield DEST/'playbooks/codex.md', (note+'\n'+guide).encode()


def payload():
    if not NODE or not AGY or not (CONFIG/'plugins/dsh-routing/hooks.json').is_file():
        raise Refused('缺少 Node、AGY 或原生代理授权钩子')
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)/'dsh-cop'
        stage_payload(base)
        files = {DEST/f.relative_to(base): f.read_bytes() for f in base.rglob('*') if f.is_file()}
    files[DEST/'rules/AGENTS.md'] = None
    files[DEST/'mcp_config.json'] = None
    files[CONFIG/'skills/dsh-direct/SKILL.md'] = None
    files[DEST/'playbooks/direct.md'] = read(ROOT/'skills/dsh-direct/SKILL.md').split('---',2)[2].lstrip().encode()
    files[DEST/'playbooks/references/operations.md'] = (ROOT/'skills/operations.md').read_bytes()
    for name in ('cop','cop-dsh','cop-team','cop-off'):
        skill = Path('skills')/name/'SKILL.md'
        if (CONFIG/skill).exists() and str(CONFIG/skill) not in get_state()['files']:
            raise Refused('已有同名未托管技能 '+name)
        files[CONFIG/skill] = (ROOT/skill).read_bytes()
    files.update(agy_routes())
    files.update(codex_and_dsh())
    return files


def expected_host():
    src = HOST.read_bytes()
    if STATE.exists():
        rec = json.loads(read(STATE))['files'].get(str(HOST))
        if rec:
            src = Path(rec['backup']).read_bytes()
    code = build(src)
    subprocess.run([NODE,'--input-type=module','--check'],input=code,check=True)
    return code


def active_legacy():
    for file in (HOME/'.dsh-baton/host-runs').glob('hrun-*.json'):
        if json.loads(read(file)).get('state') in ('running','waiting','queued'):
            return True
    return False


def get_state():
    if STATE.exists():
        return json.loads(read(STATE))
    return {'dir':str(DATA/'backups'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')),'files':{}}


def check_files(state):
    for file,rec in state['files'].items():
        path = Path(file)
        if (sha(path.read_bytes()) if path.exists() else None) not in (rec['after'],rec['before']):
            raise Refused('外部改动已保留，停止覆盖 '+file)
        if rec['backup'] and sha(Path(rec['backup']).read_bytes())!=rec['before']:
            raise Refused('备份校验失败 '+file)


def set_raw(state,restore=False):
    # Back up and compare only the Baton entry. Never capture unrelated server secrets.
    orig = MCP.read_bytes()
    cfg = json.loads(orig.decode('utf-8-sig'))
    servers = cfg['mcpServers']
    raw = servers['dsh-baton']
    if 'raw' not in state:
        if restore:
            return
        if raw.get('disabled') or raw.get('enabled') is False:
            raise Refused('原始入口已手动停用，未改变设置')
        state['raw'] = raw.copy()
        atomic(STATE,encode(state).encode())
    disabled = {**state['raw'],'disabled':True}
    if raw not in (disabled,state['raw']):
        raise Refused('Baton 配置已变化，停止覆盖')
    servers['dsh-baton'] = state['raw'] if restore else disabled
    if MCP.read_bytes()!=orig:
        raise Refused('配置正在变更')
    atomic(MCP,(json.dumps(cfg,indent=2,ensure_ascii=False)+'\n').encode())


def install(files,activate=False):
    state = get_state()
    check_files(state)
    if not state['files'] and DEST.exists() and any(DEST.iterdir()):
        raise Refused('已有未托管的 COP 插件')
    for path,content in files.items():
        if str(path) not in state['files']:
            before = path.read_bytes() if path.exists() else None
            backup = Path(state['dir'])/str(len(state['files']))
            if before is not None:
                atomic(backup,before)
            state['files'][str(path)] = dict(backup=str(backup) if before is not None else None,
                before=sha(before) if before is not None else None,after=None)
    # Preserve the original backup across upgrades. Preflight refuses external edits.
    for path,content in files.items():
        state['files'][str(path)]['after'] = sha(content) if content is not None else None
    atomic(STATE,encode(state).encode())
    for path,content in files.items():
        if content is None:
            path.unlink(missing_ok=True)
        elif not path.exists() or path.read_bytes()!=content:
            atomic(path,content)
    if activate:
        set_raw(state)
        PAUSED.unlink(missing_ok=True)
    print('备份目录',state['dir'])


def rollback():
    if not STATE.is_file():
        raise Refused('未找到受托管的安装')
    ledger = Store(DATA)
    with closing(ledger.db), ledger.tx() as db:
        PAUSED.touch()
        if db.execute("SELECT 1 FROM tasks WHERE held OR state IN "
                      "('sending','unknown','running','waiting','cancelling')").fetchone():
            raise Refused('已暂停新派发。保留现有监听，待任务与冻结范围处理完再回退')
    state = get_state()
    check_files(state)
    if 'raw' in state:
        set_raw(state,True)
    for file,rec in reversed(list(state['files'].items())):
        if rec['backup']:
            atomic(Path(file),Path(rec['backup']).read_bytes())
        else:
            Path(file).unlink(missing_ok=True)
    for path in (DEST/'playbooks/references',DEST/'playbooks',DEST/'rules',DEST/'scripts',DEST/'assets',DEST,
                 *(CONFIG/'skills'/n for n in ('cop','cop-dsh','cop-team','cop-off')
                   if str(CONFIG/'skills'/n/'SKILL.md') in state['files'])):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    atomic(Path(state['dir'])/'manifest.json',STATE.read_bytes())
    STATE.unlink()
    print('已恢复原文件和入口，保留本地收件箱与备份。重新加载宿主后生效。')


def release(req):
    """Admin-only recovery after local inspection. No MCP bypass of pending cancellation."""
    if not req or not STATE.exists():
        raise Refused('需要有效安装和已核查的请求标识')
    store = Store(DATA)
    engine = Engine(store,rpc=probe)
    row = engine.get(req)
    if not row or not row['held'] or row['state'] not in ('failed','blocked','cancelled','done'):
        raise Refused('仅可解除已确认终态的冻结')
    if engine.remote('busy',row).get('busy') is not False:
        raise Refused('仍有未结束活动')
    with store.tx() as db:
        db.execute('UPDATE tasks SET held=0 WHERE id=? AND state=?',(req,row['state']))
        store.emit(req,'released','manual','本地复查后已解除冻结，原验收结论不变。')
    print('已解除冻结，没有重新派单。')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['check','host','install','probe','rollback','resume','release'])
    parser.add_argument('--inspected-request')
    action_args = parser.parse_args()
    action = action_args.action
    if action=='check':
        payload()
        expected_host()
        print('本机预检通过，未安装')
        return
    if action=='probe':
        print(encode(preflight(probe)))
        return
    DATA.mkdir(exist_ok=True,parents=True)
    with exclusive(DATA/'deployment.lock') as free:
        if not free:
            raise Refused('另一个安装进程正在执行')
        if action=='rollback':
            rollback()
        elif action=='resume':
            PAUSED.unlink(missing_ok=True)
        elif action=='release':
            release(action_args.inspected_request)
        elif action=='host':
            if active_legacy():
                raise Refused('仍有运行中的旧任务')
            install({HOST:expected_host()})
        elif action=='install':
            preflight(probe)
            if HOST.read_bytes()!=expected_host() or active_legacy() or Store().active():
                raise Refused('先加载匹配的宿主扩展并等待旧任务结束')
            install(payload(),True)


if __name__=='__main__':
    try:
        main()
    except Refused as e:
        raise SystemExit(str(e))
