#!/usr/bin/env python3
"""Independent R&D file collector. Help: python3 collector.py --help."""
import argparse
import fnmatch
import hashlib
import ipaddress
import json
import os
import platform
import shutil
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def base_url(value):
    if not isinstance(value,str) or any(ch.isspace() or ord(ch)<32 for ch in value):
        raise ValueError("an absolute service origin is required")
    u=urllib.parse.urlsplit(value)
    if u.port == 0:
        raise ValueError("a valid service port is required")
    try: local=ipaddress.ip_address(u.hostname or "").is_loopback
    except ValueError: local=u.hostname=="localhost"
    if not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
        raise ValueError("a service origin is required")
    if not (u.scheme=="https" or (u.scheme=="http" and local)):
        raise ValueError("remote collection requires HTTPS; loopback may use HTTP")
    return value.rstrip("/")


def post(opener,base,endpoint,auth,body):
    data=json.dumps(dict(body,**auth),ensure_ascii=False).encode("utf-8")
    req=urllib.request.Request(base+"/rd/"+endpoint,data=data,headers={"Content-Type":"application/json"})
    with opener.open(req,timeout=10) as response:
        raw=response.read(512*1024+1)
    if len(raw)>512*1024:
        raise ValueError("response too large")
    return json.loads(raw)


def record_start_pattern(pattern):
    """Accept a bounded, fixed-width ASCII prefix, e.g. ^\d{4}-\d{2}-\d{2}."""
    import re
    if not isinstance(pattern,str) or len(pattern)>192 or not pattern.startswith("^"):
        raise ValueError("多行行首须以 ^ 开始，最多 192 字符")
    atom=re.compile(r"(?:\\[dws.\[\]{}^$*+?()|/\\-]|\[\^?[A-Za-z0-9_ :./=\-]{1,32}\]|[A-Za-z0-9_ :,/@=\-])(?:\{([1-9][0-9]?)\})?")
    pos,width=1,0
    while pos<len(pattern):
        token=atom.match(pattern,pos)
        if not token:
            raise ValueError("多行行首支持字面量、单字符类和固定长度 {n}")
        width+=int(token[1] or 1)
        pos=token.end()
    if not 1<=width<=192:raise ValueError("多行行首须匹配 1 至 192 个字符")
    try:return re.compile(pattern,re.ASCII)
    except re.error as exc:raise ValueError("多行行首字符类无效") from exc


def metrics(previous):
    disk=shutil.disk_usage(Path.cwd().anchor or os.sep)
    result={"disk_percent":round(100*disk.used/disk.total,2)}
    if hasattr(os,"getloadavg"):result["load1"]=round(os.getloadavg()[0],3)
    if not sys.platform.startswith("linux"):return result,previous
    try:
        mem={}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k,v=line.split(":",1);mem[k]=int(v.split()[0])
        result["memory_percent"]=round(100*(1-mem["MemAvailable"]/mem["MemTotal"]),2)
        nums=list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        total,idle=sum(nums),nums[3]+nums[4]
        if previous and total>previous[0]:
            result["cpu_percent"]=round(max(0,min(100,100*(1-(idle-previous[1])/(total-previous[0])))),2)
        previous=(total,idle)
    except (OSError,KeyError,ValueError,IndexError,ZeroDivisionError):
        pass
    return result,previous


