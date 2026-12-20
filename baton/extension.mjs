// Embedded by patch.py into the verified host module. No changes to legacy RPC contracts.
// Bind before enqueueing. A durable reservation without a mapping NEVER permits another send.
export function copExtension({ fs, path, crypto, store, send, getRun, publicRun, wait, cancel,
  activity, answerQuestion, activeRunsFor, approvalsMode }) {
  const dir = path.join(path.dirname(store.dir), 'cop-requests-v1')
  function record(id) {
    if (!store.enabled || !/^[0-9a-f]{32}$/.test(id)) throw Error('COP_BAD_REQUEST')
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
    return path.join(dir, id + '.json')
  }
  function save(file, value) {
    const fd = fs.openSync(file, 'wx', 0o600)
    try {
      fs.writeFileSync(fd, JSON.stringify(value))
      fs.fsyncSync(fd)
    } finally { fs.closeSync(fd) }
  }
  function verified({ request_id, run_id }) {
    const entry = JSON.parse(fs.readFileSync(record(request_id), 'utf8'))
    if (!entry.run_id || (run_id && run_id !== entry.run_id)) throw Error('COP_UNRESOLVED')
    const run = getRun(entry.run_id)
    if (run.copId !== request_id || run.sender !== 'agy-cop' || run.sessionId !== entry.session_id)
      throw Error('COP_BAD_OWNER')
    return run
  }
  function view(data) {
    // No cross-run references, human messages, traces, model configuration or session listing.
    const keys = ['run_id', 'session_id', 'state', 'final_text', 'turn_end', 'needs_input',
      'timed_out', 'question', 'ended_at', 'stopped_by_user']
    return { ...Object.fromEntries(keys.filter(k => data[k] != null).map(k => [k, data[k]])),
      ...(data.error ? { error: 'Baton task failed' } : {}),
      ...(data.approvals_allowed?.length ? { approvals_allowed: true } : {}),
      ...(data.left_running?.length ? { left_running: true } : {}),
      ...(data.card ? { card: true } : {}) }
  }
  async function dispatch({ request_id, cwd, message }) {
    const file = record(request_id)
    if (!path.isAbsolute(cwd) || !message?.startsWith('/codex-handoff-reply\n'))
      throw Error('COP_BAD_ENVELOPE')
    const digest = crypto.createHash('sha256').update(JSON.stringify([cwd, message])).digest('hex')
    try { save(file, { digest }) }
    catch (e) {
      if (e.code !== 'EEXIST') throw e
      const old = JSON.parse(fs.readFileSync(file, 'utf8'))
      if (old.digest !== digest) throw Error('COP_CONFLICT')
      return view(publicRun(verified({ request_id }), 0))
    }
    return view(await send({ sender: 'agy-cop', cwd, message }, {
      id: request_id,
      bind(run) {
        const tmp = file + '.pending'
        save(tmp, { digest, run_id: run.id, session_id: run.sessionId })
        fs.renameSync(tmp, file)
      }
    }))
  }
  return {
    cop_probe: () => ({ protocol: 1, ready: store.enabled, isolation: 'advisory',
      approvals: 'harness', legacy_approvals: approvalsMode() }),
    cop_send: dispatch,
    cop_lookup: p => view(publicRun(verified(p), 0)),
    cop_wait: async p => view(await wait({ run_id: verified(p).id, timeout_s: 25 })),
    cop_answer(p) {
      // Synchronous check and submission, including question content and item identities.
      const run = verified(p)
      if (!run.question || run.state !== 'waiting' || run.copAnswered === p.question_id ||
          run.question.question_id !== p.question_id ||
          JSON.stringify(run.question) !== JSON.stringify(p.expected) ||
          !Array.isArray(p.answers) || p.answers.length !== run.question.questions.length ||
          !run.question.questions.every(q => !q.answered && p.answers.some(a => a.id === q.id)))
        throw Error('COP_STALE_QUESTION')
      const result = answerQuestion({ run_id: run.id, answers: p.answers })
      if (result.submitted) run.copAnswered = p.question_id
      return { submitted: result.submitted }
    },
    async cop_cancel(p) {
      const run = verified(p)
      if (activeRunsFor(run.sessionId).some(r => r.id !== run.id)) throw Error('COP_SHARED')
      if (['queued','running','waiting'].includes(run.state))
        return { busy: (await cancel({ run_id: run.id })).still_busy !== false }
      return { busy: (await activity({ session_id: run.sessionId })).busy !== false }
    },
    async cop_busy(p) {
      return { busy: (await activity({ session_id: verified(p).sessionId })).busy !== false }
    }
  }
}
