"""Restricted monitoring, scheduling and local MCP extensions for the R&D console."""
import datetime
import hashlib
import hmac
import secrets
import json
import os
import time
from pathlib import Path

SCHEMA="""
CREATE TABLE IF NOT EXISTS ops_delivery_attempts(kind TEXT,id INTEGER,attempt INTEGER,next_at INTEGER,status TEXT,reason TEXT,ts INTEGER,PRIMARY KEY(kind,id,attempt));
CREATE TABLE IF NOT EXISTS ops_mcp_links(id INTEGER PRIMARY KEY,name TEXT,kind TEXT,enabled INTEGER,owner_id INTEGER,department TEXT);
CREATE TABLE IF NOT EXISTS ops_skill_versions(skill_id INTEGER PRIMARY KEY,version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ops_run_context(run_id INTEGER PRIMARY KEY,agent_id INTEGER,elapsed_ms REAL,executor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ops_node_schedules(schedule_id INTEGER PRIMARY KEY REFERENCES ops_schedules(id),agent_id INTEGER NOT NULL REFERENCES ops_agents(id));
CREATE TABLE IF NOT EXISTS ops_node_links(link_id INTEGER PRIMARY KEY REFERENCES ops_mcp_links(id) ON DELETE CASCADE,agent_id INTEGER NOT NULL REFERENCES ops_agents(id));
CREATE TABLE IF NOT EXISTS ops_schedule_cron(schedule_id INTEGER PRIMARY KEY,expr TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ops_monitor_channels(agent_id INTEGER PRIMARY KEY,interval_sec INTEGER NOT NULL,window_min INTEGER NOT NULL,
 store_id INTEGER,owner_id INTEGER NOT NULL,last_write INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops_process_samples(id INTEGER PRIMARY KEY,agent_id INTEGER,ts INTEGER,payload TEXT);
CREATE INDEX IF NOT EXISTS ops_procs_by_agent ON ops_process_samples(agent_id,id);
CREATE TABLE IF NOT EXISTS ops_task_templates(task_id INTEGER PRIMARY KEY,template_id INTEGER);
CREATE TABLE IF NOT EXISTS ops_task_paths(task_id INTEGER,agent_id INTEGER,path TEXT,offset_start INTEGER,offset_end INTEGER,
 file_size INTEGER,read_seconds REAL,lines INTEGER,last_seen INTEGER,PRIMARY KEY(task_id,agent_id,path));
CREATE TABLE IF NOT EXISTS ops_task_modes(task_id INTEGER PRIMARY KEY,mode TEXT NOT NULL,deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops_run_agent(run_id INTEGER PRIMARY KEY,agent_id INTEGER NOT NULL);
"""


def install_mysql(db):
    # Collector paths can exceed a MySQL utf8mb4 index key. Preserve the full
    # path in diagnostics while enforcing the same task/agent/path identity.
    if db.execute_native("""SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
            AND TABLE_NAME='ops_task_paths' AND COLUMN_NAME='path_digest'""").fetchone() is None:
        db.execute_native("""ALTER TABLE ops_task_paths DROP PRIMARY KEY, MODIFY COLUMN path LONGTEXT NOT NULL,
            ADD COLUMN path_digest BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(path,256))) STORED,
            ADD UNIQUE INDEX ops_task_agent_path (task_id,agent_id,path_digest)""")


ALLOWED_KEYS=("demo","build")
TOOL={"redis":"redis_get","mysql":"mysql_lookup","s3":"s3_read_saved"}
SKILLS={
 "redis-get":("Redis 读取指定值","通过只读 MCP 读取本地部署者开放的样本键。","GET rd:probe:{key}"),
 "mysql-lookup":("MySQL 查询指定标签","从专用数据表按允许的标签进行参数化查询。","SELECT val FROM fixture WHERE label = ?"),
 "agent-health":("Agent 心跳检查","汇总当前账号可见的 Agent 心跳。","统计可见 Agent 的在线状态"),
 "ingest-summary":("近一小时采集量","查询可见日志库近一小时写入量。","按可见日志库聚合计数"),
 "error-summary":("近一小时错误分布","统计可见日志库的 ERROR 和 FATAL。","以 ERROR/FATAL 分组计数")}
