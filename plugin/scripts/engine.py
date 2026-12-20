"""One detached process per direct task. The ledger, not process memory, owns results."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from baseline import snapshot
import policy
from store import DATA, Refused, exclusive, encode, OPEN

HERE = Path(__file__).resolve().parent
HIDDEN = getattr(subprocess,'CREATE_NO_WINDOW',0)
LIVE = ('queued','running','waiting')
TERMINAL = ('completed','cancelled','failed','interrupted')


def bridge(op, **params):
    node = json.loads((HERE/'runtime.json').read_text(encoding='utf8'))['node']
    try:
        out = subprocess.run([node, str(HERE/'bridge.mjs')], input=encode(dict(op=op,params=params)),
                             cwd=HERE, encoding='utf8', capture_output=True, timeout=52, check=True,
                             creationflags=HIDDEN, env={**os.environ,'ELECTRON_RUN_AS_NODE':'1'})
        result = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Refused('Baton 连接不可用') from None
    if 'fault' in result:
        raise Refused('Baton ' + result['fault'])
    return result


def preflight(rpc):
    probe = rpc('probe')
    if (probe.get('protocol') != 1 or probe.get('ready') is not True or
            probe.get('approvals') != 'harness' or probe.get('legacy_approvals') not in ('allow','ask')):
        raise Refused('无法验证 Baton 扩展和审批策略，未派发')
    return probe


def launch(root, req):
    if root != DATA:
        raise Refused('无效后台路径')
    subprocess.Popen([sys.executable,'-I','-B',str(HERE/'cop.py'),'worker',req],
                     cwd=HERE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True,
                     creationflags=HIDDEN | getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0),
                     start_new_session=os.name != 'nt')


class Engine:
    def __init__(self, store, rpc=bridge, start=launch, baseline=snapshot):
        self.s, self.rpc, self.start, self.baseline = store, rpc, start, baseline

    def get(self, req):
        return self.s.one('SELECT * FROM tasks WHERE id=?',req)

    def remote(self, op, row, **kwargs):
        return self.rpc(op, request_id=row['id'], run_id=row['run_id'], **kwargs)

    def send(self, owner, args, grant=None):
        spec = policy.normalize(args)
        grant = self.s.authorize(owner,spec['mode'],grant)
        # A replay remains queryable even when the workspace is dirty or the host is down.
        prior = self.s.one('SELECT * FROM tasks WHERE owner=? AND cwd=? AND task=? AND rev=? AND attempt=?',
                           owner,spec['cwd'],spec['task'],spec['rev'],spec['attempt'])
        if prior is None:
            preflight(self.rpc)
            try:
                before = self.baseline(Path(spec['cwd']))
            except Exception:
                raise Refused('无法建立项目基线，未派发') from None
        row, fresh = self.s.reserve(owner,spec,before if prior is None else prior['baseline'],grant)
        req = row['id']
        if fresh:
            try:
                self.s.authorize(owner,spec['mode'],grant)
            except Refused:
                with self.s.tx() as db:
                    db.execute("UPDATE tasks SET state='blocked' WHERE id=?",(req,))
                    self.s.emit(req,'blocked','terminal','派发前模式已变更，未提交。')
                raise
            try:
                data = self.rpc('send', request_id=req, cwd=spec['cwd'], message=policy.prompt(spec))
                self.bind(req,data)
            except Exception:
                with self.s.tx() as db:
                    db.execute("UPDATE tasks SET state='unknown',held=1 WHERE id=? AND state='sending'",(req,))
                    self.s.emit(req,'uncertain','send','派单回包不明，冻结范围。仅按原请求核对，禁止重派。')
        self.ensure(self.get(req))
        return self.status(owner,req)

    def bind(self, req, data):
        run, session = data.get('run_id'), data.get('session_id')
        if not isinstance(run,str) or not run.startswith('hrun-') or not session:
            raise Refused('缺少可信运行绑定')
        with self.s.tx() as db:
            row = self.get(req)
            if row['run_id'] and (row['run_id'],row['session_id']) != (run,session):
                raise Refused('绑定冲突')
            if row['state'] in ('sending','unknown'):
                db.execute("""UPDATE tasks SET run_id=?,session_id=?,state='running',held=0,
                             touched=? WHERE id=?""",(run,session,time.time(),req))
                self.retire(req,'uncertain')

    def retire(self, req, *kinds):
        for kind in kinds:
            self.s.db.execute("UPDATE events SET outcome='resolved' WHERE req=? AND kind=? "
                              "AND outcome IS NULL",(req,kind))

    def ensure(self, row):
        if row['state'] not in ('sending','unknown','running','waiting','cancelling'):
            return
        with exclusive(self.s.root/(row['id']+'.lock')) as free:
            if not free:
                return
        try:
            self.start(self.s.root, row['id'])
        except (OSError,Refused):
            with self.s.tx():
                self.s.emit(row['id'],'blocked','worker','后台等待未启动，恢复原任务，禁止重派。')

    def status(self, owner, req):
        row = self.s.owned(owner,req)
        return {k:row[k] for k in ('id','task','rev','attempt','state','held','old')}

    def observe(self, req, data):
        row = self.get(req)
        if (not row['run_id'] or row['run_id'] != data.get('run_id') or
                row['session_id'] != data.get('session_id')):
            raise Refused('回传来源不匹配')
        state = data.get('state')
        if state not in LIVE+TERMINAL or data.get('harness_down'):
            raise Refused('等待核对')
        if state in TERMINAL:
            self.finish(row,data)
            return
        q = data.get('question')
        waiting = state == 'waiting' or bool(data.get('needs_input')) or bool(q)
        ui = waiting and (data.get('needs_input')=='harness-ui' or policy.restricted(q))
        kind = 'harness-ui' if ui else 'question'
        question = encode(q) if q else None
        cached = None
        with self.s.tx() as db:
            row = self.get(req)
            if row['state'] not in ('running','waiting','cancelling'):
                return
            self.retire(req,'offline')
            if row['cancel_pending']:
                db.execute('UPDATE tasks SET touched=?,lost=0 WHERE id=?',(time.time(),req))
                return
            if row['question'] != question or not waiting:
                self.retire(req,'question','harness-ui')
            if data.get('approvals_allowed'):
                db.execute('UPDATE tasks SET held=1 WHERE id=?',(req,))
                self.s.emit(req,'blocked','approval','检测到意外自动审批，冻结范围并核查。')
            db.execute('UPDATE tasks SET state=?,question=?,cursor=cursor+1,touched=?,lost=0 WHERE id=?',
                       ('waiting' if waiting else 'running',question,time.time(),req))
            if not waiting:
                return
            if ui and not q:
                # Keep one version throughout a single uninterrupted UI wait.
                last = self.s.one("SELECT version FROM events WHERE req=? AND kind='harness-ui' "
                                  "AND outcome IS NULL",req)
                version = last[0] if last else 'ui-'+str(row['cursor']+1)
            else:
                version = q['question_id']
            if not ui and not row['old'] and not row['held']:
                cached = self.s.one('SELECT c.*,d.version FROM choices c JOIN dispatch_modes d USING(req) '
                                    'WHERE req=? AND fingerprint=?',req,policy.fingerprint(row,q))
            if not cached:
                self.s.emit(req,kind,version,policy.question_brief(None if ui else q))
        if cached:
            try:
                grant = (cached['version'],self.s.mode(row['owner'])['step'])
                self.answer(row['owner'],req,version,json.loads(cached['answer']),cached['source'],True,grant)
            except Exception:
                with self.s.tx():
                    self.s.emit(req,'question',version,policy.question_brief(q))

    def finish(self, row, data):
        req = row['id']
        flags = []
        if data.get('left_running'):
            flags.append('仍有后台活动')
        if data.get('approvals_allowed'):
            flags.append('意外自动审批')
        try:
            if self.remote('busy',row).get('busy') is not False:
                flags.append('会话仍忙')
        except Exception:
            flags.append('后台活动待核对')
        if row['mode']=='investigate':
            try:
                if self.baseline(Path(row['cwd'])) != row['baseline']:
                    flags.append('调查期间工作区发生变化')
            except Exception:
                flags.append('无法核对项目基线')
        held = bool(flags)
        kind, body = policy.report(row,data,flags)
        with self.s.tx() as db:
            row = self.get(req)
            if row['state'] not in ('running','waiting','cancelling'):
                return
            self.retire(req,'question','harness-ui','offline','cancel_unknown')
            db.execute("""UPDATE tasks SET state=?,question=NULL,held=?,cancel_pending=0,
                        cursor=cursor+1,touched=?,lost=0 WHERE id=?""",
                       ('done' if kind=='completed' else kind,held,time.time(),req))
            self.s.emit(req,kind,'terminal',body)

    def answer(self, owner, req, version, answers, source, reuse=False, grant=None):
        row = self.s.owned(owner,req)
        q = json.loads(row['question'] or 'null')
        if (row['state']!='waiting' or row['held'] or row['old'] or not q
                or version!=q['question_id'] or source not in ('agy','user')
                or self.s.one("SELECT 1 FROM events WHERE req=? AND kind='harness-ui' "
                              "AND outcome IS NULL",req)):
            raise Refused('旧版或审批问题不可回答')
        policy.validate_answers(q,answers)
        if reuse and (len(answers)!=1 or 'text' in answers[0]):
            raise Refused('只允许复用明确的单题选项')
        # The host does the final compare-and-submit synchronously. Never retry a lost answer.
        with exclusive(self.s.root/(req+'.answer.lock')) as free:
            if not free:
                raise Refused('已在回答，禁止重复提交')
            current = self.s.owned(owner,req)
            if current['old'] or current['question']!=row['question'] or current['state']!='waiting':
                raise Refused('问题已变化')
            self.s.authorize(owner,row['mode'],grant)
            result = self.remote('answer',row,question_id=version,expected=q,answers=answers)
            if result.get('submitted') is not True:
                raise Refused('提交未确认，核对原问题')
        with self.s.tx() as db:
            if reuse:
                db.execute('INSERT OR REPLACE INTO choices VALUES(?,?,?,?)',
                           (req,policy.fingerprint(row,q),encode(answers),source))
            db.execute("UPDATE tasks SET state='running',question=NULL WHERE id=? AND state='waiting' "
                       "AND question=?",(req,row['question']))
            db.execute("UPDATE events SET outcome=?,received=? WHERE req=? AND kind='question' AND version=?",
                       ('answered_by_'+source,time.time(),req,version))
        return {'answered':True}

    def cancel(self, owner, req):
        with self.s.tx() as db:
            row = self.s.owned(owner,req)
            if not row['run_id'] or row['state'] not in ('running','waiting'):
                raise Refused('无法确认运行状态，禁止重复取消')
            db.execute("UPDATE tasks SET state='cancelling',held=1,cancel_pending=1 WHERE id=?",(req,))
            self.retire(req,'question','harness-ui')
        try:
            if self.remote('cancel',row).get('busy') is not False:
                raise Refused('仍有活动')
        except Exception:
            with self.s.tx():
                if self.get(req)['cancel_pending']:
                    self.s.emit(req,'cancel_unknown','cancel','取消未确认，保持冻结，等待原任务终态。')
        self.ensure(self.get(req))
        return self.status(owner,req)

    def step(self, req, first=False):
        row = self.get(req)
        if row['state']=='sending':
            if time.time()-row['touched'] < 65:
                time.sleep(1)
                return
            with self.s.tx() as db:
                db.execute("UPDATE tasks SET state='unknown',held=1 WHERE id=? AND state='sending'",(req,))
                if self.get(req)['state']=='unknown':
                    self.s.emit(req,'uncertain','send','派单中断，待核对，禁止重派。')
            row = self.get(req)
        if not row['run_id']:
            data = self.remote('lookup',row)
            self.bind(req,data)
        else:
            data = self.remote('lookup' if first else 'wait',row)
        self.observe(req,data)

    def work(self, req):
        with exclusive(self.s.root/(req+'.lock')) as acquired:
            if not acquired:
                return
            first = True
            while self.s.one(f'SELECT 1 FROM tasks WHERE id=? AND state IN {OPEN}',req):
                try:
                    self.step(req,first)
                    first = False
                except Exception:
                    with self.s.tx() as db:
                        row = self.get(req)
                        lost = row['lost']+1
                        db.execute('UPDATE tasks SET lost=?,touched=? WHERE id=?',(lost,time.time(),req))
                        if lost >= 3 and row['run_id']:
                            self.s.emit(req,'offline',str(row['cursor']),'连接中断，后台将继续等待原任务，禁止重派。')
                    first = True
                    time.sleep(min(60,2**min(6,lost)))
