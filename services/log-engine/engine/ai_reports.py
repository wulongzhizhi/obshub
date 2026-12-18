"""Bounded, read-only time windows for model evidence, with explicit source provenance."""
import datetime
import json
import os
import re
import stat
from urllib.parse import urlsplit
from pathlib import Path

SCHEMA="""
CREATE TABLE IF NOT EXISTS rd_ai_limits(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 max_rows INTEGER NOT NULL,max_groups INTEGER NOT NULL,max_steps INTEGER NOT NULL);
INSERT OR IGNORE INTO rd_ai_limits VALUES(1,10,8,2);
"""
def limits(db):
    return dict(db.execute("SELECT max_rows,max_groups,max_steps FROM rd_ai_limits WHERE singleton=1").fetchone())

def save_limits(db,body):
    old=limits(db)
    settings={}
    for key,maxvalue in (("max_rows",50),("max_groups",50),("max_steps",2)):
        value=body.get(key,old[key])
        if type(value) is not int or not 1<=value<=maxvalue:raise ValueError("invalid "+key)
        settings[key]=value
    db.execute("UPDATE rd_ai_limits SET max_rows=:max_rows,max_groups=:max_groups,max_steps=:max_steps WHERE singleton=1",settings)

def provider_config(name):
    prefix={"openai":"RD_OPENAI","deepseek":"RD_DEEPSEEK","qwen":"RD_QWEN"}[name]
    url=os.environ.get(prefix+"_BASE_URL") or (os.environ.get("RD_AI_BASE_URL") if name=="openai" else None)
    filename=os.environ.get(prefix+"_KEY_FILE") or (os.environ.get("RD_AI_API_KEY_FILE") if name=="openai" else None)
    return url,Path(filename) if filename else None

def provider_user_agent(provider,key):
    value=os.environ.get("RD_"+provider.upper()+"_USER_AGENT","")
    if not value:return None
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./();,_-]{0,159}",value)
            or key in value or re.search(r"(?i)\b(?:sk-|bearer\b|authorization\b|api[_-]?key\b|token\b)",value)):
        raise ValueError("invalid provider user agent")
    return value

def cloud_setup(provider):
    url, file = provider_config(provider)
    try:
        parts = urlsplit(url or "")
        valid_url = bool(parts.scheme == "https" and parts.hostname and not parts.username
                         and not parts.password and not parts.query and not parts.fragment
                         and parts.port != 0 and not any(c.isspace() for c in url))
    except ValueError:
        valid_url = False
    endpoint = "就绪" if valid_url else ("需要有效的 HTTPS 端点" if url else "未配置")
    credential = "未配置"
    if file is not None:
        try:
            info = file.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or not os.access(file, os.R_OK):
                credential = "需要仅服务账户可读的常规文件"
            elif not 1 <= info.st_size <= 16 * 1024:
                credential = "凭据文件为空或过大"
            else:
                try:
                    provider_key(file)
                    credential = "就绪"
                except ValueError:
                    credential = "凭据文件格式无效"
        except OSError:
            credential = "文件不可读"
    return {"provider":provider, "endpoint":endpoint, "credential":credential,
            "configured":valid_url and credential=="就绪"}


def provider_key(file):
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("invalid key file permissions")
        value = stream.read(16 * 1024 + 1)
    if len(value) > 16 * 1024 or not re.fullmatch(rb"[!-~]+", value.strip()):
        raise ValueError("invalid key file")
    return value.strip().decode("ascii")


def identifier(value):
    if isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:/._-]{0,191}",value):
        return value
    return None


def header_identifier(value):
    if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,191}",value) and not value.lower().startswith(("sk-","http:","https:","bearer:")):
        return value
    return None

