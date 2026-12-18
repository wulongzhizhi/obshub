"""Round-robin collector for dev02's existing per-file tasks and FD supervisor."""
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import platform
import signal
import socket
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

import collector
from multiline_record import FramingHold, read_group
from legacy_guard import broker_open

STATE = Path('/handoff')
READ_ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error, http.client.HTTPException)
ORIGINAL_OPEN = collector.open_local
ORIGINAL_PARSE = collector.parse_line


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def log(kind, **fields):
    print(json.dumps(dict(kind=kind, at=time.time(), **fields), separators=(',', ':')), flush=True)


def cursor(db, tid, path):
    row = db.execute('select file_id,pos from file_offsets where task_id=? and path=?', (tid,path)).fetchone()
    short = db.execute('select file_id,pos from offsets where task_id=?', (tid,)).fetchone()
    if row is None or row != short:
        raise ValueError('legacy cursor records differ')
    return row


def matching(task, row):
    marker = r'^\d{4}-\d{2}-\d{2}' if row['task'] in (7,8,9,10) else ''
    return (task['path'] == row['path'] and (task.get('start_pattern') or '') == marker
            and task['format'] == ('json' if row['task'] == 18 else 'raw')
            and bool(task.get('template_id')) == bool(marker))


class Engine:
    def __init__(self, db, sources, post, state=STATE):
        self.db = db
        self.post = post
        self.sources = {r['new_task_id']:r for r in sources}
        self.state = state
        self.due = {}
        self.failures = {}
        self.previous = None
        self.closed = {}
        if len(self.sources) != len(sources):
            raise ValueError('duplicate mapped task')
        self.db.execute('''create table if not exists agent_v002_pending(
            task_id integer primary key, path text not null, fid text not null,
            start integer not null, end integer not null, body blob not null)''')
        self.db.execute('''create table if not exists agent_v002_framing_holds(
            task_id integer, fid text, start integer, reason text, observed_end integer, first_seen integer,
            primary key(task_id,fid,start,reason))''')

    def read(self, task):
        row = self.sources[task['id']]
        if not matching(task, row):
            raise ValueError('unapproved path or parser')
        tid, path = task['id'], row['path']
        key, pos = cursor(self.db, tid, path)

        def trusted_open(name, explicit, dirs):
            if name != path:
                raise ValueError('source path changed')
            endpoint = self.state/'rotate.sock'
            if endpoint.is_socket():
                return broker_open(endpoint,row,self.db)
            handle, st, actual = ORIGINAL_OPEN(path, {Path(path)}, set())
            fid = '%d:%d' % (st.st_dev,st.st_ino)
            if actual != Path(path) or not (fid == key == row['file_id'] and row['offset'] <= pos <= st.st_size):
                handle.close()
                raise ValueError('FD supervisor unavailable and original bind cannot safely resume')
            return handle, st, actual

        def parse(raw, fmt, actual):
            if row['task'] != 18:
                return ORIGINAL_PARSE(raw, fmt, actual)
            env = json.loads(raw)
            if not isinstance(env,dict) or not isinstance(env.get('log'),str):
                raise ValueError('invalid Docker envelope')
            fields = dict(env, source_path=str(actual))
            return dict(message=env['log'].rstrip('\n'),ts=env['time'],
                        level='WARN' if env.get('stream')=='stderr' else 'INFO',fields=fields)

        # The archived collector uses module functions for opening and parsing. This
        # single-threaded dispatcher scopes both substitutions to the current file.
        collector.open_local, collector.parse_line = trusted_open, parse
        try:
            if tid==1 and task.get('template_format')=='raw' and task.get('start_pattern') and row['task']==7:
                found=read_group(task,row,self.db,trusted_open,self.closed)
            else:
                found = collector.read_batch(task,self.db,{Path(path)},set())
        finally:
            collector.open_local, collector.parse_line = ORIGINAL_OPEN, ORIGINAL_PARSE
        if not found:
            return None
        payload, fid, end = found
        position = cursor(self.db, tid, path)
        start = payload['diagnostic']['offset_start']
        if position != (fid,start) or not start < end:
            raise ValueError('source or cursor changed while reading')
        # A growing file may serve bytes appended after read_batch's initial fstat.
        payload['diagnostic']['file_size']=max(end,payload['diagnostic']['file_size'])
        with self.db:
            self.db.execute('insert into agent_v002_pending values(?,?,?,?,?,?)',
                            (tid,path,fid,start,end,encode(payload)))
        return path,fid,start,end,payload

    def step(self, task):
        tid = task['id']
        saved = self.db.execute('select path,fid,start,end,body from agent_v002_pending where task_id=?',(tid,)).fetchone()
        if saved:
            path, fid, start, end, body = saved
            payload = json.loads(body)
            diag=payload['diagnostic']
            if (diag['path'],diag['offset_start'],diag['offset_end'])!=(path,start,end):
                raise ValueError('saved diagnostic differs from cursor')
            if diag['file_size']<end:
                # The server rejects this diagnostic before processing events. This
                # repair retains the original event array, source range, and receipt ID.
                diag['file_size']=end
                with self.db:
                    repaired=self.db.execute('update agent_v002_pending set body=? where task_id=? and body=?',
                                             (encode(payload),tid,body)).rowcount
                    if repaired!=1:raise ValueError('pending batch changed before repair')
        else:
            result = self.read(task)
            if result is None:
                return False
            path,fid,start,end,payload = result
        if path != task['path'] or cursor(self.db,tid,path) != (fid,start):
            raise ValueError('pending batch no longer matches approved cursor')
        reply = self.post('agent-batch',payload)
        n = len(payload['events'])
        if not isinstance(reply,dict) or any(type(reply.get(k)) is not int for k in ('input_lines','accepted','sampled','rejected')):
            raise ValueError('invalid response counters')
        if (type(reply.get('duplicate')) is not bool or reply['input_lines']!=n or reply['sampled'] or reply['rejected']
                or reply['accepted']<0 or ((not task.get('template_id') or 'physical_lines' in payload['diagnostic'])
                                          and reply['accepted']!=n)):
            raise ValueError('incomplete receipt; cursor held')
        with self.db:
            n1=self.db.execute('update file_offsets set pos=? where task_id=? and path=? and file_id=? and pos=?',
                               (end,tid,path,fid,start)).rowcount
            n2=self.db.execute('update offsets set pos=? where task_id=? and file_id=? and pos=?',
                               (end,tid,fid,start)).rowcount
            if n1!=1 or n2!=1:
                raise ValueError('cursor changed before commit')
            self.db.execute('delete from agent_v002_pending where task_id=?',(tid,))
        diag=payload['diagnostic']
        log('ack',task=tid,fid=fid,start=start,end=end,lines=n,accepted=reply['accepted'],
            batch_id=payload['batch_id'],duplicate=reply['duplicate'],
            **{k:diag[k] for k in ('physical_lines','context_bytes') if k in diag})
        return True

    def cycle(self, tasks, stop):
        progressed = False
        for task in tasks:
            if stop.is_set():
                break
            tid = task['id']
            if self.due.get(tid,0)>time.monotonic():
                continue
            try:
                if self.step(task):
                    progressed=True
                    self.due.pop(tid,None)
                else:
                    self.due[tid]=time.monotonic()+0.4
                self.failures.pop(tid,None)
            except READ_ERRORS as exc:
                if isinstance(exc,FramingHold):
                    with self.db:
                        self.db.execute('insert or ignore into agent_v002_framing_holds values(?,?,?,?,?,?)',
                            (tid,exc.identity,exc.start,exc.reason,exc.end,int(time.time())))
                delay=min(5,2*self.failures.get(tid,0.1))
                self.failures[tid]=delay
                self.due[tid]=time.monotonic()+delay
                log('hold',task=tid,failure=type(exc).__name__,retry_s=delay,
                    **({'reason':exc.reason,'source_offset':exc.start} if isinstance(exc,FramingHold) else {}))
        return progressed

    def run(self,stop,aid):
        tasks=[]
        heartbeat_due=0
        while not stop.is_set():
            if time.monotonic()>=heartbeat_due:
                try:
                    metrics,self.previous=collector.metrics(self.previous)
                    r=self.post('agent-heartbeat',dict(version='rd-dev02-burst/0.002',host=socket.gethostname(),
                          os_name=platform.system(),os_release=platform.release(),metrics=metrics,
                          processes=collector.process_snapshot(())))
                    if r.get('agent_id')!=aid:
                        raise ValueError('heartbeat identity mismatch')
                    tasks=[]
                    for t in r['tasks']:
                        row=self.sources.get(t['id'])
                        if row is None: continue
                        if matching(t,row):
                            tasks.append(t)
                        else: log('held_parser',task=t['id'])
                    heartbeat_due=time.monotonic()+5
                    log('heartbeat',agent=aid,tasks=len(tasks))
                except READ_ERRORS as exc:
                    tasks=[]
                    heartbeat_due=time.monotonic()+1
                    log('heartbeat_hold',error=type(exc).__name__)
            progressed=False
            for _ in range(8):
                if time.monotonic()>=heartbeat_due or stop.is_set(): break
                progressed=self.cycle(tasks,stop)
                if not progressed: break
            stop.wait(.005 if progressed else .1)


def main():
    os.umask(0o077)
    ident=json.loads((STATE/'identity.json').read_bytes())
    rows=json.loads((STATE/'mapping.json').read_bytes())
    base=collector.base_url(ident['base_url'])
    auth={k:ident[k] for k in ('agent_id','token')}
    http=urllib.request.build_opener(urllib.request.ProxyHandler({}),collector.NoRedirect())
    stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:stop.set())
    with (STATE/'dev02-v002.lock').open('a') as lock, contextlib.closing(sqlite3.connect(
         'file:%s?mode=rw'%(STATE/'offsets.sqlite3'),uri=True,timeout=5)) as db:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db.execute('pragma synchronous=full')
        Engine(db,rows,lambda route,body:collector.post(http,base,route,auth,body)).run(stop,auth['agent_id'])
    return 0
