#!/usr/bin/env python3
"""YXL middleware collector with legacy LCA cursor handoff. Runtime: Python 3.6+, adjacent frozen collector.py."""
import argparse
import collections
import contextlib
import datetime
import fcntl
import glob
import hashlib
import http.client
import json
import os
import re
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import collector
import handoff_fds

DOCKER_FILE = re.compile(r'^/data/docker/containers/([0-9a-f]{64})/\1-json\.log$')
OLD_LINK = re.compile(r'^/data/software/lca-agent/dev0[13]-docker-logs/[^/]+\.log$')
STAMP = r'^\d{4}-\d{2}-\d{2}'
FORMATS = ('raw', 'docker', 'multiline')
OLD = Path('/data/software/lca-agent/offsets.json')
SCHEMA = """
CREATE TABLE cursors(t INTEGER,path TEXT,identity TEXT,pos INTEGER,skip_fragment INTEGER,PRIMARY KEY(t,path,identity));
CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT);
CREATE TABLE pending(t INTEGER,path TEXT,identity TEXT,end_pos INTEGER,data TEXT,PRIMARY KEY(t,path,identity));
CREATE TABLE gaps(t INTEGER,path TEXT,identity TEXT,reason TEXT,start_pos INTEGER,end_pos INTEGER,seen INTEGER,
 UNIQUE(t,path,identity,reason,start_pos,end_pos));
CREATE TABLE counts(k TEXT PRIMARY KEY,n INTEGER DEFAULT 0);
"""


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def file_id(st):
    return '%s:%s' % (st.st_dev, st.st_ino)


def rules_at(directory):
    rows = json.loads((directory/'etc/rules.json').read_text())
    if not rows or len({r['old_id'] for r in rows}) != len(rows) or len({r['task_id'] for r in rows}) != len(rows):
        raise ValueError('invalid rule mapping')
    for r in rows:
        pattern = Path(r['path'])
        if not pattern.is_absolute() or '..' in pattern.parts or len(pattern.parts)<4 or '**' in str(pattern):
            raise ValueError('unscoped rule')
        if r['kind'] not in FORMATS or (r['kind']=='multiline' and r.get('start_pattern') not in (STAMP,'^# Time:')):
            raise ValueError('unsupported parser')
    return rows