def process_snapshot(watched=()):
    found=[]
    if sys.platform.startswith("linux"):
        try:
            uptime=float(Path("/proc/uptime").read_text().split()[0])
            ticks=os.sysconf("SC_CLK_TCK");page=os.sysconf("SC_PAGE_SIZE")//1024
            for statfile in Path("/proc").glob("[0-9]*/stat"):
                try:
                    raw=statfile.read_text();left,_,tail=raw.rpartition(")")
                    fields=tail.split();pid=int(statfile.parent.name)
                    wall=max(.01,uptime-int(fields[19])/ticks)
                    cpu=(int(fields[11])+int(fields[12]))/ticks*100/wall
                    found.append({"pid":pid,"name":left.partition("(")[2][:100],"rss_kb":max(0,int(fields[21])*page),"cpu_percent":round(cpu,2)})
                except (OSError,ValueError,IndexError):continue
        except (OSError,ValueError,KeyError):pass
    elif sys.platform=="darwin":
        try:
            raw=subprocess.check_output(["/bin/ps","-A","-o","pid=,pcpu=,rss=,comm="],timeout=3,encoding="utf-8",errors="replace")
            for ln in raw.splitlines():
                try:
                    pid,cpu,rss,name=ln.strip().split(None,3)
                    found.append({"pid":int(pid),"name":os.path.basename(name)[:100],"rss_kb":int(rss),"cpu_percent":float(cpu)})
                except ValueError:continue
        except (OSError,subprocess.SubprocessError):pass
    found.sort(key=lambda p:(p["pid"] in watched,p["rss_kb"]),reverse=True)
    return found[:24]


def permitted(target,explicit,dirs):
    return target in explicit or any(directory in target.parents for directory in dirs)


def open_local(path,explicit,dirs):
    target=Path(path).resolve(strict=True)
    if not permitted(target,explicit,dirs):
        raise ValueError("task path outside local allowlist")
    fd=os.open(target,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)|getattr(os,"O_BINARY",0))
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("regular files only")
        if sys.platform.startswith("linux"):
            actual=Path(os.readlink("/proc/self/fd/"+str(fd))).resolve(strict=True)
            if actual!=target or not permitted(actual,explicit,dirs):
                raise ValueError("file changed during open")
        elif not os.path.samestat(info,target.stat()):
            raise ValueError("file changed during open")
        return os.fdopen(fd,"rb"),info,target
    except BaseException:
        os.close(fd)
        raise


def parse_line(raw,fmt,path):
    text=raw.decode("utf-8",errors="replace").rstrip("\r\n")
    if fmt=="json":
        try:
            item=json.loads(text)
            if isinstance(item,dict) and isinstance(item.get("message"),str):
                fields=item.get("fields",{})
                if isinstance(fields,dict):
                    return {**{k:v for k,v in item.items() if k in ("message","level","trace_id","ts")},
                            "fields":{**fields,"source_path":str(path)}}
        except ValueError: pass
    fields={"source_path":str(path)}
    if fmt=="json":fields["parse_error"]=True
    return {"message":text,"level":"INFO","fields":fields}


def matching_paths(pattern,explicit,dirs):
    p=Path(pattern)
    if not p.is_absolute() or ".." in p.parts:raise ValueError("only absolute in-scope paths are accepted")
    magic=lambda part:any(ch in part for ch in "*?[")
    if not any(magic(part) for part in p.parts):return [p]
    idx=next(i for i,part in enumerate(p.parts) if magic(part))
    base=Path(*p.parts[:idx]).resolve(strict=True)
    if base not in dirs and not any(parent in base.parents for parent in dirs):
        return sorted(file for file in explicit if file.match(pattern))
    matches=set(); visited=0
    def scan(directory,parts):
        nonlocal visited
        if not parts:return
        if parts[0]=="**":
            scan(directory,parts[1:])
        for candidate in directory.iterdir():
            visited+=1
            if visited>12000:raise ValueError("glob traversal limit reached")
            if candidate.is_symlink():continue
            if parts[0]=="**" and candidate.is_dir():scan(candidate,parts)
            elif fnmatch.fnmatchcase(candidate.name,parts[0]):
                if len(parts)==1 and candidate.is_file():matches.add(candidate)
                elif len(parts)>1 and candidate.is_dir():scan(candidate,parts[1:])
            if len(matches)>256:raise ValueError("glob file limit reached")
    scan(base,p.parts[idx:])
    return sorted(matches)


