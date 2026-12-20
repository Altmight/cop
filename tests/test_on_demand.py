"""Exercise the same command rewrite and one-use tickets as the AGY plugin."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from test_cop import ROOT
from turns import turn,tool,checkpoint
import cop
import local_tools
import modes
from store import Store,digest,Refused


class Lazy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home/'.gemini'
        self.s = Store(self.root/'cop')
        self.addCleanup(self.s.db.close)

    def event(self,text,index=0,owner='a'):
        self.p = turn(self.root,owner,text,index)
        return modes.invoke(self.s,self.p)

    def cmd(self,text):
        return cop.pre(self.s,tool(self.p,'run_command',dict(CommandLine=text)))

    def prepare(self,text):
        out = self.cmd(text)
        self.assertEqual(out['decision'],'allow',out)
        parts = shlex.split(out['overwrite']['CommandLine'])
        self.assertEqual(parts[4],'use')
        return parts[-2:]

    def execute(self,pair):
        return local_tools.execute(cop.Engine(self.s),*pair,cop.TOOLS,cop.call)

    def test_zero_default_and_single_guide_per_version(self):
        self.assertEqual(self.event('普通消息'),{})
        self.assertEqual(self.event('讨论 /cop-team',1),{})
        self.assertFalse(self.s.one('SELECT 1 FROM modes'))
        standalone = str(self.event('/cop-dsh',2))
        self.assertNotIn('playbooks',standalone)
        self.assertIn('只回复这一行状态',standalone)
        first = str(self.event('查入口',3))
        self.assertIn('COP 已确认 AGY＋DSH',first)
        self.assertNotIn('codex_start_task',first)
        self.assertNotIn('playbooks',first)
        self.assertNotIn('cop_status',first)
        self.assertIn('cop_send',first)
        self.assertEqual(self.event('继续',4),{})
        checkpoint(self.root,'a',5)
        reopen = str(self.event('/cop-dsh',6))
        self.assertNotIn('playbooks',reopen)
        self.assertIn('只回复这一行状态',reopen)
        self.assertIn('COP 已确认 AGY＋DSH',str(self.event('压缩后继续',7)))
        self.assertEqual(self.event('继续',8),{})
        checkpoint(self.root,'a',9)
        self.assertIn('COP 已确认 AGY＋Codex＋DSH',str(self.event('/cop-team 压缩后开发',10)))
        self.assertEqual(self.event('另一个窗口',0,'b'),{})
        self.assertEqual(self.event('继续',11),{})
        self.assertNotIn('playbooks',str(self.event('/cop-off',12)))
        self.assertEqual(self.event('普通消息',13),{})
        self.assertEqual(self.s.mode('b')['mode'],'off')
        self.assertFalse(self.s.one('SELECT 1 FROM tickets'))

    def test_help_and_access_control(self):
        self.event('hi')
        for text in ['#cop cop_send {}','#cop codex_ask {}','#cop help {"tool":"cop_send"}',
                     '#cop codex_list_models {}','#cop unknown {}','#cop cop_mode {}\nWrite-Output x',
                     '#cop cop_mode {"ticket":"other"}']:
            self.assertEqual(self.cmd(text)['decision'],'deny')
        self.event('/cop-dsh 查入口',1)
        self.assertEqual(self.cmd('#cop help {"tool":"codex_start_task"}')['decision'],'deny')
        pair = self.prepare('#cop help {"tool":"cop_send"}')
        schema = self.execute(pair)
        self.assertNotIn('ticket',schema['properties'])
        self.assertIn('goal',schema['required'])
        with self.assertRaises(Refused):
            self.execute(pair)
        self.assertFalse(self.s.one('SELECT 1 FROM local_calls'))
        pair = self.prepare('#cop cop_send '+json.dumps(dict(cwd=str(self.home),task='a',goal='echo $env:X')))
        self.event('/cop-off',2)
        with self.assertRaises(Refused):
            self.execute(pair)
        self.assertFalse(self.s.active())
        self.assertTrue(self.execute(self.prepare('#cop cop_next {}'))['empty'])

    def test_program_supplies_dispatch_settings_and_scoped_help(self):
        self.event('/cop-team 开发')
        schema = self.execute(self.prepare('#cop help {"tool":"cop_send"}'))
        self.assertEqual(schema['properties']['mode']['enum'],['investigate'])
        self.assertNotIn('duo',schema['properties'])
        self.assertIn('AGY',schema['usage'])
        update = self.cmd('#cop codex_start_task {"prompt":"test"}')['overwrite']
        self.assertEqual(update['WaitMsBeforeAsync'],500)
        self.assertFalse(update['IsDaemon'])
        self.assertNotIn('WaitMsBeforeAsync',self.cmd('#cop cop_status {}')['overwrite'])
        self.event('/cop-dsh 开发',1)
        schema = self.execute(self.prepare('#cop help {"tool":"cop_send"}'))
        self.assertIn('develop',schema['properties']['mode']['enum'])

    def test_codex_self_contained_runner_without_global_registration(self):
        scripts = self.home/'plugin/scripts'
        shutil.copytree(ROOT/'plugin/scripts',scripts)
        server = self.home/'run_server.py'
        server.write_text("""
