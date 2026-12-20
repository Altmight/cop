"""Version-locked, additive patch. Never modify an npm hardlink in place."""
from pathlib import Path
import hashlib

UPSTREAM = 'fa447c3624c056f7ca4d9bbe3557291e2d0879940ee5787a497abf741920296d'


def build(original):
    if hashlib.sha256(original).hexdigest() != UPSTREAM:
        raise ValueError("Expected verified dsh-baton-host 0.6.23. No patch for this build.")
    code = original.decode()
    replacements = [
        ("sender, model, reasoning_effort, team }) {",
         "sender, model, reasoning_effort, team }, cop = null) {"),
        ("    remember(run)\n    // Harness answers",
         "    if (cop) run.copId = cop.id\n    remember(run)\n"
         "    if (cop) { writeRunFile(run); cop.bind(run) }\n    // Harness answers"),
        ("    if (!runs.length || approvalsMode()",
         "    if (runs.some(r => r.copId)) return next()\n    if (!runs.length || approvalsMode()"),
        ("  const methods = {\n",
         "  const methods = {\n    ...copExtension({ fs, path, crypto, store, send, getRun, "
         "publicRun, wait, cancel, activity, answerQuestion, activeRunsFor, approvalsMode }),\n"),
    ]
    for before, after in replacements:
        if code.count(before) != 1:
            raise ValueError("Unexpected host layout: " + before)
        code = code.replace(before, after)
    extra = Path(__file__).with_name('extension.mjs').read_text(encoding='utf8')
    return (code + '\n' + extra.replace('export function copExtension', 'function copExtension')).encode()
