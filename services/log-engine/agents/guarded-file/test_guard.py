import contextlib, hashlib, http.client, io, json, os, sqlite3, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch
import guarded_burst as g

class Case(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.db=sqlite3.connect(str(self.root/'offsets.sqlite3')); self.addCleanup(self.db.close)
        self.db.executescript('create table offsets(task_id integer primary key,file_id text,pos integer);create table file_offsets(task_id integer,path text,file_id text,pos integer,primary key(task_id,path));')
        self.rows=[];self.tasks=[];self.seen={};self.calls=[];self.correct=True;self.drop=False
    def source(self, legacy, name, lines):
        p=self.root/name;p.write_bytes(lines)
        tid=len(self.rows)+1; st=p.stat();fid='%d:%d'%(st.st_dev,st.st_ino)
        self.rows.append(dict(task=legacy,new_task_id=tid,path=str(p),offset=0,file_id=fid))
        templ=legacy in (7,8,9,10)
        t=dict(id=tid,path=str(p),format='json' if legacy==18 else 'raw',template_id=3 if templ else None,
               start_pattern=r'^\d{4}-\d{2}-\d{2}' if templ else '',template_format='multiline' if templ else '')
        self.tasks.append(t)
        self.db.execute('insert into offsets values(?,?,0)',(tid,fid))
        self.db.execute('insert into file_offsets values(?,?,?,0)',(tid,str(p),fid));self.db.commit()
        return p, t
    def post(self,route,payload):
        tid=payload['task_id']; k=(tid,payload['batch_id']); old=self.seen.get(k); raw=g.encode(payload)
        if old is not None: self.assertEqual(old,raw)
        self.calls.append(tid); self.seen[k]=raw
        if self.drop:
            self.drop=False; raise http.client.IncompleteRead(b'q',1)
        n=len(payload['events'])
        return dict(duplicate=old is not None,input_lines=n,accepted=(n if not self.tasks[tid-1]['template_id'] else 1),sampled=0,rejected=0 if self.correct else 1)
    def engine(self):return g.Engine(self.db,self.rows,self.post,state=self.root)
    def test_receipt_restart_after_append_and_reject(self):
        p,t=self.source(11,'file',b'one\n'); engine=self.engine();self.drop=True
        with self.assertRaises(http.client.IncompleteRead):engine.step(t)
        self.assertEqual(g.cursor(self.db,1,str(p))[1],0)
        with p.open('ab') as f:f.write(b'two\n')
        self.correct=False
        with self.assertRaises(ValueError):self.engine().step(t)
        self.assertEqual(g.cursor(self.db,1,str(p))[1],0)
        self.correct=True;self.assertTrue(self.engine().step(t))
        self.assertEqual(g.cursor(self.db,1,str(p))[1],4)
        self.assertTrue(engine.step(t));self.assertEqual(len(self.seen),2);self.assertEqual(g.cursor(self.db,1,str(p))[1],8)
    def test_persisted_growing_file_diagnostic_repair(self):
        p,t=self.source(11,'busy',b'first\nsecond\n');eng=self.engine()
        eng.read(t)
        old=json.loads(self.db.execute('select body from agent_v002_pending').fetchone()[0])
        end=old['diagnostic']['offset_end']
        old['diagnostic']['file_size']=end-2
        self.db.execute('update agent_v002_pending set body=?',(g.encode(old),));self.db.commit()
        self.assertTrue(eng.step(t))
        sent=json.loads(next(iter(self.seen.values())))
        old['diagnostic']['file_size']=end
        self.assertEqual(sent,old);self.assertEqual(g.cursor(self.db,1,str(p))[1],end)
    def test_fairness_and_legacy_docker(self):
        raw=(b'{"time":"2026-11-22T00:00:00.000000001Z","stream":"stderr","log":"hello\\n"}\n')*72
        p,t=self.source(18,'docker',raw); q,other=self.source(11,'low',b'cold\n');e=self.engine()
        for _ in range(4):e.cycle(self.tasks,threading.Event())
        self.assertEqual(self.calls,[1,2,1,1]);self.assertEqual(g.cursor(self.db,1,str(p))[1],len(raw))
        first=json.loads(next(iter(self.seen.values())))['events'][0]; self.assertEqual(first['message'],'hello')
        self.assertEqual(first['level'],'WARN');self.assertEqual(first['fields']['log'],'hello\n')
    def test_multiline_legacy_original_payload(self):
        data=b'2026-11-22 begin\n  continued\n2026-11-22 another\n stack\n'
        p,t=self.source(7,'log',data);self.assertTrue(self.engine().step(t))
        obj=json.loads(next(iter(self.seen.values())))
        self.assertEqual(obj['events'],data.decode().splitlines());self.assertEqual(g.cursor(self.db,1,str(p))[1],len(data))
    def test_long_dated_record_recover_retry_and_active_eof(self):
        head=b'2026-11-22 00:00 first\r\n'; tail=b'  first stack frame\r\n'*147
        second=b'2026-11-22 00:01 second\n'+b'  second stack frame\n'*150
        third=b'2026-11-22 00:02 active\n'
        p,t=self.source(7,'long',head+tail+second+third)
        t['template_format']='raw'; self.rows[0]['offset']=len(head)
        self.db.execute('update offsets set pos=?',(len(head),))
        self.db.execute('update file_offsets set pos=?',(len(head),));self.db.commit()
        self.drop=True
        with self.assertRaises(http.client.IncompleteRead):self.engine().step(t)
        with p.open('ab') as f:f.write(b'  late frame\n')
        eng=self.engine();self.assertTrue(eng.step(t));self.assertTrue(eng.step(t))
        self.assertFalse(eng.step(t));self.assertEqual(g.cursor(self.db,1,str(p))[1],len(head+tail+second))
        with p.open('ab') as f:f.write(b'2026-11-22 00:03 stop\n')
        self.assertTrue(eng.step(t))
        sent=[json.loads(v) for v in self.seen.values()]
        self.assertEqual([e['events'] for e in sent],[[b'\n'.join(record.splitlines()).decode()] for record in [head+tail,second,third+b'  late frame\n']])
        self.assertEqual([e['diagnostic']['context_bytes'] for e in sent],[len(head),0,0])
        self.assertEqual([e['diagnostic']['physical_lines'] for e in sent],[147,151,2])
    def test_oversized_logical_record_registered_and_held(self):
        p,t=self.source(7,'huge',b'2026-11-22 huge\n'+(b'a'*1000+b'\n')*70+b'2026-11-22 next\n')
        t['template_format']='raw';q,u=self.source(11,'healthy',b'normal\n')
        self.engine().cycle(self.tasks,threading.Event())
        self.assertEqual(g.cursor(self.db,1,str(p))[1],0)
        self.assertEqual(self.calls,[2])
        self.assertEqual(self.db.execute('select reason from agent_v002_framing_holds').fetchone()[0],'logical_record_exceeds_server_limit')
    def test_seal_pinned_rotated_file_at_quiet_eof(self):
        p,t=self.source(7,'dated',b'2026-11-22 complete\n    final stack\n')
        t['template_format']='raw';eng=self.engine()
        f=p.open('rb');self.addCleanup(f.close);p.unlink()
        def retained(*_):
            h=os.fdopen(os.dup(f.fileno()),'rb')
            return h,os.fstat(h.fileno()),p
        with patch.object(g,'ORIGINAL_OPEN',side_effect=retained):
            self.assertFalse(eng.step(t))
            key=next(iter(eng.closed));end,observed=eng.closed[key];eng.closed[key]=(end,observed-4)
            self.assertTrue(eng.step(t));self.assertFalse(eng.step(t))
        self.assertEqual(len(self.seen),1)
    @unittest.skipUnless(os.uname().sysname=='Linux','kernel FD dentry requires Linux procfs')
    def test_move_to_archive_and_preserve_unterminated_tail(self):
        p,t=self.source(7,'dated.log',b'2026-11-22 complete\n    last bytes without LF')
        t['template_format']='raw';eng=self.engine()
        folder=self.root/'archive';folder.mkdir()
        old=folder/'dated.2026-11-22.log';p.rename(old)
        p.write_bytes(b'2026-11-23 new file\n')
        def retained(*_):
            h=old.open('rb');return h,os.fstat(h.fileno()),p
        with patch.object(g,'ORIGINAL_OPEN',side_effect=retained):
            self.assertFalse(eng.step(t));key=next(iter(eng.closed))
            stamp,when=eng.closed[key];eng.closed[key]=(stamp,when-4)
            self.assertTrue(eng.step(t));self.assertFalse(eng.step(t))
        self.assertEqual(json.loads(next(iter(self.seen.values())))['events'],['2026-11-22 complete\n    last bytes without LF'])
    def test_multibyte_physical_line_and_exact_logical_receipt(self):
        message='2026-11-22 '+('汉'*22000)
        p,t=self.source(7,'dated',(message+'\n2026-11-23 boundary\n').encode())
        t['template_format']='raw';eng=self.engine()
        original=eng.post
        for invalid in [0,2]:
            eng.post=lambda *a, count=invalid:dict(original(*a),accepted=count)
            with self.assertRaises(ValueError):eng.step(t)
            self.assertEqual(g.cursor(self.db,1,str(p))[1],0)
        eng.post=original;self.assertTrue(eng.step(t))
        self.assertEqual(json.loads(next(iter(self.seen.values())))['events'],[message])
    def test_rotation_broker_called_and_cursor_is_atomic(self):
        p,t=self.source(11,'log',b'current\n')
        # Broker owns authorization for re-opening approved descriptors and migrating both mirrors.
        import socket
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.bind(str(self.root/'rotate.sock'))
            def broker(endpoint,row,db):
                self.assertEqual(str(endpoint),str(self.root/'rotate.sock'))
                self.assertEqual(row['new_task_id'],t['id'])
                h=open(p,'rb');return h,os.fstat(h.fileno()),p
            with patch.object(g,'broker_open',side_effect=broker) as call:
                self.assertTrue(self.engine().step(t));self.assertEqual(call.call_count,1)
        self.assertEqual(g.cursor(self.db,1,str(p))[1],8)
    @unittest.skipUnless(os.uname().sysname=='Linux','production FD transport runs on Linux')
    def test_linux_rotation_sends_real_fds(self):
        import array,socket
        p,t=self.source(11,'live',b'old\n')
        oldfd=open(p,'rb');self.addCleanup(oldfd.close)
        oldfid='%d:%d'%(p.stat().st_dev,p.stat().st_ino)
        p.rename(self.root/'rotated')
        p.write_bytes(b'new\n');newfd=open(p,'rb');self.addCleanup(newfd.close)
        newfid='%d:%d'%(p.stat().st_dev,p.stat().st_ino)
        faults=[]
        with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as srv:
            srv.settimeout(4);srv.bind(str(self.root/'rotate.sock'));srv.listen(1)
            def serve():
                try:
                    for mode,obj,fid,edge in [('read',oldfd,oldfid,0),('advance',newfd,newfid,4)]:
                        conn,_=srv.accept()
                        with conn:
                            req=json.loads(conn.recv(2048))
                            self.assertEqual(req,dict(task=1,id=oldfid,pos=edge))
                            obj.seek(0)
                            resp=dict(status=mode,identity=fid,previous=oldfid,position=0)
                            conn.sendmsg([g.encode(resp)],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[obj.fileno()]))])
                except Exception as error:
                    faults.append(error)
            thread=threading.Thread(target=serve,daemon=True);thread.start()
            eng=self.engine()
            self.assertTrue(eng.step(t));self.assertEqual(g.cursor(self.db,1,str(p)),(oldfid,4))
            self.assertTrue(eng.step(t));self.assertEqual(g.cursor(self.db,1,str(p)),(newfid,4))
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(faults,[])
            self.assertEqual([json.loads(v)['events'][0]['message'] for v in self.seen.values()],['old','new'])
    def test_task_hold_and_mismatched_parser(self):
        p,t=self.source(11,'a',b'a\n');q,o=self.source(11,'b',b'b\n')
        self.db.execute('update offsets set pos=3 where task_id=1');self.db.commit()
        e=self.engine();e.cycle(self.tasks,threading.Event());self.assertEqual(self.calls,[2])
        self.assertFalse(g.matching(dict(o,format='json'),self.rows[1]))

if __name__=='__main__':unittest.main()