def opened(source, rule, archived=False):
    source = Path(source)
    actual = source.resolve(strict=True)
    if str(source) != str(actual):
        if archived or rule['kind'] != 'docker' or not OLD_LINK.match(str(source)) or not DOCKER_FILE.match(str(actual)):
            raise ValueError('unverified-symlink')
    if rule['kind']=='docker' and not archived and not DOCKER_FILE.match(str(actual)):
        raise ValueError('invalid-docker-log-path')
    fd = os.open(str(actual), os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not os.path.samestat(st,os.stat(str(source))):
            raise ValueError('source-changed-during-open')
        if sys.platform.startswith('linux') and os.readlink('/proc/self/fd/%s'%fd)!=str(actual):
            raise ValueError('source-renamed-during-open')
        return os.fdopen(fd,'rb')
    except BaseException:
        os.close(fd)
        raise


def find_archive(source, rule, inode, identity=None):
    source = Path(source)
    if rule['kind']=='docker' and source.is_symlink():
        source=source.resolve()
    for name in sorted(glob.glob(glob.escape(str(source))+'.*')):
        if name.endswith(('.gz','.bz2','.xz','.zst','.zip')): continue
        try:
            st=os.lstat(name)
            if st.st_ino!=inode or not stat.S_ISREG(st.st_mode): continue
            f=opened(name,rule,archived=True)
            st=os.fstat(f.fileno())
            if st.st_ino==inode and (identity is None or file_id(st)==identity):return f
            f.close()
        except (OSError,ValueError):continue
    return None


def boundary(f, pos, size):
    if type(pos) is not int or not 0<=pos<=size:return False
    if not pos:return True
    f.seek(pos-1)
    return f.read(1)==b'\n'


def cutover(rules, oldfile):
    content = oldfile.read_bytes()
    prior = collections.defaultdict(list)
    for entry in json.loads(content):
        prior[(entry['task_id'],entry['file_path'])].append(entry)
    report={'time':int(time.time()),'legacy_sha256':hashlib.sha256(content).hexdigest(),
            'sources':[],'gaps':[],'rule_counts':{}}
    for r in rules:
        oldid, tid = r['old_id'],r['task_id']
        matches=sorted(glob.glob(r['path']))
        report['rule_counts'][str(oldid)]=len(matches)
        for source in matches:
            entries=prior.pop((oldid,source),[])
            old=entries[0] if len(entries)==1 else None
            with opened(source,r) as f:
                st=os.fstat(f.fileno())
                why=None
                if not old:why='ambiguous-old-cursor' if entries else 'no-old-cursor'
                elif old['file_inode']!=st.st_ino:why='old-inode-mismatch'
                elif not boundary(f,old['offset'],st.st_size):why='unverified-offset'
                if why:
                    reason='cutover-eof'
                    pos=st.st_size
                    evidence={'reason':why,'old':entries,'path':source,'task_id':tid,'old_id':oldid,
                              'current_inode':st.st_ino,'eof':pos}
                    if old and why=='old-inode-mismatch':
                        tail=find_archive(source,r,old['file_inode'])
                        if tail is not None:
                            with tail:
                                ts=os.fstat(tail.fileno())
                                if boundary(tail,old['offset'],ts.st_size):
                                    report['sources'].append(dict(task_id=tid,old_id=oldid,path=source,
                                        identity=file_id(ts),pos=old['offset'],size=ts.st_size,
                                        reason='verified-rotated-tail',skip_fragment=0))
                                    evidence['old_tail']='verified'
                        if 'old_tail' not in evidence:evidence['old_tail']='unavailable'
                    report['gaps'].append(evidence)
                else:
                    reason='verified-cursor'
                    pos=old['offset']
                report['sources'].append(dict(task_id=tid,old_id=oldid,path=source,identity=file_id(st),
                    pos=pos,size=st.st_size,reason=reason,skip_fragment=int(not boundary(f,pos,st.st_size))))
    by_old={r['old_id']:r for r in rules}
    for (oldid,path),entries in sorted(prior.items()):
        if oldid not in by_old:continue
        r=by_old[oldid]
        for old in entries:
            recovered=False
            # A stale path must still match the locally approved literal/glob before opening a sibling.
            if Path(path).match(r['path']) and len(entries)==1:
                tail=find_archive(path,r,old['file_inode'])
                if tail is not None:
                    with tail:
                        st=os.fstat(tail.fileno())
                        if boundary(tail,old['offset'],st.st_size):
                            recovered=True
                            report['sources'].append(dict(task_id=r['task_id'],old_id=oldid,path=path,
                                identity=file_id(st),pos=old['offset'],size=st.st_size,
                                reason='verified-rotated-tail',skip_fragment=0))
            if not recovered:
                report['gaps'].append(dict(task_id=r['task_id'],old_id=oldid,path=path,old=[old],reason='old-path-unavailable'))
    return report


def initialize(directory, rules):
    state=directory/'state'
    state.mkdir(mode=0o700,exist_ok=True)
    if subprocess.call(['systemctl','is-active','--quiet','lca-agent'])==0:
        raise ValueError('legacy agent still active')
    check=state/'offsets.sqlite3'
    if check.exists():raise ValueError('state already initialized')
    report=cutover(rules, OLD)
    temp=state/('initial-%s.sqlite3'%os.getpid())
    try:
        with contextlib.closing(sqlite3.connect(str(temp))) as db:
            db.executescript(SCHEMA)
            with db:
                for s in report['sources']:
                    db.execute('INSERT INTO cursors VALUES(?,?,?,?,?)',(s['task_id'],s['path'],s['identity'],s['pos'],s['skip_fragment']))
                db.execute('INSERT INTO meta VALUES(?,?)',('cutover',encoded(report)))
                db.execute('INSERT INTO meta VALUES(?,?)',('rules',encoded(rules)))
        with (state/'cutover.json.tmp').open('w') as out:
            json.dump(report,out,indent=2,ensure_ascii=False)
            out.flush();os.fsync(out.fileno())
        os.replace(str(state/'cutover.json.tmp'),str(state/'cutover.json'))
        os.link(str(temp),str(check))
    finally:
        if temp.exists():temp.unlink()
    return report


class Client:
    def __init__(self,directory):
        f=directory/'etc/identity.json'
        if f.stat().st_mode & 0o077:raise ValueError('identity permissions must be 0600')
        token=json.loads(f.read_text())
        self.auth={'agent_id':token['agent_id'],'token':token['token']}
        url=urllib.parse.urlsplit(collector.base_url(token['base_url']))
        self.direct = token['base_url'] == 'http://127.0.0.1:19681'
        if self.direct:
            self.host, self.port = '127.0.0.1', 19681
        else:
            if url.scheme != 'https':
                raise ValueError('TLS required outside the server loopback')
            self.host, self.port = url.hostname, url.port or 443
            self.destination = token.get('connect_host') or self.host
            self.context = ssl.create_default_context(cafile=str(directory/'etc/ca.pem'))

    def post(self,route,data):
        if self.direct:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=12)
        else:
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=12, context=self.context)
            conn._create_connection = lambda address,timeout,source_address: socket.create_connection(
                (self.destination,self.port),timeout,source_address)
        try:
            data=encoded(dict(data,**self.auth)).encode()
            conn.request('POST','/rd/'+route,body=data,headers={'Content-Type':'application/json'})
            response=conn.getresponse()
            raw=response.read(512*1024+1)
            if response.status!=200 or len(raw)>512*1024:raise ValueError('HTTP %s on %s'%(response.status,route))
            return json.loads(raw.decode())
        finally:conn.close()