def skill_meta(base):
    name,desc,preview=SKILLS[base]
    return {"name":name,"purpose":desc,"risk":"只读","timeout_sec":12,"preview":preview,"parameters":"key=demo|build" if base in ("redis-get","mysql-lookup") else "无","credentials":"服务端托管"}

def local_config():
    base=os.environ.get("RD_STATE_DIR")
    path=os.environ.get("RD_MCP_LOCAL_FILE") or (str(Path(base)/"rd-mcp/client.json") if base else None)
    try:
        if not path or Path(path).stat().st_mode&0o077:raise ValueError()
        cfg=json.loads(Path(path).read_text())
        if cfg["url"]!="http://127.0.0.1:18797/mcp" or len(cfg["token"])<28:raise ValueError()
        return cfg
    except (OSError,ValueError,KeyError,TypeError):raise ops.Problem(503,"local_mcp_not_configured")

def rpc(method,params):
    cfg=local_config()
    payload={"jsonrpc":"2.0","method":method,"params":params}
    if method!="notifications/initialized":payload["id"]=1
    raw=ops.post_configured(cfg["url"],payload,{"Authorization":"Bearer "+cfg["token"],"Accept":"application/json, text/event-stream",
        "MCP-Protocol-Version":"2025-03-26"},allow_loopback=True,timeout=4)
    if method=="notifications/initialized":return {}
    try:
        data=json.loads(raw)
        if data.get("id")!=1 or data.get("jsonrpc")!="2.0" or not isinstance(data.get("result"),dict):raise ValueError()
        return data["result"]
    except (TypeError,ValueError,AttributeError):raise ops.Problem(502,"local_mcp_bad_response")

