"""Bound one dated record by the next dated header or the stable end of a rotated file."""
import hashlib
import os
import time

import collector

MAX_PHYSICAL_BYTES=4*65536+2


def normalized(line):
    if line.endswith(b'\n'):
        line=line[:-1]
        if line.endswith(b'\r'):line=line[:-1]
    return line.decode('utf-8',errors='replace')


class FramingHold(ValueError):
    def __init__(self,reason,identity,start,end):
        super().__init__(reason)
        self.reason,self.identity,self.start,self.end=reason,identity,start,end


def sealed(handle,path,closed,key,end):
    """Use the FD's kernel dentry, distinct from the container's frozen bind mount."""
    st=os.fstat(handle.fileno())
    try:
        link=os.readlink('/proc/self/fd/%d'%handle.fileno())
    except OSError:
        link=str(path)
    # All canonical broker paths on dev02 are absolute and explicitly mapped.
    retired=st.st_nlink==0 or (os.path.isabs(link) and link!=str(path))
    if not retired or st.st_size!=end:
        closed.pop(key,None)
        return False
    stamp=(end,st.st_mtime_ns)
    mark=closed.get(key)
    if not mark or mark[0]!=stamp:
        closed[key]=(stamp,time.monotonic())
        return False
    return time.monotonic()-mark[1]>=3


def read_group(task, row, db, open_source, closed):
    started=time.monotonic()
    handle,info,path=open_source(row['path'],set(),set())
    with handle:
        fid='%d:%d'%(info.st_dev,info.st_ino)
        ident,start=db.execute('select file_id,pos from file_offsets where task_id=? and path=?',(task['id'],str(path))).fetchone()
        if ident!=fid or start>info.st_size:raise FramingHold('source_cursor_changed',fid,start,info.st_size)
        key=(task['id'],fid)
        marker=collector.record_start_pattern(task['start_pattern'])
        handle.seek(start)
        def begins(raw):
            return bool(marker.match(raw[:256].decode('utf-8',errors='replace')))
        raw=handle.readline(MAX_PHYSICAL_BYTES+1)
        if not raw:return None
        if len(raw)>MAX_PHYSICAL_BYTES:
            raise FramingHold('physical_line_exceeds_limit',fid,start,handle.tell())
        if not raw.endswith(b'\n'):
            if not sealed(handle,path,closed,key,handle.tell()):return None
        prefix=b''
        if not begins(raw):
            # Only the originally imported cursor can begin part way through an event.
            if start!=row['offset'] or fid!=row['file_id'] or start==0:
                raise FramingHold('missing_record_header',fid,start,handle.tell())
            end=handle.tell()
            lo=max(0,start-MAX_PHYSICAL_BYTES-1);handle.seek(lo);before=handle.read(start-lo)
            previous=before.rfind(b'\n',0,-1)+1
            prefix=before[previous:]
            if (lo and not previous) or not prefix.endswith(b'\n') or not begins(prefix):
                raise FramingHold('imported_cursor_header_not_found',fid,start,end)
            handle.seek(end)
        physical=[raw]
        raw_size=len(prefix)+len(raw)
        while True:
            end=handle.tell()
            nxt=handle.readline(MAX_PHYSICAL_BYTES+1)
            if not nxt:
                # A live file may acquire stack frames later. A pinned FD for a renamed
                # file exposes its new path on Linux. Retire its last record after quiet EOF.
                if not sealed(handle,path,closed,key,end):return None
                closed.pop(key,None)
                break
            if begins(nxt):break
            if len(nxt)>MAX_PHYSICAL_BYTES:
                raise FramingHold('physical_line_exceeds_limit',fid,start,handle.tell())
            if not nxt.endswith(b'\n') and not sealed(handle,path,closed,key,handle.tell()):return None
            raw_size+=len(nxt)
            if raw_size>350000:
                raise FramingHold('logical_record_exceeds_source_limit',fid,start,handle.tell())
            physical.append(nxt)
        parts=([normalized(prefix)] if prefix else [])+[normalized(b) for b in physical]
        message='\n'.join(parts)
        if len(message)>65536:raise FramingHold('logical_record_exceeds_server_limit',fid,start,end)
        digest=hashlib.sha256(f"{task['id']}|{fid}|{start}|{task['format']}|{task.get('template_id')}".encode())
        for b in physical:digest.update(b)
        diagnostic=dict(path=str(path),offset_start=start,offset_end=end,file_size=max(info.st_size,end),
                  read_seconds=max(.000001,time.monotonic()-started),physical_lines=len(physical),
                  context_bytes=len(prefix))
        return dict(task_id=task['id'],batch_id=digest.hexdigest(),events=[message],diagnostic=diagnostic),fid,end
