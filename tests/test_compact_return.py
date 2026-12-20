"""No model calls. Use real Codex callback, queue, and review gate when installed."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'plugin/scripts'))
import compact_return as cr
import codex_session
import local_tools
from store import Store
from turns import turn,tool
import cop
import modes
import shlex

RUNTIME = Path.home()/'.gemini/config/plugins/dsh-cop/scripts/runtime.json'
META = dict(task_id='TEST-1',revision='1',attempt='1',remaining_rework='2',task_role='implement')
SHORT = dict(outcome='PARTIAL',scope='clean',checks='partial',brief='测试未执行，缺少图片。')


class ReturnContract(unittest.TestCase):
    def test_binding_balance_and_failure(self):
        report = json.dumps({**SHORT,'remaining_rework':1},ensure_ascii=False)
        result = cr.expand(report,META,{})
        self.assertIn('task_id: TEST-1',result)
        self.assertIn('remaining_rework: 1',result)
        self.assertIn('outcome: PARTIAL',result)
        self.assertEqual(cr.expand(result,META,{}),result)
        for raw in ['not json',json.dumps(SHORT),report[:-1]+',"scope":"clean"}',
                    json.dumps({**SHORT,'remaining_rework':True}),
                    json.dumps({**SHORT,'remaining_rework':3}),
                    json.dumps({**SHORT,'remaining_rework':2,'task_id':'FORGED'})]:
            self.assertTrue(cr.expand(raw,META,{}).startswith('BLOCKED:'),raw)

    def test_review_no_balance_change(self):
        review = dict(META,task_role='review',review_of='evt_dev')
        result = cr.expand(json.dumps(SHORT),review,{})
        self.assertIn('review_of: evt_dev',result)
        self.assertIn('remaining_rework: 2',result)
        invalid = json.dumps({**SHORT,'remaining_rework':1})
        self.assertTrue(cr.expand(invalid,review,{}).startswith('BLOCKED:'))


@unittest.skipUnless(RUNTIME.is_file(),'local Codex MCP runtime not installed')
class Callback(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.s=Store(self.home/'cop')
        self.addCleanup(self.s.db.close)
        self.p=turn(self.home,'test-owner','/goal /cop-team 验收',goal=True)
        modes.invoke(self.s,self.p)
        with patch.object(local_tools,'__file__',str(RUNTIME.with_name('local_tools.py'))):
            self.server=local_tools.codex_server()
        self.worker=self.server.CodexAppServerClient
        from codex_mcp.handoff_queue import HandoffQueueStore
        self.queue=HandoffQueueStore(self.home/'queue')

    def run_job(self,report,review_of=None,close_mode=False,**audit):
        sandbox='read-only' if review_of else 'workspace-write'
        fields=dict(schema_version=1,protocol='task-brief',**META,cwd=str(self.home),
                    thread_id='none',sandbox=sandbox,base_commit='non-git',delegation_policy='forbidden')
        if review_of:
            fields.update(task_role='review',review_of=review_of)
        prompt='```yaml\n'+''.join(f'{k}: {v}\n' for k,v in fields.items())+'```\n验证'
        args=dict(prompt=prompt,cwd=str(self.home),sandbox=sandbox)
        line='#cop codex_start_task '+json.dumps(args)
        grant=cop.pre(self.s,tool(self.p,'run_command',dict(CommandLine=line)))
        ticket,name=shlex.split(grant['overwrite']['CommandLine'])[-2:]
        seen=[]
        def simulate(**kw):
            seen.append(kw['prompt'])
            if close_mode:
                other = Store(self.s.root)
                try:
                    modes.invoke(other,turn(self.home,'test-owner','/cop-off',2))
                finally:
                    other.db.close()
            return dict(text=json.dumps(report,ensure_ascii=False),thread_id='test-'+fields['task_role'],
                        model='test-only',reasoning_effort='low',**audit)
        client=self.worker(handoff_queue_dir=self.home/'queue')
        client.run_task=simulate
        with patch.object(local_tools,'codex_server',return_value=self.server), \
                patch.object(self.server,'CodexAppServerClient',return_value=client):
            out=codex_session.invoke('test-owner',ticket,name,store=self.s)
        self.assertFalse(out['isError'],out)
        self.assertEqual(len(seen),1)
        self.assertIn('return_format: cop-mini',seen[0])
        return json.loads(out['text'])

    def test_automatic_targeted_delivery_and_real_review_gate(self):
        unrelated=self.queue.enqueue_completion('test-owner',job_id='other',status='completed')
        dev=self.run_job(dict(outcome='COMPLETED',checks='passed',scope='clean',
                         brief='入口修复，pytest 退出 0。',remaining_rework=2),changed_files=['example.py'])
        self.assertEqual(dev['changed_count'],1)
        self.assertEqual(dev['task_id'],'TEST-1')
        self.assertNotIn('details_required',dev)
        event=self.queue.read_event('test-owner',dev['event_id'])
        self.assertEqual(event['state'],'delivered')
        self.assertEqual(event['model'],'test-only')
        self.assertNotIn('model',dev)
        self.assertEqual(self.queue.read_event('test-owner',unrelated['event_id'])['state'],'pending')
        review=self.run_job(SHORT,dev['event_id'])
        self.assertEqual(review['review_of'],dev['event_id'])
        self.assertEqual(review['outcome'],'PARTIAL')
        self.assertTrue(review['details_required'])
        self.assertEqual(self.queue.status('test-owner')['delivered_count'],2)
        self.assertEqual(self.queue.status('test-owner')['history_count'],0)

    def test_show_is_scoped_and_does_not_claim(self):
        event=self.queue.enqueue_completion('test-owner',job_id='show',status='completed',
                                            summary='original evidence')
        def show(**extra):
            a=dict(action='show',event_id=event['event_id'],**extra)
            line='#cop codex_handoff_queue '+json.dumps(a)
            return cop.pre(self.s,tool(self.p,'run_command',dict(CommandLine=line)))
        self.assertEqual(show(parent_conversation_id='another')['decision'],'deny')
        with patch('codex_mcp.handoff_queue.HandoffQueueStore',return_value=self.queue), \
                patch.object(local_tools,'codex_server',return_value=self.server):
            for view in ['brief','full']:
                ticket,name=shlex.split(show(view=view)['overwrite']['CommandLine'])[-2:]
                out=codex_session.invoke('test-owner',ticket,name,store=self.s)
                data=json.loads(out['text'])
                self.assertEqual(data['summary'],'original evidence')
                self.assertEqual('parent_conversation_id' in data,view=='full')
        self.assertEqual(self.queue.status('test-owner')['pending_count'],1)

    def test_conflict_cannot_become_a_success(self):
        for kwargs in [dict(head_changed=True),dict(preexisting_dirty_overlap=True),{}]:
            card=self.run_job(dict(outcome='COMPLETED',checks='passed',scope='clean',
                brief='通过' if kwargs else '测试未执行',remaining_rework=1),**kwargs)
            self.assertEqual(card['outcome'],'PARTIAL')
            self.assertTrue(card['details_required'])

    def test_close_while_running_keeps_receipt_only(self):
        card=self.run_job(dict(outcome='COMPLETED',checks='passed',scope='clean',
                               brief='pytest 退出 0',remaining_rework=2),close_mode=True)
        self.assertEqual(self.s.mode('test-owner')['mode'],'off')
        self.assertIn('只收件',card['next'])
        self.assertEqual(self.queue.status('test-owner')['delivered_count'],1)