def parse_openai_response(raw):
    """Read the completed response and its output text, including streamed-only items."""
    parts = {}
    def collect_item(index, item):
        if item.get("type") != "message" or item.get("role", "assistant") != "assistant":
            return
        if item.get("status", "completed") != "completed":
            raise ValueError("unfinished assistant message")
        for position, block in enumerate(item.get("content", [])):
            if block.get("type") == "output_text" and isinstance(block.get("text"), str) and block["text"]:
                parts[index, position] = block["text"]

    text = raw.decode("utf-8-sig").strip()
    if text.startswith("{"):
        response = json.loads(text)
    else:
        response = None
        for frame in re.split(r"\n\n+", text.replace("\r\n", "\n").replace("\r", "\n")):
            lines = [line[5:].removeprefix(" ") for line in frame.split("\n") if line.startswith("data:")]
            data = "\n".join(lines)
            if not data or data == "[DONE]":
                continue
            event = json.loads(data)
            kind = event["type"]
            if kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
                raise ValueError("unsuccessful response event")
            if kind == "response.completed":
                if response is not None:
                    raise ValueError("duplicate terminal event")
                response = event["response"]
            elif kind in ("response.output_text.delta", "response.output_text.done", "response.output_item.done"):
                if response is not None:
                    raise ValueError("output after terminal event")
                index = event["output_index"]
                if type(index) is not int or index < 0:
                    raise ValueError("invalid output index")
                if kind == "response.output_item.done":
                    collect_item(index, event["item"])
                else:
                    position = event["content_index"]
                    if type(position) is not int or position < 0:
                        raise ValueError("invalid content index")
                    slot = index, position
                    if kind == "response.output_text.done":
                        parts[slot] = event["text"]
                    else:
                        parts[slot] = parts.get(slot, "") + event["delta"]
    if not isinstance(response, dict) or response.get("status") != "completed" or response.get("error"):
        raise ValueError("missing completed response")
    for index, item in enumerate(response.get("output", [])):
        collect_item(index, item)
    return response, "".join(parts[slot] for slot in sorted(parts))


def redacted_http_event(fields):
    """Select measured HTTP fields suitable for sending one log to an external service."""
    if not isinstance(fields, dict):
        raise ValueError("invalid_http_event")
    result = {}
    method = fields.get("method")
    if isinstance(method, str) and method in ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH", "CONNECT", "TRACE"):
        result["method"] = method
    status = fields.get("status")
    if not re.fullmatch(r"[1-5][0-9]{2}", str(status)):
        raise ValueError("http_status_required")
    result["status"] = int(status)
    protocol = fields.get("protocol")
    if isinstance(protocol, str) and re.fullmatch(r"HTTP/(?:1\.[01]|2(?:\.0)?|3(?:\.0)?)", protocol):
        result["protocol"] = protocol
    size = fields.get("body_bytes_sent")
    if re.fullmatch(r"[0-9]{1,15}", str(size)):
        result["body_bytes_sent"] = int(size)
    return result