def summary(plan):
    return {'time':plan['time'],'legacy_sha256':plan['legacy_sha256'],'matches':plan['rule_counts'],
            'positions':dict(collections.Counter(s['reason'] for s in plan['sources'])),
            'gaps':dict(collections.Counter(g['reason'] for g in plan['gaps']))}


def make_event(r, contents, pos, end, host):
    msg=contents.decode('utf8','replace').rstrip('\r\n')
    fields={'origin_host':host,'legacy_rule_id':r['old_id'],'file_offset_start':pos,'file_offset_end':end,
            'source_sha256':hashlib.sha256(contents).hexdigest()}
    fields.pop('legacy_rule_id')
    fields['middleware_service'] = r['service']
    event={'message':msg,'level':'INFO','fields':fields}
    if r.get('journal'):
        entry = json.loads(msg)
        fields.update(journal_cursor=entry['cursor'], journal_unit=entry['unit'])
        event.update(message=entry['message'], ts=entry['ts'], level=entry['level'])
    if r['kind']=='docker':
        env=json.loads(msg)
        if not isinstance(env.get('log'),str) or env.get('stream') not in ('stdout','stderr') or not env.get('time'):
            raise ValueError('invalid Docker JSON record')
        event.update(message=env['log'].rstrip('\n'),ts=env['time'],level='WARN' if env['stream']=='stderr' else 'INFO')
        fields.update(stream=env['stream'],docker_time=env['time'])
    return event


