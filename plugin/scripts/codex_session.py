"""Self-contained per-call Codex runner inside AGY's run_command lifecycle."""
from contextlib import closing
from pathlib import Path
import signal
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_tools
import modes
import compact_return
from store import Store, Refused, digest, encode


def _wait_jobs(client, cancel_event):
    while True:
        with client._state_lock:
            jobs = getattr(client, '_jobs', {})
            running = [j for j in jobs.values() if isinstance(j, dict) and j.get('status') == 'running']
            active = getattr(client, '_active_turns', 0)
        if not running and not active:
            return
        if cancel_event.is_set():
            for job in running:
                jid = job.get('job_id')
                if jid and hasattr(client, 'cancel_task'):
                    try:
                        client.cancel_task(jid)
                    except Exception:
                        pass
            return
        time.sleep(0.2)


def _start_summary(client, fallback):
    with client._state_lock:
        jobs = getattr(client, '_jobs', {})
        job = next(iter(jobs.values()), None)
        snap = dict(job) if isinstance(job, dict) else None
    if not snap:
        return fallback
    summary = {
        k: snap[k] for k in (
            'job_id', 'status', 'thread_id', 'model',
            'reasoning_effort', 'sandbox', 'error', 'handoff_event_id', 'handoff_error'
        ) if snap.get(k) is not None
    }
    if snap.get('handoff_event_id'):
        summary['next'] = '用 #cop codex_handoff_queue {"action":"next"} 领取交付事件'
    elif isinstance(snap.get('result'), dict) and snap['result'].get('text'):
        summary['text'] = str(snap['result']['text'])[:2000]
    return {'text': encode(summary), 'isError': snap.get('status') in ('failed', 'cancelled')}


def invoke(owner, ticket, name, store=None):
    if name not in local_tools.CODEX_TOOLS:
        raise Refused('工具不匹配')
    owned_store = store is None
    s = Store() if owned_store else store
    try:
        real_owner, params = local_tools.request(s, ticket, name)
        if digest(real_owner) != digest(owner):
            raise Refused('会话不匹配')
        args = params['arguments']
        _, grant = modes.consume(s, name, args, {})
        if args.get('parent_conversation_id', real_owner) != real_owner:
            raise Refused('父会话不匹配')
        if name not in modes.CODEX_INBOX:
            s.authorize(real_owner, 'codex', grant)
    finally:
        if owned_store:
            s.db.close()
    if name in ('codex_cancel_task', 'codex_task_status'):
        raise Refused(
            'Codex 任务在当前对话的后台 run_command 内独立运行；'
            '核对请用 #cop codex_handoff_queue {"action":"status"} 或 manage_task，'
            '取消请停止对应后台任务并核对交付队列')
    server = local_tools.codex_server()
    if name=='codex_handoff_queue' and args.get('action')=='show':
        from codex_mcp.handoff_queue import HandoffQueueStore
        from codex_mcp.handoff_view import brief_event
        try:
            event = HandoffQueueStore().read_event(owner,args['event_id'])
        except ValueError as exc:
            raise Refused('本会话中没有该交付事件') from exc
        return {'text':encode(event if args.get('view')=='full' else brief_event(event)), 'isError':False}
    client = server.CodexAppServerClient()
    stop = threading.Event()
    prev = {}
    if threading.current_thread() is threading.main_thread():
        def _stop(_sig, _frame):
            stop.set()
        for sig_name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    prev[sig] = signal.signal(sig, _stop)
                except (OSError, ValueError):
                    pass
    try:
        delivery = compact_return.attach(client,args,owner) if name=='codex_start_task' else None
        result = server.handle_message(client, {'method': 'tools/call', 'params': params})
        out = {'text': result['content'][0]['text'], 'isError': result.get('isError', False)}
        if name == 'codex_start_task' and not out['isError']:
            _wait_jobs(client, stop)
            if delivery:
                try:
                    # A completed job still belongs to its original conversation
                    # after /cop-off. Do not suggest advancing a stale dispatch.
                    current = False
                    check = Store() if owned_store else s
                    try:
                        check.authorize(owner,'codex',grant)
                        current = True
                    except Refused:
                        pass
                    finally:
                        if owned_store:
                            check.db.close()
                    card = delivery.deliver(current=current)
                except (OSError,RuntimeError,ValueError,KeyError):
                    card = None
                if card:
                    return card
            return _start_summary(client, out)
        return out
    except KeyboardInterrupt:
        stop.set()
        _wait_jobs(client, stop)
        raise Refused('Codex 任务已中断，请核对交付队列')
    finally:
        for sig, handler in prev.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass
        try:
            client.shutdown()
        except Exception:
            pass
