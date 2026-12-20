import { test } from 'node:test'
import assert from 'node:assert/strict'
import os from 'node:os'
import fs from 'node:fs'
import crypto from 'node:crypto'
import path from 'node:path'
import { copExtension } from '../baton/extension.mjs'

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'cop-test-'))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  let sent = 0, answered = 0
  const runs = new Map()
  const args = { request_id:'b'.repeat(32),cwd:root,message:'/codex-handoff-reply\n测试' }
  const host = {
    fs,path,crypto,store:{dir:path.join(root,'host-runs'),enabled:true},
    approvalsMode:()=> 'allow',
    send:async ({sender},cop)=>{
      sent++
      const run = {id:'hrun-1',sessionId:'s1',sender,copId:cop.id,state:'running'}
      runs.set(run.id,run)
      await new Promise(resolve=>setImmediate(resolve))
      cop.bind(run)
      return host.publicRun(run)
    },
    publicRun:r=>({run_id:r.id,session_id:r.sessionId,state:r.state,
      recent_events:['private'],superseded_by:'hidden',human_interjections:['private']}),
    getRun:id=>runs.get(id), answerQuestion:()=>{ answered++;return {submitted:true} }
  }
  const api = copExtension(host)
  return {host,api,args,runs,count:()=>[sent,answered]}
}

test('reservation survives races, lost reply and restart, scoped by exact request',async t=>{
  const {host,api,args,count,runs}=fixture(t)
  const results = await Promise.allSettled([api.cop_send(args),api.cop_send(args)])
  assert.deepEqual(results.map(r=>r.status),['fulfilled','rejected'])
  assert.equal(api.cop_probe().approvals,'harness')
  assert.deepEqual(await copExtension(host).cop_send(args),{run_id:'hrun-1',session_id:'s1',state:'running'})
  assert.equal(api.cop_lookup(args).run_id,'hrun-1')
  await assert.rejects(api.cop_send({...args,message:args.message+'x'}),/CONFLICT/)
  assert.throws(()=>api.cop_lookup({...args,run_id:'hrun-2'}))
  runs.get('hrun-1').sender='codex'
  assert.throws(()=>api.cop_lookup(args),/OWNER/)
  assert.deepEqual(count(),[1,0])
})

test('no retry when host died before a trustworthy mapping',async t=>{
  const {host,args}=fixture(t)
  let sent=0
  host.send=async()=>{sent++;throw Error('lost')}
  await assert.rejects(copExtension(host).cop_send(args))
  await assert.rejects(copExtension(host).cop_send(args),/UNRESOLVED/)
  assert.equal(sent,1)
})

test('question changed, another answer won, item changed, duplicate',async t=>{
  const {api,args,count,runs}=fixture(t)
  await api.cop_send(args)
  const r=runs.get('hrun-1')
  r.state='waiting'
  r.question={question_id:'q2',questions:[{id:'x',options:[1,2]}]}
  const answer={...args,question_id:'q2',answers:[{id:'x',choose:[1]}],expected:r.question}
  assert.throws(()=>api.cop_answer({...answer,question_id:'q1'}))
  assert.throws(()=>api.cop_answer({...answer,expected:{...r.question,questions:[]}}))
  assert.throws(()=>api.cop_answer({...answer,answers:[{id:'y'}]}))
  assert.equal(api.cop_answer(answer).submitted,true)
  assert.throws(()=>api.cop_answer(answer))
  assert.deepEqual(count(),[1,1])
})