import threading, time
class CodexAppServerClient:
    def __init__(self):
        self._state_lock=threading.Lock()
        self._jobs={}
        self._active_turns=0
        self.shutdown_called=False
    def shutdown(self):
        self.shutdown_called=True

def handle_message(client,msg):
    p=msg['params']
    assert 'ticket' not in p['arguments']
    name=p['name']
    if name=='codex_start_task':
        assert p['arguments']['parent_conversation_id']=='a'
        assert p['arguments']['handoff_callback'] is True
        job={'job_id':'job123','status':'running','thread_id':None,'model':'gpt-test',
             'reasoning_effort':'low','sandbox':'read-only','error':None}
        with client._state_lock:
            client._jobs['job123']=job
        def work():
            time.sleep(0.15)
            with client._state_lock:
                job['status']='completed'
                job['thread_id']='thr_1'
                job['handoff_event_id']='evt_1'
        threading.Thread(target=work,daemon=True).start()
        return {'content':[{'text':'running'}]}
    if name=='codex_handoff_queue':
        return {'content':[{'text':'queue-ok'}]}
    return {'content':[{'text':'ok'}]}
""",encoding='utf8')
        (scripts/'runtime.json').write_text(json.dumps({'codex':str(server)}))
        env = dict(os.environ,HOME=str(self.home),USERPROFILE=str(self.home))
        self.event('/cop-team 开发')
        def run(pair,expect=0):
            out = subprocess.run([sys.executable,'-I','-B',str(scripts/'cop.py'),'use',*pair],
                env=env,timeout=10,capture_output=True,encoding='utf8')
            self.assertEqual(out.returncode,expect,out.stderr+out.stdout)
            return json.loads(out.stdout)
        started = run(self.prepare('#cop codex_start_task {"prompt":"test"}'))
        self.assertFalse(started['isError'])
        summary = json.loads(started['text'])
        self.assertEqual(summary['job_id'],'job123')
        self.assertEqual(summary['status'],'completed')
        self.assertEqual(summary['thread_id'],'thr_1')
        self.assertEqual(summary['handoff_event_id'],'evt_1')
        self.assertIn('codex_handoff_queue',summary['next'])
        stale = self.prepare('#cop codex_ask {"prompt":"test"}')
        self.event('/cop-off',1)
        self.assertIn('error',run(stale))
        self.assertEqual(run(self.prepare('#cop codex_handoff_queue {"action":"status"}'))['text'],'queue-ok')
        self.assertIn('error',run(self.prepare('#cop codex_task_status {"job_id":"job123"}'),expect=1))