def read_batch(task,db,explicit,dirs):
    started=time.monotonic()
    handle,info,path=open_local(task["path"],explicit,dirs)
    with handle:
        identity=str(info.st_dev)+":"+str(info.st_ino)
        db.execute("""CREATE TABLE IF NOT EXISTS file_offsets(task_id INTEGER,path TEXT,file_id TEXT,pos INTEGER,
                     PRIMARY KEY(task_id,path))""")
        saved=db.execute("SELECT file_id,pos FROM file_offsets WHERE task_id=? AND path=?",(task["id"],str(path))).fetchone()
        if not saved:
            saved=db.execute("SELECT file_id,pos FROM offsets WHERE task_id=?",[task["id"]]).fetchone()
        start=saved[1] if saved and saved[0]==identity and saved[1]<=info.st_size else 0
        handle.seek(start)
        records=[];ends=[];pending=set();safe_count=0
        marker=record_start_pattern(task["start_pattern"]) if task.get("start_pattern") else None
        while len(records)<100:
            raw=handle.readline(65537)
            if not raw or len(raw)<65537 and not raw.endswith(b"\n"):break
            if not raw.endswith(b"\n"):raise ValueError("unterminated line exceeds limit")
            if handle.tell()-start>350000:break
            records.append(raw);ends.append(handle.tell())
            if task.get("template_format")=="cri":
                parts=raw.split(b" ",3)
                if len(parts)==4 and parts[2]==b"P":pending.add(parts[1])
                elif len(parts)==4 and parts[2]==b"F":pending.discard(parts[1])
            if not pending:
                if marker:
                    peek=handle.peek(256)
                    if peek and not marker.match(peek[:256].decode("utf8",errors="replace")):
                        continue
                safe_count=len(records)
                if len(records)>=24:
                    if task.get("template_format")=="multiline":
                        continuation=handle.peek(16)
                        if continuation.startswith((b" ",b"\t",b"Caused by:",b"Suppressed:",b"... ")):continue
                    break
        if not safe_count:
            if marker and (len(records)>=100 or handle.tell()-start>350000):
                raise ValueError("多行事件超过单次采集上限")
            return None
        records=records[:safe_count];end=ends[safe_count-1]
        digest=hashlib.sha256(f"{task['id']}|{identity}|{start}|{task['format']}|{task.get('template_id')}".encode())
        for line in records:digest.update(line)
        events=[line.decode("utf8",errors="replace").rstrip("\r\n") for line in records] if task.get("template_id") else [parse_line(line,task["format"],path) for line in records]
        diag={"path":str(path),"offset_start":start,"offset_end":end,"file_size":info.st_size,
              "read_seconds":max(.000001,time.monotonic()-started)}
        return {"task_id":task["id"],"batch_id":digest.hexdigest(),"events":events,"diagnostic":diag},identity,end


def collect(opener,base,auth,db,explicit,dirs,previous,monitor=None,watched=()):
    result,previous=metrics(previous)
    response=post(opener,base,"agent-heartbeat",auth,{"version":"rd-collector/1","host":socket.gethostname(),"os_name":platform.system(),"os_release":platform.release(),"metrics":result,"processes":process_snapshot(watched)})
    if monitor is not None:monitor["interval_sec"]=response.get("interval_sec")
    failed=False
    for task in response["tasks"]:
        try:
            for matched in matching_paths(task["path"],explicit,dirs):
                row=read_batch({**task,"path":str(matched)},db,explicit,dirs)
                if not row:continue
                payload,identity,end=row
                counts=post(opener,base,"agent-batch",auth,payload)
                acknowledged=counts.get("input_lines",sum(counts[k] for k in ("accepted","sampled","rejected")))
                if acknowledged!=len(payload["events"]):raise ValueError("unexpected batch receipt")
                with db:
                    db.execute("INSERT OR REPLACE INTO file_offsets VALUES(?,?,?,?)",(task["id"],payload["diagnostic"]["path"],identity,end))
                    db.execute("INSERT OR REPLACE INTO offsets(task_id,file_id,pos) VALUES(?,?,?)",(task["id"],identity,end))
                print("task={} accepted={} sampled={} rejected={}".format(task["id"],counts["accepted"],counts["sampled"],counts["rejected"]))
        except (OSError,ValueError,KeyError) as exc:
            print("task {}: {}".format(task.get("id","?"),exc),file=sys.stderr)
            failed=True
    return previous,failed


