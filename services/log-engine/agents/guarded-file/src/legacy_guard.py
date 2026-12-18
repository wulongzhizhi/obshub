"""Run the frozen dev02 collector with exact file mounts and an enforced cursor floor."""
import array
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import sys
import time
import urllib.request

APP = Path('/opt/rd-log-platform')
ARCHIVE_COLLECTOR_SHA = '01a84d30236aaa0e1f164141a3b6b3d8202ad66ec40f80145ade981ca7ed4636'
STATE = Path('/handoff')


def broker_open(endpoint, row, db):
    tid,path=row['new_task_id'],row['path']
    cur=db.execute('SELECT file_id,pos FROM file_offsets WHERE task_id=? AND path=?',(tid,path)).fetchone()
    if not cur:raise ValueError('missing approved task cursor')
    with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as sock:
        sock.settimeout(4)
        sock.connect(str(endpoint))
        sock.send(json.dumps({'task':tid,'id':cur[0],'pos':cur[1]}).encode())
        data,control,flags,_=sock.recvmsg(2048,socket.CMSG_SPACE(array.array('i').itemsize))
    fds=array.array('i')
    for level,kind,payload in control:
        if level==socket.SOL_SOCKET and kind==socket.SCM_RIGHTS:
            fds.frombytes(payload[:len(payload)//fds.itemsize*fds.itemsize])
    try:
        reply=json.loads(data)
        if flags & socket.MSG_CTRUNC or len(fds)!=1 or reply['status'] not in ('read','advance'):
            raise ValueError('rotation supervisor held the cursor')
        st=os.fstat(fds[0]); fid='%d:%d' % (st.st_dev,st.st_ino)
        if not stat.S_ISREG(st.st_mode) or fid!=reply['identity']:
            raise ValueError('unexpected rotated file descriptor')
        if reply['status']=='advance':
            if fid==cur[0] or reply['previous']!=cur[0] or reply['position']!=0:
                raise ValueError('invalid rotation handoff')
            with db:
                changed=db.execute('UPDATE file_offsets SET file_id=?,pos=0 WHERE task_id=? AND path=? AND file_id=? AND pos=?',
                                   (fid,tid,path,cur[0],cur[1])).rowcount
                if changed!=1:raise ValueError('concurrent cursor update')
                db.execute('UPDATE offsets SET file_id=?,pos=0 WHERE task_id=?',(fid,tid))
        elif fid!=cur[0] or reply['position']!=cur[1] or cur[1]>st.st_size:
            raise ValueError('invalid rotation read boundary')
        return os.fdopen(fds.pop(),'rb'),st,Path(path)
    finally:
        for fd in fds:os.close(fd)


def run():
    if hashlib.sha256((APP/'collector.py').read_bytes()).hexdigest() != ARCHIVE_COLLECTOR_SHA:
        raise ValueError('unexpected frozen collector revision')
    sys.path.insert(0,str(APP))
    import collector
    ident = json.loads((STATE/'identity.json').read_bytes())
    source_rows = json.loads((STATE/'mapping.json').read_bytes())
    allowed = {r['new_task_id']:r for r in source_rows}
    explicit = {Path(r['path']) for r in source_rows}
    auth = {'agent_id':ident['agent_id'],'token':ident['token']}
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}),collector.NoRedirect())
    base = collector.base_url(ident['base_url'])
    original_post = collector.post
    original_open = collector.open_local
    original_parse = collector.parse_line
    original_batch = collector.read_batch
    active = {}

    def checked_post(opener, origin, route, credentials, body):
        result = original_post(opener,origin,route,credentials,body)
        if route == 'agent-batch' and body.get('diagnostic',{}).get('file_size',0) > body['diagnostic']['offset_end']:
            active['backlog'] = True
        if route == 'agent-heartbeat':
            observed = {}
            for task in result['tasks']:
                r = allowed.get(task['id'])
                if r is None:
                    continue
                marker = r'^\d{4}-\d{2}-\d{2}' if r['task'] in (7,8,9,10) else ''
                expected_format = 'json' if r['task'] == 18 else 'raw'
                if (task['path']!=r['path'] or (task.get('start_pattern') or '')!=marker
                        or task['format']!=expected_format or bool(task.get('template_id'))!=bool(marker)):
                    raise ValueError('task path/parser differs from handoff')
                observed[task['id']] = task
            if set(observed) != set(allowed):
                print('handoff tasks absent from heartbeat:',sorted(set(allowed)-set(observed)),flush=True)
            result['tasks'] = list(observed.values())
        if route == 'agent-batch' and (result.get('rejected',0) or result.get('sampled',0)):
            raise ValueError('server returned rejected/sampled lines; cursor retained')
        return result

    def checked_batch(task, db, files, dirs):
        if task['id'] not in allowed or task['path'] != allowed[task['id']]['path']:
            raise ValueError('unmapped task')
        active['row'] = allowed[task['id']]
        active['db'] = db
        try:
            return original_batch(task,db,files,dirs)
        finally:
            active.pop('row', None)
            active.pop('db', None)

    def checked_open(path, files, dirs):
        endpoint = STATE/'rotate.sock'
        if endpoint.is_socket():
            return broker_open(endpoint,active['row'],active['db'])
        handle, info, target = original_open(path,files,dirs)
        try:
            row = active['row']
            cur = active['db'].execute('SELECT file_id,pos FROM file_offsets WHERE task_id=? AND path=?',
                                        (row['new_task_id'],str(target))).fetchone()
            fid = '%d:%d' % (info.st_dev,info.st_ino)
            if not cur or cur[0]!=fid or row['file_id']!=fid or not row['offset']<=cur[1]<=info.st_size:
                raise ValueError('handoff cursor identity/boundary changed')
            return handle, info, target
        except BaseException:
            handle.close()
            raise

    def parse_docker(raw, fmt, path):
        if active['row']['task'] != 18:
            return original_parse(raw,fmt,path)
        envelope = json.loads(raw)
        if not isinstance(envelope,dict) or not isinstance(envelope.get('log'),str):
            raise ValueError('invalid Docker JSON envelope; cursor retained')
        fields = dict(envelope)
        fields['source_path'] = str(path)
        return {'message':envelope['log'].rstrip('\n'),'ts':envelope['time'],
                'level':'WARN' if envelope.get('stream')=='stderr' else 'INFO','fields':fields}

    collector.post = checked_post
    collector.open_local = checked_open
    collector.read_batch = checked_batch
    collector.parse_line = parse_docker
    previous = None
    monitoring = {}
    with contextlib.closing(sqlite3.connect('file:%s?mode=rw' % (STATE/'offsets.sqlite3'),uri=True)) as db:
        while True:
            try:
                previous,failed = collector.collect(client,base,auth,db,explicit,set(),previous,monitoring)
                if failed: print('one or more file tasks did not advance',flush=True)
            except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
                print('cycle failed:',type(exc).__name__,flush=True)
            time.sleep(1 if active.pop('backlog', False) else (monitoring.get('interval_sec') or 30))


if __name__=='__main__':
    os.umask(0o077)
    run()