def batch_for(f, r, path, identity, pos, host):
    tick=time.monotonic()
    f.seek(pos)
    start=pos
    limit=245760
    events=[]
    marker=re.compile(r['start_pattern'].encode()) if r['kind']=='multiline' else None
    while len(events)<64 and f.tell()-start<limit:
        pos=f.tell()
        line=f.readline(65537)
        if len(line)>65536:raise ValueError('physical log record exceeds 64 KiB')
        if not line.endswith(b'\n'):break
        if marker:
            parts=[line]
            size=len(line)
            while True:
                at=f.tell()
                peek=f.readline(65537)
                if not peek or marker.match(peek):
                    f.seek(at)
                    break
                if not peek.endswith(b'\n'):
                    if len(peek)>65536:raise ValueError('physical log record exceeds 64 KiB')
                    f.seek(pos)
                    break
                size+=len(peek)
                if size>65536:raise ValueError('multiline record exceeds server limit')
                parts.append(peek)
            if f.tell()==pos:break
            line=b''.join(parts)
            # Leave a recently modified last event open for delayed continuation lines.
            if f.tell()==os.fstat(f.fileno()).st_size and time.time()-os.fstat(f.fileno()).st_mtime<2:
                f.seek(pos)
                break
        end=f.tell()
        event=make_event(r,line,pos,end,host)
        if len(encoded(event).encode())>400000:raise ValueError('event exceeds batch byte limit')
        events.append(event)
        if len(encoded(events).encode())>405000:
            events.pop()
            break
    if not events:return None
    end=events[-1]['fields']['file_offset_end']
    digest=hashlib.sha256(encoded([r['task_id'],path,identity,start,end,events]).encode()).hexdigest()
    return {'task_id':r['task_id'],'batch_id':digest,'events':events,'diagnostic':{'path':path,
            'offset_start':start,'offset_end':end,'file_size':max(end,os.fstat(f.fileno()).st_size),
            'read_seconds':max(.000001,time.monotonic()-tick)}}