def private_token_file(path):
    if os.name!="nt":return not path.stat().st_mode & 0o077
    # Windows ACLs express access independently of POSIX permission bits.
    script=(
        "$ErrorActionPreference='Stop';$u=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
        "$ok=@($u,'S-1-5-18','S-1-5-32-544');$acl=Get-Acl -LiteralPath $env:RD_COLLECT_TOKEN_ACL_PATH;"
        "$rules=$acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]);"
        "foreach($r in $rules){if($r.AccessControlType -eq 'Allow' -and "
        "($r.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::ReadData) -and "
        "$r.IdentityReference.Value -notin $ok){exit 2}};exit 0")
    try:
        executable=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        proc=subprocess.run([str(executable),"-NoProfile","-NonInteractive","-Command",script],
            env={**os.environ,"RD_COLLECT_TOKEN_ACL_PATH":str(path.resolve(strict=True))},capture_output=True,timeout=7)
        return proc.returncode==0
    except (OSError,KeyError,subprocess.SubprocessError):return False


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url",required=True)
    p.add_argument("--ca-file",type=Path,help="trust the provided private CA for this HTTPS collector connection")
    p.add_argument("--agent-id",required=True,type=int)
    p.add_argument("--token-file",required=True,type=Path)
    p.add_argument("--file",action="append",default=[],type=Path,help="explicit allowed local log file (repeatable)")
    p.add_argument("--allow-dir",action="append",default=[],type=Path,help="explicit allowed log directory (repeatable)")
    p.add_argument("--state",type=Path,required=True,help="local cursor SQLite database")
    p.add_argument("--interval",type=int,default=30)
    p.add_argument("--once",action="store_true")
    p.add_argument("--monitor-pid",action="append",type=int,default=[],help="include this local process in metrics")
    args=p.parse_args()
    os.umask(0o077)
    base=base_url(args.base_url)
    explicit={path.resolve(strict=True) for path in args.file}
    dirs={path.resolve(strict=True) for path in args.allow_dir}
    if not all(path.is_dir() and path.parent!=path for path in dirs):
        p.error("choose specific existing log directories")
    if not all(path.is_file() for path in explicit):p.error("--file must be a regular file")
    if not private_token_file(args.token_file):p.error("token file must be private (POSIX 0600 or a restricted Windows ACL)")
    if any(permitted(path.resolve(),explicit,dirs) for path in (args.token_file,args.state)):
        p.error("keep the token and state outside allowed collection paths")
    if not 1<=args.interval<=3600:p.error("--interval must be 1..3600")
    auth={"agent_id":args.agent_id,"token":args.token_file.read_text().strip()}
    handlers=[NoRedirect()]
    if args.ca_file:
        if not base.startswith("https://"):
            p.error("--ca-file requires an HTTPS collector origin")
        handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(args.ca_file))))
    opener=urllib.request.build_opener(*handlers)
    db=sqlite3.connect(args.state)
    db.execute("CREATE TABLE IF NOT EXISTS offsets(task_id INTEGER PRIMARY KEY,file_id TEXT NOT NULL,pos INTEGER NOT NULL)")
    previous=None
    monitoring={}
    while True:
        try: previous,failed=collect(opener,base,auth,db,explicit,dirs,previous,monitoring,args.monitor_pid)
        except (OSError,ValueError,KeyError) as exc:
            print("collection cycle failed: "+str(exc),file=sys.stderr);failed=True
        if args.once:return int(failed)
        time.sleep(monitoring.get("interval_sec") or args.interval)


if __name__=="__main__":
    sys.exit(main())
