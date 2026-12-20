from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_cop import Host, question
from turns import turn, tool, checkpoint, filler
import codex_gate
import cop
from engine import Engine
import modes
from store import Store, Refused


class Modes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = Store(self.root/'db')
        self.addCleanup(self.s.db.close)
        self.host = Host()
        self.engine = Engine(self.s,self.host,Mock(),baseline=lambda _: 'baseline')
        self.args = dict(task='check',cwd=str(self.root),goal='调查')
        self.index = 0

    def submit(self,text,owner='a',**kwargs):
        p = turn(self.root,owner,text,self.index,**kwargs)
        self.index += 2
        modes.invoke(self.s,p)
        return p

    def test_independent_restore_and_query(self):
        a = self.submit('/cop-dsh')
        self.assertEqual(cop.pre(self.s,tool(a,'cop_send',self.args))['decision'],'deny')
        b = self.submit('做同一件事','b')
        a = self.submit('做同一件事')
        self.assertEqual(cop.pre(self.s,tool(a,'cop_send',self.args))['decision'],'allow')
        self.assertEqual(cop.pre(self.s,tool(b,'cop_send',self.args))['decision'],'deny')
        self.submit('/cop')
        restored = Store(self.s.root)
        try:
            self.assertEqual(modes.status(restored,'a')['mode'],'dsh')
            self.assertEqual(modes.status(restored,'b')['mode'],'off')
            self.assertFalse(restored.channel('a'))
            self.assertNotIn('做同一件事',str(list(restored.db.iterdump())))
        finally:
            restored.db.close()

    def test_untrusted_commands(self):
        for text in ['提及 /cop-team','> /cop-team','/cop-teamwork','\n/cop-team','~~~\n/cop-team\n~~~',
                     '/cop-dsh /cop-team','/cop-team\n/cop-off','/cop-team，开发']:
            self.submit(text)
        self.submit('/cop-team',slash=False)
        self.submit('/cop-team',source='SYSTEM_SDK')
        self.submit('/cop-team',created='2000-01-01T00:00:00Z')
        p = turn(self.root,'a','/cop-team',self.index)
        for diff in [dict(rootConversationId='b'),dict(rootConversationId=''),dict(invocationNum=1),
                     dict(lastUserInput='/cop-dsh'),dict(initialNumSteps=10000),dict(transcriptPath='missing')]:
            modes.invoke(self.s,{**p,**diff})
        self.assertEqual(self.s.mode('a')['mode'],'off')

    def test_desktop_slash_reference_only_and_inline_task(self):
        skill = modes.SKILLS/'cop-dsh/SKILL.md'
        p = self.submit('/cop-dsh 调查入口',desktop=skill)
        self.assertEqual(self.s.mode('a')['mode'],'dsh')
        self.assertEqual(cop.pre(self.s,tool(p,'cop_send',self.args))['decision'],'allow')
        self.assertEqual(modes.invoke(self.s,p),{})
        self.submit('/cop-off ',desktop=modes.SKILLS/'cop-off/SKILL.md')
        self.assertEqual(self.s.mode('a')['mode'],'off')
        p = self.submit('/cop-dsh ',desktop=skill)
        self.assertEqual(self.s.mode('a')['version'],3)
        self.assertEqual(cop.pre(self.s,tool(p,'cop_send',self.args))['decision'],'deny')
        follow = self.submit('继续',desktop=skill,slash=False)
        self.assertEqual(cop.pre(self.s,tool(follow,'cop_send',self.args))['decision'],'allow')
        self.submit('/cop-team 继续',desktop=modes.SKILLS/'cop-team/SKILL.md')
        self.assertEqual(self.s.mode('a')['mode'],'team')

    def test_native_goal_both_orders_only_on_verified_user_turn(self):
        for owner,text,desktop in [
                ('a','/goal /cop-team 完成开发',modes.SKILLS/'cop-team/SKILL.md'),
                ('b','/cop-team /goal 完成开发',None),
                ('c','/goal  /cop-team  完成开发',None),
                ('d','/cop-team /goal 完成开发',modes.SKILLS/'cop-team/SKILL.md')]:
            p = turn(self.root,owner,text,0,goal=True,desktop=desktop)
            result = str(modes.invoke(self.s,p))
            self.assertIn('codex_start_task',result)
            self.assertEqual(self.s.mode(owner)['mode'],'team')
            self.assertEqual(modes.invoke(self.s,p),{})
            self.assertEqual(cop.pre(self.s,tool(p,'codex_start_task',{}))['decision'],'allow')
            self.assertEqual(cop.pre(self.s,tool(p,'cop_send',self.args))['decision'],'allow')
            dev = dict(self.args,mode='develop')
            self.assertEqual(cop.pre(self.s,tool(p,'cop_send',dev))['decision'],'deny')
            checkpoint(self.root,owner,2,desktop=bool(desktop))
            mid = dict(p,invocationNum=1,initialNumSteps=3)
            self.assertIn('codex_start_task',str(modes.invoke(self.s,mid)))
            self.assertEqual(self.s.mode(owner)['version'],1)
            self.assertEqual(modes.invoke(self.s,mid),{})

    def test_native_goal_rejects_missing_and_conflicting_markers(self):
        text = '/goal /cop-team 任务'
        for i,(prompt,kwargs) in enumerate([
                (text,dict(slash=False,goal=True)),(text,{}),('/cop-team /goal 任务',{}),
                (text,dict(goal=True,source='SYSTEM_SDK')),
                (text,dict(goal=True,desktop=self.root/'cop-team/SKILL.md')),
                (text,dict(goal=True,created='2000-01-01T00:00:00Z')),
                ('/goal /cop-team',dict(goal=True)),('/cop-team /goal',dict(goal=True)),
                ('/goal /cop-team /cop-off 任务',dict(goal=True)),
                ('/cop-team /goal /goal 任务',dict(goal=True)),
                ('/goal 讨论 /cop-team 任务',dict(goal=True)),
                ('> /goal /cop-team 任务',dict(goal=True)),('/goal 任务',dict(slash=False))]):
            owner = str(i)
            p = turn(self.root,owner,prompt,0,**kwargs)
            modes.invoke(self.s,p)
            self.assertEqual(self.s.mode(owner)['mode'],'off',(prompt,kwargs))
        self.submit('/cop-dsh 继续')
        p = turn(self.root,'a',text,2,goal=True)
        self.assertEqual(cop.pre(self.s,tool(p,'cop_send',self.args))['decision'],'deny')
        self.assertEqual(self.s.mode('a')['mode'],'dsh')

    def test_goal_and_team_anywhere_and_cli_goal_suffix(self):
        for i,text in enumerate([
                '完成开发 /goal /cop-team/goal',
                '执行 /cop-team 检查并验收 /goal/goal',
                '/goal 继续修复 /cop-team',
                '请 /goal 测试 /cop-team 然后复核',
                '/cop-team 请先修复，然后验收 /goal/goal',
                '开发 /cop-team\n分两步验证\n/goal 通过后汇报',
                '先核对 /goal /cop-team 再提交结果。']):
            owner = f'pair{i}'
            p = turn(self.root,owner,text,0,slash=text.startswith('/cop-team'),goal=True)
            self.assertIn('codex_start_task',str(modes.invoke(self.s,p)),text)
            self.assertEqual(cop.pre(self.s,tool(p,'codex_start_task',{}))['decision'],'allow')
            self.assertEqual(modes.invoke(self.s,p),{})
            self.assertEqual(self.s.mode(owner)['version'],1)

    def test_quoted_commands_conflicts_and_unverified_text(self):
        for i,text in enumerate(['引用 `/cop-team /goal` 示例','示例 “使用 /goal /cop-team 处理”',
                '示例\n> /goal /cop-team 任务','示例\n```\n/goal /cop-team 任务\n```',
                '例子 /goal /cop-teamwork','任务 /cop-team /cop-off /goal',
                '/goal 示例 /cop-team /cop-team','任务 /goal /cop-team /goal',
                '查看 /goal https://x/cop-team','/goal 说明 /cop-team/log.txt']):
            owner = f'example{i}'
            p = turn(self.root,owner,text,0,slash=False,goal=True)
            modes.invoke(self.s,p)
            self.assertEqual(self.s.mode(owner)['mode'],'off',text)
        p=turn(self.root,'a','任务 /goal /cop-team',0,slash=False)
        modes.invoke(self.s,p)
        self.assertEqual(self.s.mode('a')['mode'],'off')

    def test_inline_team_when_cli_does_not_expand_skill(self):
        for i,text in enumerate(['请 /cop-team 完成验收','完成验收 /cop-team','检查完毕后\n/cop-team']):
            owner = f'team{i}'
            p = turn(self.root,owner,text,0,slash=False)
            self.assertIn('codex_start_task',str(modes.invoke(self.s,p)))
            self.assertEqual(self.s.mode(owner)['mode'],'team')
        for i,text in enumerate(['讨论 /cop-team','例子 `/cop-team`','验收 /cop-team/log']):
            p = turn(self.root,'mention',text,i,slash=False)
            self.assertEqual(modes.invoke(self.s,p),{})

    def test_guidance_filters_inbox_and_avoids_unnecessary_lookups(self):
        with patch.object(modes,'_codex_pending',return_value=False) as pending:
            self.submit('普通消息')
            self.submit('/cop-dsh 查证')
            pending.assert_not_called()
            self.engine.send('a',self.args)
            other = turn(self.root,'b','/cop-team 继续',0)
            note = str(modes.invoke(self.s,other))
            pending.assert_called_once_with('b')
            for token in ['cop_status','cop_next','handoff_queue','playbooks','dsh-baton']:
                self.assertNotIn(token,note)
            pending.return_value = True
            reset = turn(self.root,'a','/goal /cop-team 继续',4,goal=True)
            note = str(modes.invoke(self.s,reset))
            self.assertIn('cop_status',note)
            self.assertIn('codex_handoff_queue',note)
            self.assertEqual(modes.invoke(self.s,reset),{})
            self.assertEqual(pending.call_count,2)

    def test_desktop_wrong_skill_or_expired_reference(self):
        skill = modes.SKILLS/'cop-dsh/SKILL.md'
        self.submit('/cop-team',desktop=skill)
        self.submit('/cop-dsh',desktop=self.root/'cop-dsh/SKILL.md')
        self.submit('/cop-dsh',desktop=skill,created='2000-01-01T00:00:00Z')
        self.submit('/cop-dsh',desktop=skill,source='SYSTEM_SDK')
        self.assertEqual(self.s.mode('a')['version'],0)

    def test_replay_conflict_stale_and_fork(self):
        a = self.submit('/cop-team 做事')
        modes.invoke(self.s,a)
        self.assertEqual(self.s.mode('a')['version'],1)
        conflict = self.submit('/cop-off 或 /cop-team')
        self.assertEqual(self.s.mode('a')['mode'],'team')
        for p in [conflict,a]:
            self.assertEqual(cop.pre(self.s,tool(p,'codex_ask',{}))['decision'],'deny')
        self.submit('/cop-off')
        modes.invoke(self.s,a)
        modes.invoke(self.s,dict(a,conversationId='fork',rootConversationId='fork'))
        self.assertEqual(self.s.mode('a')['mode'],'off')
        self.assertEqual(self.s.mode('fork')['mode'],'off')

    def test_ticket_binding_and_change_during_preflight(self):
        p = self.submit('/cop-dsh 调查')
        def issue():
            args = cop.pre(self.s,tool(p,'cop_send',self.args,True))['overwrite']['Arguments']
            return dict(name='cop_send',arguments=args)
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_send',arguments=self.args,
                                      _meta={'antigravity.google/conversation_id':'a'}))
        changed = issue()
        changed['arguments']['goal']='other'
        with self.assertRaises(Refused):
            cop.call(self.engine,changed)
        wrong = issue()
        wrong['_meta']={'antigravity.google/conversation_id':'b'}
        with self.assertRaises(Refused):
            cop.call(self.engine,wrong)
        stale = issue()
        self.submit('/cop-off')
        p = self.submit('/cop-dsh 继续')
        with self.assertRaises(Refused):
            cop.call(self.engine,stale)
        self.engine.baseline=lambda _: self.submit('/cop-off')
        with self.assertRaises(Refused):
            cop.call(self.engine,issue())
        self.assertFalse(self.host.count('send'))

    def test_matrix_and_codex_gate(self):
        server = SimpleNamespace(TOOLS=[],handle_message=Mock(return_value={'ok':True}))
        codex_gate.guard(server)
        def dispatch(name,args):
            with patch.object(codex_gate,'Store',lambda: Store(self.s.root)):
                return server.handle_message(None,dict(method='tools/call',params=dict(name=name,arguments=args)))
        for mode in ('off','dsh','team'):
            p = self.submit('/cop-'+mode+' 任务')
            for wrapped in (True,False):
                for name in modes.CODEX:
                    args = dict(prompt='review')
                    r = cop.pre(self.s,tool(p,name,args,wrapped))
                    self.assertEqual(r['decision'],'allow' if mode=='team' else 'deny')
                    if mode=='team':
                        grant = r['overwrite']
                        values = grant['Arguments'] if wrapped else {**args,**grant}
                        self.assertTrue(dispatch(name,values.copy())['ok'])
                        self.assertTrue(dispatch(name,values.copy())['isError'])
                for action,allowed in [('develop',mode=='dsh'),('investigate',mode!='off')]:
                    r = cop.pre(self.s,tool(p,'cop_send',dict(self.args,mode=action),wrapped))
                    self.assertEqual(r['decision'],'allow' if allowed else 'deny')
        wrong = cop.pre(self.s,tool(p,'codex_start_task',dict(parent_conversation_id='b')))
        self.assertEqual(wrong['decision'],'deny')
        stale = cop.pre(self.s,tool(p,'codex_ask',{}))['overwrite']
        self.submit('/cop-off')
        self.assertTrue(dispatch('codex_ask',stale)['isError'])
        self.assertTrue(dispatch('codex_task_status',{})['ok'])

    def test_no_automatic_answer_after_switch(self):
        self.submit('/cop-dsh 调查')
        req = self.engine.send('a',self.args)['id']
        run = self.host.runs[req]
        run.update(state='waiting',question=question())
        self.engine.step(req)
        answers = [dict(id='item',choose=[1])]
        self.engine.answer('a',req,'q1',answers,'agy',True)
        self.submit('/cop-off')
        run.update(state='waiting',question=question('q2'))
        self.engine.step(req)
        self.assertEqual(self.s.take('a')['kind'],'question')
        with self.assertRaises(Refused):
            self.engine.answer('a',req,'q2',answers,'agy')
        self.assertEqual(self.host.count('answer'),1)
        self.assertEqual(self.engine.status('a',req)['state'],'waiting')

    def test_off_does_not_release_write_scope(self):
        self.submit('/cop-dsh 开发')
        args = dict(self.args,mode='develop',authority='file',duo=True)
        req = self.engine.send('a',args)['id']
        self.submit('/cop-off')
        self.submit('/cop-dsh 开发','b')
        with self.assertRaises(Refused):
            self.engine.send('b',args)
        self.assertEqual(self.host.count('cancel'),0)
        self.host.runs[req].update(state='completed',final_text='DONE file:1')
        self.engine.step(req)
        e = self.s.take('a')
        self.assertEqual(e['req'],req)
        self.assertFalse(self.s.take('a'))
        with self.assertRaises(Refused):
            self.s.acknowledge('a',e['eid'],'rework')
        self.s.acknowledge('a',e['eid'],'received')

    def test_storage_failure_and_expiration(self):
        p = self.submit('/cop-team 调查')
        params = cop.pre(self.s,tool(p,'cop_send',self.args))['overwrite']
        self.s.db.execute('UPDATE tickets SET expires=0')
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_send',arguments={**self.args,**params}))
        original = Mock()
        server = SimpleNamespace(TOOLS=[],handle_message=original)
        codex_gate.guard(server)
        with patch.object(codex_gate,'Store',side_effect=OSError):
            denied = server.handle_message(None,dict(method='tools/call',params=dict(name='codex_ask',arguments={})))
        self.assertTrue(denied['isError'])
        original.assert_not_called()

    def test_fallbacks_and_readers(self):
        p = self.submit('hello')
        for name in ['invoke_subagent','send_message','manage_subagents','mcp_dsh_baton_dsh_send',
                     'mcp_codex_codex_start_task']:
            self.assertEqual(cop.pre(self.s,tool(p,name,{}))['decision'],'deny')
        for cmd in ['codex exec work','& "C:/bin/agy.exe" -p run','node scripts/bridge.mjs','dsh run',
                    '& "C:/Program Files/bin/dsh-baton.exe" run','git status; C:/bin/codex.exe exec work']:
            self.assertEqual(cop.pre(self.s,tool(p,'run_command',dict(CommandLine=cmd)))['decision'],'deny')
        for name in ['cop_cancel','cop_status','cop_next','cop_mode','cop_question']:
            self.assertEqual(cop.pre(self.s,tool(p,name,{}))['decision'],'allow')
        for cmd in ['git status','rg codex .','Get-Content scripts/bridge.mjs','python cop.py watch abc',
                    r"Get-ChildItem 'C:\mcp'; if (Test-Path 'C:\mcp\dsh-baton') { Get-ChildItem 'C:\mcp\dsh-baton' }; git status"]:
            self.assertEqual(cop.pre(self.s,tool(p,'run_command',dict(CommandLine=cmd))),{})

    def test_compaction_restores_mode_and_preserves_tasks(self):
        p = self.submit('/cop-dsh 调查')
        req = self.engine.send('a',self.args)['id']
        stale = cop.pre(self.s,tool(p,'cop_send',self.args,True))['overwrite']['Arguments']
        checkpoint(self.root,'a',self.index)
        self.index += 2
        p_after = turn(self.root,'a','开始 Phase 1',self.index,slash=False)
        self.index += 2
        res = modes.invoke(self.s,p_after)
        self.assertIn('COP 已确认 AGY＋DSH',str(res))
        self.assertIn('#cop cop_status',str(res))
        self.assertEqual(modes.invoke(self.s,p_after),{})
        self.assertEqual(self.s.mode('a')['mode'],'dsh')
        self.assertEqual(self.s.mode('a')['version'],1)
        self.assertEqual(cop.pre(self.s,tool(p_after,'cop_send',self.args))['decision'],'allow')
        self.assertEqual(cop.pre(self.s,tool(p_after,'codex_ask',{}))['decision'],'deny')
        with self.assertRaises(Refused):
            cop.call(self.engine,dict(name='cop_send',arguments=stale))
        self.assertEqual(self.host.count('cancel'),0)
        self.assertEqual(cop.pre(self.s,tool(p_after,'cop_status',dict(req=req)))['decision'],'allow')
        p_next = turn(self.root,'a','继续本地处理',self.index,slash=False)
        self.index += 2
        self.assertEqual(modes.invoke(self.s,p_next),{})

        # A query after compaction is read-only and defers the guide to the next task.
        self.submit('/cop-team 调查')
        checkpoint(self.root,'a',self.index)
        self.index += 2
        q = turn(self.root,'a','/cop',self.index)
        self.index += 2
        q_res = modes.invoke(self.s,q)
        self.assertNotIn('playbooks',str(q_res))
        self.assertIn('AGY＋Codex＋DSH',str(q_res))
        self.assertEqual(self.s.mode('a')['mode'],'team')
        self.assertEqual(cop.pre(self.s,tool(q,'codex_ask',{}))['decision'],'deny')
        follow = turn(self.root,'a','继续',self.index,slash=False)
        self.index += 2
        self.assertIn('COP 已确认 AGY＋Codex＋DSH',str(modes.invoke(self.s,follow)))

        self.submit('/cop-dsh 调查')
        checkpoint(self.root,'a',self.index)
        self.index += 2
        bad = turn(self.root,'a','/cop-dsh /cop-team',self.index)
        self.index += 2
        self.assertIn('本次未切换',str(modes.invoke(self.s,bad)))
        self.assertEqual(self.s.mode('a')['mode'],'dsh')
        self.assertTrue(self.s.mode('a')['blocked'])

        # Compaction when already off keeps zero injection.
        checkpoint(self.root,'b',0)
        self.assertEqual(modes.invoke(self.s,turn(self.root,'b','普通消息',1,slash=False)),{})

    def test_compaction_detected_across_large_tail(self):
        self.submit('/cop-dsh 调查')
        checkpoint(self.root,'a',self.index)
        self.index += 1
        filler(self.root,'a',self.index,650*1024)
        self.index += 1
        filler(self.root,'a',self.index,650*1024)
        self.index += 1
        p = turn(self.root,'a','继续',self.index,slash=False)
        res = modes.invoke(self.s,p)
        self.assertIn('COP 已确认 AGY＋DSH',str(res))
        self.assertEqual(self.s.mode('a')['mode'],'dsh')

    def test_mid_task_compaction_once_without_replaying_slash(self):
        p = self.submit('/cop-team 检查')
        before = self.s.mode('a')
        for index in (3,7):
            checkpoint(self.root,'a',index)
            mid = dict(p,invocationNum=index,initialNumSteps=index+1)
            self.assertEqual(modes.invoke(self.s,dict(mid,rootConversationId='b')),{})
            self.assertIn('COP 已确认 AGY＋Codex＋DSH',str(modes.invoke(self.s,mid)))
            self.assertEqual(modes.invoke(self.s,mid),{})
            filler(self.root,'a',index+1,10)
            self.assertEqual(modes.invoke(self.s,dict(mid,invocationNum=0,initialNumSteps=index+2)),{})
            self.assertEqual(self.s.mode('a'),before)
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',9,slash=False)),{})

    def test_checkpoint_between_first_task_and_hook(self):
        self.submit('/cop-dsh')
        task = turn(self.root,'a','查入口',2,slash=False)
        checkpoint(self.root,'a',3)
        mid = dict(task,initialNumSteps=4)
        self.assertIn('COP 已确认 AGY＋DSH',str(modes.invoke(self.s,mid)))
        self.assertTrue(self.s.mode('a')['blocked'])
        self.assertEqual(cop.pre(self.s,tool(mid,'cop_send',self.args))['decision'],'allow')
        self.assertEqual(modes.invoke(self.s,mid),{})
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',5,slash=False)),{})

    def test_session_start_only_invalidates_matching_active_guide(self):
        p = self.submit('/cop-team 开发')
        start = dict(p,hookEventName='SessionStart')
        self.assertEqual(modes.invoke(self.s,dict(start,artifactDirectoryPath='bad')),{})
        self.assertEqual(modes.invoke(self.s,dict(start,rootConversationId='other')),{})
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',2,slash=False)),{})
        for _ in range(2):
            self.assertEqual(modes.invoke(self.s,start),{})
        self.assertIn('COP 已确认 AGY＋Codex＋DSH',str(modes.invoke(self.s,turn(self.root,'a','继续',4,slash=False))))
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',6,slash=False)),{})
        self.assertEqual(modes.invoke(self.s,start),{})
        off = turn(self.root,'a','/cop-off',8)
        self.assertNotIn('playbooks',str(modes.invoke(self.s,off)))
        self.assertEqual(modes.invoke(self.s,start),{})
        checkpoint(self.root,'a',9)
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',10,slash=False)),{})
        self.assertEqual(self.s.mode('a')['mode'],'off')

    def test_system_restart_and_manual_compaction(self):
        p = self.submit('/cop-dsh 调查')
        path = Path(p['transcriptPath'])
        def notice(index,source):
            record = dict(step_index=index,type='SYSTEM_MESSAGE',source=source,status='DONE',
                content='<SYSTEM_MESSAGE>\n[Message] timestamp=2026-12-19T02:41:25Z sender=system '
                        'priority=MESSAGE_PRIORITY_LOW content=[Notice] All your subagents and '
                        'background tasks have been stopped due to server restart.\n</SYSTEM_MESSAGE>')
            with path.open('a',encoding='utf8') as f:
                print(json.dumps(record),file=f)
        notice(1,'MODEL')
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',2,slash=False)),{})
        notice(3,'SYSTEM')
        self.assertIn('COP 已确认 AGY＋DSH',str(modes.invoke(self.s,turn(self.root,'a','继续',4,slash=False))))
        compact = turn(self.root,'a','/compact ',5,slash=False)
        self.assertEqual(modes.invoke(self.s,compact),{})
        self.assertEqual(cop.pre(self.s,tool(compact,'cop_send',self.args))['decision'],'deny')
        notice(6,'SYSTEM')
        checkpoint(self.root,'a',7)
        self.assertEqual(modes.invoke(self.s,dict(compact,initialNumSteps=8)),{})
        self.assertIn('COP 已确认 AGY＋DSH',str(modes.invoke(self.s,turn(self.root,'a','继续',8,slash=False))))
        self.assertEqual(modes.invoke(self.s,turn(self.root,'a','继续',9,slash=False)),{})

    def test_api_error_retry_reusing_step_index(self):
        skill = modes.SKILLS/'cop-dsh/SKILL.md'
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(seconds=30)).isoformat()
        t1 = (now - timedelta(seconds=5)).isoformat()
        t2 = (now - timedelta(seconds=3)).isoformat()
        t3 = (now - timedelta(seconds=1)).isoformat()
        t4 = now.isoformat()

        # Attempt 1 succeeds in hook, then API fails and AGY retries reusing step_index=358.
        p0 = turn(self.root,'a','/cop-dsh ',358,desktop=skill,created=t0)
        r0 = modes.invoke(self.s,p0)
        self.assertIn('COP 已切换为 AGY＋DSH',str(r0))
        self.assertIn('只回复这一行状态',str(r0))
        # Exact duplicate delivery must still be ignored.
        self.assertEqual(modes.invoke(self.s,p0),{})
        # Expired retry at same step must be ignored.
        p_old = turn(self.root,'a','/cop-dsh ',358,desktop=skill,created='2000-01-01T00:00:00Z')
        self.assertEqual(modes.invoke(self.s,p_old),{})
        # Live retry at same step_index with newer created_at must re-confirm.
        p1 = turn(self.root,'a','/cop-dsh ',358,desktop=skill,created=t1)
        r1 = modes.invoke(self.s,p1)
        self.assertIn('COP 已切换为 AGY＋DSH',str(r1))
        self.assertIn('只回复这一行状态',str(r1))
        self.assertEqual(self.s.mode('a')['version'],2)

        # First task turn emits guidance; API-EOF retry of that same step re-emits guidance.
        task0 = turn(self.root,'a','开始 Phase 1',360,desktop=skill,slash=False,created=t2)
        g0 = modes.invoke(self.s,task0)
        self.assertIn('COP 已确认 AGY＋DSH',str(g0))
        task1 = turn(self.root,'a','开始 Phase 1',360,desktop=skill,slash=False,created=t3)
        g1 = modes.invoke(self.s,task1)
        self.assertIn('COP 已确认 AGY＋DSH',str(g1))

        # Rolling back the switch step itself into a plain message resets mode to off.
        edited = turn(self.root,'a','算了自己做',358,desktop=skill,slash=False,created=t4)
        modes.invoke(self.s,edited)
        self.assertEqual(self.s.mode('a')['mode'],'off')

    def test_stale_last_user_input_on_non_user_tail_is_silent(self):
        p = self.submit('/cop-team 握手测试')
        self.assertEqual(self.s.mode('a')['mode'],'team')
        # Simulate AGY firing PreInvocation when tail is PLANNER_RESPONSE (e.g. queued user message).
        step_idx = p['initialNumSteps']
        filler(self.root,'a',step_idx,10)
        stale_payload = {**p,'initialNumSteps':step_idx+1}
        self.assertEqual(modes.invoke(self.s,stale_payload),{})
        # A forged different /cop command on a non-user tail must still be rejected.
        forged = {**stale_payload,'lastUserInput':'/cop-dsh 伪造'}
        self.assertIn('未核实本次 COP 命令',str(modes.invoke(self.s,forged)))
        self.assertEqual(self.s.mode('a')['mode'],'team')

    def test_pretool_sync_preserves_mode_and_defers_guide(self):
        # Active team mode, then a queued follow-up message misses PreInvocation.
        self.submit('/cop-team 调查')
        missed = turn(self.root,'a','继续修复吧',self.index,slash=False)
        self.index += 2
        filler(self.root,'a',self.index,10)
        self.index += 2
        self.assertEqual(cop.pre(self.s,tool(missed,'codex_start_task',dict(prompt='hi')))['decision'],'allow')
        self.assertEqual(self.s.mode('a')['step'],missed['initialNumSteps']-1)
        # Queued /cop-off that missed PreInvocation must NOT be auto-synced for dispatch.
        missed_off = turn(self.root,'a','/cop-off',self.index)
        self.index += 2
        self.assertEqual(cop.pre(self.s,tool(missed_off,'codex_start_task',dict(prompt='hi')))['decision'],'deny')
        modes.invoke(self.s,missed_off)
        self.assertEqual(self.s.mode('a')['mode'],'off')
        self.submit('/cop-team 调查')
        # A missed ordinary task can sync and the next invocation restores the guide.
        checkpoint(self.root,'a',self.index)
        self.index += 2
        after_compact = turn(self.root,'a','压缩后继续',self.index,slash=False)
        self.index += 2
        allowed = cop.pre(self.s,tool(after_compact,'codex_start_task',dict(prompt='hi')))
        self.assertEqual(allowed['decision'],'allow')
        self.assertEqual(self.s.mode('a')['mode'],'team')
        filler(self.root,'a',self.index,10)
        self.index += 2
        mid = dict(after_compact,invocationNum=1)
        self.assertIn('COP 已确认 AGY＋Codex＋DSH',str(modes.invoke(self.s,mid)))
        self.assertEqual(modes.invoke(self.s,mid),{})
        self.submit('/cop-off')
        # Off mode can never be enabled by PreToolUse sync.
        plain = turn(self.root,'a','继续',self.index,slash=False)
        self.assertEqual(cop.pre(self.s,tool(plain,'codex_start_task',dict(prompt='hi')))['decision'],'deny')

    def test_legacy_schema_migration(self):
        legacy_dir = self.root/'legacy'
        legacy_dir.mkdir()
        con = sqlite3.connect(legacy_dir/'direct.sqlite3')
        con.executescript("""
        CREATE TABLE guidance(owner TEXT PRIMARY KEY, version INTEGER NOT NULL);
        CREATE TABLE modes(owner TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('off','dsh','team')),
          version INTEGER NOT NULL, step INTEGER NOT NULL, prompt_hash TEXT NOT NULL, blocked INTEGER NOT NULL);
        INSERT INTO modes VALUES('legacy','dsh',1,358,'hash',1);
        INSERT INTO guidance VALUES('legacy',1);
        """)
        con.commit()
        con.close()
        migrated = Store(legacy_dir)
        try:
            row = migrated.mode('legacy')
            self.assertEqual(row['mode'],'dsh')
            self.assertEqual(row['step'],358)
            self.assertEqual(row['created_at'],0.0)
            self.assertEqual(row['switch_step'],-1)
            guide = migrated.one('SELECT version, step FROM guidance WHERE owner=?','legacy')
            self.assertEqual(tuple(guide),(1,-1))
        finally:
            migrated.db.close()