def evidence(db,mode,base,params,clause,scope_args,store_id,now,options,scrub):
    import es_ops_bridge
    if es_ops_bridge.use_es():
        return es_ops_bridge.evidence_from_clause(db,mode,clause,scope_args,store_id,now,options,scrub)
    hour=3600
    duration=hour if mode=="hour-errors" else 7*24*hour
    def utc(t):
        return datetime.datetime.fromtimestamp(t,datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    today=datetime.datetime.fromtimestamp(now,datetime.timezone.utc).date()
    first=today-datetime.timedelta(days=6)
    start=now-duration if mode=="hour-errors" else datetime.datetime.combine(first,datetime.time.min,datetime.timezone.utc).timestamp()
    scoped=base+" AND e.ts>=? AND e.ts<?"
    bound=[*params,utc(start),utc(now+1)]
    used={r[0] for r in db.execute("SELECT DISTINCT e.store_id"+scoped,bound)}
    if mode=="hour-errors":
        scoped+=" AND e.level IN ('ERROR','FATAL')"
        n=db.execute("SELECT count(*)"+scoped,bound).fetchone()[0]
        facts={"window_hours":1,"errors":n,"steps":1}
        if options["max_steps"]>1:
            rows=db.execute("SELECT e.id,e.store_id,e.ts,e.level,e.message"+scoped+" ORDER BY e.ts DESC,e.id DESC LIMIT ?",[*bound,options["max_rows"]])
            facts.update(steps=2,records=[{**dict(r),"message":scrub(r["message"],180)} for r in rows])
    else:
        rows=db.execute("SELECT substr(e.ts,1,10) AS day,count(*) AS logs"+scoped+" GROUP BY 1 ORDER BY 1",bound)
        counts_by_day={r["day"]:r["logs"] for r in rows}
        days=[(first+datetime.timedelta(days=i)).isoformat() for i in range(7)]
        facts={"calendar_days":7,"timezone":"UTC","daily":[{"day":d,"logs":counts_by_day.get(d,0)} for d in days],"steps":1}
        if options["max_steps"]>1:
            within=clause; args=list(scope_args)
            if store_id is not None:within+=" AND s.id=?";args.append(store_id)
            # Include all contributing stores in history access checks, including stores with only incidents.
            counts=db.execute("SELECT s.id,s.name,count(*) AS alarms FROM ops_incidents i JOIN rdlog_stores s ON s.id=i.store_id WHERE "+within+
                " AND i.opened_at BETWEEN ? AND ? GROUP BY s.id,s.name ORDER BY alarms DESC,s.id",[*args,start,now])
            counts=list(counts);used.update(r["id"] for r in counts)
            facts.update(steps=2,alarm_sources=[dict(r) for r in counts[:options["max_groups"]]],alarm_total=sum(r["alarms"] for r in counts))
    facts.update(window_start=utc(start),as_of=utc(now))
    return facts,sorted(used)

SCHEMA+="""
CREATE TABLE IF NOT EXISTS rd_ai_threads(
 id INTEGER PRIMARY KEY,owner_id INTEGER NOT NULL REFERENCES users(id),title TEXT NOT NULL,
 store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),provider TEXT NOT NULL,model TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rd_ai_cloud_receipts(chat_id INTEGER PRIMARY KEY REFERENCES ops_chats(id), receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rd_ai_thread_posts(
 chat_id INTEGER PRIMARY KEY REFERENCES ops_chats(id),thread_id INTEGER NOT NULL REFERENCES rd_ai_threads(id));
"""

def thread_list(db,actor):
    import logdata
    scope,params=logdata.scope_clause(actor)
    return [dict(r) for r in db.execute(
        "SELECT t.id,t.title,t.store_id,t.provider,t.model FROM rd_ai_threads t JOIN rdlog_stores s ON s.id=t.store_id "+
        "WHERE t.owner_id=? AND "+scope+" ORDER BY t.id DESC",[actor["id"],*params])]

def thread(db,actor,identifier):
    return next((r for r in thread_list(db,actor) if r["id"]==int(identifier)),None)

def dispatch(db,method,path,query,body,actor):
    if path!="/rd/conversations":return None
    import logdata,ops
    if not actor:return 401,{"error":"需要登录"}
    if method=="GET":return 200,{"items":thread_list(db,actor)}
    if method!="POST":return 405,{"error":"需要 POST"}
    try:store=logdata.visible_store(db,actor,body.get("store_id"))
    except logdata.Problem as exc:return exc.status,{"error":str(exc)}
    title=str(body.get("title","")).strip()
    if not title or len(title)>128:return 400,{"error":"需要会话名称（最多128字符）"}
    cfg=ops.model_settings(db)
    if not cfg["enabled"] or body.get("model")!=cfg["model"]:return 400,{"error":"仅可选择管理员启用的模型"}
    rid=db.execute("INSERT INTO rd_ai_threads(owner_id,title,store_id,provider,model) VALUES(?,?,?,?,?)",
        (actor["id"],title,store["id"],cfg["provider"],cfg["model"])).lastrowid
    import lca_audit_logs
    lca_audit_logs.record_ai_conversation(db, thread_id=rid, user_id=actor["id"], title=title)
    return 201,{"id":rid,"title":title,"store_id":store["id"],"provider":cfg["provider"],"model":cfg["model"]}

def fact_text(mode,facts):
    if mode=="hour-errors":
        ids="、".join("#"+str(row["id"]) for row in facts.get("records",[]))
        return "最近一小时共有 "+str(facts["errors"])+" 条错误日志。"+(" 样本为 "+ids+"。" if ids else "")
    if mode=="today-alert-sources":
        names="、".join(row["source"]+" "+str(row["alarms"])+" 起" for row in facts["sources"])
        return "今日（北京时间）新增告警 "+str(facts["total"])+" 起。"+("来源排名为 "+names+"。" if names else "")
    if mode=="weekly":
        daily="，".join(row["day"]+" "+str(row["logs"])+" 条" for row in facts["daily"])
        result="UTC 每日日志量为 "+daily+"。"
        if "alarm_total" in facts:
            sources="，".join(row["name"]+" "+str(row["alarms"])+" 起" for row in facts["alarm_sources"])
            result+=" 期间新告警共 "+str(facts["alarm_total"])+" 起。"+(" 按来源统计为 "+sources+"。" if sources else "")
        return result
    return None

def highlights(facts):
    """Bound a model-selected emphasis to text computed from the verified result."""
    counts=facts["daily"]
    peak=max(row["logs"] for row in counts)
    peaks="、".join(row["day"] for row in counts if row["logs"]==peak)
    empty=sum(row["logs"]==0 for row in counts)
    return {"PEAK":f"单日最高为 {peak} 条，日期为 {peaks}。","EMPTY":f"其中有 {empty} 天没有日志。",
            "TOTAL":f"这七个 UTC 日期合计 {sum(row['logs'] for row in counts)} 条日志。"}
