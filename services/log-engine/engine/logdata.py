"""Independent scoped log storage, ingestion, reporting and CSV exports."""
import contextlib
import csv
import gzip
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import shlex
import threading
import time
import mysql_db
import runtime_mysql
import flow_redaction
import format_registry
try:
    import official_nginx
except ImportError:
    official_nginx = None
try:
    import orgadmin
except ImportError:
    orgadmin = None
from datetime import datetime, time as dt_time, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


SCHEMA = """
CREATE TABLE IF NOT EXISTS rdlog_stores(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, owner_id INTEGER NOT NULL,
 department TEXT NOT NULL, busi_group_id INTEGER NOT NULL DEFAULT 0, key_hash TEXT NOT NULL, quota_daily INTEGER NOT NULL DEFAULT 0,
 sample_rate REAL NOT NULL DEFAULT 1, drop_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rdlog_store_key_lookup ON rdlog_stores(key_hash);
CREATE TABLE IF NOT EXISTS rdlog_kafka_intake_stores(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id)
);
CREATE TABLE IF NOT EXISTS rdlog_events(
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),
 ts TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL, trace_id VARCHAR(256) NOT NULL DEFAULT '',
 fields_json TEXT NOT NULL DEFAULT '{}', bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS rdlog_events_store_time ON rdlog_events(store_id,ts);
CREATE INDEX IF NOT EXISTS rdlog_events_trace ON rdlog_events(trace_id,ts);
CREATE TABLE IF NOT EXISTS rdlog_usage(
 store_id INTEGER NOT NULL, day TEXT NOT NULL, accepted INTEGER NOT NULL DEFAULT 0,
 sampled INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(store_id,day)
);
CREATE TABLE IF NOT EXISTS rdlog_fields(
 id INTEGER PRIMARY KEY,store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),
 name TEXT NOT NULL,description TEXT NOT NULL,kind TEXT NOT NULL,UNIQUE(store_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_templates(
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),name TEXT NOT NULL,
 format TEXT NOT NULL,delimiter TEXT NOT NULL,columns_json TEXT NOT NULL,UNIQUE(store_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_tasks(
 id INTEGER PRIMARY KEY,store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),name TEXT NOT NULL,
 template_id INTEGER NOT NULL REFERENCES rdlog_templates(id),active INTEGER NOT NULL DEFAULT 1,
 UNIQUE(store_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_packs(
 id INTEGER PRIMARY KEY,store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),
 name TEXT NOT NULL,installed_at TEXT NOT NULL,UNIQUE(store_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_boards(
 id INTEGER PRIMARY KEY,owner_id INTEGER NOT NULL,name TEXT NOT NULL,query_json TEXT NOT NULL,
 UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_exports(
 id INTEGER PRIMARY KEY,owner_id INTEGER NOT NULL,created_at TEXT NOT NULL,filename TEXT NOT NULL,
 csv_text TEXT NOT NULL,store_ids TEXT NOT NULL,row_count INTEGER NOT NULL
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_template_options(
 template_id INTEGER PRIMARY KEY REFERENCES rdlog_templates(id),
 pattern TEXT NOT NULL DEFAULT '',continuation TEXT NOT NULL DEFAULT 'stacktrace'
);
CREATE TABLE IF NOT EXISTS rdlog_derived(
 store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),name TEXT NOT NULL,
 source TEXT NOT NULL,transform TEXT NOT NULL,PRIMARY KEY(store_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_store_policy(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id),soft_daily INTEGER NOT NULL DEFAULT 0,
 quota_mode TEXT NOT NULL DEFAULT 'hard',keep_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS rdlog_deadletters(
 id INTEGER PRIMARY KEY,store_id INTEGER NOT NULL REFERENCES rdlog_stores(id),received_at TEXT NOT NULL,
 reason TEXT NOT NULL,ts TEXT NOT NULL,level TEXT NOT NULL,message TEXT NOT NULL,
 trace_id TEXT NOT NULL,fields_json TEXT NOT NULL,bytes INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS rdlog_deadletters_store ON rdlog_deadletters(store_id,id);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_saved(
 id INTEGER PRIMARY KEY,owner_id INTEGER NOT NULL,name TEXT NOT NULL,query_json TEXT NOT NULL,UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS rdlog_lifecycle(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id),description TEXT NOT NULL DEFAULT '',
 retention_days INTEGER NOT NULL DEFAULT 14
);
CREATE TABLE IF NOT EXISTS rdlog_export_queue(
 export_id INTEGER PRIMARY KEY REFERENCES rdlog_exports(id),query_json TEXT NOT NULL,
 state TEXT NOT NULL,error TEXT NOT NULL DEFAULT ''
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_receipts(
 trace TEXT PRIMARY KEY,store_id INTEGER NOT NULL,received TEXT NOT NULL,
 accepted INTEGER NOT NULL,sampled INTEGER NOT NULL,rejected INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rdlog_receipt_events(
 trace TEXT NOT NULL, event_id INTEGER NOT NULL, store_id INTEGER NOT NULL, day TEXT NOT NULL,
 PRIMARY KEY(trace,event_id)
);
"""
SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_board_panels(board_id INTEGER PRIMARY KEY REFERENCES rdlog_boards(id),panels_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rdlog_ingest_bytes(store_id INTEGER NOT NULL,day TEXT NOT NULL,bytes INTEGER NOT NULL,
 PRIMARY KEY(store_id,day));
"""
SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_record_start(template_id INTEGER PRIMARY KEY REFERENCES rdlog_templates(id),pattern TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rdlog_line_filters(
 template_id INTEGER PRIMARY KEY REFERENCES rdlog_templates(id),
 include_text TEXT NOT NULL DEFAULT '', exclude_text TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rdlog_pack_collectors(pack_id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdlog_pack_links(
 pack_id INTEGER PRIMARY KEY REFERENCES rdlog_packs(id),template_id INTEGER NOT NULL,
 task_id INTEGER NOT NULL,rule_id INTEGER NOT NULL
);
"""
import store_lifecycle

SCHEMA += runtime_mysql.SQLITE_SCHEMA + store_lifecycle.SCHEMA
if official_nginx is not None:
    SCHEMA += official_nginx.SCHEMA
FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
BUILTIN = {"level", "message", "trace_id", "ts", "store_id", "bytes", "id"}
OPS = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
LEVELS = {"TRACE", "DEBUG", "INFO", "NOTICE", "WARN", "ERROR", "CRITICAL", "FATAL"}


SCHEMA += """
CREATE TABLE IF NOT EXISTS rdlog_envs(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 code TEXT NOT NULL UNIQUE,
 name TEXT NOT NULL,
 color TEXT NOT NULL DEFAULT 'blue',
 sort_order INTEGER NOT NULL DEFAULT 10,
 is_default INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL
);
"""
SCHEMA += flow_redaction.SCHEMA


class Problem(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.status = code


def fail(message, status=400):
    raise Problem(status, message)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def iso(value):
    if not isinstance(value, str) or len(value) > 48:
        fail("时间需为含时区的 ISO 8601 时间")
    try:
        value = re.sub(r"(\.\d{6})\d+(?=Z|[+-]|$)", r"\1", value)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            fail("时间缺少时区")
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        fail("时间需为含时区的 ISO 8601 时间")


def resolve_timezone(tz_name=None):
    # 优化（yxl-0.019-ha-rc.1）：统一解析 IANA 时区参数，未指定时默认跟随 RD_DASHBOARD_TIMEZONE（Asia/Shanghai）
    default_tz = os.environ.get("RD_DASHBOARD_TIMEZONE", "Asia/Shanghai").strip() or "Asia/Shanghai"
    raw = (str(tz_name).strip() if tz_name not in (None, "") else "") or default_tz
    if len(raw) > 64:
        fail("时区参数无效")
    try:
        zone = ZoneInfo(raw)
    except Exception:
        fail("不支持的时区参数：" + raw)
    return zone.key, zone


def histogram_bounds(data, bucket, max_buckets=750):
    # 优化（yxl-0.019-ha-rc.1）：当查询带起止时间且预期桶数可控（<=750）时，返回对齐边界供补零分桶使用
    if not (data.get("start") and data.get("end")):
        return None
    start_dt = datetime.fromisoformat(iso(data["start"]).replace("Z", "+00:00"))
    end_dt = datetime.fromisoformat(iso(data["end"]).replace("Z", "+00:00"))
    if end_dt < start_dt:
        return None
    step_sec = {"minute": 60, "hour": 3600, "day": 86400}[bucket]
    if (end_dt - start_dt).total_seconds() / step_sec > max_buckets - 2:
        return None
    return start_dt, end_dt


def text_field(value, label, limit, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        fail(label + "格式或长度无效")
    return value


def integer(value, label, low=1, high=2**63 - 1):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not re.fullmatch(r"[0-9]{1,19}", str(value)):
        fail(label + "须为整数")
    result = int(value)
    if not low <= result <= high:
        fail(label + "超出范围")
    return result


def jdump(data):
    try:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        fail("无效 JSON 数据")


def key_name(name):
    if not isinstance(name, str) or not FIELD.fullmatch(name):
        fail("自定义字段名仅支持英文、数字和下划线，且不能以数字开头")
    return name


def list_keys(value):
    if not isinstance(value, list) or len(value) > 64:
        fail("字段列表格式无效")
    keys = [key_name(k) for k in value]
    if len(set(keys)) != len(keys):
        fail("字段名重复")
    return keys


def require_admin(actor):
    if not actor or actor.get("role") != "admin":
        fail("需要管理员权限", 403)


def scope_clause(actor, alias="s"):
    if not FIELD.fullmatch(alias):
        raise ValueError("invalid SQL alias")
    if not actor or actor.get("id") is None:
        return "0", []
    scope = actor.get("scope")
    if scope == "all":
        return "1", []
    if scope == "busi_group":
        if os.environ.get("RD_ROLES_CONFIG", "").strip():
            return "1", []
        gids = [int(g) for g in (actor.get("busi_group_ids") or [])]
        if not gids:
            return "0", []
        return alias + ".busi_group_id IN (" + ",".join("?" for _ in gids) + ")", gids
    if scope == "department" and actor.get("department"):
        return alias + ".department=?", [actor["department"]]
    if scope == "self":
        return alias + ".owner_id=?", [actor["id"]]
    return "0", []


def visible_store(db, actor, store_id):
    where, args = scope_clause(actor)
    r = db.execute("SELECT s.* FROM rdlog_stores s WHERE s.id=? AND " + where,
                   [integer(store_id, "日志库 ID"), *args]).fetchone()
    if r is None:
        fail("日志库不存在或不可访问", 404)
    return r


def policies(data, base=None):
    base = dict(base or {})
    quota = integer(data.get("quota_daily", base.get("quota_daily", 0)), "每日条数配额", 0, 1_000_000_000)
    rate = data.get("sample_rate", base.get("sample_rate", 1))
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 1:
        fail("采样率应介于 0 和 1")
    drops = list_keys(data.get("drop_fields", json.loads(base.get("drop_json", "[]"))))
    return quota, rate, jdump(drops)


def create_store(db, body, actor):
    require_admin(actor)
    if actor.get("scope") not in {"all", "self", "department", "busi_group"} or (actor["scope"] == "department" and not actor.get("department")):
        fail("账户未分配有效数据范围", 403)
    name = text_field(body.get("name"), "日志库名称", 96).strip()
    quota, rate, drops = policies(body)
    bg_raw = body.get("busi_group_id")
    if bg_raw is None or bg_raw == "":
        bg_ids = actor.get("busi_group_ids") or []
        busi_group_id = int(bg_ids[0]) if bg_ids else 0
    else:
        busi_group_id = integer(bg_raw, "业务组 ID", 0, 1_000_000_000)
    if actor.get("scope") == "busi_group" and busi_group_id not in set(actor.get("busi_group_ids") or []):
        fail("无权在该业务组下创建日志库", 403)
    key = secrets.token_urlsafe(36)
    external = runtime_mysql.required(db)
    binding = runtime_mysql.fresh_binding() if external else digest(key)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if hasattr(db, "acquire_catalog_lock"):
        db.acquire_catalog_lock()
    sid = db.execute("""SELECT max(coalesce((SELECT max(id) FROM rdlog_stores),0),
        coalesce((SELECT max(id) FROM rdlog_removed_stores),0))+1""").fetchone()[0]
    db.execute("""INSERT INTO rdlog_stores(id,name,owner_id,department,busi_group_id,key_hash,quota_daily,sample_rate,drop_json,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)""", (sid, name, actor["id"], actor.get("department") or "", busi_group_id, binding, quota, rate, drops, now()))
    write_extra_policy(db, sid, body)
    if external:
        runtime_mysql.bind_new(db, sid, name, binding, digest(key))
        sync_ingest_policy(db, sid)
    if os.environ.get("RD_INGEST_MODE") == "kafka":
        extra = extra_policy(db, sid)
        if extra["retention_days"] > 0:
            import dataflow
            with contextlib.suppress(dataflow.FlowError):
                dataflow.sync_store_retention_ilm(db, sid, extra["retention_days"])
    return {"id": sid, "name": name, "busi_group_id": busi_group_id, "api_key": key}


def default_search_env(db):
    try:
        row = db.execute("SELECT code FROM rd_search_envs WHERE is_default=1 ORDER BY sort_order, id LIMIT 1").fetchone()
        if row and row["code"]:
            return str(row["code"]).strip().lower()
    except Exception:
        pass
    return "test"


STORE_RENAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


def rename_store(db, actor, sid, new_name_raw):
    require_admin(actor)
    r = visible_store(db, actor, sid)
    new_name = text_field(new_name_raw, "日志库名称", 96).strip().lower()
    if not STORE_RENAME_RE.fullmatch(new_name) or "--" in new_name:
        fail("日志库名称须为 2~63 位小写字母、数字、连字符(-)或下划线(_)，且不能包含连续 --")
    if new_name == r["name"]:
        return r
    dup = db.execute("SELECT id FROM rdlog_stores WHERE name=? AND id<>?", (new_name, r["id"])).fetchone()
    if dup is not None:
        fail(f"日志库名称 {new_name} 已存在", 409)
    if runtime_mysql.required(db) or str(r["key_hash"] or "").startswith(runtime_mysql.MARKER):
        runtime_mysql.rename_store(db, r, new_name)
    db.execute("UPDATE rdlog_stores SET name=? WHERE id=?", (new_name, r["id"]))
    with contextlib.suppress(Exception):
        db.execute("UPDATE rd_onboarding_records SET store_name=? WHERE store_id=?", (new_name, r["id"]))
    return visible_store(db, actor, r["id"])


def default_retention_days():
    raw = os.environ.get("RD_DEFAULT_RETENTION_DAYS", "14").strip()
    try:
        days = int(raw)
    except ValueError:
        return 14
    return days if 0 <= days <= 3650 else 14


def extra_policy(db, sid):
    info = db.execute("SELECT description,retention_days FROM rdlog_lifecycle WHERE store_id=?", (sid,)).fetchone()
    metadata = dict(info) if info else {"description": "", "retention_days": default_retention_days()}
    obj = db.execute("SELECT soft_daily,quota_mode,keep_json FROM rdlog_store_policy WHERE store_id=?", (sid,)).fetchone()
    return {**metadata, **({"soft_daily": obj[0], "quota_mode": obj[1], "keep_levels": json.loads(obj[2])} if obj else {
        "soft_daily": 0, "quota_mode": "hard", "keep_levels": []})}


def stored_ingest_policy(db, row):
    return {**extra_policy(db, row["id"]), "quota_daily": row["quota_daily"],
            "sample_rate": row["sample_rate"], "drop_fields": json.loads(row["drop_json"])}


def read_ingest_policy(db, row):
    if runtime_mysql.parity_enabled():
        return runtime_mysql.ingest_policy(db, row)
    return stored_ingest_policy(db, row)


def sync_ingest_policy(db, sid):
    if not runtime_mysql.parity_enabled():
        return
    row = db.execute("SELECT * FROM rdlog_stores WHERE id=?", (sid,)).fetchone()
    policy = stored_ingest_policy(db, row)
    require_kafka_policy(policy["quota_daily"], policy)
    runtime_mysql.save_ingest_policy(db, row, policy)


def write_extra_policy(db, sid, data):
    cfg = extra_policy(db, sid)
    retention = integer(data.get("retention_days",cfg["retention_days"]),"保留天数",0,3650)
    desc = text_field(data.get("description",cfg["description"]),"说明",2048,empty=True)
    db.execute("INSERT INTO rdlog_lifecycle(store_id,description,retention_days) VALUES(?,?,?) "
               "ON CONFLICT(store_id) DO UPDATE SET description=excluded.description,retention_days=excluded.retention_days",
               (sid,desc,retention))
    soft = integer(data.get("soft_daily", cfg["soft_daily"]), "预警条数", 0, 1_000_000_000)
    mode = data.get("quota_mode", cfg["quota_mode"])
    levels = data.get("keep_levels", cfg["keep_levels"])
    if mode not in ("soft", "hard") or not isinstance(levels, list) or len(levels)>len(LEVELS):
        fail("无效的配额模式或保留级别")
    if any(not isinstance(v, str) or v.upper() not in LEVELS for v in levels):
        fail("保留级别无效")
    db.execute("INSERT INTO rdlog_store_policy(store_id,soft_daily,quota_mode,keep_json) VALUES(?,?,?,?) "
               "ON CONFLICT(store_id) DO UPDATE SET soft_daily=excluded.soft_daily,quota_mode=excluded.quota_mode,"
               "keep_json=excluded.keep_json", (sid,soft,mode,jdump(sorted({v.upper() for v in levels}))))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def public_store(row):
    obj = dict(row)
    obj.pop("key_hash", None)
    obj["drop_fields"] = json.loads(obj.pop("drop_json"))
    return obj


def line_filters(data):
    return {key: text_field(data.get(key, ""), "文本过滤词", 128, empty=True)
            for key in ("include_text", "exclude_text")}


def prepare_filtered(events, template):
    logical = prep_lines(events, template)
    if not template:
        return logical, 0
    include, exclude = template["include_text"] or "", template["exclude_text"] or ""
    if not include and not exclude:
        return logical, 0
    selected = []
    for event in logical:
        value = event.get("message", "") if isinstance(event, dict) else event
        text_field(value, "待过滤文本", 65536, empty=True)
        if (not include or include in value) and (not exclude or exclude not in value):
            selected.append(event)
    return selected, len(logical) - len(selected)


# SHA-256 of the two parse_config strings shipped in official Nginx Access 1.0.0.
# Keep their original expressions in the template, while preventing arbitrary regex execution.
LCA_NGINX_PATTERN_DIGESTS = {
    "b36b77b152e7efc7a17b83c8c9917516ae261995ca2da420388fa8ff3dbc31f2",
    "2a098b1c1fc4ac06451776ddb9ce002ebfd4df100627ff9cfbea4f74a27d9217",
}


def lca_nginx_pattern(pattern):
    if not isinstance(pattern, str) or len(pattern) > 2048 or digest(pattern) not in LCA_NGINX_PATTERN_DIGESTS:
        fail("需要官方 Nginx Access 内容包中的 access 或 error 原始表达式")
    return re.compile(pattern, re.ASCII)


def template_shape(body):
    fmt = body.get("format", "raw")
    if fmt not in ("raw", "json", "delimited", "csv", "regex", "multiline", "cri", "combined", "preset", "lca-nginx"):
        fail("解析格式支持 raw、json、csv、delimited、regex、multiline、cri、combined、preset、lca-nginx")
    prefix=body.get("start_pattern","")
    if prefix:
        if fmt in ("cri","multiline"):fail("CRI 或内置多行模式已定义分段规则")
        import collector
        try:collector.record_start_pattern(prefix)
        except ValueError as exc:fail(str(exc))
    columns = list_keys(body.get("columns", []))
    delim = body.get("delimiter", ",")
    if not isinstance(delim, str) or len(delim) != 1 or delim in "\r\n\x00":
        fail("分隔符必须为单个可用字符")
    if fmt in ("delimited", "csv") and not columns:
        fail("分隔格式需要列名")
    if fmt == "preset" and (not isinstance(body.get("preset"),str) or body["preset"] not in format_registry.registry()):
        fail("需要选择已安装的内置格式")
    if fmt == "lca-nginx":
        lca_nginx_pattern(body.get("pattern"))
    if fmt == "regex":
        regex_parts(body.get("pattern"))
    if fmt == "multiline" and body.get("continuation", "stacktrace") not in ("indent","stacktrace"):
        fail("多行模式支持 indent、stacktrace")
    return fmt, delim, columns


HTTP_COMBINED = re.compile(
    r'(?P<client>\S+) \S+ \S+ \[(?P<time>[^]\r\n]{1,45})\] '
    r'"(?P<method>[A-Z]{1,16}) (?P<path>[^ "]+) HTTP/(?P<http_version>[0-9]+\.[0-9]+)" '
    r'(?P<status>[1-5][0-9]{2}) (?P<sent>[0-9]{1,16}|-)'
    r'(?: "(?P<referer>[^"\r\n]*)" "(?P<user_agent>[^"\r\n]*)")?'
)


def combined_event(line):
    match = HTTP_COMBINED.fullmatch(line)
    if not match:
        fail("访问日志与 common/combined 格式不匹配")
    values = {k: v for k, v in match.groupdict().items() if v is not None}
    try:
        stamp = datetime.strptime(values.pop("time"), "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        fail("访问日志时间无效")
    status = int(values["status"])
    values["status"] = status
    sent = values.pop("sent")
    if sent != "-":
        values["response_bytes"] = int(sent)
    return {"ts": stamp.isoformat(), "level": "ERROR" if status >= 500 else "WARN" if status >= 400 else "INFO",
            "message": line, "fields": values}


def lca_nginx_event(line, pattern):
    match = lca_nginx_pattern(pattern).fullmatch(line)
    if not match:
        fail("日志行与官方 Nginx 模板不匹配")
    fields = {name: value for name, value in match.groupdict().items() if value is not None}
    event = {"message": line, "fields": fields}
    if "status" in fields:
        status = int(fields["status"])
        fields["body_bytes_sent"] = integer(fields["body_bytes_sent"], "body_bytes_sent", 0)
        event["level"] = "ERROR" if status >= 500 else "WARN" if status >= 400 else "INFO"
        try:
            event["ts"] = datetime.strptime(fields["time_local"], "%d/%b/%Y:%H:%M:%S %z").isoformat()
        except ValueError:
            fail("Nginx 访问日志时间无效")
    else:
        level = fields["level"].upper()
        level = {"CRIT": "CRITICAL", "ALERT": "CRITICAL", "EMERG": "FATAL"}.get(level, level)
        event["level"] = level if level in LEVELS else "INFO"
        # Nginx error timestamps have no UTC offset. Retain the original captured timestamp.
    return event


def parse_line(line, template):
    text_field(line, "原始日志", 65536, empty=True)
    fmt = template["format"] if template else "raw"
    if fmt in ("raw", "multiline"):
        return {"message": line}
    if fmt == "preset":
        try:
            return format_registry.parse(template["pattern"],line)
        except ImportError:
            fail("内置格式引擎未安装",503)
        except ValueError as exc:
            fail(str(exc))
    if fmt == "lca-nginx":
        return lca_nginx_event(line, template["pattern"])
    if fmt == "combined":
        return combined_event(line)
    if fmt == "json":
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            fail("日志行无法按 JSON 解析")
        if not isinstance(doc, dict):
            fail("JSON 日志行须为对象")
    elif fmt == "regex":
        doc = regex_match(line, template["pattern"])
    elif fmt == "cri":
        bits = line.split(" ", 3)
        if len(bits) != 4 or bits[1] not in ("stdout", "stderr") or bits[2] not in ("P", "F"):
            fail("CRI 日志需包含时间、stdout/stderr、P/F 标记和消息")
        return {"ts":iso(bits[0]), "message":bits[3], "level":"WARN" if bits[1]=="stderr" else "INFO",
                "fields":{"stream":bits[1], "partial":bits[2]=="P"}}
    else:
        try:
            values = next(csv.reader([line], delimiter=template["delimiter"], strict=True))
        except (StopIteration, csv.Error):
            fail("日志行无法按分隔符解析")
        cols = json.loads(template["columns_json"])
        if len(cols) != len(values):
            fail("分隔日志列数不符")
        doc = dict(zip(cols, values))
    fields = doc.pop("fields", {})
    if not isinstance(fields, dict):
        fail("fields 须为对象")
    reserved = {"message", "level", "trace_id", "ts"}
    known = {k: doc.pop(k) for k in list(doc) if k in reserved}
    known.setdefault("message", "")
    return {**known, "fields": {**doc, **fields}}


def clean_event(item, tpl, drops, stamp, source_fields=None):
    if isinstance(item, str):
        item = parse_line(item, tpl)
    if not isinstance(item, dict):
        fail("日志记录须为对象或原始文本")
    msg = text_field(item.get("message"), "message", 65536, empty=True)
    level = text_field(item.get("level", "INFO"), "level", 16).upper()
    if level == "WARNING":
        level = "WARN"
    if level not in LEVELS:
        fail("未知日志级别")
    trace = text_field(item.get("trace_id", ""), "trace_id", 256, empty=True).strip()
    # v0.4.6: 清洗无效占位 trace_id（如 unavailable / null / -），避免污染关联检索与 Jaeger 400 报错
    if trace.lower() in ("unavailable", "unknown", "none", "null", "nil", "n/a", "undefined", "-"):
        trace = ""
    ts = iso(item["ts"]) if "ts" in item else stamp
    fields = item.get("fields", {})
    if not isinstance(fields, dict) or len(fields) > 128:
        fail("fields 需为最多 128 个键的对象")
    if source_fields:
        fields = {**fields, **source_fields}
    encoded = jdump({key_name(k): v for k, v in fields.items() if k not in drops})
    size = len(msg.encode()) + len(encoded.encode())
    if size > 131072:
        fail("单条日志正文与字段合计超过 128 KiB", 413)
    return ts, level, msg, trace, encoded, size


def capture_plan(db, store_id, actor, api_key, template_id, external):
    sid = integer(store_id, "日志库 ID")
    if actor is None:
        row = db.execute("SELECT * FROM rdlog_stores WHERE id=?", (sid,)).fetchone()
        if not isinstance(api_key, str) or len(api_key) > 256 or row is None:
            fail("无效日志库凭证", 401)
    else:
        require_admin(actor)
        row = visible_store(db, actor, sid)
    if external or row["key_hash"].startswith(runtime_mysql.MARKER):
        runtime_mysql.authorize(db, row, digest(api_key) if actor is None else None)
    elif actor is None and not hmac.compare_digest(digest(api_key), row["key_hash"]):
        fail("无效日志库凭证", 401)
    template = None
    if template_id is not None:
        template = db.execute(
            """SELECT t.*,o.pattern,o.continuation,f.include_text,f.exclude_text,m.pattern AS start_pattern
            FROM rdlog_templates t LEFT JOIN rdlog_record_start m ON m.template_id=t.id
            LEFT JOIN rdlog_template_options o ON o.template_id=t.id
            LEFT JOIN rdlog_line_filters f ON f.template_id=t.id WHERE t.id=? AND t.store_id=?""",
            (integer(template_id, "模板 ID"), sid),
        ).fetchone()
        if not template:
            fail("本库找不到指定模板", 404)
    return row, template


def normalize_batch(events, template, drops, stamp, source_fields=None):
    if not isinstance(events, list) or not 1 <= len(events) <= 500:
        fail("每批须包含 1 至 500 条日志")
    events, filtered = prepare_filtered(events, template)
    return [clean_event(item, template, drops, stamp, source_fields) for item in events], filtered


def redact_batch(prepared):
    try:
        prepared = [flow_redaction.normalized(record) for record in prepared]
    except RecursionError:
        fail("脱敏字段嵌套层级过深")
    if any(record[-1] > 131072 for record in prepared):
        fail("脱敏后单条正文与字段合计超过 128 KiB", 413)
    return prepared


def is_sampled(event, sample_rate, keep_levels):
    return (event[1] not in keep_levels and sample_rate < 1
            and secrets.randbelow(1_000_000) >= sample_rate * 1_000_000)


def kafka_store(db, sid):
    return db.execute("SELECT 1 FROM rdlog_kafka_intake_stores WHERE store_id=?", (sid,)).fetchone() is not None


def require_kafka_policy(quota, policy):
    if (quota or policy["soft_daily"]) and not runtime_mysql.parity_enabled():
        fail("Kafka 直写库的每日配额和预警需要 MySQL 配额配置", 409)


_INTERNAL_PUBLISHERS = None
_INTERNAL_PUBLISHERS_LOCK = threading.Lock()


def _internal_publisher_pool():
    global _INTERNAL_PUBLISHERS
    with _INTERNAL_PUBLISHERS_LOCK:
        if _INTERNAL_PUBLISHERS is None:
            import intake_control
            _INTERNAL_PUBLISHERS = intake_control.PublisherPool()
        return _INTERNAL_PUBLISHERS


def _publish_batch_to_kafka(db, store_id, events, actor=None, api_key=None, template_id=None,
                            receipt=False, source_fields=None):
    import dataflow
    import intake_control
    import kafka_ingest

    if not isinstance(events, list) or not events:
        fail("每批须包含至少 1 条日志")
    external = runtime_mysql.required(db)
    r, template = capture_plan(db, store_id, actor, api_key, template_id, external)
    sid = r["id"]
    if source_fields is not None:
        if actor is None:
            fail("仅受管采集器可写入来源标识", 403)
        if not isinstance(source_fields, dict) or set(source_fields) - {"agent_id", "task_id", "source_path"}:
            fail("采集来源字段无效")
        checked = {}
        for key, val in source_fields.items():
            checked[key] = text_field(val, "来源路径", 1024) if key == "source_path" else integer(val, key)
        source_fields = checked
    policy = read_ingest_policy(db, r)
    require_kafka_policy(policy["quota_daily"], policy)
    redact = db.execute("SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?", (sid,)).fetchone() is not None
    ns = dataflow.namespace(db)
    parity = runtime_mysql.parity_enabled()

    accepted = sampled = filtered_total = 0
    last_receipt = None
    for idx in range(0, len(events), 500):
        chunk = events[idx:idx + 500]
        stamp = now()
        prepared, filtered = normalize_batch(chunk, template, set(policy["drop_fields"]), stamp, source_fields)
        if redact:
            prepared = redact_batch(prepared)
        retained = [ev for ev in prepared if not is_sampled(ev, policy["sample_rate"], policy["keep_levels"])]
        intake_control.indexable_records(retained)
        chunk_sampled = len(prepared) - len(retained)
        operation = None
        with db:
            db.execute("INSERT OR IGNORE INTO rdlog_kafka_intake_stores VALUES(?)", (sid,))
            if parity:
                ident = secrets.token_hex(16)
                operation = kafka_ingest.reserve(db, "internal", ident, sid, ident)
        pub_res = _internal_publisher_pool().get(ns).publish(
            sid, retained, sampled=chunk_sampled, filtered=filtered, operation=operation,
        )
        accepted += pub_res["accepted"]
        sampled += chunk_sampled
        filtered_total += filtered
        last_receipt = pub_res["receipt_id"]

    result = {"accepted": accepted, "sampled": sampled, "rejected": 0}
    if filtered_total:
        result["filtered"] = filtered_total
    if receipt and last_receipt:
        result["receipt_id"] = last_receipt
        result["trace_id"] = last_receipt
    return result


def ingest_batch(db, store_id, events, actor=None, api_key=None, template_id=None, receipt=False, source_fields=None):
    if os.environ.get("RD_INGEST_MODE") == "kafka":
        return _publish_batch_to_kafka(db, store_id, events, actor=actor, api_key=api_key,
                                       template_id=template_id, receipt=receipt, source_fields=source_fields)
    external = runtime_mysql.required(db)
    if external and not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    r, template = capture_plan(db, store_id, actor, api_key, template_id, external)
    sid = r["id"]
    if source_fields is not None:
        if actor is None: fail("仅受管采集器可写入来源标识",403)
        if not isinstance(source_fields,dict) or set(source_fields)-{"agent_id","task_id","source_path"}:
            fail("采集来源字段无效")
        checked={}
        for key, val in source_fields.items():
            checked[key]=text_field(val,"来源路径",1024) if key=="source_path" else integer(val,key)
        source_fields=checked
    stamp = now()
    prepared, filtered = normalize_batch(events, template, set(json.loads(r["drop_json"])), stamp, source_fields)
    policy = extra_policy(db, sid)
    day = stamp[:10]
    db.execute("INSERT OR IGNORE INTO rdlog_usage(store_id,day) VALUES(?,?)", (sid, day))
    # The usage write above takes the write lock: profile creation and first ingress serialize.
    if db.execute("SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?", (sid,)).fetchone():
        prepared = redact_batch(prepared)
    used = db.execute("SELECT accepted FROM rdlog_usage WHERE store_id=? AND day=?", (sid, day)).fetchone()[0]
    sampled = rejected = 0
    accepted = []
    dead = []
    for event in prepared:
        if is_sampled(event, r["sample_rate"], policy["keep_levels"]):
            sampled += 1
        elif policy["quota_mode"] == "hard" and r["quota_daily"] and used + len(accepted) >= r["quota_daily"]:
            rejected += 1
            dead.append((sid,stamp,"daily_quota",*event))
        else:
            accepted.append((sid, *event))
    insert = "INSERT INTO rdlog_events(store_id,ts,level,message,trace_id,fields_json,bytes) VALUES(?,?,?,?,?,?,?)"
    if receipt:
        receipt_id = secrets.token_hex(16)
        db.execute("INSERT INTO rdlog_receipts VALUES(?,?,?,?,?,?)",(receipt_id,sid,stamp,len(accepted),sampled,rejected))
        for record in accepted:
            eid = db.execute(insert, record).lastrowid
            event_day = record[1][:10]
            db.execute("INSERT INTO rdlog_receipt_events VALUES(?,?,?,?)",(receipt_id,eid,sid,event_day))
    else:
        db.executemany(insert,accepted)
    db.execute("UPDATE rdlog_usage SET accepted=accepted+?,sampled=sampled+?,rejected=rejected+? WHERE store_id=? AND day=?",
               (len(accepted), sampled, rejected, sid, day))
    if accepted:
        db.execute("INSERT INTO rdlog_ingest_bytes(store_id,day,bytes) VALUES(?,?,?) "
                   "ON CONFLICT(store_id,day) DO UPDATE SET bytes=bytes+excluded.bytes",(sid,day,sum(x[-1] for x in accepted)))
    if dead:
        db.executemany("INSERT INTO rdlog_deadletters(store_id,received_at,reason,ts,level,message,trace_id,fields_json,bytes) "
                       "VALUES(?,?,?,?,?,?,?,?,?)", dead)
        cutoff = db.execute("SELECT id FROM rdlog_deadletters WHERE store_id=? ORDER BY id DESC LIMIT 1 OFFSET 499",
                            (sid,)).fetchone()
        if cutoff:
            db.execute("DELETE FROM rdlog_deadletters WHERE store_id=? AND id<?", (sid, cutoff[0]))
    result = {"accepted": len(accepted), "sampled": sampled, "rejected": rejected}
    if filtered:
        result["filtered"] = filtered
    if receipt:
        result["receipt_id"] = receipt_id
        result["trace_id"] = receipt_id  # Legacy acknowledgement response field.
    threshold = policy["soft_daily"] or (r["quota_daily"] if policy["quota_mode"]=="soft" else 0)
    if threshold and used + len(accepted) >= threshold:
        result["quota_warning"] = True
    return result


def expr(name):
    if isinstance(name, str) and name in BUILTIN:
        return "e." + name
    if isinstance(name, str) and name.startswith("fields."):
        # Strict ASCII identifier grammar makes the validated path safe to embed.
        field = key_name(name[7:])
        source = "CASE d.source " + " ".join("WHEN '"+k+"' THEN e."+k for k in sorted(BUILTIN)) + (
            " ELSE json_extract(e.fields_json,'$.' || substr(d.source,8)) END")
        return ("coalesce(json_extract(e.fields_json,'$."+field+"'),(SELECT rdlog_derive("+source+",d.transform) "
                "FROM rdlog_derived d WHERE d.store_id=e.store_id AND d.name='"+field+"'))")
    fail("字段须为内置字段或 fields.自定义字段")


def parse_store_ids(raw):
    """解析多日志库筛选参数 store_ids（支持逗号分隔字符串或整数列表），供采集域分类查询防串库。"""
    if raw in (None, ""):
        return None
    if isinstance(raw, (list, tuple)):
        items = raw
    elif isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        fail("store_ids 格式无效")
    if len(items) > 100:
        fail("store_ids 最多指定 100 个日志库")
    seen, out = set(), []
    for item in items:
        sid = integer(item, "store_id", 1)
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


def where_query(db, actor, data):
    if getattr(db, "dialect", None) != "mysql":
        db.create_function("rdlog_derive", 2, derived_value, deterministic=True)
    scope, args = scope_clause(actor)
    parts = [scope]
    if data.get("store_id") not in (None, ""):
        store = visible_store(db, actor, data["store_id"])
        parts.append("e.store_id=?")
        args.append(store["id"])
    else:
        # 多库分类过滤（yxl-0.016-ha-rc.1）：仅在已授权范围内收敛至指定 store_ids，避免空分类或多库分类串查全库
        requested_ids = parse_store_ids(data.get("store_ids"))
        if requested_ids is not None:
            if not requested_ids:
                parts.append("1=0")
            else:
                parts.append("e.store_id IN (" + ",".join("?" for _ in requested_ids) + ")")
                args.extend(requested_ids)
    if data.get("query_string"):
        clauses, params = text_query(data["query_string"])
        parts.append(clauses)
        args.extend(params)
    if data.get("q"):
        parts.append("instr(lower(e.message),lower(?))>0")
        args.append(text_field(data["q"], "检索文本", 2048))
    for k in ("level", "trace_id"):
        if data.get(k):
            value = text_field(data[k], k, 256)
            parts.append("e." + k + "=?")
            args.append(value.upper() if k == "level" else value)
    for k, op in (("start", ">="), ("end", "<=")):
        if data.get(k):
            parts.append("e.ts" + op + "?")
            args.append(iso(data[k]))
    filters = data.get("filters", [])
    if not isinstance(filters, list) or len(filters) > 24:
        fail("filters 须为最多 24 个条件的数组")
    for f in filters:
        if not isinstance(f, dict):
            fail("过滤条件须为对象")
        col = expr(f.get("field"))
        op = f.get("op")
        if op == "exists":
            parts.append(col + " IS NOT NULL")
            continue
        val = f.get("value")
        if val is None or not isinstance(val, (str, int, float)) or isinstance(val, int) and abs(val) > 2**63-1:
            fail("过滤值须为字符串或有效数值")
        if isinstance(val, float) and not math.isfinite(val):
            fail("过滤数值须为有限数")
        if op == "contains":
            parts.append("instr(CAST(" + col + " AS TEXT),?)>0")
        elif isinstance(op, str) and op in OPS:
            if isinstance(val,(float,int)) and op in ("gt","gte","lt","lte"):
                parts.append("typeof("+col+") IN ('integer','real')")
            parts.append(col + OPS[op] + "?")
        else:
            fail("不支持的过滤运算")
        args.append(val)
    return " FROM rdlog_events e JOIN rdlog_stores s ON s.id=e.store_id WHERE " + " AND ".join(parts), args


def event_obj(row, defs=None):
    result = dict(row)
    original = json.loads(result.pop("fields_json"))
    result["fields"] = dict(original)
    for entry in (defs or {}).get(result["store_id"], []):
        k = entry["name"]
        if original.get(k) is not None:
            continue
        source = entry["source"]
        value = original.get(source[7:]) if source.startswith("fields.") else result.get(source)
        value = derived_value(value, entry["transform"])
        if value is not None:
            result["fields"][k] = value
    return result


def search(db, actor, data, max_limit=500, oldest=False):
    import pilot_search
    if os.environ.get("RD_INGEST_MODE") == "kafka":
        return pilot_search.kafka_read(db, actor, data, max_limit, oldest)
    return pilot_search.routed_read(db, actor, data, max_limit, oldest, sql_search)


def sql_search(db, actor, data, max_limit=500, oldest=False):
    base, args = where_query(db, actor, data)
    limit = integer(data.get("limit", 100), "limit", 1, max_limit)
    offset = integer(data.get("offset", 0), "offset", 0, 10_000_000)
    direction = "ASC" if oldest else "DESC"
    total = db.execute("SELECT count(*)" + base, args).fetchone()[0]
    rows = db.execute("SELECT e.*,s.name AS store_name" + base + " ORDER BY e.ts " + direction +
                      ",e.id " + direction + " LIMIT ? OFFSET ?", [*args, limit, offset])
    defs = derived_defs(db, actor)
    return {"total": total, "items": [event_obj(r,defs) for r in rows], "limit": limit, "offset": offset}


def aggregate(db, actor, body):
    if os.environ.get("RD_INGEST_MODE") == "kafka":
        import pilot_search

        return pilot_search.indexed_aggregate(db, actor, body)
    base, args = where_query(db, actor, body)
    groups = body.get("group_by", [])
    if isinstance(groups, str):
        groups = [groups] if groups else []
    if not isinstance(groups, list) or len(groups) > 3 or any(not isinstance(x, str) for x in groups) or len(set(groups)) != len(groups):
        fail("group_by 支持最多三个不同的字段")
    dims = []
    for f in groups:
        if f == "day":
            dims.append("substr(e.ts,1,10)")
        elif f == "hour":
            dims.append("substr(e.ts,1,13)")
        else:
            dims.append(expr(f))
    metric = body.get("metric", "count")
    if metric == "count":
        measure = "count(*)"
    elif metric in ("avg", "sum", "min", "max", "distinct"):
        col = expr(body.get("metric_field"))
        if metric == "distinct":
            measure = "count(DISTINCT " + col + ")"
        else:
            measure = metric + "(CASE WHEN typeof(" + col + ") IN ('integer','real') THEN " + col + " END)"
    else:
        fail("不支持的指标")
    selection = [c + " AS d" + str(i) for i, c in enumerate(dims)]
    selection.extend([measure + " AS value", "count(*) AS count"])
    sql = "SELECT " + ",".join(selection) + base
    if dims:
        sql += " GROUP BY " + ",".join(str(i+1) for i in range(len(dims)))
    lim = integer(body.get("limit", 100), "limit", 1, 500)
    sql += " ORDER BY value DESC" + "".join(",d" + str(i) for i in range(len(dims))) + " LIMIT ?"
    rows = db.execute(sql, [*args, lim])
    return {"items": [{"dimensions": {k: r["d"+str(i)] for i, k in enumerate(groups)},
                       "value": r["value"], "count": r["count"]} for r in rows], "metric": metric}


def stats(db, actor, data):
    days = integer(data.get("days", 7), "days", 1, 366)
    where, args = scope_clause(actor)
    if data.get("store_id") not in (None, ""):
        sid = visible_store(db, actor, data["store_id"])["id"]
        where += " AND s.id=?"
        args.append(sid)
    today = now()[:10]
    indexed = os.environ.get("RD_INGEST_MODE") == "kafka"
    statement = (
        "SELECT s.id AS store_id,s.name,s.quota_daily,coalesce(u.accepted,0) AS accepted_today,"
        "coalesce(u.rejected,0) AS rejected_today,coalesce(u.sampled,0) AS sampled_today"
    )
    usage = " FROM rdlog_stores s LEFT JOIN rdlog_usage u ON u.store_id=s.id AND u.day=?"
    if indexed:
        rows = db.execute(statement + usage + " WHERE " + where + " ORDER BY s.id", [today, *args])
    else:
        rows = db.execute(
            statement + ",count(e.id) AS events,coalesce(sum(e.bytes),0) AS bytes,max(e.ts) AS last_event_at" +
            usage + " LEFT JOIN rdlog_events e ON e.store_id=s.id WHERE " + where + " GROUP BY s.id ORDER BY s.id",
            [today, *args],
        )
    items = [dict(r) for r in rows]
    quotas = runtime_mysql.daily_counts(db, [item["store_id"] for item in items], today) if runtime_mysql.parity_enabled() else None
    ids = [item["store_id"] for item in items]
    if ids:
        packed = json.dumps(ids)
        lifecycle = {r[0]: r for r in db.execute(
            "SELECT store_id,description,retention_days FROM rdlog_lifecycle "
            "WHERE store_id IN (SELECT value FROM json_each(?))", (packed,))}
        policies = {r[0]: r for r in db.execute(
            "SELECT store_id,soft_daily,quota_mode,keep_json FROM rdlog_store_policy "
            "WHERE store_id IN (SELECT value FROM json_each(?))", (packed,))}
        week=(datetime.now(timezone.utc).date()-timedelta(days=6)).isoformat()
        byte_rows = {r[0]: (r[1], r[2]) for r in db.execute(
            "SELECT store_id,coalesce(sum(CASE WHEN day=? THEN bytes ELSE 0 END),0) AS bytes_today,"
            "coalesce(sum(bytes),0) AS week_bytes FROM rdlog_ingest_bytes "
            "WHERE store_id IN (SELECT value FROM json_each(?)) AND day>=? GROUP BY store_id",
            (today, packed, week))}
    else:
        lifecycle = policies = byte_rows = {}
    for item in items:
        if quotas is not None:
            item["accepted_today"], item["rejected_today"] = quotas.get(item["store_id"], (0, 0))
        info = lifecycle.get(item["store_id"])
        policy = policies.get(item["store_id"])
        cfg = {"description": info[1] if info else "", "retention_days": info[2] if info else default_retention_days(),
               "soft_daily": policy[1] if policy else 0, "quota_mode": policy[2] if policy else "hard",
               "keep_levels": json.loads(policy[3]) if policy else []}
        threshold = cfg["soft_daily"] or (item["quota_daily"] if cfg["quota_mode"]=="soft" else 0)
        item.update(cfg)
        item["bytes_today"], week_bytes = byte_rows.get(item["store_id"], (0, 0))
        item["mean_ingest_bytes_7d"]=round(week_bytes/7,2)
        item["estimated_retained_bytes"]=round(week_bytes*cfg["retention_days"]/7) if cfg["retention_days"] else None
        item["quota_fraction_today"]=round(item["accepted_today"]/item["quota_daily"],4) if item["quota_daily"] else None
        item["quota_warning"] = bool(threshold and item["accepted_today"] >= threshold)
    # 优化（yxl-0.019-ha-rc.1）：首页日志趋势按 RD_DASHBOARD_TIMEZONE（默认 Asia/Shanghai）切分自然日，与「今日日志」时区保持一致
    tz_name, zone = resolve_timezone()
    first = datetime.now(zone).date() - timedelta(days=days-1)
    last = first + timedelta(days=days)
    start_utc = datetime.combine(first, dt_time.min, tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    end_utc = datetime.combine(last, dt_time.min, tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    today_local = None
    if indexed:
        import pilot_search

        if data.get("include_local_today"):
            import dashboard_stats
            _, today_bounds = dashboard_stats.local_day_bounds()
            store_metrics, counts, today_local = pilot_search.indexed_stats(
                db, actor, items, start_utc, end_utc, today_bounds=today_bounds, time_zone=tz_name)
        else:
            store_metrics, counts = pilot_search.indexed_stats(
                db, actor, items, start_utc, end_utc, time_zone=tz_name)
        for item in items:
            metrics = store_metrics.get(str(item["store_id"]))
            item.update(events=metrics["doc_count"] if metrics else 0,
                        bytes=int(metrics["bytes"]["value"]) if metrics else 0,
                        last_event_at=metrics["last"].get("value_as_string") if metrics else None)
    else:
        hour_rows = db.execute(
            "SELECT substr(e.ts,1,13),count(*) FROM rdlog_events e JOIN rdlog_stores s ON s.id=e.store_id "
            "WHERE " + where + " AND e.ts>=? AND e.ts<? GROUP BY 1", [*args, start_utc, end_utc])
        counts = {}
        for hkey, cnt in hour_rows:
            if not hkey or len(hkey) < 13:
                continue
            dt_utc = datetime.strptime(hkey, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)
            day_key = dt_utc.astimezone(zone).strftime("%Y-%m-%d")
            counts[day_key] = counts.get(day_key, 0) + int(cnt)
    days_list = [(first + timedelta(days=i)).isoformat() for i in range(days)]
    return {"items": items, "series": [{"label": d, "count": counts.get(d, 0)} for d in days_list],
            "series_timezone": tz_name,
            "total_events": sum(r["events"] for r in items), "total_bytes": sum(r["bytes"] for r in items),
            **({"events_today_local": today_local} if today_local is not None else {}),
            **({"event_counts_source": "elasticsearch",
                "ingest_counters_source": "mysql_quota_ledger" if quotas is not None else "mysql_legacy"}
               if indexed else {})}


CATALOG = {
    "fields": "rdlog_fields",
    "templates": "rdlog_templates",
    "collect-tasks": "rdlog_tasks",
    "packs": "rdlog_packs",
}
PACK = {"name": "http-access", "title": "HTTP 访问日志",
        "description": "安装状态码、路径、耗时字段和 JSON 访问日志解析模板"}


WEB_PACK = {"name":"nginx-combined", "title":"Nginx combined 访问日志",
            "description":"安装访问日志解析模板、字段字典、样本采集任务和 HTTP 5xx 告警规则"}


def bind_pack_collector(db,actor,installed,data):
    import ops
    record=db.execute("SELECT t.id,t.agent_id,t.path FROM rdlog_pack_collectors c JOIN ops_tasks t ON t.id=c.task_id WHERE c.pack_id=?",
                      (installed["id"],)).fetchone()
    aid=data.get("agent_id")
    path=data.get("path")
    if aid in (None,"") and path in (None,""):
        return {**installed,**({"file_task_id":record["id"]} if record else {})}
    aid=integer(aid,"Agent 编号")
    path=text_field(path,"采集路径",800)
    if record:
        if record["agent_id"]!=aid or record["path"]!=path:
            fail("内容包已绑定另一个文件任务，请在任务管理中编辑",409)
        return {**installed,"file_task_id":record["id"]}
    try:
        file=ops.save_task(db,{"name":"Nginx combined · "+str(installed["store_id"]),"agent_id":aid,
            "store_id":installed["store_id"],"path":path,"format":"raw","template_id":installed["template_id"]},actor)
    except ops.Problem as exc:
        fail(exc.code,exc.status)
    db.execute("INSERT OR REPLACE INTO rdlog_pack_collectors VALUES(?,?)",(installed["id"],file["id"]))
    return {**installed,"file_task_id":file["id"]}


def install_web_pack(db, actor, sid):
    import ops
    name = WEB_PACK["name"]
    pack = db.execute("SELECT id FROM rdlog_packs WHERE store_id=? AND name=?", (sid,name)).fetchone()
    if pack:
        links = db.execute("SELECT template_id,task_id,rule_id FROM rdlog_pack_links WHERE pack_id=?", (pack["id"],)).fetchone()
        if links:
            return {"id":pack["id"],"name":name,"store_id":sid,**dict(links),"already_installed":True}
    table_present = (mysql_db.table_exists(db, "ops_rules") if getattr(db, "dialect", None) == "mysql"
                     else db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_rules'").fetchone())
    if not table_present:
        fail("需要启用告警模块",503)
    for field, kind, desc in (
        ("client","text","客户端地址"),("method","text","HTTP 方法"),("path","text","请求路径"),
        ("http_version","text","协议版本"),("status","number","HTTP 状态码"),("response_bytes","number","响应字节数"),
        ("referer","text","来源页面"),("user_agent","text","客户端标识"),
    ):
        db.execute("INSERT OR IGNORE INTO rdlog_fields(store_id,name,kind,description) VALUES(?,?,?,?)",
                   (sid,field,kind,desc))
    tpl = catalog_create(db,actor,"templates",{"store_id":sid,"name":"Nginx combined","format":"combined"})
    task = catalog_create(db,actor,"collect-tasks",{"store_id":sid,"name":"解析 Nginx 访问日志","template_id":tpl["id"]})
    rule = ops.save_rule(db,{"store_id":sid,"name":"HTTP 5xx","level":"ERROR","threshold":1,"window_min":5,
                             "filters":[{"field":"fields.status","op":"gt","value":499}]},actor)
    pid = db.execute("INSERT INTO rdlog_packs(store_id,name,installed_at) VALUES(?,?,?)", (sid,name,now())).lastrowid
    db.execute("INSERT INTO rdlog_pack_links VALUES(?,?,?,?)",(pid,tpl["id"],task["id"],rule["id"]))
    return {"id":pid,"name":name,"store_id":sid,"template_id":tpl["id"],"task_id":task["id"],
            "rule_id":rule["id"],"already_installed":False}


def catalog_list(db, actor, route, data):
    clause, args = scope_clause(actor)
    if data.get("store_id") not in (None, ""):
        sid = visible_store(db, actor, data["store_id"])["id"]
        clause += " AND t.store_id=?"
        args.append(sid)
    items = [dict(r) for r in db.execute("SELECT t.*,s.name AS store_name FROM " + CATALOG[route] +
                                        " t JOIN rdlog_stores s ON s.id=t.store_id WHERE " + clause + " ORDER BY t.id", args)]
    if route == "fields":
        for obj in items:
            factory=db.execute("SELECT source_type,example,indexed FROM rdlog_factory_field WHERE field_id=?",(obj["id"],)).fetchone()
            if factory: obj.update(dict(factory))
            spec = db.execute("SELECT source,transform FROM rdlog_derived WHERE store_id=? AND name=?",(obj["store_id"],obj["name"])).fetchone()
            if spec:
                obj["derive"] = dict(spec)
    if route == "templates":
        for obj in items:
            marker=db.execute("SELECT pattern FROM rdlog_record_start WHERE template_id=?",(obj["id"],)).fetchone()
            if marker:obj["start_pattern"]=marker[0]
            spec = db.execute("SELECT pattern,continuation FROM rdlog_template_options WHERE template_id=?", (obj["id"],)).fetchone()
            if spec: obj.update(dict(spec))
            if obj["format"]=="preset": obj["preset"]=obj["pattern"]
            filt = db.execute("SELECT include_text,exclude_text FROM rdlog_line_filters WHERE template_id=?",(obj["id"],)).fetchone()
            if filt:
                obj.update(dict(filt))
            obj["columns"] = json.loads(obj.pop("columns_json"))
    return {"items": items, **({"available": [PACK, WEB_PACK]} if route == "packs" else {})}


def portable_template_settings(entry):
    fmt, delimiter, columns = template_shape(entry)
    return (fmt, delimiter, columns, entry.get("start_pattern") or "",
            entry.get("pattern", "") if fmt in ("regex", "lca-nginx") else "",
            entry.get("preset", "") if fmt == "preset" else "",
            entry.get("continuation", "stacktrace") if fmt == "multiline" else "",
            line_filters(entry))


def catalog_create(db, actor, route, data):
    require_admin(actor)
    sid = visible_store(db, actor, data.get("store_id"))["id"]
    name = text_field(data.get("name", PACK["name"] if route == "packs" else None), "名称", 96).strip()
    if route == "fields":
        name = key_name(name)
        kind = data.get("kind", "text")
        if kind not in ("text", "number", "boolean", "object"):
            fail("字段类型支持 text、number、boolean、object")
        desc = text_field(data.get("description", ""), "说明", 1024, empty=True)
        derive = data.get("derive")
        if derive:
            if not isinstance(derive, dict) or derive.get("transform") not in ("copy","status_class","path_normalize"):
                fail("派生规则支持 copy、status_class 和 path_normalize")
            src = derive.get("source")
            if not isinstance(src,str) or (src not in BUILTIN and not (src.startswith("fields.") and FIELD.fullmatch(src[7:]))):
                fail("派生字段源无效")
            if src == "fields."+name:
                fail("派生字段不能引用自身")
            db.execute("INSERT INTO rdlog_derived(store_id,name,source,transform) VALUES(?,?,?,?) "
                       "ON CONFLICT(store_id,name) DO UPDATE SET source=excluded.source,transform=excluded.transform",
                       (sid,name,src,derive["transform"]))
        elif "derive" in data:
            db.execute("DELETE FROM rdlog_derived WHERE store_id=? AND name=?",(sid,name))
        db.execute("INSERT INTO rdlog_fields(store_id,name,kind,description) VALUES(?,?,?,?) "
                   "ON CONFLICT(store_id,name) DO UPDATE SET kind=excluded.kind,description=excluded.description",
                   (sid, name, kind, desc))
        rid = db.execute("SELECT id FROM rdlog_fields WHERE store_id=? AND name=?", (sid, name)).fetchone()[0]
    elif route == "templates":
        fmt, delim, cols = template_shape(data)
        filt = line_filters(data)
        rid = db.execute("INSERT INTO rdlog_templates(store_id,name,format,delimiter,columns_json) VALUES(?,?,?,?,?)",
                         (sid, name, fmt, delim, jdump(cols))).lastrowid
        if data.get("start_pattern"):
            db.execute("INSERT INTO rdlog_record_start VALUES(?,?)",(rid,data["start_pattern"]))
        db.execute("INSERT INTO rdlog_template_options(template_id,pattern,continuation) VALUES(?,?,?)",
                   (rid, data.get("preset","") if fmt=="preset" else (data.get("pattern","") if fmt in ("regex","lca-nginx") else ""), data.get("continuation","stacktrace") if fmt=="multiline" else "stacktrace"))
        db.execute("INSERT INTO rdlog_line_filters VALUES(?,?,?)",(rid,filt["include_text"],filt["exclude_text"]))
    elif route == "collect-tasks":
        tid = integer(data.get("template_id"), "模板 ID")
        if not db.execute("SELECT 1 FROM rdlog_templates WHERE store_id=? AND id=?", (sid, tid)).fetchone():
            fail("本库未找到指定模板", 404)
        rid = db.execute("INSERT INTO rdlog_tasks(store_id,name,template_id) VALUES(?,?,?)", (sid, name, tid)).lastrowid
    else:
        if name == WEB_PACK["name"]:
            installed=install_web_pack(db,actor,sid)
            return bind_pack_collector(db,actor,installed,data)
        if name != PACK["name"]:
            fail("不支持的内容包")
        db.execute("INSERT OR IGNORE INTO rdlog_packs(store_id,name,installed_at) VALUES(?,?,?)", (sid, name, now()))
        db.executemany("INSERT OR IGNORE INTO rdlog_fields(store_id,name,kind,description) VALUES(?,?,?,?)",
                       [(sid, "status", "number", "HTTP 状态码"), (sid, "path", "text", "请求路径"),
                        (sid, "latency_ms", "number", "请求耗时（毫秒）")])
        db.execute("INSERT OR IGNORE INTO rdlog_templates(store_id,name,format,delimiter,columns_json) "
                   "VALUES(?,?,'json',',','[]')", (sid, PACK["name"]))
        rid = db.execute("SELECT id FROM rdlog_packs WHERE store_id=? AND name=?", (sid, name)).fetchone()[0]
    return {"id": rid, "name": name, "store_id": sid}


# 优化（yxl-0.021-ha-rc.1）：流式导出落盘、智能压缩（小文件明文 CSV / 大文件 CSV.GZ）、TTL 自动清理与截断保护
EXPORT_EXTS = (".csv.gz", ".csv", ".jsonl.gz", ".jsonl", ".md", ".txt")
SUPPORTED_EXPORT_FORMATS = ("md", "txt", "auto", "csv", "csv.gz", "jsonl", "jsonl.gz")


def _export_int_env(name, default, low, high):
    try:
        val = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        val = default
    return max(low, min(high, val))


def _export_dir():
    state_dir = os.environ.get("RD_STATE_DIR")
    if not state_dir:
        return None
    base = Path(state_dir)
    if not base.is_dir() or base.is_symlink():
        return None
    folder = base / "exports"
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o755)
    return folder


def _export_file_path(export_id, ext=".csv"):
    folder = _export_dir()
    if folder is None:
        return None
    return folder / f"export-{int(export_id)}{ext}"


def _find_export_file(export_id, filename=""):
    folder = _export_dir()
    if folder is None:
        return None
    if filename:
        for ext in EXPORT_EXTS:
            if filename.endswith(ext):
                cand = folder / f"export-{int(export_id)}{ext}"
                if cand.is_file():
                    return cand
    for ext in EXPORT_EXTS:
        cand = folder / f"export-{int(export_id)}{ext}"
        if cand.is_file():
            return cand
    return None


def _export_content_type(name):
    lower = str(name or "").lower()
    if lower.endswith(".gz"):
        return "application/gzip"
    if lower.endswith(".jsonl"):
        return "application/x-ndjson; charset=utf-8"
    if lower.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if lower.endswith(".txt"):
        return "text/plain; charset=utf-8"
    return "text/csv; charset=utf-8"


def _export_ttl_seconds():
    return _export_int_env("RD_EXPORT_TTL_SECONDS", 3600, 60, 7 * 86400)


def _mark_export_downloaded(target):
    # 优化（yxl-0.021-ha-rc.1）：方案 A — 保留 Nginx X-Accel-Redirect 零拷贝，下载后将文件剩余寿命缩短至宽限期（默认 180 秒）自动清理
    ttl = _export_ttl_seconds()
    grace = _export_int_env("RD_EXPORT_DOWNLOAD_GRACE_SECONDS", 180, 10, ttl)
    now_ts = time.time()
    target_mtime = now_ts - ttl + grace
    with contextlib.suppress(OSError):
        cur_mtime = target.stat().st_mtime
        if cur_mtime > target_mtime:
            os.utime(target, (now_ts, target_mtime))


def prune_export_files():
    # 优化（yxl-0.021-ha-rc.1）：默认 1 小时（RD_EXPORT_TTL_SECONDS=3600）未下载自动清理，已下载文件宽限期到期后同步清理
    folder = _export_dir()
    if folder is None:
        return
    ttl_seconds = _export_ttl_seconds()
    max_dir_bytes = _export_int_env("RD_EXPORT_MAX_DIR_BYTES", 1 * 1024 * 1024 * 1024, 64 * 1024 * 1024, 100 * 1024 * 1024 * 1024)
    cutoff = time.time() - ttl_seconds
    entries = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        if p.name.startswith(".") and p.name.endswith(".tmp"):
            with contextlib.suppress(OSError):
                if p.stat().st_mtime < time.time() - 3600:
                    p.unlink()
            continue
        if not p.name.startswith("export-"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            with contextlib.suppress(OSError):
                p.unlink()
        else:
            entries.append((st.st_mtime, st.st_size, p))
    total = sum(size for _, size, _ in entries)
    if total > max_dir_bytes:
        for _, size, p in sorted(entries, key=lambda item: item[0]):
            if total <= max_dir_bytes:
                break
            with contextlib.suppress(OSError):
                p.unlink()
                total -= size


def _write_atomic_bytes(target, payload):
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _csv_cell(value):
    value = str(value)
    if value.lstrip(" \r\n\t").startswith(("=", "+", "-", "@")) or value.startswith(("\r", "\n", "\t")):
        return "'" + value
    return value


def _export_ext_for_format(fmt, compressed=False):
    if fmt == "md":
        return ".md"
    if fmt == "txt":
        return ".txt"
    if fmt in ("jsonl", "jsonl.gz"):
        return ".jsonl.gz" if compressed else ".jsonl"
    return ".csv.gz" if compressed else ".csv"


def _format_export_preamble(fmt, stamp, data, limit, include_fields):
    env_label = str(data.get("env") or "全部")
    kw_label = str(data.get("keyword") or data.get("q") or "无")
    level_label = str(data.get("level") or "全部")
    store_raw = data.get("store_id") or data.get("store_ids")
    store_label = str(store_raw) if store_raw else "全部可见日志库"
    time_range = f"{data.get('start') or '-'} ~ {data.get('end') or '-'}" if (data.get("start") or data.get("end")) else "默认时间窗"
    labels = data.get("labels") if isinstance(data.get("labels"), dict) else {}
    label_parts = [f"{k}={v}" for k, v in labels.items() if v not in (None, "")]
    if data.get("service_name") and "service_name" not in labels:
        label_parts.append(f"service_name={data['service_name']}")
    if data.get("trace_id"):
        label_parts.append(f"trace_id={data['trace_id']}")
    labels_str = ", ".join(label_parts) if label_parts else "无"
    if fmt == "md":
        return (
            "# ObsHub 日志导出报告\n\n"
            f"- **导出时间 (UTC)**: {stamp}\n"
            f"- **运行环境**: {env_label} | **日志库**: `{store_label}` | **级别**: `{level_label}`\n"
            f"- **时间范围**: `{time_range}`\n"
            f"- **关键词**: `{kw_label}` | **标签条件**: `{labels_str}`\n"
            f"- **条数上限**: {limit} | **包含扩展字段**: {'是' if include_fields else '否'}\n\n"
            "---\n\n"
        )
    if fmt == "txt":
        return (
            f"# ObsHub Logs Export | exported_at={stamp} | env={env_label} | store={store_label} | "
            f"level={level_label} | range={time_range} | query={kw_label} | labels={labels_str} | limit={limit}\n"
            + "=" * 72 + "\n"
        )
    return ""


def _format_export_footer(fmt, count, level_counts, truncated=False, truncate_reason=""):
    order = ("FATAL", "ERROR", "WARN", "WARNING", "INFO", "DEBUG")
    parts = [f"{lvl}: {level_counts[lvl]}" for lvl in order if level_counts.get(lvl)]
    for lvl, cnt in sorted(level_counts.items()):
        if lvl not in order and cnt:
            parts.append(f"{lvl}: {cnt}")
    dist = " · ".join(parts) if parts else "无记录"
    trunc_note = f" | {truncate_reason}" if truncated and truncate_reason else ""
    if fmt == "md":
        return f"---\n\n**本次导出汇总**：共 `{count}` 条（{dist}）{trunc_note}\n"
    if fmt == "txt":
        return "\n" + "=" * 72 + f"\n# Summary: total={count} ({dist}){trunc_note}\n"
    return ""


def _format_text_record(fmt, index, r, include_fields):
    ts = str(r.get("ts") or "")
    store = str(r.get("store_name") or "")
    level = str(r.get("level") or "INFO")
    trace_id = str(r.get("trace_id") or "-")
    msg = str(r.get("message") or "")
    if fmt == "md":
        fence = "````" if "```" in msg else "```"
        out = f"### {index}. [{level}] `{ts}` · `{store}` · `trace={trace_id}`\n\n{fence}text\n{msg}\n{fence}\n"
        if include_fields and r.get("fields"):
            out += f"- **fields**: `{jdump(r['fields'])}`\n"
        return out + "\n"
    line = f"[{ts}] [{level}] [{store}] [trace={trace_id}] {msg}\n"
    if include_fields and r.get("fields"):
        line += f"  fields: {jdump(r['fields'])}\n"
    return line



def export_csv(db, actor, data, existing=None, progress_cb=None):
    max_rows = _export_int_env("RD_EXPORT_MAX_ROWS", 50_000, 100, 500_000)
    max_bytes = _export_int_env("RD_EXPORT_MAX_BYTES", 50 * 1024 * 1024, 1 * 1024 * 1024, 1024 * 1024 * 1024)
    gzip_threshold = _export_int_env("RD_EXPORT_GZIP_THRESHOLD", 1 * 1024 * 1024, 64 * 1024, 50 * 1024 * 1024)
    fmt = str(data.get("format", "md") or "md").strip().lower()
    if fmt not in SUPPORTED_EXPORT_FORMATS:
        fail("不支持的导出格式，可选 md / txt / auto / csv / csv.gz / jsonl / jsonl.gz")
    limit = integer(data.get("limit", 5000), "limit", 1, max_rows)
    include_fields = data.get("include_fields", True) is not False

    if os.environ.get("RD_INGEST_MODE") == "kafka":
        import pilot_search
        objects = pilot_search.kafka_export_iter(
            db, actor, data, limit + 1, include_fields=include_fields, batch_size=1000
        )
    else:
        base, args = where_query(db, actor, data)
        defs = derived_defs(db, actor) if include_fields else []
        rows = db.execute("SELECT e.*,s.name AS store_name" + base + " ORDER BY e.ts DESC,e.id DESC LIMIT ?",
                          [*args, limit + 1])
        objects = (event_obj(row, defs) for row in rows)

    stamp = now()
    is_jsonl = fmt in ("jsonl", "jsonl.gz")
    is_plain_doc = fmt in ("md", "txt")
    auto_compress = fmt == "auto"
    compressed = fmt in ("csv.gz", "jsonl.gz")
    offload = getattr(db, "dialect", None) == "mysql" and bool(os.environ.get("RD_STATE_DIR"))
    folder = _export_dir() if offload else None
    if offload and folder is None:
        offload = False

    ids = set()
    level_counts = {}
    count = 0
    truncated = False
    truncate_reason = ""
    headers = ["time_utc", "store", "level", "message", "trace_id"] + (["fields"] if include_fields else [])


    if not offload:
        # In-memory fallback (SQLite tests / non-offload environments)
        out = io.StringIO(newline="")
        writer = None if (is_jsonl or is_plain_doc) else csv.writer(out)
        if is_plain_doc:
            out.write(_format_export_preamble(fmt, stamp, data, limit, include_fields))
        elif writer is not None:
            writer.writerow(headers)
        for r in objects:
            if count == limit:
                truncated = True
                truncate_reason = f"已截断：达到单次最大条数上限（{limit} 条）"
                break
            if is_jsonl:
                rec = {k: r[k] for k in ("ts", "store_name", "level", "message", "trace_id")}
                if include_fields:
                    rec["fields"] = r["fields"]
                out.write(jdump(rec) + "\n")
            elif is_plain_doc:
                out.write(_format_text_record(fmt, count + 1, r, include_fields))
            else:
                row_vals = [_csv_cell(r[k]) for k in ("ts", "store_name", "level", "message", "trace_id")]
                if include_fields:
                    row_vals.append(jdump(r["fields"]))
                writer.writerow(row_vals)
            ids.add(r["store_id"])
            lvl = str(r.get("level") or "INFO").upper()
            level_counts[lvl] = level_counts.get(lvl, 0) + 1
            count += 1
            if out.tell() >= max_bytes:
                truncated = True
                truncate_reason = f"已截断：达到体积上限，保留前 {count} 条"
                break
        if is_plain_doc:
            out.write(_format_export_footer(fmt, count, level_counts, truncated, truncate_reason))
        ext = _export_ext_for_format(fmt, compressed=False)
        filename = f"rd-logs-{stamp[:10]}{ext}"
        csv_value = out.getvalue()
        if existing is None:
            rid = db.execute("INSERT INTO rdlog_exports(owner_id,created_at,filename,csv_text,store_ids,row_count) "
                             "VALUES(?,?,?,?,?,?)", (actor["id"], stamp, filename, csv_value, jdump(sorted(ids)), count)).lastrowid
        else:
            rid = existing
            db.execute("UPDATE rdlog_exports SET filename=?,csv_text=?,store_ids=?,row_count=? WHERE id=? AND owner_id=?",
                       (filename, csv_value, jdump(sorted(ids)), count, rid, actor["id"]))
        return {"id": rid, "filename": filename, "row_count": count, "truncated": truncated,
                "notice": truncate_reason, "status": "complete"}

    # Streaming offload directly to disk (/state/exports)
    token = secrets.token_hex(6)
    tmp_plain = folder / f".export-{token}.tmp"
    tmp_gz = folder / f".export-{token}.gz.tmp"
    active_tmp = tmp_gz if compressed else tmp_plain
    raw_fh = None
    text_fh = None
    writer = None

    def _open_stream(use_gz):
        nonlocal raw_fh, text_fh, writer, active_tmp, compressed
        compressed = use_gz
        active_tmp = tmp_gz if use_gz else tmp_plain
        fd = os.open(active_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        raw_fh = os.fdopen(fd, "wb")
        enc = "utf-8" if (is_jsonl or is_plain_doc) else "utf-8-sig"
        if use_gz:
            gz_fh = gzip.GzipFile(fileobj=raw_fh, mode="wb", compresslevel=1)
            text_fh = io.TextIOWrapper(gz_fh, encoding=enc, newline="")
        else:
            text_fh = io.TextIOWrapper(raw_fh, encoding=enc, newline="")
        writer = None if (is_jsonl or is_plain_doc) else csv.writer(text_fh)

    def _upgrade_to_gzip():
        nonlocal raw_fh, text_fh, writer, active_tmp, compressed
        text_fh.flush()
        text_fh.close()
        raw_fh = None
        text_fh = None
        fd = os.open(tmp_gz, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        raw_fh = os.fdopen(fd, "wb")
        gz_fh = gzip.GzipFile(fileobj=raw_fh, mode="wb", compresslevel=1)
        with open(tmp_plain, "rb") as src_fh:
            while True:
                chunk = src_fh.read(65536)
                if not chunk:
                    break
                gz_fh.write(chunk)
        with contextlib.suppress(OSError):
            tmp_plain.unlink()
        compressed = True
        active_tmp = tmp_gz
        text_fh = io.TextIOWrapper(gz_fh, encoding="utf-8", newline="")
        writer = None if (is_jsonl or is_plain_doc) else csv.writer(text_fh)

    try:
        _open_stream(compressed)
        if is_plain_doc:
            text_fh.write(_format_export_preamble(fmt, stamp, data, limit, include_fields))
        elif writer is not None:
            writer.writerow(headers)
        for r in objects:
            if count == limit:
                truncated = True
                truncate_reason = f"已截断：达到单次最大条数上限（{limit} 条）"
                break
            if is_jsonl:
                rec = {k: r[k] for k in ("ts", "store_name", "level", "message", "trace_id")}
                if include_fields:
                    rec["fields"] = r["fields"]
                text_fh.write(jdump(rec) + "\n")
            elif is_plain_doc:
                text_fh.write(_format_text_record(fmt, count + 1, r, include_fields))
            else:
                row_vals = [_csv_cell(r[k]) for k in ("ts", "store_name", "level", "message", "trace_id")]
                if include_fields:
                    row_vals.append(jdump(r["fields"]))
                writer.writerow(row_vals)
            ids.add(r["store_id"])
            lvl = str(r.get("level") or "INFO").upper()
            level_counts[lvl] = level_counts.get(lvl, 0) + 1
            count += 1
            if count % 200 == 0:
                text_fh.flush()
                written = raw_fh.tell()
                if auto_compress and not compressed and written >= gzip_threshold:
                    _upgrade_to_gzip()
                    written = raw_fh.tell()
                if written >= max_bytes:
                    truncated = True
                    truncate_reason = f"已截断：达到体积上限（{max_bytes // (1024 * 1024)} MB），保留前 {count} 条"
                    break
            if progress_cb is not None and count % 1000 == 0:
                progress_cb(count)

        if is_plain_doc:
            text_fh.write(_format_export_footer(fmt, count, level_counts, truncated, truncate_reason))
        text_fh.flush()
        text_fh.close()
        text_fh = None
        raw_fh = None

        ext = _export_ext_for_format(fmt, compressed=compressed)
        filename = f"rd-logs-{stamp[:10]}{ext}"
        if existing is None:
            rid = db.execute("INSERT INTO rdlog_exports(owner_id,created_at,filename,csv_text,store_ids,row_count) "
                             "VALUES(?,?,?,?,?,?)", (actor["id"], stamp, filename, "", jdump(sorted(ids)), count)).lastrowid
        else:
            rid = existing
            db.execute("UPDATE rdlog_exports SET filename=?,csv_text=?,store_ids=?,row_count=? WHERE id=? AND owner_id=?",
                       (filename, "", jdump(sorted(ids)), count, rid, actor["id"]))
        for old_ext in EXPORT_EXTS:
            old_path = folder / f"export-{int(rid)}{old_ext}"
            if old_path.is_file():
                with contextlib.suppress(OSError):
                    old_path.unlink()
        target = folder / f"export-{int(rid)}{ext}"
        os.chmod(active_tmp, 0o644)
        os.replace(active_tmp, target)
        active_tmp = None
        return {"id": rid, "filename": filename, "row_count": count, "truncated": truncated,
                "notice": truncate_reason, "status": "complete"}
    finally:
        if text_fh is not None:
            with contextlib.suppress(Exception):
                text_fh.close()
        if raw_fh is not None and not raw_fh.closed:
            with contextlib.suppress(Exception):
                raw_fh.close()
        for leftover in (tmp_plain, tmp_gz):
            if leftover.exists():
                with contextlib.suppress(OSError):
                    leftover.unlink()


def board_definition(row):
    q=json.loads(row["query_json"])
    panels=json.loads(row["panels_json"]) if row["panels_json"] else [{"title":row["name"],"chart":"bar","query":q}]
    return {"id":row["id"],"name":row["name"],"query":q,"panels":panels}


def body_dict(obj):
    if not isinstance(obj, dict):
        fail("请求数据须为 JSON 对象")
    return obj


def ingest_ndjson(db, raw):
    """批量采集入口：每行一个 {"store_id","api_key","event"|"events"}。

    供 Vector/Filebeat 等通用批量采集器使用，逐行复用 ingest_batch，
    单次请求最多 2MiB，因此一条连接即可承载每秒数百至上千行。
    """
    accepted = sampled = rejected = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        body = body_dict(json.loads(line))
        events = body.get("events", [body["event"]] if "event" in body else None)
        result = ingest_batch(db, body.get("store_id"), events, api_key=body.get("api_key"),
                              template_id=body.get("template_id"), receipt=False)
        accepted += result["accepted"]
        sampled += result["sampled"]
        rejected += result["rejected"]
    return {"accepted": accepted, "sampled": sampled, "rejected": rejected}


ENV_COLORS = {"blue", "red", "orange", "green", "purple", "slate"}
ENV_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}\Z")


def ensure_default_envs(db):
    """v0.3.16: 初始化默认运行环境字典（默认选中测试环境 test，并内置生产环境 prod）。"""
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT id, code, name, color, sort_order, is_default, created_at "
            "FROM rdlog_envs ORDER BY sort_order ASC, id ASC"
        ).fetchall()
    ]
    if not rows:
        ts = now()
        db.execute(
            "INSERT INTO rdlog_envs(code, name, color, sort_order, is_default, created_at) VALUES(?,?,?,?,?,?)",
            ("test", "测试环境", "blue", 1, 1, ts),
        )
        db.execute(
            "INSERT INTO rdlog_envs(code, name, color, sort_order, is_default, created_at) VALUES(?,?,?,?,?,?)",
            ("prod", "生产环境", "red", 2, 0, ts),
        )
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT id, code, name, color, sort_order, is_default, created_at "
                "FROM rdlog_envs ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        ]
    for r in rows:
        r["is_default"] = bool(r.get("is_default"))
        r["configured"] = True
    return rows


def discover_envs(db, actor, configured_codes):
    """v0.3.16: 自动发现采集节点与最近日志中未录入环境字典的 fields.env 值。"""
    found = []
    seen = set(configured_codes)
    # 1) 从采集节点 host_group 发现环境（如 uat / staging / gray）
    try:
        node_rows = db.execute("SELECT DISTINCT host_group FROM collector_nodes").fetchall()
        for nr in node_rows:
            grp = str((nr[0] if not isinstance(nr, dict) else nr.get("host_group")) or "").strip().lower()
            if not grp or grp in ("default", "all"):
                continue
            code = "prod" if grp in ("prod", "production") else grp
            if code not in seen and ENV_CODE_RE.match(code):
                seen.add(code)
                found.append(code)
    except Exception:
        pass
    # 2) 从最近日志字段（fields.env）发现环境
    if os.environ.get("RD_INGEST_MODE") == "kafka":
        try:
            import pilot_search
            res = pilot_search.indexed_aggregate(
                db, actor, {"group_by": ["fields.env"], "metric": "count", "limit": 50}
            )
            for item in res.get("items") or []:
                val = (item.get("dimensions") or {}).get("fields.env")
                code = str(val or "").strip().lower()
                if code and code != "all" and code not in seen and ENV_CODE_RE.match(code):
                    seen.add(code)
                    found.append(code)
        except Exception:
            pass
    else:
        try:
            clause, args = scope_clause(actor)
            ev_rows = db.execute(
                "SELECT e.fields_json FROM rdlog_events e JOIN rdlog_stores s ON s.id=e.store_id "
                "WHERE " + clause + " ORDER BY e.id DESC LIMIT 200",
                args,
            ).fetchall()
            for er in ev_rows:
                raw_json = er[0] if not isinstance(er, dict) else er.get("fields_json")
                if not raw_json:
                    continue
                fobj = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
                code = str((fobj or {}).get("env") or "").strip().lower()
                if code and code != "all" and code not in seen and ENV_CODE_RE.match(code):
                    seen.add(code)
                    found.append(code)
        except Exception:
            pass
    return [
        {"code": c, "name": c, "color": "slate", "sort_order": 999, "is_default": False, "configured": False}
        for c in sorted(found)
    ]


def list_envs(db, actor, *, include_discovered=True):
    """v0.3.16: 返回环境配置列表、自动发现环境及默认环境编码。"""
    items = ensure_default_envs(db)
    default_env = next((r["code"] for r in items if r["is_default"]), None) or (items[0]["code"] if items else "test")
    discovered = discover_envs(db, actor, {r["code"] for r in items}) if include_discovered else []
    return {"items": items, "discovered": discovered, "default_env": default_env}


def upsert_env(db, actor, body):
    """v0.3.16: 新增或更新自定义环境配置。"""
    require_admin(actor)
    ensure_default_envs(db)
    code = str(body.get("code") or "").strip().lower()
    if not code or code == "all" or not ENV_CODE_RE.match(code):
        fail("环境编码需为 1-32 位小写字母、数字、下划线或连字符，且不能为 all")
    name = text_field(body.get("name"), "环境名称", 64).strip()
    color = str(body.get("color") or "blue").strip().lower()
    if color not in ENV_COLORS:
        color = "blue"
    try:
        sort_order = int(body.get("sort_order") if body.get("sort_order") is not None else 10)
    except (TypeError, ValueError):
        fail("排序值需为整数")
    is_default = 1 if body.get("is_default") else 0
    if is_default:
        db.execute("UPDATE rdlog_envs SET is_default=0")
    existing = db.execute("SELECT id FROM rdlog_envs WHERE code=?", (code,)).fetchone()
    if existing:
        db.execute(
            "UPDATE rdlog_envs SET name=?, color=?, sort_order=?, is_default=? WHERE code=?",
            (name, color, sort_order, is_default, code),
        )
    else:
        db.execute(
            "INSERT INTO rdlog_envs(code, name, color, sort_order, is_default, created_at) VALUES(?,?,?,?,?,?)",
            (code, name, color, sort_order, is_default, now()),
        )
    # 确保始终存在至少一个默认环境
    if not db.execute("SELECT id FROM rdlog_envs WHERE is_default=1").fetchone():
        fallback = db.execute("SELECT id FROM rdlog_envs WHERE code='test'").fetchone() or db.execute(
            "SELECT id FROM rdlog_envs ORDER BY sort_order ASC, id ASC LIMIT 1"
        ).fetchone()
        if fallback:
            fid = fallback[0] if not isinstance(fallback, dict) else fallback["id"]
            db.execute("UPDATE rdlog_envs SET is_default=1 WHERE id=?", (fid,))
    return list_envs(db, actor, include_discovered=False)


def delete_env(db, actor, code):
    """v0.3.16: 删除自定义环境配置（至少保留 1 个环境）。"""
    require_admin(actor)
    ensure_default_envs(db)
    target_code = str(code or "").strip().lower()
    row = db.execute("SELECT id, is_default FROM rdlog_envs WHERE code=?", (target_code,)).fetchone()
    if not row:
        fail("环境配置不存在", 404)
    total_row = db.execute("SELECT COUNT(*) FROM rdlog_envs").fetchone()
    total = total_row[0] if not isinstance(total_row, dict) else next(iter(total_row.values()))
    if int(total) <= 1:
        fail("至少需保留一个运行环境")
    was_default = bool(row[1] if not isinstance(row, dict) else row["is_default"])
    db.execute("DELETE FROM rdlog_envs WHERE code=?", (target_code,))
    if was_default:
        fallback = db.execute("SELECT id FROM rdlog_envs WHERE code='test'").fetchone() or db.execute(
            "SELECT id FROM rdlog_envs ORDER BY sort_order ASC, id ASC LIMIT 1"
        ).fetchone()
        if fallback:
            fid = fallback[0] if not isinstance(fallback, dict) else fallback["id"]
            db.execute("UPDATE rdlog_envs SET is_default=1 WHERE id=?", (fid,))
    return list_envs(db, actor, include_discovered=False)


def run(db, method, route, tail, query, body, actor):
    if route == "ingest" and not tail:
        if method != "POST":
            fail("该接口需要 POST", 405)
        return 200, ingest_batch(db, body.get("store_id"), body.get("events", [body["event"]] if "event" in body else None), api_key=body.get("api_key"),
                                 template_id=body.get("template_id"),receipt=True)
    if not actor or not actor.get("id"):
        fail("请登录", 401)
    if route == "saved-searches":
        if not tail and method=="GET":
            items=[{"id":r[0],"name":r[1],"query":json.loads(r[2])} for r in db.execute(
                "SELECT id,name,query_json FROM rdlog_saved WHERE owner_id=? ORDER BY id", (actor["id"],))]
            return 200, {"items":items}
        if not tail and method=="POST":
            name=text_field(body.get("name"),"名称",96).strip()
            spec=body_dict(body.get("query",{}))
            where_query(db,actor,spec)
            rid=db.execute("INSERT INTO rdlog_saved(owner_id,name,query_json) VALUES(?,?,?)",(actor["id"],name,jdump(spec))).lastrowid
            return 201, {"id":rid,"name":name}
        if len(tail)==1 and method=="GET":
            row=db.execute("SELECT query_json FROM rdlog_saved WHERE id=? AND owner_id=?",
                           (integer(tail[0],"搜索 ID"),actor["id"])).fetchone()
            if not row: fail("保存的搜索不存在",404)
            return 200, search(db,actor,json.loads(row[0]))
    if route == "search" and tail == ["stores"] and method == "GET":
        clause, args = scope_clause(actor)
        options = db.execute("SELECT s.id, s.name FROM rdlog_stores s WHERE " + clause +
                             " ORDER BY s.name, s.id", args)
        return 200, {"items": [dict(row) for row in options]}
    # v0.3.16: 运行环境配置字典与自动发现接口
    if route == "search" and tail == ["envs"] and method == "GET":
        return 200, list_envs(db, actor)
    if route == "search" and tail == ["envs"] and method == "POST":
        return 200, upsert_env(db, actor, body)
    if route == "search" and len(tail) == 2 and tail[0] == "envs" and method == "DELETE":
        return 200, delete_env(db, actor, tail[1])
    if route == "search" and tail in (["facets"],["histogram"]) and method in ("GET","POST"):
        opts=query if method=="GET" else body
        if tail[0]=="facets": return 200, field_inventory(db,actor,opts)
        bucket=opts.get("bucket","hour")
        if bucket not in ("minute","hour","day"): fail("直方图支持 minute、hour 或 day")
        if os.environ.get("RD_INGEST_MODE") == "kafka":
            import pilot_search

            return 200, pilot_search.indexed_histogram(db, actor, opts, bucket)
        # 优化（yxl-0.019-ha-rc.1）：SQLite/MySQL 回退直方图按目标时区（tz 或默认 Asia/Shanghai）归桶并返回毫秒 ts 与可控空桶补齐
        tz_name, zone = resolve_timezone(opts.get("tz"))
        base, args = where_query(db, actor, opts)
        prefix_len = 16 if bucket == "minute" else 13
        parse_fmt = "%Y-%m-%dT%H:%M" if prefix_len == 16 else "%Y-%m-%dT%H"
        out_fmt = {"minute": "%Y-%m-%dT%H:%M", "hour": "%Y-%m-%dT%H"}.get(bucket, "%Y-%m-%d")
        sql_limit = 750 if bucket != "day" else 750 * 24
        rows = db.execute("SELECT substr(e.ts,1,?) AS k,count(*) AS count" + base +
                          " GROUP BY 1 ORDER BY 1 DESC LIMIT ?", [prefix_len, *args, sql_limit])
        bucket_counts = {}
        bucket_ts = {}
        for row in rows:
            raw_k = row["k"]
            if not raw_k or len(raw_k) < prefix_len:
                continue
            dt_local = datetime.strptime(raw_k, parse_fmt).replace(tzinfo=timezone.utc).astimezone(zone)
            if bucket == "minute":
                floored = dt_local.replace(second=0, microsecond=0)
            elif bucket == "hour":
                floored = dt_local.replace(minute=0, second=0, microsecond=0)
            else:
                floored = dt_local.replace(hour=0, minute=0, second=0, microsecond=0)
            lbl = floored.strftime(out_fmt)
            bucket_counts[lbl] = bucket_counts.get(lbl, 0) + int(row["count"])
            bucket_ts.setdefault(lbl, int(floored.timestamp() * 1000))
        bounds = histogram_bounds(opts, bucket)
        if bounds is not None:
            cur = bounds[0].astimezone(zone)
            end_local = bounds[1].astimezone(zone)
            if bucket == "minute":
                cur = cur.replace(second=0, microsecond=0)
                step = timedelta(minutes=1)
            elif bucket == "hour":
                cur = cur.replace(minute=0, second=0, microsecond=0)
                step = timedelta(hours=1)
            else:
                cur = cur.replace(hour=0, minute=0, second=0, microsecond=0)
                step = timedelta(days=1)
            items = []
            while cur <= end_local and len(items) < 750:
                lbl = cur.strftime(out_fmt)
                items.append({"label": lbl, "ts": int(cur.timestamp() * 1000), "count": bucket_counts.get(lbl, 0)})
                cur += step
        else:
            ordered = sorted(bucket_counts.keys())[-750:]
            items = [{"label": lbl, "ts": bucket_ts[lbl], "count": bucket_counts[lbl]} for lbl in ordered]
        return 200, {"items": items, "bucket": bucket, "timezone": tz_name}
    if route == "packs" and tail==["original"] and method=="GET":
        return 200, official_nginx.export_original(db,visible_store(db,actor,query.get("store_id"))["id"])
    if route == "packs" and tail==["export"] and method=="GET":
        sid=visible_store(db,actor,query.get("store_id"))["id"]
        bundled = [r[0] for r in db.execute("SELECT name FROM rdlog_packs WHERE store_id=? AND name=?",(sid,WEB_PACK["name"]))]
        return 200, {**({"bundles":bundled} if bundled else {}),"version":1,"fields":catalog_list(db,actor,"fields",{"store_id":sid})["items"],
                     "templates":catalog_list(db,actor,"templates",{"store_id":sid})["items"]}
    if route == "packs" and tail==["import"] and method=="POST":
        require_admin(actor)
        sid=visible_store(db,actor,body.get("store_id"))["id"]
        original=body.get("pack_text")
        if original is None:
            bundle=body_dict(body.get("pack"))
        else:
            if not isinstance(original,str) or "pack" in body:
                fail("请选择一个 JSON 原文件或一份内容包对象")
            try:
                bundle=body_dict(json.loads(original))
            except (json.JSONDecodeError,RecursionError):
                fail("无法解析内容包 JSON")
        if "collect_tasks" in bundle and "store" in bundle:
            installed=official_nginx.install(db,actor,sid,body,bundle,original)
            return 201, {"store_id":sid,"imported":{"fields":len(bundle["field_dict"]),"templates":len(bundle["collect_tasks"])},
                         "installed_bundles":[installed]}
        if type(bundle.get("version")) is not int or bundle["version"] != 1:
            fail("内容包格式版本不受支持")
        components = {"fields", "templates", "bundles"}
        unknown = bundle.keys() - components - {"version","name","title","description","author"}
        if unknown:
            fail("无法导入内容包组件：" + "、".join(sorted(unknown)[:8]))
        if not components.intersection(bundle):
            fail("内容包缺少字段、模板或内置包引用")
        counts={}
        bundled=bundle.get("bundles",[])
        if not isinstance(bundled,list) or len(bundled)>1 or any(k!=WEB_PACK["name"] for k in bundled):
            fail("内容包引用项无效")
        if not bundled and any(body.get(k) not in (None,"") for k in ("agent_id","path")):
            fail("绑定文件采集需要内容包包含 Nginx 内置包引用")
        assets=[]
        for name in bundled:
            installed=install_web_pack(db,actor,sid)
            assets.append(bind_pack_collector(db,actor,installed,body))
        templates = {row["name"]:row for row in catalog_list(db,actor,"templates",{"store_id":sid})["items"]}
        for kind in ("fields","templates"):
            entries=bundle.get(kind,[])
            if not isinstance(entries,list) or len(entries)>100: fail("每类最多 100 项")
            for entry in entries:
                data={**body_dict(entry),"store_id":sid}
                if kind=="templates":
                    name=text_field(data.get("name"),"名称",96).strip()
                    existing=templates.get(name)
                    if existing is not None:
                        if portable_template_settings(existing)!=portable_template_settings(data):
                            fail("目标库存在不同配置的同名模板：" + name,409)
                        continue
                    templates[name]=data
                catalog_create(db,actor,kind,data)
            counts[kind]=len(entries)
        return 201, {"store_id":sid,"imported":counts,"installed_bundles":assets}
    if route == "templates" and tail==["presets"] and method=="GET":
        return 200, {"items":[{"name":key,"family":spec["family"],"description":spec["description"]}
                              for key,spec in sorted(format_registry.registry().items())]}
    if route == "templates" and tail==["preview"] and method=="POST":
        visible_store(db,actor,body.get("store_id"))
        fmt,delim,cols=template_shape(body)
        lines=body.get("lines")
        if not isinstance(lines,list) or not 1<=len(lines)<=50: fail("请提供 1 至 50 个样本")
        tpl={"start_pattern":body.get("start_pattern"),"format":fmt,"delimiter":delim,"columns_json":jdump(cols),"pattern":body.get("preset") if fmt=="preset" else body.get("pattern"),"continuation":body.get("continuation","stacktrace"),**line_filters(body)}
        result=[]
        selected, filtered = prepare_filtered(lines,tpl)
        for raw in selected:
            ts,level,msg,trace,fields,size=clean_event(raw,tpl,set(),now())
            result.append({"ts":ts,"level":level,"message":msg,"trace_id":trace,"fields":json.loads(fields),"bytes":size})
        return 200, {"items":result,"persisted":False,"filtered":filtered}
    if route == "stores" and len(tail)==2 and tail[1]=="assignment" and method=="POST":
        require_admin(actor)
        if actor.get("scope")!="all": fail("库归属变更需要全局管理权限",403)
        sid=visible_store(db,actor,tail[0])["id"]
        if body.get("unassigned") is True:
            uid,dept=0,""
        else:
            uid=integer(body.get("user_id"),"目标用户 ID")
            owner=db.execute("SELECT department FROM users WHERE id=? AND enabled=1",(uid,)).fetchone()
            if not owner: fail("目标用户不存在或已停用",404)
            dept=owner["department"] or ""
        db.execute("UPDATE rdlog_stores SET owner_id=?,department=? WHERE id=?",(uid,dept,sid))
        return 200, {"store_id":sid,"owner_id":uid,"department":dept,"unassigned":uid==0}
    if route == "stores":
        if not tail and method == "GET":
            clause, args = scope_clause(actor)
            return 200, {"items": [{**public_store(r), **extra_policy(db, r["id"])} for r in db.execute("SELECT s.* FROM rdlog_stores s WHERE " + clause +
                                                                      " ORDER BY s.id", args)]}
        if not tail and method == "POST":
            return 201, create_store(db, body, actor)
        # 一键幂等初始化 6 大标准默认日志库（支持按环境前缀初始化，仅补齐缺失库，不覆盖已有库配置）
        if tail == ["bootstrap-defaults"] and method == "POST":
            import store_blueprint
            req_env = body.get("env") if isinstance(body, dict) else None
            return 201, store_blueprint.ensure_default_stores(db, actor, env=req_env)
        if len(tail) == 1 and method == "DELETE":
            return 200, store_lifecycle.remove_empty(db, actor, tail[0], body.get("confirm_name"))
        if len(tail) == 1 and method in ("PATCH", "PUT", "POST"):
            require_admin(actor)
            r = visible_store(db, actor, tail[0])
            if isinstance(body, dict) and body.get("name") not in (None, "") and str(body.get("name")).strip() != r["name"]:
                r = rename_store(db, actor, r["id"], body.get("name"))
            quota, rate, drops = policies(body, r)
            db.execute("UPDATE rdlog_stores SET quota_daily=?,sample_rate=?,drop_json=? WHERE id=?",
                       (quota, rate, drops, r["id"]))
            write_extra_policy(db, r["id"], body)
            updated = extra_policy(db, r["id"])
            if kafka_store(db, r["id"]):
                require_kafka_policy(quota, updated)
            sync_ingest_policy(db, r["id"])
            if os.environ.get("RD_INGEST_MODE") == "kafka" and ("retention_days" in body or updated["retention_days"] > 0):
                import dataflow
                with contextlib.suppress(dataflow.FlowError):
                    dataflow.sync_store_retention_ilm(db, r["id"], updated["retention_days"])
            return 200, {**public_store(visible_store(db, actor, r["id"])), **updated}
        if len(tail) == 2 and tail[1] == "rotate-key" and method == "POST":
            require_admin(actor)
            r = visible_store(db, actor, tail[0])
            key = secrets.token_urlsafe(36)
            if runtime_mysql.required(db) or r["key_hash"].startswith(runtime_mysql.MARKER):
                runtime_mysql.change_key(db, r, digest(key))
            else:
                db.execute("UPDATE rdlog_stores SET key_hash=? WHERE id=?", (digest(key), r["id"]))
            return 200, {"id": r["id"], "api_key": key}
        if len(tail) == 2 and tail[1] == "write-enabled" and method == "POST":
            require_admin(actor)
            r = visible_store(db, actor, tail[0])
            if not runtime_mysql.required(db):
                fail("此操作适用于已配置 MySQL 权威控制的部署", 409)
            return 200, runtime_mysql.set_enabled(db, r, body.get("enabled"))
    if route == "deadletters" and len(tail)==2 and tail[1]=="replay" and method=="POST":
        require_admin(actor)
        rid=integer(tail[0],"死信编号")
        row=db.execute("SELECT * FROM rdlog_deadletters WHERE id=?",(rid,)).fetchone()
        if not row: fail("死信不存在或不可访问",404)
        visible_store(db,actor,row["store_id"])
        event={k:row[k] for k in ("ts","level","message","trace_id")}
        event["fields"]=json.loads(row["fields_json"])
        result=ingest_batch(db,row["store_id"],[event],actor=actor,receipt=True)
        if not result["accepted"]:
            fail("当前配额或采样策略未接纳该记录，原死信已保留",409)
        db.execute("DELETE FROM rdlog_deadletters WHERE id=?",(rid,))
        return 200, {"id":rid,**result}
    if route == "search" and tail and method=="GET" and (len(tail)==1 or (len(tail)==2 and tail[1]=="related")):
        rid=integer(tail[0], "日志 ID")
        found=search(db,actor,{"filters":[{"field":"id","op":"eq","value":rid}], "limit":1})["items"]
        if not found:
            fail("日志不存在或不可访问",404)
        row=found[0]
        if len(tail)==1:
            return 200, {"item":row}
        field=query.get("field","trace_id")
        expr(field)
        value=row["fields"].get(field[7:]) if field.startswith("fields.") else row.get(field)
        if value in (None,"") or not isinstance(value,(str,float,int)):
            fail("此条日志的关联字段无标量值")
        opts={k:v for k,v in query.items() if k in ("start","end","limit","offset")}
        opts["filters"]=[{"field":field,"op":"eq","value":value}]
        return 200, search(db,actor,opts,oldest=False)
    if not tail and method == "GET":
        if route == "query":
            return 200, aggregate(db,actor,{"group_by":"level", **query})
        if route == "deadletters":
            if runtime_mysql.parity_enabled():
                import kafka_ingest

                return 200, kafka_ingest.list_deadletters(db, actor, query)
            clause,args = scope_clause(actor)
            if query.get("store_id"):
                sid = visible_store(db,actor,query["store_id"])["id"]
                clause += " AND s.id=?"
                args.append(sid)
            limit = integer(query.get("limit",100),"limit",1,500)
            rows = db.execute("SELECT d.*,s.name AS store_name FROM rdlog_deadletters d JOIN rdlog_stores s ON s.id=d.store_id WHERE "
                              +clause+" ORDER BY d.id DESC LIMIT ?",[*args,limit])
            return 200, {"items":[event_obj(r) for r in rows], "retained_per_store":500}
        if route == "stats":
            return 200, stats(db, actor, query)
        if route == "search":
            return 200, search(db, actor, query)
        if route == "correlate":
            tid = str(query.get("trace_id") or "").strip()
            if len(tid) < 4 or tid in ("-", "null", "None", "nil", "N/A", "undefined"):
                fail("跨库关联需要有效的 trace_id")
            return 200, search(db, actor, query, oldest=True)
        if route in CATALOG:
            return 200, catalog_list(db, actor, route, query)
    if not tail and method == "POST":
        if route == "search":
            return 200, search(db, actor, body)
        if route == "query":
            return 200, aggregate(db, actor, body)
        if route in CATALOG:
            return 201, catalog_create(db, actor, route, body)
    if route == "collect-tasks" and len(tail)==1 and method in ("POST","PATCH","DELETE"):
        require_admin(actor)
        rid = integer(tail[0],"任务编号")
        task = db.execute("SELECT * FROM rdlog_tasks WHERE id=?", (rid,)).fetchone()
        if not task: fail("任务不存在",404)
        visible_store(db,actor,task["store_id"])
        if method == "DELETE" or body.get("action") == "delete":
            if db.execute("SELECT 1 FROM rdlog_pack_links WHERE task_id=?", (rid,)).fetchone():
                fail("此任务由内容包管理，可以停用",409)
            db.execute("DELETE FROM rdlog_tasks WHERE id=?",(rid,))
            return 200, {"id":rid,"deleted":True}
        name=text_field(body.get("name",task["name"]),"任务名称",96)
        active=body.get("active",bool(task["active"]))
        if not isinstance(active,bool): fail("启用状态须为布尔值")
        tid=integer(body.get("template_id",task["template_id"]),"模板编号")
        if not db.execute("SELECT 1 FROM rdlog_templates WHERE id=? AND store_id=?",(tid,task["store_id"])).fetchone():
            fail("本库未找到指定模板",404)
        db.execute("UPDATE rdlog_tasks SET name=?,template_id=?,active=? WHERE id=?",(name,tid,int(active),rid))
        return 200, {"id":rid,"name":name,"template_id":tid,"active":active}
    if route == "collect-tasks" and len(tail) == 2 and tail[1] == "run" and method == "POST":
        require_admin(actor)
        tid = integer(tail[0], "任务 ID")
        t = db.execute("SELECT * FROM rdlog_tasks WHERE id=?", (tid,)).fetchone()
        if not t:
            fail("任务不存在", 404)
        visible_store(db, actor, t["store_id"])
        if not t["active"]:
            fail("任务未启用", 409)
        return 200, ingest_batch(db, t["store_id"], body.get("lines", body.get("events")), actor=actor, template_id=t["template_id"])
    if route == "boards":
        if not tail and method == "GET":
            records=db.execute("SELECT b.id,b.name,b.query_json,p.panels_json FROM rdlog_boards b LEFT JOIN rdlog_board_panels p "
                               "ON p.board_id=b.id WHERE b.owner_id=? ORDER BY b.id",(actor["id"],))
            return 200, {"items":[board_definition(r) for r in records]}
        if len(tail)<=1 and method in ("POST","PUT","PATCH"):
            bid=tail[0] if tail else body.get("id")
            prior=None
            if bid is not None:
                prior=db.execute("SELECT b.*,p.panels_json FROM rdlog_boards b LEFT JOIN rdlog_board_panels p ON p.board_id=b.id "
                                 "WHERE b.id=? AND b.owner_id=?",(integer(bid,"看板 ID"),actor["id"])).fetchone()
                if not prior:fail("看板不存在",404)
            old=board_definition(prior) if prior else {}
            name=text_field(body.get("name",old.get("name")),"看板名称",96).strip()
            spec=body_dict(body.get("query",old.get("query",{})))
            pieces=body.get("panels")
            if pieces is None:
                pieces=old.get("panels") if prior and "query" not in body else [{"title":name,"chart":"bar","query":spec}]
            if not isinstance(pieces,list) or not 1<=len(pieces)<=12:fail("每个看板需要 1 至 12 个面板")
            validated=[]
            for raw in pieces:
                pane=body_dict(raw)
                chart=pane.get("chart","bar")
                if chart not in ("line","bar","stacked","pie","heatmap","table"):fail("未知图表类型")
                title=text_field(pane.get("title",name),"面板标题",96)
                query_spec=body_dict(pane.get("query",spec))
                aggregate(db,actor,query_spec)
                validated.append({"title":title,"chart":chart,"query":query_spec})
            spec=validated[0]["query"]
            if prior:
                db.execute("UPDATE rdlog_boards SET name=?,query_json=? WHERE id=?",(name,jdump(spec),prior["id"]))
                rid=prior["id"]
            else:
                rid=db.execute("INSERT INTO rdlog_boards(owner_id,name,query_json) VALUES(?,?,?)",
                               (actor["id"],name,jdump(spec))).lastrowid
            db.execute("INSERT INTO rdlog_board_panels VALUES(?,?) ON CONFLICT(board_id) DO UPDATE SET panels_json=excluded.panels_json",
                       (rid,jdump(validated)))
            return 200 if prior else 201, {"id":rid,"name":name,"panels":validated}
        if len(tail)==1 and method=="GET":
            row=db.execute("SELECT b.*,p.panels_json FROM rdlog_boards b LEFT JOIN rdlog_board_panels p ON p.board_id=b.id "
                           "WHERE b.id=? AND b.owner_id=?",(integer(tail[0],"看板 ID"),actor["id"])).fetchone()
            if not row:fail("看板不存在",404)
            board=board_definition(row)
            for panel in board["panels"]:
                panel["result"]=aggregate(db,actor,panel["query"])
            return 200,{**board,**board["panels"][0]["result"]}
    if route == "exports":
        if not tail and method == "POST":
            if body.get("async") is True:
                where_query(db, actor, body)
                stamp = now()
                fmt = str(body.get("format", "md") or "md").strip().lower()
                if fmt not in SUPPORTED_EXPORT_FORMATS:
                    fail("不支持的导出格式，可选 md / txt / auto / csv / csv.gz / jsonl / jsonl.gz")
                ext = _export_ext_for_format(fmt, compressed=(fmt in ("csv.gz", "jsonl.gz")))
                rid = db.execute("INSERT INTO rdlog_exports(owner_id,created_at,filename,csv_text,store_ids,row_count) VALUES(?,?,?,?,?,?)",
                                 (actor["id"], stamp, "rd-logs-" + stamp[:10] + ext, "", "[]", 0)).lastrowid
                db.execute("INSERT INTO rdlog_export_queue(export_id,query_json,state) VALUES(?,?,?)", (rid, jdump(body), "queued"))
                return 202, {"id": rid, "status": "queued"}
            return 201, export_csv(db, actor, body)
        if not tail and method == "GET":
            items = [dict(r) for r in db.execute(
                "SELECT x.id,created_at,filename,row_count,coalesce(q.state,'complete') AS status,q.error,LENGTH(x.csv_text) AS _csv_len "
                "FROM rdlog_exports x LEFT JOIN rdlog_export_queue q ON q.export_id=x.id WHERE owner_id=? ORDER BY x.id DESC",
                (actor["id"],))]
            for item in items:
                csv_len = item.pop("_csv_len", 0) or 0
                if item.get("status") == "complete":
                    target = _find_export_file(item["id"], item.get("filename", ""))
                    if target is not None:
                        with contextlib.suppress(OSError):
                            item["file_size"] = target.stat().st_size
                        item["download_url"] = f"/rd/exports/{item['id']}/download"
                    elif csv_len > 0:
                        item["file_size"] = csv_len
                        item["download_url"] = f"/rd/exports/{item['id']}/download"
                    else:
                        item["download_url"] = ""
            return 200, {"items": items}
        if len(tail) == 2 and tail[1] == "download" and method in ("GET", "HEAD"):
            r = db.execute("SELECT * FROM rdlog_exports WHERE id=? AND owner_id=?",
                           (integer(tail[0], "导出 ID"), actor["id"])).fetchone()
            if not r:
                fail("导出任务不存在", 404)
            job = db.execute("SELECT state,error FROM rdlog_export_queue WHERE export_id=?", (r["id"],)).fetchone()
            if job and job["state"] != "complete":
                return 409, {"status": job["state"], "error": job["error"] or "导出进行中"}
            for sid in json.loads(r["store_ids"]):
                visible_store(db, actor, sid)
            target = _find_export_file(r["id"], r["filename"])
            if target is not None:
                if method == "GET":
                    _mark_export_downloaded(target)
                accel_prefix = os.environ.get("RD_EXPORT_ACCEL_PREFIX", "").rstrip("/")
                return 200, {
                    "id": r["id"],
                    "filename": r["filename"],
                    "content_type": _export_content_type(r["filename"]),
                    "file_path": str(target),
                    "accel_path": f"{accel_prefix}/{target.name}" if accel_prefix else "",
                }
            csv_body = r["csv_text"] or ""
            if not csv_body and r["row_count"] > 0:
                fail("导出文件已过期清理，请重新导出", 410)
            if str(r["filename"] or "").lower().endswith((".md", ".txt", ".jsonl")):
                raw_data = csv_body.encode("utf-8")
            else:
                raw_data = csv_body.encode("utf-8-sig")
            return 200, {
                "id": r["id"],
                "filename": r["filename"],
                "content_type": _export_content_type(r["filename"]),
                "data": raw_data,
            }
        if len(tail) == 1 and method == "GET":
            r = db.execute("SELECT * FROM rdlog_exports WHERE id=? AND owner_id=?",
                           (integer(tail[0], "导出 ID"), actor["id"])).fetchone()
            if not r:
                fail("导出任务不存在", 404)
            job = db.execute("SELECT state,error FROM rdlog_export_queue WHERE export_id=?", (r["id"],)).fetchone()
            if job and job["state"] != "complete":
                return 409, {"status": job["state"], "error": job["error"] or "导出进行中"}
            for sid in json.loads(r["store_ids"]):
                visible_store(db, actor, sid)
            csv_body = r["csv_text"]
            target = _find_export_file(r["id"], r["filename"])
            if not csv_body and target is not None:
                if target.name.endswith(".gz") or target.stat().st_size > 2_000_000:
                    return 200, {
                        "id": r["id"],
                        "filename": r["filename"],
                        "row_count": r["row_count"],
                        "download_url": f"/rd/exports/{r['id']}/download",
                    }
                csv_body = target.read_text(encoding="utf-8-sig")
            return 200, {"id": r["id"], "filename": r["filename"], "row_count": r["row_count"], "csv": csv_body}
    fail("不支持此路径或请求方式", 405)


ROUTES = {"saved-searches", "deadletters", "ingest", "stores", "stats", "search", "correlate", "query", "boards", "exports", *CATALOG}


def dispatch(db, method, path, query, body, actor):
    chunks = path.strip("/").split("/")
    if len(chunks) < 2 or chunks[0] != "rd" or chunks[1] not in ROUTES:
        return None
    write = method in ("POST", "PUT", "PATCH", "DELETE")
    if write:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        db.execute("SAVEPOINT logdata_request")
    try:
        result = run(db, method, chunks[1], chunks[2:], query or {}, body_dict({} if body is None else body), actor)
    except (Problem, mysql_db.IntegrityError, UnicodeError) as err:
        if write:
            db.execute("ROLLBACK TO logdata_request")
        if isinstance(err, Problem):
            result = err.status, {"error": str(err)}
        elif isinstance(err, UnicodeError):
            result = 400, {"error": "不支持此文本编码"}
        else:
            result = 409, {"error": "名称已占用或记录约束不满足"}
    except Exception:
        if write:
            db.execute("ROLLBACK TO logdata_request")
        raise
    finally:
        if write:
            db.execute("RELEASE logdata_request")
    return result


CAPTURE = re.compile(
    r"\(\?P<([A-Za-z_][A-Za-z0-9_]{0,63})>"
    r"(\\[dwsS]|\.|\[\^?[A-Za-z0-9_/ .,:@+%=-]{1,64}\])"
    r"(\+|\*|\?|\{[0-9]{1,4}(?:,[0-9]{1,4})?\})?\)"
)


def regex_parts(pattern):
    """Tokenize a small anchored grammar. Matching never backtracks across groups."""
    text_field(pattern, "自定义正则", 512)
    if not (pattern.startswith("^") and pattern.endswith("$")):
        fail("安全正则必须使用 ^ 与 $ 锚定")
    tokens = []
    names = set()
    pos, end = 1, len(pattern)-1
    while pos < end:
        cap = CAPTURE.match(pattern, pos, end)
        if cap:
            name, atom, quant = cap.groups()
            if name in names or len(names) >= 16:
                fail("捕获名重复或超过 16 个")
            names.add(name)
            if quant in (None, "?"):
                lo, hi = (1, 1) if quant is None else (0, 1)
            elif quant in ("*", "+"):
                lo, hi = (0 if quant == "*" else 1), 65536
            else:
                bounds = [int(x) for x in quant[1:-1].split(",")]
                lo, hi = bounds[0], bounds[-1]
                if lo > hi or hi > 4096:
                    fail("正则长度区间无效")
            try:
                atom_re = re.compile(atom, re.ASCII)
            except re.error:
                fail("字符类无效")
            tokens.append(("group", name, atom_re, lo, hi))
            pos = cap.end()
        elif pattern.startswith(r"\s+", pos):
            tokens.append(("space",))
            pos += 3
        else:
            char = pattern[pos]
            if char == "\\" and pos+1 < end and pattern[pos+1] in r"\[](){}.*+?$^|-":
                pos += 1
                char = pattern[pos]
            elif char in r"\[](){}.*+?$^|":
                fail("只支持字面量、空白分隔，以及单字符类的命名捕获")
            tokens.append(("literal", char))
            pos += 1
    if not names:
        fail("安全正则至少要有一个命名捕获")
    for left, right in zip(tokens, tokens[1:]):
        if left[0] == "group" and left[3] != left[4]:
            if right[0] == "group" or (right[0] == "literal" and left[2].fullmatch(right[1])) or (
                    right[0] == "space" and any(left[2].fullmatch(c) for c in " \t")):
                fail("可变长度捕获后须使用与字符类不重叠的分隔符")
        if left[0] == "space" and right[0] == "space":
            fail("相邻空白匹配含歧义")
    return tokens


def regex_match(line, pattern):
    tokens = regex_parts(pattern)
    pos, result = 0, {}
    for token in tokens:
        typ = token[0]
        if typ == "literal":
            if pos >= len(line) or line[pos] != token[1]:
                fail("日志行不匹配已配置的正则")
            pos += 1
        elif typ == "space":
            start = pos
            while pos < len(line) and line[pos] in " \t":
                pos += 1
            if pos == start:
                fail("日志行缺少空白分隔符")
        else:
            _, name, atom, low, high = token
            start = pos
            stop = min(len(line), start+high)
            while pos < stop and atom.fullmatch(line[pos]):
                pos += 1
            if pos-start < low:
                fail("命名字段捕获失败")
            result[name] = line[start:pos]
    if pos != len(line):
        fail("日志行含未匹配的尾部")
    return result


def prep_lines(events, template):
    if template and "start_pattern" in template.keys() and template["start_pattern"]:
        import collector
        marker=collector.record_start_pattern(template["start_pattern"])
        groups=[]
        for line in events:
            text_field(line,"原始行",65536,empty=True)
            if marker.match(line):groups.append([line])
            elif groups:groups[-1].append(line)
            else:fail("多行事件首行不匹配行首规则")
        merged=[]
        for group in groups:
            event=parse_line(group[0],template)
            if len(group)>1:event["message"]="\n".join([event.get("message") or group[0],*group[1:]])
            merged.append(event)
        return merged
    if not template or template["format"] not in ("multiline", "cri"):
        return events
    if any(not isinstance(line, str) for line in events):
        fail("CRI 和多行模板只接受原始文本行")
    for line in events:
        text_field(line, "原始行", 65536, empty=True)
    if template["format"] == "multiline":
        groups = []
        for line in events:
            joined = line.startswith((" ", "\t")) or (template["continuation"] != "indent" and
                     line.startswith(("Caused by:", "Suppressed:", "... ")))
            if joined and groups:
                groups[-1].append(line)
            else:
                groups.append([line])
        return [{"message":"\n".join(group)} for group in groups]
    out, pending = [], {}
    for line in events:
        doc = parse_line(line, template)
        stream = doc["fields"]["stream"]
        if stream not in pending:
            pending[stream] = (doc, [])
        first, pieces = pending[stream]
        pieces.append(doc["message"])
        if not doc["fields"]["partial"]:
            first["message"] = "".join(pieces)
            first["fields"]["partial"] = False
            out.append(first)
            del pending[stream]
    for first, pieces in pending.values():
        first["message"] = "".join(pieces)
        out.append(first)
    return out


def derived_value(value, transform):
    if transform == "copy":
        return value
    if transform == "status_class":
        if isinstance(value, (int, str)) and re.fullmatch(r"[1-5][0-9]{2}",str(value)):
            return str(value)[0]+"xx"
        return None
    if transform == "path_normalize" and isinstance(value,str):
        stem = value.split("?",1)[0].split("#",1)[0]
        return "/".join(":id" if re.fullmatch(r"[0-9]+",p) else p for p in stem.split("/"))
    return None


def derived_defs(db, actor):
    clause, args = scope_clause(actor)
    defs = {}
    for row in db.execute("SELECT d.* FROM rdlog_derived d JOIN rdlog_stores s ON s.id=d.store_id WHERE "+clause,args):
        defs.setdefault(row["store_id"],[]).append(row)
    return defs


def text_expression(source):
    """Common KQL/Lucene subset: fields, comparisons, phrases, flat/parenthesized boolean clauses, ranges."""
    lexer=shlex.shlex(text_field(source,"结构化检索",2048),posix=True,punctuation_chars="()")
    lexer.whitespace_split=True
    lexer.commenters=""
    try:
        tokens=[]
        for word in lexer:
            if re.fullmatch(r"[()]+",word):tokens.extend(word)
            else:tokens.append(word)
    except ValueError:fail("检索引号不匹配")
    if not 1<=len(tokens)<=96:fail("检索词数量无效")
    pos=0
    def field_name(raw):
        if raw=="@timestamp":return "ts"
        if raw=="_trace_id":return "trace_id"
        if raw in BUILTIN or raw.startswith("fields."):return raw
        return "fields."+key_name(raw)
    def typed(v):
        if re.fullmatch(r"-?[0-9]{1,16}",v):return int(v)
        if re.fullmatch(r"-?[0-9]{1,15}\.[0-9]{1,10}",v):return float(v)
        return v
    def term():
        nonlocal pos
        if pos>=len(tokens):fail("缺少搜索条件")
        token=tokens[pos];pos+=1
        if token.upper() in ("AND","OR") or token in ("(",")"):fail("逻辑表达式无效")
        match=re.fullmatch(r"(@?[A-Za-z_][\w.]*)(:|>=|<=|>|<|=)(.*)",token)
        if not match and pos<len(tokens) and tokens[pos] in (">","<",">=","<=","=",":"):
            op=tokens[pos];pos+=1
            match=re.fullmatch(r"(@?[A-Za-z_][\w.]*)(:|>=|<=|>|<|=)(.*)",token+op)
        if not match:
            return "contains", "message", token
        raw,op,val=match.groups()
        field=field_name(raw)
        expr(field)
        if not val:
            if pos>=len(tokens) or tokens[pos].upper() in ("AND","OR","NOT") or tokens[pos] in ("(",")"):
                fail("字段检索需要值")
            val=tokens[pos];pos+=1
        if op==":" and val.startswith(("[","{")):
            parts=[val]
            while not parts[-1].endswith(("]","}")) and pos<len(tokens) and len(parts)<6:
                parts.append(tokens[pos]);pos+=1
            bounds=re.fullmatch(r"(\[|\{)(.+?)\s+TO\s+(.+?)(\]|\})"," ".join(parts),re.I)
            if not bounds:fail("范围格式应为 [下界 TO 上界]")
            low,high=bounds[2],bounds[3]
            clauses=[]
            if low!="*":
                clauses.append(("compare",field,">=" if bounds[1]=="[" else ">",typed(low)))
            if high!="*":
                clauses.append(("compare",field,"<=" if bounds[4]=="]" else "<",typed(high)))
            return ("and",clauses) if clauses else ("exists",field)
        if op in (">","<",">=","<=","="):return "compare",field,op,typed(val)
        if val=="*":return "exists",field
        if val.endswith("*") and val.count("*")==1:return "prefix",field,val[:-1]
        return "term",field,val
    def unary(depth):
        nonlocal pos
        if depth>12 or pos>=len(tokens):fail("检索表达式层级过深或条件缺失")
        if tokens[pos].upper()=="NOT":
            pos+=1
            return "not",unary(depth+1)
        if tokens[pos]=="(":
            pos+=1
            result=disj(depth+1)
            if pos>=len(tokens) or tokens[pos]!=")":fail("检索括号不匹配")
            pos+=1
            return result
        return term()
    def conj(depth):
        nonlocal pos
        result=[unary(depth)]
        while pos<len(tokens) and tokens[pos]!=")" and tokens[pos].upper()!="OR":
            if tokens[pos].upper()=="AND":pos+=1
            result.append(unary(depth))
        return ("and",result) if len(result)>1 else result[0]
    def disj(depth):
        nonlocal pos
        result=[conj(depth)]
        while pos<len(tokens) and tokens[pos].upper()=="OR":
            pos+=1
            result.append(conj(depth))
        return ("or",result) if len(result)>1 else result[0]
    output=disj(0)
    if pos!=len(tokens):fail("检索表达式含多余符号")
    return output


def text_query(source):
    args = []
    def compile_sql(node):
        kind, *items = node
        if kind in ("and", "or"):
            return "(" + (" " + kind.upper() + " ").join(map(compile_sql, items[0])) + ")"
        if kind == "not":
            return "(NOT (" + compile_sql(items[0]) + "))"
        field = expr(items[0])
        if kind == "exists":
            return field + " IS NOT NULL"
        if kind == "contains":
            args.append(items[1])
            return "instr(lower(" + field + "),lower(?))>0"
        if kind == "prefix":
            args.extend([len(items[1]), items[1]])
            return "substr(lower(CAST(" + field + " AS TEXT)),1,?)=lower(?)"
        if kind == "term":
            args.append(items[1])
            return "lower(CAST(" + field + " AS TEXT))=lower(?)"
        op, value = items[1:]
        args.append(value)
        comparison = field + op + "?"
        if type(value) in (int, float):
            comparison = "typeof(" + field + ") IN ('integer','real') AND " + comparison
        return "(" + comparison + ")"
    return compile_sql(text_expression(source)), args


def field_inventory(db,actor,opts):
    cap=integer(opts.get("limit",200),"limit",1,500)
    objects=search(db,actor,{**opts,"limit":cap,"offset":0})["items"]
    counts={}
    for obj in objects:
        for key,val in obj["fields"].items():
            label="boolean" if type(val) is bool else "number" if isinstance(val,(float,int)) else "object" if isinstance(val,(dict,list)) else "text"
            counts[(key,label)]=counts.get((key,label),0)+1
    names=sorted({k for k,_ in counts})
    docs = {}
    if names:
        clause,args=scope_clause(actor)
        if opts.get("store_id") not in (None,""):
            clause += " AND t.store_id=?"
            args.append(visible_store(db,actor,opts["store_id"])["id"])
        for row in db.execute("SELECT t.name,t.store_id,t.kind,t.description FROM rdlog_fields t "
                              "JOIN rdlog_stores s ON s.id=t.store_id WHERE " + clause +
                              " AND t.name IN (" + ",".join("?"*len(names)) + ") ORDER BY t.id",[*args,*names]):
            docs.setdefault(row["name"],[]).append({"store_id":row["store_id"],"description":row["description"],"kind":row["kind"]})
    return {"sampled_events":len(objects),"items":[{"name":k,"kind":t,"occurrences":n,"definitions":docs.get(k,[])}
                                          for (k,t),n in sorted(counts.items())]}


def _mysql_maintenance_gc(db, cutoff):
    """Prune expired events, delivered outbox rows and stale control/audit ledgers without global locks or ES delete cascades."""
    import dataflow
    import time as _time

    native = getattr(db, "execute_native", None)

    def delete_bounded(mysql_sql, fallback_sql, params):
        if native is not None:
            native(mysql_sql, params)
        else:
            db.execute(fallback_sql, params)

    kafka_mode = os.environ.get("RD_INGEST_MODE") == "kafka"
    configured_retentions = dict(db.execute("SELECT store_id,retention_days FROM rdlog_lifecycle WHERE retention_days>0"))

    if kafka_mode and configured_retentions:
        for sid, days in configured_retentions.items():
            with contextlib.suppress(dataflow.FlowError):
                dataflow.sync_store_retention_ilm(db, sid, days)

    # 1. Prune expired rdlog_events in small trigger-suppressed batches (never triggers rdflow_enqueue_delete -> ES).
    targets = dict(configured_retentions)
    if kafka_mode and os.environ.get("RD_PRUNE_MYSQL_EVENTS", "1") == "1":
        legacy_days = int(os.environ.get("RD_LEGACY_EVENT_RETENTION_DAYS", "3"))
        if legacy_days >= 0:
            legacy_stores = [r[0] for r in db.execute("SELECT DISTINCT store_id FROM rdlog_events LIMIT 64")]
            for sid in legacy_stores:
                pending = db.execute("SELECT 1 FROM rdflow_outbox WHERE sid=? AND done IS NULL LIMIT 1", (sid,)).fetchone()
                if not pending and sid not in targets:
                    targets[sid] = legacy_days

    for sid, days in targets.items():
        before = (cutoff - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        before_day = before[:10]
        for _ in range(20):
            expired = [row[0] for row in db.execute(
                "SELECT id FROM rdlog_events WHERE store_id=? AND ts<? ORDER BY ts LIMIT 2000", (sid, before)
            )]
            if not expired:
                break
            binds = ",".join("?" for _ in expired)
            with db.maintenance_batch(suppress_triggers=True):
                db.execute(f"DELETE FROM rdlog_receipt_events WHERE store_id=? AND event_id IN ({binds})", [sid, *expired])
                db.execute(f"DELETE FROM rdlog_events WHERE id IN ({binds})", expired)
            if len(expired) < 2000:
                break
            _time.sleep(0.01)
        with db.maintenance_batch(suppress_triggers=True):
            delete_bounded(
                "DELETE FROM rdflow_locations WHERE sid=? AND day<? LIMIT 5000",
                "DELETE FROM rdflow_locations WHERE sid=? AND day<?",
                (sid, before_day),
            )

    # 2. Prune already-indexed rdflow_outbox rows (> 1 hour old) and child snapshots/mappings.
    now_epoch = int(_time.time())
    done_before = now_epoch - 3600
    for _ in range(10):
        done_seqs = [row[0] for row in db.execute(
            "SELECT seq FROM rdflow_outbox WHERE done IS NOT NULL AND done < ? ORDER BY seq LIMIT 5000",
            (done_before,),
        )]
        if not done_seqs:
            break
        binds = ",".join("?" for _ in done_seqs)
        with db.maintenance_batch(suppress_triggers=True):
            db.execute(f"DELETE FROM rdflow_full_events WHERE seq IN ({binds})", done_seqs)
            db.execute(f"DELETE FROM rdflow_receipt_seq WHERE seq IN ({binds})", done_seqs)
            db.execute(f"DELETE FROM rdflow_outbox WHERE seq IN ({binds})", done_seqs)
        if len(done_seqs) < 5000:
            break
        _time.sleep(0.01)

    # 3. Prune rolling control-plane ledgers (minute buckets > 24h, intake operations & quota reservations > 7d).
    stale_minute = now_epoch // 60 - 1440
    stale_op_ts = (cutoff - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with contextlib.suppress(Exception):
        with db.maintenance_batch(suppress_triggers=True):
            delete_bounded(
                "DELETE FROM rd_ingest_minutes WHERE minute < ? LIMIT 5000",
                "DELETE FROM rd_ingest_minutes WHERE minute < ?",
                (stale_minute,),
            )
    with contextlib.suppress(Exception):
        with db.maintenance_batch(suppress_triggers=True):
            delete_bounded(
                "DELETE FROM rdflow_intake_operations WHERE received_at < ? LIMIT 5000",
                "DELETE FROM rdflow_intake_operations WHERE received_at < ?",
                (stale_op_ts,),
            )
    with contextlib.suppress(Exception):
        runtime_mysql.prune_old_reservations(days=7, limit=5000)

    # 4. Prune high-frequency Agent batch dedup runs (default 7d), process samples (> 24h), and finished work queue.
    task_run_days = int(os.environ.get("RD_TASK_RUN_RETENTION_DAYS", "7"))
    if task_run_days > 0:
        stale_run_epoch = now_epoch - task_run_days * 86400
        with contextlib.suppress(Exception):
            old_runs = [r[0] for r in db.execute(
                "SELECT id FROM ops_task_runs WHERE ts < ? ORDER BY id LIMIT 2000", (stale_run_epoch,)
            )]
            if old_runs:
                binds = ",".join("?" for _ in old_runs)
                with db.maintenance_batch(suppress_triggers=True):
                    db.execute(f"DELETE FROM ops_run_agent WHERE run_id IN ({binds})", old_runs)
                    db.execute(f"DELETE FROM ops_task_runs WHERE id IN ({binds})", old_runs)
    with contextlib.suppress(Exception):
        with db.maintenance_batch(suppress_triggers=True):
            delete_bounded(
                "DELETE FROM ops_process_samples WHERE ts < ? LIMIT 2000",
                "DELETE FROM ops_process_samples WHERE ts < ?",
                (now_epoch - 86400,),
            )
            delete_bounded(
                "DELETE FROM ops_work_queue WHERE state IN ('done','cancelled','failed') AND lease = 0 LIMIT 1000",
                "DELETE FROM ops_work_queue WHERE state IN ('done','cancelled','failed') AND lease = 0",
                (),
            )

    # 5. Prune expired platform internal audit/login/operation/alert logs (default 14d, 0 disables).
    log_retention_days = int(os.environ.get("RD_INTERNAL_LOG_RETENTION_DAYS", str(default_retention_days())))
    if log_retention_days > 0:
        cutoff_epoch = now_epoch - log_retention_days * 86400
        cutoff_iso = (cutoff - timedelta(days=log_retention_days)).isoformat(timespec="seconds")
        cutoff_dt = (cutoff - timedelta(days=log_retention_days)).strftime("%Y-%m-%d %H:%M:%S.000")
        with contextlib.suppress(Exception):
            with db.maintenance_batch(suppress_triggers=True):
                delete_bounded("DELETE FROM login_logs WHERE created_at < ? LIMIT 2000",
                               "DELETE FROM login_logs WHERE created_at < ?", (cutoff_dt,))
                delete_bounded("DELETE FROM logins WHERE at < ? LIMIT 2000",
                               "DELETE FROM logins WHERE at < ?", (cutoff_iso,))
                delete_bounded("DELETE FROM audit_logs WHERE created_at < ? LIMIT 2000",
                               "DELETE FROM audit_logs WHERE created_at < ?", (cutoff_dt,))
                delete_bounded(
                    "DELETE FROM audit WHERE at < ? AND NOT EXISTS (SELECT 1 FROM vault_audit v WHERE v.audit_id = audit.id) LIMIT 2000",
                    "DELETE FROM audit WHERE at < ? AND NOT EXISTS (SELECT 1 FROM vault_audit v WHERE v.audit_id = audit.id)",
                    (cutoff_iso,),
                )
                delete_bounded("DELETE FROM agent_operation_logs WHERE created_at < ? LIMIT 2000",
                               "DELETE FROM agent_operation_logs WHERE created_at < ?", (cutoff_dt,))
                delete_bounded("DELETE FROM alert_histories WHERE status = 'resolved' AND updated_at < ? LIMIT 2000",
                               "DELETE FROM alert_histories WHERE status = 'resolved' AND updated_at < ?", (cutoff_dt,))
                delete_bounded("DELETE FROM ops_delivery_attempts WHERE ts < ? LIMIT 2000",
                               "DELETE FROM ops_delivery_attempts WHERE ts < ?", (cutoff_epoch,))
            old_skills = [r[0] for r in db.execute(
                "SELECT id FROM ops_skill_runs WHERE ts < ? ORDER BY id LIMIT 2000", (cutoff_epoch,)
            )]
            if old_skills:
                binds = ",".join("?" for _ in old_skills)
                with db.maintenance_batch(suppress_triggers=True):
                    db.execute(f"DELETE FROM ops_run_context WHERE run_id IN ({binds})", old_skills)
                    db.execute(f"DELETE FROM ops_skill_runs WHERE id IN ({binds})", old_skills)
        with contextlib.suppress(Exception):
            old_incidents = [r[0] for r in db.execute(
                "SELECT id FROM ops_incidents WHERE state = 'resolved' AND updated_at < ? ORDER BY id LIMIT 1000",
                (cutoff_epoch,),
            )]
            if old_incidents:
                binds = ",".join("?" for _ in old_incidents)
                with db.maintenance_batch(suppress_triggers=True):
                    db.execute(f"DELETE FROM ops_deliveries WHERE incident_id IN ({binds})", old_incidents)
                    db.execute(f"DELETE FROM ops_evidence WHERE incident_id IN ({binds})", old_incidents)
                    db.execute(f"DELETE FROM ops_incident_events WHERE incident_id IN ({binds})", old_incidents)
                    db.execute(f"DELETE FROM ops_auto_runs WHERE incident_id IN ({binds})", old_incidents)
                    db.execute(f"DELETE FROM rd_alert_archives WHERE kind = 'rule' AND event_id IN ({binds})", old_incidents)
                    db.execute(f"DELETE FROM ops_incidents WHERE id IN ({binds})", old_incidents)
        with contextlib.suppress(Exception):
            old_outages = [r[0] for r in db.execute(
                "SELECT id FROM ops_agent_outages WHERE closed_at IS NOT NULL AND closed_at < ? ORDER BY id LIMIT 1000",
                (cutoff_epoch,),
            )]
            if old_outages:
                binds = ",".join("?" for _ in old_outages)
                with db.maintenance_batch(suppress_triggers=True):
                    db.execute(f"DELETE FROM ops_agent_messages WHERE outage_id IN ({binds})", old_outages)
                    db.execute(f"DELETE FROM rd_alert_archives WHERE kind = 'agent' AND event_id IN ({binds})", old_outages)
                    db.execute(f"DELETE FROM ops_agent_outages WHERE id IN ({binds})", old_outages)


def tick(db):
    """Run one export and bounded retention work."""
    cutoff = datetime.now(timezone.utc)
    if getattr(db, "dialect", None) == "mysql":
        _mysql_maintenance_gc(db, cutoff)
        if not db.in_transaction:
            db.execute("BEGIN")
    else:
        if not db.in_transaction:
            db.execute("BEGIN")
        for cfg in list(db.execute("SELECT store_id,retention_days FROM rdlog_lifecycle WHERE retention_days>0")):
            before = (cutoff - timedelta(days=cfg[1])).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            for _ in range(10):
                expired = [row[0] for row in db.execute(
                    "SELECT id FROM rdlog_events WHERE store_id=? AND ts<? ORDER BY ts LIMIT 2000", (cfg[0], before))]
                if not expired:
                    break
                binds = ",".join("?" for _ in expired)
                db.execute(f"DELETE FROM rdlog_events WHERE id IN ({binds})", expired)
                if len(expired) < 2000:
                    break
    prune_export_files()


def pending_exports(db):
    row = db.execute("SELECT 1 FROM rdlog_export_queue WHERE state='queued' LIMIT 1").fetchone()
    return row is not None


def tick_exports(db):
    job = db.execute("SELECT q.export_id,q.query_json,x.owner_id FROM rdlog_export_queue q JOIN rdlog_exports x ON x.id=q.export_id "
                     "WHERE q.state='queued' ORDER BY q.export_id LIMIT 1").fetchone()
    if not job:
        return False
    db.execute("UPDATE rdlog_export_queue SET state='running',error='' WHERE export_id=?", (job["export_id"],))
    db.commit()
    account = db.execute("SELECT id,username,role,scope,department FROM users WHERE id=? AND enabled=1",
                         (job["owner_id"],)).fetchone()
    def _progress(count):
        with contextlib.suppress(Exception):
            db.execute("UPDATE rdlog_exports SET row_count=? WHERE id=?", (count, job["export_id"]))
            db.commit()
    try:
        identity = orgadmin.resolve_identity(db, account)
        if identity is None:
            fail("导出账户或角色不可用", 403)
        if not orgadmin.access(identity.actor, "POST", "/rd/exports", orgadmin.allowed_pages(db, identity)):
            fail("当前角色无权导出日志", 403)
        res = export_csv(db, identity.actor, json.loads(job["query_json"]), existing=job["export_id"], progress_cb=_progress)
        status, error = "complete", res.get("notice", "")
    except Problem as err:
        status, error = "failed", str(err)
    except Exception as err:
        status, error = "failed", f"导出执行异常：{type(err).__name__}"
    db.execute("UPDATE rdlog_export_queue SET state=?,error=? WHERE export_id=?", (status, error, job["export_id"]))
    db.commit()
    return True