def call_local(kind,key):
    if kind not in TOOL or key not in ALLOWED_KEYS:raise ops.Problem(400,"unsupported_key_or_tool")
    start=time.monotonic()
    init=rpc("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"rd-ops","version":"1"}})
    if init.get("protocolVersion")!="2025-03-26":raise ops.Problem(502,"mcp_version")
    rpc("notifications/initialized",{})
    metadata=rpc("tools/list",{})
    if TOOL[kind] not in [v.get("name") for v in metadata.get("tools",[])]:raise ops.Problem(502,"tool_missing")
    out=rpc("tools/call",{"name":TOOL[kind],"arguments":{"key":key}})
    if out.get("isError"):raise ops.Problem(503,"mcp_source_unavailable")
    try:
        facts=json.loads(out["content"][0]["text"])
        if facts["key"]!=key or not isinstance(facts["value"],str):raise ValueError()
    except (IndexError,KeyError,TypeError,ValueError):raise ops.Problem(502,"mcp_value_invalid")
    return {"connected":True,"tool":TOOL[kind],"key":key,"value":facts["value"],"elapsed_ms":round((time.monotonic()-start)*1000,2),"protocol":init["protocolVersion"]}

def links(db,actor,agent_id=None):
    acl,args=ops.scope(actor,"s")
    node_acl,node_args=ops.scope(actor,"a")
    conditions=["("+acl+")","(n.agent_id IS NULL OR ("+node_acl+"))"]
    args=[*args,*node_args]
    if agent_id is not None:
        ops.visible_object(db,"ops_agents",agent_id,actor)
        conditions.append("(n.agent_id IS NULL OR n.agent_id=?)")
        args.append(agent_id)
    return ops.rows(db,"SELECT s.id,s.name,s.kind,s.enabled,n.agent_id FROM ops_mcp_links s "
                    "LEFT JOIN ops_node_links n ON n.link_id=s.id LEFT JOIN ops_agents a ON a.id=n.agent_id "
                    "WHERE "+" AND ".join(conditions)+" ORDER BY s.id",args)

def manage_link(db,actor,b):
    ops.require_admin(actor)
    action=ops.choice(b,"action",("save","delete","check","read"))
    if action=="save":
        kind=ops.choice(b,"kind",TOOL)
        name=ops.textval(b,"name",96)
        aid=ops.integer(b,"agent_id") if b.get("agent_id") else None
        if aid:ops.visible_object(db,"ops_agents",aid,actor)
        values=(name,kind,ops.enabled(b),actor["id"],actor.get("department",""))
        if b.get("id") not in (None,""):
            key=ops.integer(b,"id")
            if not any(link["id"]==key for link in links(db,actor)):
                raise ops.Problem(404,"connection_not_found")
            db.execute("UPDATE ops_mcp_links SET name=?,kind=?,enabled=?,owner_id=?,department=? WHERE id=?",(*values,key))
        else:key=db.execute("INSERT INTO ops_mcp_links(name,kind,enabled,owner_id,department) VALUES(?,?,?,?,?)",values).lastrowid
        if aid:
            db.execute("INSERT OR REPLACE INTO ops_node_links VALUES(?,?)",(key,aid))
        return {"id":key,"name":name,"kind":kind,"enabled":bool(values[2])}
    link=next((x for x in links(db,actor) if x["id"]==ops.integer(b,"id")),None)
    if not link:raise ops.Problem(404,"connection_not_found")
    if action=="delete":
        db.execute("DELETE FROM ops_node_links WHERE link_id=?",[link["id"]])
        db.execute("DELETE FROM ops_mcp_links WHERE id=?",[link["id"]]);return {"id":link["id"],"deleted":True}
    if not link["enabled"]:raise ops.Problem(409,"connection_disabled")
    if link["kind"]=="s3":return scoped_s3(db,actor,link["id"],ops.integer(b,"object_id"))
    if getattr(db, "in_transaction", False):
        db.commit()
    return call_local(link["kind"],b.get("key","demo"))

def scoped_s3(db,actor,link,object_id):
    import objectstore,logdata
    try:objectstore.visible_object(db,actor,object_id)
    except logdata.Problem as exc:raise ops.Problem(exc.status,"saved_object_unavailable")
    if getattr(db, "in_transaction", False):
        db.commit()
    cfg=local_config()
    claims=json.dumps([actor["id"],link,object_id,int(time.time())+25,secrets.token_hex(8)],separators=(",",":"))
    token=hmac.new(cfg["token"].encode(),("rd-object-read/v1:"+claims).encode(),hashlib.sha256).hexdigest()
    init=rpc("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"rd-ops","version":"1"}})
    rpc("notifications/initialized",{})
    if "s3_read_saved" not in [m["name"] for m in rpc("tools/list",{})["tools"]]:raise ops.Problem(502,"tool_missing")
    reply=rpc("tools/call",{"name":"s3_read_saved","arguments":{"object_id":object_id,"ticket":claims+"."+token}})
    if reply.get("isError"):raise ops.Problem(503,"object_readback_failed")
    try:
        data=json.loads(reply["content"][0]["text"])
        if data.get("id")!=object_id or not data.get("verified"):raise ValueError()
    except (TypeError,ValueError,IndexError,KeyError):raise ops.Problem(502,"invalid_verification")
    return {"tool":"s3_read_saved","protocol":init["protocolVersion"],**data}

def skill_lookup(db,actor,skill,key,agent_id=None):
    kind="redis" if skill=="redis-get" else "mysql"
    if not any(v["enabled"] and v["kind"]==kind for v in links(db,actor,agent_id) if v["agent_id"] in (None,agent_id)):
        raise ops.Problem(409,"no_enabled_connection")
    if getattr(db, "in_transaction", False):
        db.commit()
    return call_local(kind,key)

def cron_values(part,lowest,highest):
    vals=set()
    for spec in part.split(","):
        item,sep,step=spec.partition("/")
        try:
            stride=int(step) if sep else 1
            if stride<1 or stride>highest+1:raise ValueError()
            if item=="*":lo,hi=lowest,highest
            elif "-" in item:lo,hi=map(int,item.split("-"))
            else:lo=hi=int(item)
            if not lowest<=lo<=hi<=highest:raise ValueError()
            vals.update(range(lo,hi+1,stride))
        except ValueError:raise ops.Problem(400,"invalid_cron")
    return sorted(vals)

def next_cron(expr,now):
    parts=expr.split()
    if len(parts)!=5 or len(expr)>120:raise ops.Problem(400,"invalid_cron")
    mins,hours,days,months,week=[cron_values(p,*bounds) for p,bounds in zip(parts,[(0,59),(0,23),(1,31),(1,12),(0,7)])]
    week={v%7 for v in week}
    base=datetime.datetime.fromtimestamp(now,datetime.timezone.utc)
    day=base.replace(hour=0,minute=0,second=0,microsecond=0)
    for i in range(5*366):
        at=day+datetime.timedelta(days=i)
        weekday=(at.weekday()+1)%7 in week
        in_days=at.day in days
        eligible=weekday or in_days if parts[2]!="*" and parts[4]!="*" else weekday and in_days
        if at.month not in months or not eligible:continue
        for hour in hours:
            for minute in mins:
                candidate=int(at.replace(hour=hour,minute=minute).timestamp())
                if candidate>now:return candidate
    raise ops.Problem(400,"cron_has_no_next_run")

import ops

def monitor_options(db,aid):
    row=ops.rows(db,"SELECT agent_id,interval_sec,window_min,store_id,owner_id,last_write FROM ops_monitor_channels WHERE agent_id=?",[aid])
    return row[0] if row else {"agent_id":aid,"interval_sec":None,"window_min":60,"store_id":None,"last_write":0}

def configure_monitor(db,actor,b):
    ops.require_admin(actor)
    aid=ops.integer(b,"agent_id");ops.visible_object(db,"ops_agents",aid,actor)
    period=ops.integer(b,"interval_sec",2,3600,60)
    window=ops.integer(b,"window_min",1,10080,60)
    sid=ops.integer(b,"store_id") if b.get("store_id") not in (None,"") else None
    if sid:ops.visible_object(db,"rdlog_stores",sid,actor)
    db.execute("INSERT OR REPLACE INTO ops_monitor_channels VALUES(?,?,?,?,?,0)",(aid,period,window,sid,actor["id"]))
    return monitor_options(db,aid)

def record_monitor(db,aid,now,metrics,processes,host):
    if not isinstance(processes,list) or len(processes)>32:raise ops.Problem(400,"invalid_process_snapshot")
    clean=[]
    for p in processes:
        if not isinstance(p,dict):raise ops.Problem(400,"invalid_process")
        pid=ops.integer(p,"pid");rss=ops.integer(p,"rss_kb",0,2**44)
        cpu=p.get("cpu_percent")
        if type(cpu) not in (int,float) or not 0<=cpu<=100000:raise ops.Problem(400,"invalid_process_cpu")
        clean.append({"pid":pid,"name":ops.textval(p,"name",100),"rss_kb":rss,"cpu_percent":round(cpu,2)})
    cfg=monitor_options(db,aid)
    if os.environ.get("YXL_DISABLE_AGENT_METRICS") == "1":
        return cfg
    if clean:
        db.execute("INSERT INTO ops_process_samples(agent_id,ts,payload) VALUES(?,?,?)",(aid,now,json.dumps(clean)))
        cutoff=db.execute("SELECT id FROM ops_process_samples WHERE agent_id=? ORDER BY id DESC LIMIT 1 OFFSET 179",(aid,)).fetchone()
        if cutoff:
            db.execute("DELETE FROM ops_process_samples WHERE agent_id=? AND id<?",(aid,cutoff[0]))
    if cfg["store_id"] and now-cfg["last_write"]>=cfg["interval_sec"]:
        actor=ops.job_owner(db,cfg["owner_id"])
        if ops.job_may_access(db,actor,"rdlog_stores",cfg["store_id"]) and ops.job_may_access(db,actor,"ops_agents",aid):
            import logdata
            logdata.ingest_batch(db,cfg["store_id"],[{"message":"Agent 主机指标采样","level":"INFO",
                "fields":{"source":"rd-monitor","host":host,"agent_id":aid,**metrics}}],actor=actor)
            db.execute("UPDATE ops_monitor_channels SET last_write=? WHERE agent_id=?",(now,aid))
    return cfg

def processes(db,actor,query):
    aid=ops.integer(query,"agent_id");ops.visible_object(db,"ops_agents",aid,actor)
    cfg=monitor_options(db,aid)
    window=ops.integer(query,"window_min",1,10080,cfg["window_min"])
    start=int(time.time())-window*60
    found=ops.rows(db,"SELECT ts,payload FROM ops_process_samples WHERE agent_id=? AND ts>=? ORDER BY id DESC LIMIT 1",[aid,start])
    return {"agent_id":aid,"items":json.loads(found[0]["payload"]) if found else [],"ts":found[0]["ts"] if found else None}