class Runtime:
    def __init__(self,directory,rules,db):
        self.db=db
        self.rules={r['task_id']:r for r in rules}
        if json.loads(db.execute("SELECT v FROM meta WHERE k='rules'").fetchone()[0])!=rules:
            raise ValueError('rules differ from cutover mapping')
        self.client=Client(directory)
        self.host=socket.gethostname()
        self.directory=directory
        self.saved={}
        snap=directory/'state/rotation-snapshot.json'
        if snap.is_file():
            self.saved={(r['task'],r['path'],r['identity']):r for r in json.loads(snap.read_text())}
        self.previous=None
        self.live=set()
        self.handles={}
        self.last_errors={}
        self.next_beat=0
        self.retry={}

    def error(self,key,ex):
        msg=type(ex).__name__ if isinstance(ex,(OSError,ssl.SSLError)) else str(ex)
        if time.monotonic()>=self.last_errors.get((key,msg),0):
            print('error',key,msg,flush=True)
            self.last_errors[(key,msg)]=time.monotonic()+60

    def heartbeat(self):
        metrics,self.previous=collector.metrics(self.previous)
        resp=self.client.post('agent-heartbeat',dict(host=self.host,version='yxl-middleware/0.002.1',os_name='Linux',
            os_release=os.uname().release,metrics=metrics,processes=collector.process_snapshot()))
        reported={t['id']:t for t in resp['tasks']}
        self.live=set()
        for tid,r in self.rules.items():
            t=reported.get(tid)
            if t and t['path']==r['path'] and t['format']==('json' if r['kind']=='docker' else 'raw') and not t.get('template_id'):
                self.live.add(tid)
            else:self.error(tid,ValueError('disabled or task settings differ'))
        delay=max(2,min(30,int(resp.get('interval_sec') or 15)))
        self.next_beat=time.monotonic()+delay

    def gap(self,k,reason,start,end):
        with self.db:self.db.execute('INSERT OR IGNORE INTO gaps VALUES(?,?,?,?,?,?,?)',k+(reason,start,end,int(time.time())))

    def discover(self):
        current=set()
        for tid in sorted(self.live):
            r=self.rules[tid]
            for name in sorted(glob.glob(r['path'])):
                try:
                    handle=opened(name,r)
                    st=os.fstat(handle.fileno())
                    k=(tid,name,file_id(st))
                    current.add(k)
                    if k in self.handles:
                        handle.close()
                    else:
                        self.handles[k]=handle
                        with self.db:self.db.execute('INSERT OR IGNORE INTO cursors VALUES(?,?,?,?,?)',k+(0,0))
                except (OSError,ValueError) as e:self.error((tid,name),e)
        old=self.db.execute('SELECT t,path,identity,pos FROM cursors').fetchall()
        for tid,name,fid,pos in old:
            k=(tid,name,fid)
            if k in self.handles or tid not in self.live:continue
            try:
                recovered=find_archive(name,self.rules[tid],int(fid.split(':')[1]),fid)
                if recovered is None:recovered=handoff_fds.request(self.directory/'state/handoff.sock',k)
                if recovered is None and k in self.saved:
                    item=self.saved[k]
                    name_hash=hashlib.sha256(encoded(list(k)).encode()).hexdigest()
                    source=self.directory/'state/held'/(name_hash+'.log')
                    if source.is_file():
                        recovered=source.open('rb')
                        if os.fstat(recovered.fileno()).st_size!=item['size']:
                            recovered.close()
                            raise ValueError('frozen rotation size mismatch')
                if recovered is not None:self.handles[k]=recovered
                else:
                    initial=self.db.execute("SELECT v FROM meta WHERE k='cutover'").fetchone()
                    # A saved file may have been completely acknowledged. Only assert a known gap
                    # for a known unread range; otherwise expose loss of source identity separately.
                    known=next((s['size'] for s in json.loads(initial[0])['sources'] if
                        (s['task_id'],s['path'],s['identity'])==k),0)
                    self.gap(k,'unread-file-unavailable' if known>pos else 'prior-inode-unavailable',pos,max(known,pos))
            except (OSError,ValueError) as e:self.error(k,e)
        return current

    def send_pending(self,k,record):
        end,data=record
        packet=json.loads(data)
        ack=self.client.post('agent-batch',packet)
        count=len(packet['events'])
        if not isinstance(ack,dict) or not isinstance(ack.get('duplicate'),bool) or any(
                type(ack.get(field)) is not int for field in ('accepted','input_lines','rejected','sampled')):
            raise ValueError('invalid receipt, cursor retained')
        if ack['accepted']!=count or ack['input_lines']!=count or ack['rejected'] or ack['sampled']:
            raise ValueError('incomplete receipt, cursor retained')
        start=packet['diagnostic']['offset_start']
        if packet['diagnostic']['offset_end']!=end:
            raise ValueError('pending end mismatch')
        with self.db:
            changed=self.db.execute('UPDATE cursors SET pos=? WHERE t=? AND path=? AND identity=? AND pos=?',(end,)+k+(start,))
            if changed.rowcount!=1:
                raise ValueError('receipt does not match the current file cursor')
            self.db.execute('DELETE FROM pending WHERE t=? AND path=? AND identity=?',k)
            self.db.execute("INSERT OR IGNORE INTO counts VALUES('ack_events',0)")
            self.db.execute("UPDATE counts SET n=n+? WHERE k='ack_events'",(count,))

    def step(self,k,f):
        tid,path,identity=k
        if tid not in self.live:return False
        pending=self.db.execute('SELECT end_pos,data FROM pending WHERE t=? AND path=? AND identity=?',k).fetchone()
        if pending:
            self.send_pending(k,pending)
            return True
        if f is None:return False
        cur=self.db.execute('SELECT pos,skip_fragment FROM cursors WHERE t=? AND path=? AND identity=?',k).fetchone()
        pos,skip=cur
        size=os.fstat(f.fileno()).st_size
        if pos>size:
            # copytruncate destroys the old extent. Restart the truncated generation at zero.
            self.gap(k,'file-truncated',pos,size)
            with self.db:self.db.execute('UPDATE cursors SET pos=0,skip_fragment=0 WHERE t=? AND path=? AND identity=?',k)
            pos,skip=0,0
        if skip:
            f.seek(pos)
            part=f.readline(65537)
            if not part.endswith(b'\n'):return False
            self.gap(k,'cutover-incomplete-line',pos,f.tell())
            with self.db:self.db.execute('UPDATE cursors SET pos=?,skip_fragment=0 WHERE t=? AND path=? AND identity=?',(f.tell(),)+k)
            return True
        if not pos<size:return False
        data=batch_for(f,self.rules[tid],path,identity,pos,self.host)
        if not data:return False
        end=data['diagnostic']['offset_end']
        saved=encoded(data)
        with self.db:self.db.execute('INSERT INTO pending VALUES(?,?,?,?,?)',k+(end,saved))
        self.send_pending(k,(end,saved))
        return True

    def run(self):
        refresh=0
        current=set()
        next_key=0
        while True:
            if time.monotonic()>=self.next_beat:
                try:self.heartbeat()
                except (ValueError,OSError,http.client.HTTPException) as e:
                    self.live.clear()
                    self.error('heartbeat',e);time.sleep(1);continue
            if time.monotonic()>=refresh:
                current=self.discover()
                order={}
                for t,p,fid in self.db.execute('SELECT t,path,identity FROM cursors ORDER BY rowid'):
                    order.setdefault((t,p),[]).append(fid)
                refresh=time.monotonic()+.5
            waiting=list(self.db.execute('SELECT t,path,identity FROM pending'))
            keys=list(dict.fromkeys(waiting+list(self.handles)))
            busy=False
            for _ in range(8):
                if not keys or time.monotonic()>=min(refresh,self.next_beat):break
                busy=False
                for _ in range(len(keys)):
                    if time.monotonic()>=self.next_beat:break
                    k=keys[next_key%len(keys)]
                    next_key=(next_key+1)%len(keys)
                    if time.monotonic()<self.retry.get(k,0):continue
                    try:
                        # For file generations with known outstanding data, drain older before newer.
                        blocked=False
                        for fid in order.get(k[:2],[]):
                            if fid==k[2]:break
                            prev=k[:2]+(fid,)
                            handle=self.handles.get(prev)
                            if handle:
                                pos=self.db.execute('SELECT pos FROM cursors WHERE t=? AND path=? AND identity=?',prev).fetchone()[0]
                                if pos<os.fstat(handle.fileno()).st_size:
                                    blocked=True;break
                        if blocked:continue
                        f=self.handles.get(k)
                        if self.step(k,f):
                            busy=True
                        elif f and k not in current and time.time()-os.fstat(f.fileno()).st_mtime>60:
                            cur=self.db.execute('SELECT pos FROM cursors WHERE t=? AND path=? AND identity=?',k).fetchone()
                            if cur and cur[0]==os.fstat(f.fileno()).st_size:self.handles.pop(k).close()
                        self.retry.pop(k,None)
                    except (OSError,ValueError,KeyError,http.client.HTTPException,sqlite3.Error) as e:
                        self.error(k,e);self.retry[k]=time.monotonic()+1
                if not busy:break
            time.sleep(.005 if busy else .1)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir',required=True,type=Path)
    parser.add_argument('command',choices=['plan','init','run','status'])
    args=parser.parse_args()
    os.umask(0o077)
    directory=args.dir.resolve()
    rules=rules_at(directory)
    if args.command in ('plan','init'):
        plan=cutover(rules,OLD) if args.command=='plan' else initialize(directory,rules)
        print(encoded(summary(plan)))
        return
    state=directory/'state'
    path=state/'offsets.sqlite3'
    if not path.exists():raise ValueError('missing initialized state')
    with contextlib.closing(sqlite3.connect('file:'+str(path)+'?mode='+('ro' if args.command=='status' else 'rw'),uri=True)) as db:
        if args.command=='status':
            print(encoded({'rules':len(rules),'cursors':db.execute('SELECT COUNT(*) FROM cursors').fetchone()[0],
                'pending':db.execute('SELECT COUNT(*) FROM pending').fetchone()[0],
                'counters':dict(db.execute('SELECT k,n FROM counts')),
                'runtime_issues':dict(db.execute('SELECT reason,count(*) FROM gaps GROUP BY reason'))}))
            return
        with (state/'worker.lock').open('a') as lock:
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            Runtime(directory,rules,db).run()


if __name__=='__main__':main()
