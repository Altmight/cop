import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'plugin/scripts'))
import cop
import modes
from turns import turn, tool
import policy
from store import Store, Refused, exclusive
from engine import Engine
from baseline import snapshot


def question(qid='q1', labels=('甲','乙'), title='选择哪种可逆方案？'):
    return {'question_id':qid,'questions':[{'id':'item','question':title,'free_text':True,
        'multi_select':False,'options':[{'number':n,'label':x} for n,x in enumerate(labels,1)]}]}


class Host:
    def __init__(self):
        self.runs = {}
        self.ops = []
        self.fail = ''
        self.ready = True
        self.busy = False

    def __call__(self,op,**p):
        self.ops.append((op,p))
        if op=='probe':
            return {'protocol':1,'ready':self.ready,'approvals':'harness','legacy_approvals':'allow'}
        req = p['request_id']
        if op=='send':
            self.runs[req] = dict(run_id='hrun-'+req,session_id='s-'+req,state='running')
        if op == self.fail:
            raise TimeoutError()
        run = self.runs[req]
        if op=='answer':
            if p['expected'] != run.get('question'):
                raise Refused('stale')
            run.pop('question')
            run.update(state='running')
            return {'submitted':True}
        if op in ('cancel','busy'):
            return {'busy':self.busy}
        return run.copy()

    def count(self,op):
        return sum(n==op for n,_ in self.ops)


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.dbdir=self.root/'state'
        self.cwd=self.root/'work'
        self.cwd.mkdir()
        self.file=self.cwd/'file'
        self.file.write_text('dirty')
        self.s=Store(self.dbdir)
        self.addCleanup(self.s.db.close)
        self.host=Host()
        self.engine=Engine(self.s,self.host,Mock())
        self.args=dict(task='check',cwd=str(self.cwd),goal='核实入口')
        self.answers=[{'id':'item','choose':[1]}]
        for owner in ('a','b'):
            self.turn = turn(self.root,owner,'/cop-dsh 检查入口')
            modes.invoke(self.s,self.turn)

    def send(self,owner='a',**kwargs):
        return self.engine.send(owner,{**self.args,**kwargs})['id']

    def update(self,r,**status):
        self.host.runs[r].update(status)
        self.engine.step(r)

    def ask(self,r,q):
        self.update(r,state='waiting',question=q)

    def done(self,r,**data):
        self.host.runs[r].pop('question',None)
        self.update(r,**{'state':'completed','final_text':'DONE file:1',**data})

    def test_replay_and_conflicting_content(self):
        r=self.send()
        self.host.ready=False
        self.assertEqual(r,self.send())
        with self.assertRaises(Refused):self.send(goal='其他')
        self.assertEqual(self.host.count('send'),1)
        prompt=self.host.ops[1][1]['message']
        self.assertIn('自己决定',prompt)
        self.assertIn('禁止写入',prompt)

    def test_concurrent_reserve(self):
        spec=policy.normalize(self.args)
        def work(_):
            s=Store(self.dbdir)
            try:
                row,fresh=s.reserve('a',spec,'x')
                return (row['id'],fresh)
            finally:
                s.db.close()
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            data=list(pool.map(work,range(10)))
        self.assertEqual(len(set(i for i,_ in data)),1)
        self.assertEqual(sum(new for _,new in data),1)

    def test_lost_send_and_restart(self):
        self.host.fail='send'
        r=self.send()
        self.assertEqual(self.engine.get(r)['state'],'unknown')
        self.assertEqual(self.send(),r)
        with self.assertRaises(Refused):self.send(rev=2)
        self.assertEqual(self.s.take('a')['kind'],'uncertain')
        s=Store(self.dbdir)
        try:
            recovered=Engine(s,self.host,Mock())
            recovered.step(r)
            self.assertEqual(recovered.get(r)['run_id'],'hrun-'+r)
            self.assertEqual(self.host.count('send'),1)
            self.assertFalse(s.take('a',True))
        finally:
            s.db.close()

    def test_isolation_and_delivery(self):
        a,b=self.send(),self.send('b')
        self.done(b)
        self.assertFalse(self.s.take('a'))
        with self.assertRaises(Refused):self.s.owned('a',b)
        with self.assertRaises(Refused):self.engine.observe(a,self.host.runs[b])
        self.done(a)
        self.done(a)
        first=self.s.take('a')
        self.assertEqual(first['req'],a)
        self.assertFalse(self.s.take('a'))
        self.assertEqual(self.s.take('a',True)['eid'],first['eid'])
        with self.assertRaises(Refused):self.s.acknowledge('b',first['eid'],'accepted')
        self.s.acknowledge('a',first['eid'],'received')
        self.assertTrue(self.s.take('a',True))
        self.s.acknowledge('a',first['eid'],'accepted')
        self.assertFalse(self.s.take('a',True))

    def test_timeout_and_long_brief(self):
        r=self.send()
        self.update(r,timed_out=True)
        self.assertFalse(self.s.take('a'))
        self.done(r,timed_out=False,final_text='a'*3500+'\n测试失败，未执行集成')
        e=self.s.take('a')
        self.assertLessEqual(len(e['body']),500)
        self.assertIn('测试失败',e['body'])
        self.assertEqual(e['kind'],'blocked')

    def test_stale_question(self):
        r=self.send()
        self.ask(r,question())
        self.ask(r,question())
        old=self.s.take('a')
        self.assertFalse(self.s.take('a'))
        self.host.runs[r]['question']=question('q2')
        with self.assertRaises(Refused):self.engine.answer('a',r,old['version'],self.answers,'agy')
        self.engine.step(r)
        self.assertEqual(self.s.take('a',True)['version'],'q2')
        self.done(r)
        self.assertEqual(self.s.take('a',True)['kind'],'completed')

    def test_cache_pinned_to_question_options_and_version(self):
        r=self.send()
        self.ask(r,question())
        self.engine.answer('a',r,'q1',self.answers,'agy',True)
        self.ask(r,question('q2'))
        self.assertFalse(self.s.take('a'))
        self.assertEqual(self.host.count('answer'),2)
        self.ask(r,question('q3',('乙','甲')))
        self.assertEqual(self.s.take('a')['version'],'q3')
        self.done(r)
        newer=self.send(rev=2)
        self.ask(newer,question('q4'))
        self.assertEqual(self.s.take('a')['version'],'q4')

    def test_ui_and_sensitive_questions_not_answered(self):
        r=self.send()
        self.update(r,state='waiting',needs_input='harness-ui')
        self.update(r,state='waiting',needs_input='harness-ui',timed_out=True)
        self.assertEqual(self.s.take('a')['kind'],'harness-ui')
        self.assertFalse(self.s.take('a'))
        self.update(r,state='waiting',needs_input='answer',question=question(title='是否批准权限'))
        with self.assertRaises(Refused): self.engine.answer('a',r,'q1',self.answers,'user',True)
        self.assertEqual(self.host.count('answer'),0)

    def test_wrong_option(self):
        r=self.send()
        self.ask(r,question())
        for a in ([{'id':'item','choose':[3]}],[{'id':'other','choose':[1]}],[]):
            with self.assertRaises(Refused):self.engine.answer('a',r,'q1',a,'agy')

    def test_old_version_quiet(self):
        old=self.send()
        new=self.send(rev=2)
        self.done(old)
        self.assertFalse(self.s.take('a'))
        self.done(new)
        self.assertEqual(self.s.take('a')['req'],new)
        with self.assertRaises(Refused):self.send(rev=1)

    def test_permissions_fail_closed(self):
        with self.assertRaises(Refused):self.send(strict_readonly=True)
        with self.assertRaises(Refused):self.send(mode='develop')
        self.host.ready=False
        with self.assertRaises(Refused):self.send()
        self.assertEqual(self.host.count('send'),0)

    def test_baseline_and_scope(self):
        r=self.send()
        self.file.write_text('still dirty but changed')
        self.done(r)
        self.assertTrue(self.s.take('a')['held'])
        with self.assertRaises(Refused):self.send('b',mode='develop',duo=True,authority='file')

    def test_develop_and_rework(self):
        args=dict(mode='develop',duo=True,authority='file')
        for n in range(1,4):
            r=self.send(attempt=n,**args)
            self.done(r,final_text='a'*800)
            e=self.s.take('a')
            self.assertLessEqual(len(e['body']),150)
            with self.assertRaises(Refused):self.send(attempt=n+1,**args)
            self.s.acknowledge('a',e['eid'],'rework')
        with self.assertRaises(Refused):self.send(attempt=4,**args)

    def test_unverified_cancellation(self):
        r=self.send()
        self.host.fail='cancel'
        self.engine.cancel('a',r)
        with self.assertRaises(Refused):self.send('b',task='other',mode='develop',duo=True,authority='file')
        self.assertEqual(self.s.take('a')['kind'],'cancel_unknown')
        self.host.busy=True
        self.update(r,state='cancelled')
        self.assertEqual(self.s.take('a')['held'],1)

    def test_left_running(self):
        r=self.send()
        self.done(r,left_running=True)
        self.assertTrue(self.s.take('a')['held'])

    def test_worker_exclusion(self):
        r=self.send()
        with exclusive(self.dbdir/(r+'.lock')) as ok:
            self.assertTrue(ok)
            self.engine.work(r)
            self.assertEqual(self.host.count('lookup'),0)

    def test_idle_only_and_single_signal(self):
        r=self.send()
        self.done(r)
        payload=dict(terminationReason='NO_TOOL_CALL',fullyIdle=False,continuationActive=False,conversationId='a')
        self.assertEqual(cop.stop(self.s,payload),{})
        payload['fullyIdle']=True
        self.assertEqual(cop.stop(self.s,payload)['decision'],'continue')
        out=StringIO()
        with redirect_stdout(out):
            cop.watch(self.s,self.s.channel('a')['token'])
        self.assertEqual(out.getvalue(),'')
        self.assertEqual(cop.stop(self.s,payload),{})
        self.assertEqual(self.s.take('a')['req'],r)

    def test_queue_wake_without_sidebar(self):
        r=self.send()
        self.done(r)
        out=StringIO()
        with redirect_stdout(out):
            cop.watch(self.s,self.s.channel('a')['token'])
        self.assertEqual(out.getvalue().strip(),cop.SIGNAL)
        self.assertNotIn('file:1',out.getvalue())

    def test_direct_and_wrapped_provenance(self):
        for name,args in [('cop_status',{}),('call_mcp_tool',dict(ToolName='cop_status',Arguments={}))]:
            p=cop.pre(self.s,dict(conversationId='a',toolCall=dict(name=name,args=args)))
            overwrite=p['overwrite']
            token=overwrite.get('Arguments',overwrite)['ticket']
            def invoke(meta):
                return cop.call(self.engine,dict(name='cop_status',arguments=dict(ticket=token),_meta=meta))
            self.assertFalse(invoke({})['active'])
            with self.assertRaises(Refused):invoke({})
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_status',arguments={'owner':'a'}))
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_status',arguments={}))
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_status',_meta={'antigravity.google/conversation_id':'a',
                     'antigravity.google/root_conversation_id':'b'}))

    def test_stdlib_mcp(self):
        p=turn(self.root,'a','检查入口',2,slash=False)
        modes.invoke(self.s,p)
        self.args.update(cop.pre(self.s,tool(p,'cop_send',self.args))['overwrite'])
        response=cop.mcp(self.engine,dict(id=1,method='tools/call',
            params={'name':'cop_send','arguments':self.args,'_meta':{'antigravity.google/conversation_id':'a'}}))
        result=json.loads(response['result']['content'][0]['text'])
        self.assertIn('watch',result)
        self.assertNotIn('run_id',result)
        self.assertFalse(any('list' in name for name in cop.NAMES))

    def test_git_dirty_file_baseline(self):
        def git(*args):
            subprocess.run(['git','-C',str(self.cwd),*args],check=True,capture_output=True)
        git('init')
        git('add','file')
        git('-c','user.name=test','-c','user.email=test@example.invalid','commit','-m','init')
        a=snapshot(self.cwd)
        self.file.write_text('dirty another')
        b=snapshot(self.cwd)
        git('add','file')
        c=snapshot(self.cwd)
        (self.cwd/'new').write_text('untracked')
        d=snapshot(self.cwd)
        self.assertEqual(len({a,b,c,d}),4)


if __name__=='__main__':
    unittest.main()
