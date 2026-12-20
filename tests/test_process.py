"""Run real MCP, OS locks, detached watcher, SQLite and CLI against a fake Harness home."""
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from turns import checkpoint, turn, tool as hook_tool

ROOT=Path(__file__).resolve().parents[1]


class Integration(unittest.TestCase):
    def test_send_exit_wake_recover_and_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            project=home/'测试'
            project.mkdir()
            (project/'file.md').write_text('evidence')
            env={**os.environ,'HOME':tmp,'USERPROFILE':tmp}
            scripts=home/'plugin/scripts'
            shutil.copytree(ROOT/'plugin/scripts',scripts)
            (scripts/'runtime.json').write_text(json.dumps({'node':shutil.which('node')}))
            core=home/'.dsh-baton/app/src/core.mjs'
            core.parent.mkdir(parents=True)
            core.write_text("""
              import fs from 'node:fs'
              import path from 'node:path'
              import os from 'node:os'
              export async function hostCall(method, p) {
                fs.appendFileSync(path.join(os.homedir(),'methods'),method+'\\n')
                if(method==='cop_probe')return {ready:true,protocol:1,approvals:'harness',legacy_approvals:'allow'}
                if(method==='cop_busy')return {busy:false}
                const base={run_id:'hrun-test',session_id:'s-test',state:'running'}
                if(method==='cop_wait') {
                  await new Promise(r=>setTimeout(r,500))
                  return {...base,state:'completed',final_text:'DONE file.md:1'}
                }
                return base
              }""", encoding='utf8')
            cmd=[sys.executable,'-I','-B',str(scripts/'cop.py')]
            def tool(name,**params):
                message=dict(id=1,method='tools/call',params={'name':'cop_'+name,'arguments':params,
                      '_meta':{'antigravity.google/conversation_id':'conv'}})
                reply=subprocess.run(cmd+['serve'],input=json.dumps(message)+'\n',encoding='utf8',
                       capture_output=True,env=env,timeout=15,check=True)
                out=json.loads(reply.stdout)['result']
                self.assertFalse(out.get('isError'),str(out))
                return json.loads(out['content'][0]['text'])
            def hook(name,payload):
                out=subprocess.run(cmd+[name],input=json.dumps(payload),encoding='utf8',
                    capture_output=True,env=env,timeout=15,check=True)
                return json.loads(out.stdout)
            self.assertEqual(tool('mode')['mode'],'off')
            p=turn(home/'.gemini','conv','/cop-dsh 检查入口')
            hook('invoke',p)
            self.assertEqual(tool('mode')['mode'],'dsh')
            args=dict(task='test',goal='检查入口',cwd=str(project))
            def local(name,values):
                line='#cop '+name+' '+json.dumps(values,ensure_ascii=False)
                reply=hook('pre',hook_tool(p,'run_command',dict(CommandLine=line)))
                argv=shlex.split(reply['overwrite']['CommandLine'])
                self.assertEqual(argv[1:5],['-I','-B',(scripts/'cop.py').as_posix(),'use'])
                out=subprocess.run([sys.executable,*argv[1:]],env=env,timeout=15,encoding='utf8',
                                   capture_output=True,check=True)
                return json.loads(out.stdout)
            value=local('cop_send',args)
            checkpoint(home/'.gemini','conv',2)
            p=turn(home/'.gemini','conv','继续',3,slash=False)
            self.assertIn('COP 已确认 AGY＋DSH',str(hook('invoke',p)))
            self.assertEqual(hook('invoke',p),{})
            self.assertEqual(tool('mode')['mode'],'dsh')
            p=turn(home/'.gemini','conv','/cop-off',5)
            hook('invoke',p)
            self.assertEqual(tool('mode')['mode'],'off')
            token=value['watch'].split()[-1]
            wake=subprocess.run(cmd+['watch',token],env=env,capture_output=True,encoding='utf8',
                                check=True,timeout=15)
            self.assertIn('cop_next',wake.stdout)
            event=local('cop_next',{})
            self.assertEqual(event['body'],'DONE file.md:1')
            self.assertEqual(tool('next',recover=True)['eid'],event['eid'])
            tool('ack',eid=event['eid'],action='received')
            tool('ack',eid=event['eid'],action='accepted')
            self.assertTrue(tool('next',recover=True)['empty'])
            methods=(home/'methods').read_text().splitlines()
            self.assertEqual(methods.count('cop_send'),1)
            self.assertEqual(methods.count('cop_wait'),1)
            self.assertEqual(methods.count('cop_busy'),1)
