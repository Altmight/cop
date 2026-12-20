"""Durable inbox for AGY direct dispatch. Never queries the Codex queue."""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DATA = Path.home() / '.gemini' / 'cop'
OPEN = "('sending','unknown','running','waiting','cancelling')"


class Refused(ValueError):
    pass


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def uid():
    return secrets.token_hex(16)


def overlap(a, b):
    x, y = Path(a), Path(b)
    return x == y or x in y.parents or y in x.parents


@contextmanager
def exclusive(path):
    """The OS releases the lock on process death, including unclean shutdown."""
    with path.open('a+b') as f:
        f.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


class Store:
    def __init__(self, root=DATA):
        root.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.root = root
        self.db = sqlite3.connect(root / 'direct.sqlite3', timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS channels(
          owner TEXT PRIMARY KEY, token TEXT UNIQUE, signalled REAL DEFAULT 0, watching REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS tickets(
          ticket TEXT PRIMARY KEY, owner TEXT, tool TEXT, expires REAL);
        CREATE TABLE IF NOT EXISTS local_calls(
          ticket TEXT PRIMARY KEY REFERENCES tickets ON DELETE CASCADE, args TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS guidance(
          owner TEXT PRIMARY KEY, version INTEGER NOT NULL, step INTEGER NOT NULL DEFAULT -1);
        CREATE TABLE IF NOT EXISTS modes(
          owner TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('off','dsh','team')),
          version INTEGER NOT NULL, step INTEGER NOT NULL, prompt_hash TEXT NOT NULL,
          blocked INTEGER NOT NULL, created_at REAL NOT NULL DEFAULT 0,
          switch_step INTEGER NOT NULL DEFAULT -1);
        CREATE TABLE IF NOT EXISTS grants(
          ticket TEXT PRIMARY KEY REFERENCES tickets ON DELETE CASCADE,
          version INTEGER NOT NULL, step INTEGER NOT NULL, fingerprint TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(
          id TEXT PRIMARY KEY, owner TEXT REFERENCES channels, issuer TEXT DEFAULT 'agy-direct',
          cwd TEXT, task TEXT, rev INTEGER, attempt INTEGER, mode TEXT, fingerprint TEXT,
          baseline TEXT, state TEXT, run_id TEXT UNIQUE, session_id TEXT,
          cursor INTEGER DEFAULT 0, question TEXT, held INTEGER DEFAULT 0, old INTEGER DEFAULT 0,
          touched REAL, lost INTEGER DEFAULT 0, cancel_pending INTEGER DEFAULT 0,
          UNIQUE(owner,cwd,task,rev,attempt));
        CREATE TABLE IF NOT EXISTS dispatch_modes(
          req TEXT PRIMARY KEY REFERENCES tasks, version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, eid TEXT UNIQUE, req TEXT REFERENCES tasks,
          kind TEXT, version TEXT, body TEXT, claimed REAL, received REAL, outcome TEXT,
          UNIQUE(req,kind,version));
        CREATE TABLE IF NOT EXISTS choices(
          req TEXT REFERENCES tasks, fingerprint TEXT, answer TEXT, source TEXT,
          PRIMARY KEY(req,fingerprint));
        """)
        if ({'created_at','switch_step'} - {r['name'] for r in self.db.execute('PRAGMA table_info(modes)')}
                or 'step' not in {r['name'] for r in self.db.execute('PRAGMA table_info(guidance)')}):
            with self.tx() as db:
                mcols = {r['name'] for r in db.execute('PRAGMA table_info(modes)')}
                if 'created_at' not in mcols:
                    db.execute('ALTER TABLE modes ADD COLUMN created_at REAL NOT NULL DEFAULT 0')
                if 'switch_step' not in mcols:
                    db.execute('ALTER TABLE modes ADD COLUMN switch_step INTEGER NOT NULL DEFAULT -1')
                gcols = {r['name'] for r in db.execute('PRAGMA table_info(guidance)')}
                if 'step' not in gcols:
                    db.execute('ALTER TABLE guidance ADD COLUMN step INTEGER NOT NULL DEFAULT -1')

    @contextmanager
    def tx(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield self.db
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def one(self, query, *args):
        return self.db.execute(query, args).fetchone()

    def owned(self, owner, req):
        row = self.one('SELECT * FROM tasks WHERE owner=? AND id=?', owner, req)
        if not row:
            raise Refused('本会话无此直派任务')
        return row

    def channel(self, owner):
        return self.one('SELECT * FROM channels WHERE owner=?', owner)

    def mode(self, owner):
        row = self.one('SELECT * FROM modes WHERE owner=?',owner)
        return dict(row) if row else dict(
            mode='off',version=0,step=-1,prompt_hash='',blocked=True,created_at=0.0,switch_step=-1)

    def authorize(self, owner, operation, grant=None):
        state = self.mode(owner)
        if (self.root/'paused').exists():
            raise Refused('正在交还等待权，暂停新派单')
        if (state['blocked'] or state['mode'] not in ('dsh','team')
                or operation not in ('investigate','develop','codex')
                or (operation=='develop' and state['mode']!='dsh')
                or (operation=='codex' and state['mode']!='team')):
            raise Refused('当前对话或本轮不允许这项委派，用 /cop 查看模式')
        current = (state['version'],state['step'])
        if grant is not None and grant != current:
            raise Refused('协作模式或用户输入已变更，先核对原任务')
        return current

    def reserve(self, owner, spec, baseline, grant=None):
        cwd, task, rev, attempt, mode = (spec[k] for k in ('cwd','task','rev','attempt','mode'))
        key = (owner, cwd, task)
        with self.tx() as db:
            version_id, _ = self.authorize(owner,mode,grant)
            prior = self.one('SELECT * FROM tasks WHERE owner=? AND cwd=? AND task=? '
                             'ORDER BY rev DESC,attempt DESC LIMIT 1', *key)
            if prior:
                version = (prior['rev'], prior['attempt'])
                if version == (rev, attempt):
                    if prior['fingerprint'] != digest(spec):
                        raise Refused('任务版本相同但内容冲突')
                    return prior, False
                if (rev, attempt) < version:
                    raise Refused('过期任务版本')
                if rev == version[0] and (attempt != version[1] + 1 or prior['state'] not in
                                           ('done', 'failed', 'cancelled', 'blocked')):
                    raise Refused('前次未结束或返工编号不连续')
                if rev == version[0] and not self.one(
                        "SELECT 1 FROM events WHERE req=? AND version='terminal' AND outcome='rework'",prior['id']):
                    raise Refused('先由 AGY 在上一条终态事件上记录返工决定')
                if prior['state'] in ('sending','unknown','waiting','cancelling'):
                    raise Refused('前次派发、问题或取消仍待核对')
            if (not prior or rev != prior['rev']) and attempt != 1:
                raise Refused('每版从第 1 次开始')
            for other in db.execute(f'SELECT * FROM tasks WHERE held OR state IN {OPEN}'):
                if overlap(cwd, other['cwd']) and (other['held'] or mode == 'develop'
                        or other['mode'] == 'develop' or other['state'] in ('unknown','cancelling')):
                    raise Refused('工作区存在未结束或待核对任务，保持冻结')
            db.execute('INSERT OR IGNORE INTO channels(owner,token) VALUES (?,?)', (owner, uid()))
            db.execute('UPDATE tasks SET old=1 WHERE owner=? AND cwd=? AND task=?', key)
            req = uid()
            db.execute("""INSERT INTO tasks(id,owner,cwd,task,rev,attempt,mode,fingerprint,
                       baseline,state,touched) VALUES(?,?,?,?,?,?,?,?,?,'sending',?)""",
                       (req, *key, rev, attempt, mode, digest(spec), baseline, time.time()))
            db.execute('INSERT INTO dispatch_modes VALUES(?,?)',(req,version_id))
            return self.owned(owner, req), True

    def emit(self, req, kind, version, body):
        self.db.execute('INSERT OR IGNORE INTO events(eid,req,kind,version,body) VALUES(?,?,?,?,?)',
                        (uid(),req,kind,version,body[:500]))

    def pending(self, owner, claimed=False):
        clause = '' if claimed else 'AND received IS NULL AND COALESCE(claimed,0)<?'
        args = (owner,) if claimed else (owner, time.time() - 120)
        return self.one(f"""SELECT e.*, t.task,t.rev,t.attempt,t.held,t.state,t.mode
             FROM events e JOIN tasks t ON t.id=e.req WHERE t.owner=? AND NOT t.old
             AND e.outcome IS NULL {clause} ORDER BY e.seq LIMIT 1""", *args)

    def take(self, owner, recover=False):
        with self.tx() as db:
            row = self.pending(owner, recover)
            if not row:
                return {}
            db.execute('UPDATE events SET claimed=? WHERE eid=?',(time.time(),row['eid']))
            db.execute('UPDATE channels SET signalled=0 WHERE owner=?',(owner,))
            return {k: row[k] for k in ('eid','req','task','rev','attempt','kind','version','body','held')}

    def acknowledge(self, owner, eid, action):
        with self.tx() as db:
            row = self.one("""SELECT e.*,t.old,t.held FROM events e JOIN tasks t ON t.id=e.req
                            WHERE t.owner=? AND e.eid=? AND e.claimed IS NOT NULL""",owner,eid)
            if not row or row['old'] or (row['outcome'] and row['outcome'] != action):
                raise Refused('旧版、未领取或已处理事件')
            if action == 'accepted' and (row['held'] or row['kind'] != 'completed'):
                raise Refused('当前不能验收')
            if action == 'rework':
                self.authorize(owner,self.owned(owner,row['req'])['mode'])
            if action != 'received' and row['kind'] in ('question','harness-ui'):
                raise Refused('等待问题得到实际回答')
            db.execute('UPDATE events SET received=COALESCE(received,?),outcome=? WHERE eid=?',
                       (time.time(),None if action == 'received' else action,eid))
            return {'ack':action}

    def active(self, owner=None):
        sql = f'SELECT * FROM tasks WHERE state IN {OPEN}'
        if owner is not None:
            return self.db.execute(sql + ' AND owner=? AND NOT old',(owner,)).fetchall()
        return self.db.execute(sql).fetchall()
