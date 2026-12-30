"""YXL Vector（日志面）与 Categraf（指标面）统一可视化采集控制面模块。

功能概述（yxl-0.017-ha-rc.1 -> obshub-log-engine v0.3.14）：
  1. 节点心跳与自动发现：目标服务器运行轻量同步器（tools/yxl_collector_sync.py）并携带
     接入 Token 上报心跳后，自动出现在 YXL 节点列表与「目标主机」下拉框中。
  2. Vector 可视化采集任务管理：按主机（或 * 全部节点）+ 目标日志库配置宿主机文件 Glob
     与 Docker 容器前缀；后端自动渲染最佳实践 vector.toml（checksum 防原地截断断采、
     10s 目录扫描冷却、低开销多行合并、空白行短路、首行级别判定、批量 gzip 与磁盘缓冲）。
  3. Categraf 指标插件可视化配置：按主机（或 *）勾选 cpu/mem/disk/net/docker/mysql/redis
     等插件及采集间隔、VictoriaMetrics 上报地址，自动渲染标准 TOML 配置包。
  4. 安全边界：
     - 节点同步接口（/rd/collectors/heartbeat、/rd/collectors/sync）使用独立接入 Token
       （SHA-256 哈希存储）鉴权；
     - 页面预览接口始终对 X-YXL-Key 脱敏为 "••••••••"，仅向已认证节点下发真实密钥。
  5. 迭代增强（v0.4.12 ~ v0.4.14）：
     - v0.4.12：overview() 自动推导节点/任务环境并在 /rd/collectors/overview 只读发现未由 ObsHub 托管的外部静态拨测；
     - v0.4.13：delete_http_probe()/save_http_probe() 联动驾驶舱 600s Tombstone 消除删后残影，仅对被删除末项的托管主机输出空清理 http_response.toml；
     - v0.4.14：overview() 下发 default_env（缺省 "test"），支撑采集工作台默认聚焦测试环境。

变更记录：
  - v0.3.14 (2026-12-22): 正式合入 File/Docker(限256事件)/K8s CRI 多行合并、空白行短路、
    48KB 截断与首行级别判定（替代此前宿主机热补丁），并新增对 `[otel.javaagent YYYY-MM-DD HH:MM:SS:SSS +0800]`
    等“方括号组件名+日期”日志头的多行合并与毫秒冒号时间戳解析，防止异常堆栈拆行与误标 INFO。
"""

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

import logdata

# ---------------------------------------------------------------------------
# 数据库表结构（兼容 SQLite 与 MySQL）
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS collector_tokens(
 id INTEGER PRIMARY KEY,
 name TEXT UNIQUE NOT NULL,
 token_hash TEXT NOT NULL,
 token_prefix TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1,
 created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS collector_nodes(
 id INTEGER PRIMARY KEY,
 host TEXT UNIQUE NOT NULL,
 ip TEXT NOT NULL DEFAULT '',
 host_group TEXT NOT NULL DEFAULT 'default',
 vector_status TEXT NOT NULL DEFAULT 'unknown',
 vector_version TEXT NOT NULL DEFAULT '',
 vector_rev INTEGER NOT NULL DEFAULT 0,
 vector_error TEXT NOT NULL DEFAULT '',
 categraf_status TEXT NOT NULL DEFAULT 'unknown',
 categraf_version TEXT NOT NULL DEFAULT '',
 categraf_rev INTEGER NOT NULL DEFAULT 0,
 categraf_error TEXT NOT NULL DEFAULT '',
 last_seen INTEGER NOT NULL DEFAULT 0,
 meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS collector_vector_tasks(
 id INTEGER PRIMARY KEY,
 name TEXT UNIQUE NOT NULL,
 host TEXT NOT NULL,
 store_id INTEGER NOT NULL,
 source_kind TEXT NOT NULL DEFAULT 'file',
 include_json TEXT NOT NULL DEFAULT '[]',
 exclude_json TEXT NOT NULL DEFAULT '[]',
 containers_json TEXT NOT NULL DEFAULT '[]',
 enabled INTEGER NOT NULL DEFAULT 1,
 revision INTEGER NOT NULL DEFAULT 1,
 updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collector_categraf_configs(
 id INTEGER PRIMARY KEY,
 name TEXT UNIQUE NOT NULL,
 host TEXT NOT NULL,
 plugins_json TEXT NOT NULL DEFAULT '["cpu","mem","disk","diskio","net","system","processes"]',
 interval_sec INTEGER NOT NULL DEFAULT 15,
 remote_write_url TEXT NOT NULL DEFAULT '',
 extra_toml TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 1,
 revision INTEGER NOT NULL DEFAULT 1,
 updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collector_store_keys(
 store_id INTEGER PRIMARY KEY,
 api_key TEXT NOT NULL,
 updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collector_http_probes(
 id INTEGER PRIMARY KEY,
 name TEXT UNIQUE NOT NULL,
 host TEXT NOT NULL,
 category TEXT NOT NULL DEFAULT 'cdn',
 targets_json TEXT NOT NULL DEFAULT '[]',
 method TEXT NOT NULL DEFAULT 'GET',
 interval_sec INTEGER NOT NULL DEFAULT 30,
 timeout_sec INTEGER NOT NULL DEFAULT 5,
 expect_code INTEGER NOT NULL DEFAULT 200,
 follow_redirects INTEGER NOT NULL DEFAULT 1,
 insecure_skip_verify INTEGER NOT NULL DEFAULT 0,
 headers_json TEXT NOT NULL DEFAULT '{}',
 labels_json TEXT NOT NULL DEFAULT '{}',
 enabled INTEGER NOT NULL DEFAULT 1,
 revision INTEGER NOT NULL DEFAULT 1,
 updated_at INTEGER NOT NULL DEFAULT 0
);
"""

# 节点心跳超时判定阈值（秒）
NODE_ONLINE_TTL = 90

# 默认低 CPU 文件排除规则（防止自采循环、指纹冲突与零碎任务日志刷爆 CPU）
DEFAULT_VECTOR_EXCLUDES = [
    "**/*.gz",
    "**/*.bak",
    "**/*.log.last",
    "**/bak/**",
    "**/backup*/**",
    "**/rollback/**",
    "**/*.202*-*.log",
    "**/rtc-sdk/**",
    "**/agora-rtc-sdk*.log",
    "**/agoraapi.log",
    "**/xxl-job/**",
    "**/releases/**",
    "**/current/**",
    "**/sys-console.log",
    "**/build_history.log",
]

# Categraf 可视化支持的常用指标插件清单
CATEGRAF_PLUGINS = (
    "cpu",
    "mem",
    "disk",
    "diskio",
    "net",
    "system",
    "processes",
    "linux_sysctl_fs",
    "docker",
    "mysql",
    "redis",
    "nginx",
    "kafka",
    "elasticsearch",
)

HOST_RE = re.compile(r"^(\*|[A-Za-z0-9][A-Za-z0-9._-]{0,63})$")
HTTP_URL_RE = re.compile(r"^https?://[^\s\"'<>]{1,2048}$", re.IGNORECASE)
HTTP_METHODS = ("GET", "HEAD", "POST")
PROBE_CATEGORIES = ("esa", "cdn", "frontend", "site")
LABEL_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _now():
    return int(time.time())


def _hash_token(raw):
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def _toml_str(val):
    """安全转义为 TOML 双引号字符串。"""
    return json.dumps(str(val), ensure_ascii=False)


def _toml_list(items):
    return "[" + ", ".join(_toml_str(x) for x in items) + "]"


def _clean_host(val, allow_wildcard=True):
    s = str(val or "").strip()
    if not s or (s == "*" and not allow_wildcard) or not HOST_RE.fullmatch(s):
        logdata.fail("主机名格式无效（允许字母、数字、点、横线或 *）")
    return s


def _clean_str_list(val, label, max_items=64):
    if val is None or val == "":
        return []
    if isinstance(val, str):
        items = [line.strip() for line in re.split(r"[\r\n,]+", val) if line.strip()]
    elif isinstance(val, list):
        items = [str(x).strip() for x in val if str(x).strip()]
    else:
        logdata.fail(f"{label} 须为字符串数组或换行分隔文本")
    if len(items) > max_items:
        logdata.fail(f"{label} 最多支持 {max_items} 项")
    return items


# ---------------------------------------------------------------------------
# Token 鉴权与管理
# ---------------------------------------------------------------------------
def authenticate_node_token(db, headers):
    """校验节点同步器携带的 Bearer / X-YXL-Collector-Token。"""
    raw = (headers.get("X-YXL-Collector-Token") or "").strip()
    if not raw:
        auth = (headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            raw = auth[7:].strip()
    if not raw or len(raw) > 256:
        return None
    digest = _hash_token(raw)
    row = db.execute(
        "SELECT id, name, token_prefix FROM collector_tokens WHERE token_hash=? AND enabled=1",
        (digest,),
    ).fetchone()
    return dict(row) if row else None


def create_token(db, actor, body):
    logdata.require_admin(actor)
    name = logdata.text_field(body.get("name"), "令牌名称", 64).strip()
    raw = "yxlc_" + secrets.token_urlsafe(32)
    digest = _hash_token(raw)
    prefix = raw[:12] + "..."
    db.execute(
        "INSERT INTO collector_tokens(name, token_hash, token_prefix, enabled, created_at) VALUES(?,?,?,1,?)",
        (name, digest, prefix, _now()),
    )
    row = db.execute("SELECT id, name, token_prefix, enabled, created_at FROM collector_tokens WHERE name=?", (name,)).fetchone()
    return {**dict(row), "token": raw}


def delete_token(db, actor, token_id):
    logdata.require_admin(actor)
    tid = logdata.integer(token_id, "令牌编号", 1)
    db.execute("DELETE FROM collector_tokens WHERE id=?", (tid,))
    return {"deleted": tid}


# ---------------------------------------------------------------------------
# 节点心跳上报与列表
# ---------------------------------------------------------------------------
def record_heartbeat(db, body):
    host = _clean_host(body.get("host"), allow_wildcard=False)
    ip = str(body.get("ip") or "")[:64]
    group = str(body.get("host_group") or "default")[:64]
    v_status = str(body.get("vector_status") or "unknown")[:32]
    v_ver = str(body.get("vector_version") or "")[:64]
    v_rev = logdata.integer(body.get("vector_rev", 0), "vector_rev", 0, 10**12)
    v_err = str(body.get("vector_error") or "")[:512]
    c_status = str(body.get("categraf_status") or "unknown")[:32]
    c_ver = str(body.get("categraf_version") or "")[:64]
    c_rev = logdata.integer(body.get("categraf_rev", 0), "categraf_rev", 0, 10**12)
    c_err = str(body.get("categraf_error") or "")[:512]
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    now_ts = _now()
    db.execute(
        """INSERT INTO collector_nodes(
            host, ip, host_group, vector_status, vector_version, vector_rev, vector_error,
            categraf_status, categraf_version, categraf_rev, categraf_error, last_seen, meta_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(host) DO UPDATE SET
            ip=excluded.ip, host_group=excluded.host_group,
            vector_status=excluded.vector_status, vector_version=excluded.vector_version,
            vector_rev=excluded.vector_rev, vector_error=excluded.vector_error,
            categraf_status=excluded.categraf_status, categraf_version=excluded.categraf_version,
            categraf_rev=excluded.categraf_rev, categraf_error=excluded.categraf_error,
            last_seen=excluded.last_seen, meta_json=excluded.meta_json""",
        (host, ip, group, v_status, v_ver, v_rev, v_err,
         c_status, c_ver, c_rev, c_err, now_ts, json.dumps(meta, ensure_ascii=False)),
    )
    return {"ok": True, "host": host, "server_time": now_ts}


def list_nodes(db):
    now_ts = _now()
    out = []
    for r in db.execute("SELECT * FROM collector_nodes ORDER BY host"):
        item = dict(r)
        item["online"] = bool(item["last_seen"] and (now_ts - item["last_seen"]) <= NODE_ONLINE_TTL)
        try:
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
        except Exception:
            item["meta"] = {}
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# 目标库写入密钥绑定（用于 Vector 配置安全下发，UI 预览自动脱敏）
# ---------------------------------------------------------------------------
def bind_store_key(db, actor, store_id, api_key):
    logdata.require_admin(actor)
    sid = logdata.visible_store(db, actor, store_id)["id"]
    key = logdata.text_field(api_key, "日志库写入密钥", 256).strip()
    db.execute(
        "INSERT INTO collector_store_keys(store_id, api_key, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(store_id) DO UPDATE SET api_key=excluded.api_key, updated_at=excluded.updated_at",
        (sid, key, _now()),
    )
    return {"store_id": sid, "bound": True}


def _store_key_map(db):
    return {r[0]: r[1] for r in db.execute("SELECT store_id, api_key FROM collector_store_keys")}


# ---------------------------------------------------------------------------
# Vector 可视化采集任务 CRUD 与低 CPU 配置渲染器
# ---------------------------------------------------------------------------
def save_vector_task(db, actor, body):
    logdata.require_admin(actor)
    task_id = body.get("id")
    name = logdata.text_field(body.get("name"), "任务名称", 96).strip()
    host = _clean_host(body.get("host"), allow_wildcard=True)
    sid = logdata.visible_store(db, actor, body.get("store_id"))["id"]
    kind = str(body.get("source_kind") or "file").strip()
    if kind not in ("file", "docker", "both"):
        logdata.fail("source_kind 须为 file、docker 或 both")
    includes = _clean_str_list(body.get("include"), "采集路径 include")
    excludes = _clean_str_list(body.get("exclude"), "排除路径 exclude")
    containers = _clean_str_list(body.get("containers"), "Docker 容器前缀")
    if kind in ("file", "both") and not includes:
        logdata.fail("文件采集模式下至少填写一条 include 路径")
    if kind in ("docker", "both") and not containers:
        logdata.fail("Docker 采集模式下至少填写一个容器名前缀")
    if kind in ("file", "both") and not excludes and body.get("exclude") is None:
        excludes = list(DEFAULT_VECTOR_EXCLUDES)
    enabled = 1 if body.get("enabled", True) else 0
    now_ts = _now()

    # 若表单顺带提供了该库的写入密钥，则同步登记到托管密钥表
    if body.get("api_key"):
        bind_store_key(db, actor, sid, body["api_key"])

    if task_id not in (None, ""):
        tid = logdata.integer(task_id, "任务编号", 1)
        prev = db.execute("SELECT revision FROM collector_vector_tasks WHERE id=?", (tid,)).fetchone()
        if not prev:
            logdata.fail("Vector 采集任务不存在", 404)
        rev = int(prev[0]) + 1
        db.execute(
            """UPDATE collector_vector_tasks
               SET name=?, host=?, store_id=?, source_kind=?, include_json=?, exclude_json=?,
                   containers_json=?, enabled=?, revision=?, updated_at=?
               WHERE id=?""",
            (name, host, sid, kind, json.dumps(includes), json.dumps(excludes),
             json.dumps(containers), enabled, rev, now_ts, tid),
        )
        return {"id": tid, "name": name, "revision": rev}

    cur = db.execute(
        """INSERT INTO collector_vector_tasks(
            name, host, store_id, source_kind, include_json, exclude_json,
            containers_json, enabled, revision, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,1,?)""",
        (name, host, sid, kind, json.dumps(includes), json.dumps(excludes),
         json.dumps(containers), enabled, now_ts),
    )
    return {"id": cur.lastrowid, "name": name, "revision": 1}


def delete_vector_task(db, actor, task_id):
    logdata.require_admin(actor)
    tid = logdata.integer(task_id, "任务编号", 1)
    db.execute("DELETE FROM collector_vector_tasks WHERE id=?", (tid,))
    return {"deleted": tid}


def list_vector_tasks(db):
    stores = {r[0]: r[1] for r in db.execute("SELECT id, name FROM rdlog_stores")}
    keys = set(_store_key_map(db))
    out = []
    for r in db.execute("SELECT * FROM collector_vector_tasks ORDER BY id"):
        item = dict(r)
        item["store_name"] = stores.get(item["store_id"], f"#{item['store_id']}")
        item["key_bound"] = item["store_id"] in keys
        item["include"] = json.loads(item.pop("include_json") or "[]")
        item["exclude"] = json.loads(item.pop("exclude_json") or "[]")
        item["containers"] = json.loads(item.pop("containers_json") or "[]")
        item["enabled"] = bool(item["enabled"])
        out.append(item)
    return out


def _node_env_for_host(db, host):
    row = db.execute("SELECT host_group FROM collector_nodes WHERE host=?", (host,)).fetchone()
    grp = ((row[0] if row else "") or "").strip().lower()
    if grp in ("prod", "production"):
        return "prod"
    if grp in ("staging", "stage", "uat", "pre"):
        return grp
    return "test"


def _vrl_timestamp_lines(msg_var):
    """生成 VRL 时间提取片段：优先解析日志自带时间戳（兼容 CST/UTC、斜杠日期、方括号组件前缀与冒号毫秒），异常或超窗回退采集时刻。"""
    return [
        "ingest_ts = timestamp!(.timestamp)",
        "ts_parsed = ingest_ts",
        f"ts_src = truncate({msg_var}, 256)",
        # v0.3.14: 兼容 [otel.javaagent 2026-12-22 10:55:27:566 +0800] 与 YYYY/MM/DD 格式
        "m_iso, err_iso = parse_regex(ts_src, r'^(?:\\[[A-Za-z0-9._-]+\\s+|\\[?)(?P<ts>\\d{4}[-/]\\d{2}[-/]\\d{2}[T ]\\d{2}:\\d{2}:\\d{2}(?:[.,:]\\d{1,9})?(?:\\s?(?:Z|[+-]\\d{2}:?\\d{2}))?)')",
        "if err_iso == null && exists(m_iso.ts) {",
        '  raw_ts = replace(replace(string!(m_iso.ts), ",", "."), "/", "-")',
        "  raw_ts = replace(raw_ts, r'(\\d{2}:\\d{2}:\\d{2}):(\\d{1,9})', \"$$1.$$2\")",
        "  if match(raw_ts, r'(Z|[+-]\\d{2}:?\\d{2})$') {",
        '    p, pe = parse_timestamp(raw_ts, "%+")',
        "    if pe != null {",
        '      p, pe = parse_timestamp(raw_ts, "%Y-%m-%d %H:%M:%S%.f %z")',
        "    }",
        "    if pe != null {",
        '      p, pe = parse_timestamp(raw_ts, "%Y-%m-%d %H:%M:%S %z")',
        "    }",
        "    if pe == null {",
        "      ts_parsed = p",
        "    }",
        "  } else {",
        '    norm_ts = replace(raw_ts, "T", " ")',
        '    p_cn, pe_cn = parse_timestamp(norm_ts + " +0800", "%Y-%m-%d %H:%M:%S%.f %z")',
        "    if pe_cn != null {",
        '      p_cn, pe_cn = parse_timestamp(norm_ts + " +0800", "%Y-%m-%d %H:%M:%S %z")',
        "    }",
        "    if pe_cn == null {",
        '      diff_cn = to_unix_timestamp(p_cn, unit: "seconds") - to_unix_timestamp(ingest_ts, unit: "seconds")',
        "      if diff_cn >= -3600 && diff_cn <= 300 {",
        "        ts_parsed = p_cn",
        "      } else {",
        '        p_utc, pe_utc = parse_timestamp(norm_ts + " +0000", "%Y-%m-%d %H:%M:%S%.f %z")',
        "        if pe_utc != null {",
        '          p_utc, pe_utc = parse_timestamp(norm_ts + " +0000", "%Y-%m-%d %H:%M:%S %z")',
        "        }",
        "        if pe_utc == null {",
        '          diff_utc = to_unix_timestamp(p_utc, unit: "seconds") - to_unix_timestamp(ingest_ts, unit: "seconds")',
        "          if diff_utc >= -3600 && diff_utc <= 300 {",
        "            ts_parsed = p_utc",
        "          }",
        "        }",
        "      }",
        "    }",
        "  }",
        "} else {",
        "  m_hms, err_hms = parse_regex(ts_src, r'^\\[?(?P<hms>\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d{1,6})?)')",
        "  if err_hms == null && exists(m_hms.hms) {",
        '    day_cn = format_timestamp!(ingest_ts, "%Y-%m-%d", "Asia/Shanghai")',
        '    hms_norm = replace(string!(m_hms.hms), ",", ".")',
        '    p_hms, pe_hms = parse_timestamp(day_cn + " " + hms_norm + " +0800", "%Y-%m-%d %H:%M:%S%.f %z")',
        "    if pe_hms != null {",
        '      p_hms, pe_hms = parse_timestamp(day_cn + " " + hms_norm + " +0800", "%Y-%m-%d %H:%M:%S %z")',
        "    }",
        "    if pe_hms == null {",
        '      diff_hms = to_unix_timestamp(p_hms, unit: "seconds") - to_unix_timestamp(ingest_ts, unit: "seconds")',
        "      if diff_hms >= -3600 && diff_hms <= 300 {",
        "        ts_parsed = p_hms",
        "      }",
        "    }",
        '  } else if starts_with(ts_src, "{") {',
        "    m_json, err_json = parse_regex(ts_src, r'\"(?:ts|time|timestamp|@timestamp)\"\\s*:\\s*\"(?P<ts>\\d{4}-\\d{2}-\\d{2}[T ]\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d{1,9})?(?:Z|[+-]\\d{2}:?\\d{2})?)\"')",
        "    if err_json == null && exists(m_json.ts) {",
        '      j_ts = replace(string!(m_json.ts), ",", ".")',
        '      pj, pej = parse_timestamp(j_ts, "%+")',
        "      if pej == null {",
        '        diff_j = to_unix_timestamp(pj, unit: "seconds") - to_unix_timestamp(ingest_ts, unit: "seconds")',
        "        if diff_j >= -3600 && diff_j <= 300 {",
        "          ts_parsed = pj",
        "        }",
        "      }",
        "    }",
        "  }",
        "}",
        'ts_val = format_timestamp!(ts_parsed, "%+")',
    ]


def _vrl_level_lines(msg_var):
    """基于首行头部优先判定日志级别，兼容 Java/Python/Go 与 Nginx 小写 [error]/[warn]/[crit]，避免误标 INFO。"""
    return [
        f"lvl_hdr = truncate({msg_var}, 180)",
        'lvl = if contains(lvl_hdr, "FATAL") || contains(lvl_hdr, "PANIC") || contains(lvl_hdr, "CRITICAL") || contains(lvl_hdr, "[emerg]") || contains(lvl_hdr, "[alert]") || contains(lvl_hdr, "[crit]") {',
        '  "FATAL"',
        '} else if contains(lvl_hdr, "ERROR") || contains(lvl_hdr, "[error]") {',
        '  "ERROR"',
        '} else if contains(lvl_hdr, "WARN") || contains(lvl_hdr, "[warn]") {',
        f'  if contains({msg_var}, "\\n\\tat ") || contains({msg_var}, "Traceback (most recent call last)") {{ "ERROR" }} else {{ "WARN" }}',
        '} else if contains(lvl_hdr, "INFO") || contains(lvl_hdr, "DEBUG") || contains(lvl_hdr, "TRACE") || contains(lvl_hdr, "[notice]") || contains(lvl_hdr, "[info]") {',
        f'  if contains({msg_var}, "\\n\\tat ") || contains({msg_var}, "Traceback (most recent call last)") {{ "ERROR" }} else {{ "INFO" }}',
        f'}} else if contains({msg_var}, "ERROR") || contains({msg_var}, "Exception") || contains({msg_var}, "Traceback") {{',
        '  "ERROR"',
        '} else {',
        '  "INFO"',
        '}',
    ]


def _vrl_trace_lines(msg_var):
    """生成 VRL 链路 ID 提取片段：前 512 字节关键字短路 + 无效占位符过滤，兼容 JSON/KV 与 OTel 括号格式。"""
    return [
        'trace_val = ""',
        f"tr_src = truncate({msg_var}, 512)",
        'if contains(tr_src, "trace") || contains(tr_src, "Trace") {',
        "  m_tr, err_tr = parse_regex(tr_src, r'(?:\"(?:trace_id|traceId|TraceId|rtcTraceId|rtc_trace_id|x_trace_id|xTraceId)\"\\s*:\\s*\"|(?:trace_id|traceId|TraceId|rtcTraceId|rtc_trace_id|x_trace_id|xTraceId)=)(?P<tid>[A-Za-z0-9_-]{8,128})')",
        "  if err_tr == null && exists(m_tr.tid) {",
        "    cand = string!(m_tr.tid)",
        '    if cand != "null" && cand != "None" && cand != "undefined" && cand != "00000000000000000000000000000000" {',
        "      trace_val = cand",
        "    }",
        "  }",
        "}",
        'if trace_val == "" && contains(tr_src, "[") {',
        "  m_hex, err_hex = parse_regex(tr_src, r'\\[(?:[^,\\[\\]\\s]+,)?(?P<tid>[0-9a-f]{32})(?:[,-][0-9a-f]{16})?\\]')",
        "  if err_hex == null && exists(m_hex.tid) {",
        "    cand = string!(m_hex.tid)",
        '    if cand != "00000000000000000000000000000000" {',
        "      trace_val = cand",
        "    }",
        "  }",
        "}",
    ]


def render_vector_toml(db, host, *, ingest_uri=None, api_addr=None, prom_addr=None, mask_secrets=True):
    """为指定主机渲染生产级低 CPU vector.toml 及确定性配置版本号。"""
    host = _clean_host(host, allow_wildcard=False)
    node_env = _node_env_for_host(db, host)
    uri = ingest_uri or os.environ.get("YXL_COLLECTOR_INGEST_URI", "http://127.0.0.1:19881/rd/ingest")
    v_api = str(api_addr or "127.0.0.1:8686").strip()
    v_prom = str(prom_addr or "127.0.0.1:9598").strip()
    keys = _store_key_map(db)
    tasks = [
        t for t in list_vector_tasks(db)
        if t["enabled"] and (t["host"] == host or t["host"] == "*")
    ]

    # Map onboarding wizard task IDs -> explicit (service_name, env) so fields.service_name
    # matches the onboarded service rather than being guessed from filesystem directory names.
    onb_meta_by_tid = {}
    try:
        for r in db.execute("SELECT service_name, env, vector_task_ids_json FROM rd_onboarding_records").fetchall():
            svc_val = str(r["service_name"] or "").strip()
            env_val = str(r["env"] or "").strip()
            try:
                tids = json.loads(r["vector_task_ids_json"] or "[]")
            except Exception:
                tids = []
            for tid_item in tids:
                if isinstance(tid_item, int) and svc_val:
                    onb_meta_by_tid[tid_item] = (svc_val, env_val or node_env)
    except Exception:
        pass

    lines = [
        f"# 由 YXL 可视化采集中心自动生成 — host={host} env={node_env} (请勿手工编辑，修改将在下次同步被覆盖)",
        'data_dir = "/data/software/yxl/vector-data"',
        "",
        "[api]",
        "enabled = true",
        f'address = {_toml_str(v_api)}',
        "",
        "[sources.internal_metrics]",
        'type = "internal_metrics"',
        "scrape_interval_secs = 30",
        "",
        "[sinks.prometheus]",
        'type = "prometheus_exporter"',
        'inputs = ["internal_metrics"]',
        f'address = {_toml_str(v_prom)}',
        "",
    ]

    # v0.3.14: 覆盖常规日期、斜杠日期、ANSI 彩色前缀、JSON/IP/Uvicorn 及 [component YYYY-MM-DD ...] 头（如 otel.javaagent）
    head_pat_inner = r'(?:\x1b\[[0-9;]*m)*(?:\[[A-Za-z0-9._-]+\s+\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}|\[?\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}|\[?\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}|\[?\d{2}:\d{2}:\d{2}(?:[,.]\d{3,6})?|\{|(?:\d{1,3}\.){3}\d{1,3}\s|(?:INFO|WARN|WARNING|ERROR|DEBUG|CRITICAL):\s)'
    head_pat = "^" + head_pat_inner
    cri_head_pat = r'^\d{4}-\d{2}-\d{2}T[^ ]+\s+(?:stdout|stderr)\s+[FP]\s+' + head_pat_inner

    sink_inputs_by_store = {}
    for t in tasks:
        tid = t["id"]
        sid = t["store_id"]
        sink_inputs = sink_inputs_by_store.setdefault(sid, [])

        if t["source_kind"] in ("file", "both") and t["include"]:
            src_id = f"task_{tid}_files"
            prep_id = f"prep_{tid}_files"
            is_k8s_pod = any("/var/log/pods/" in str(p) for p in t["include"])
            ml_pat = cri_head_pat if is_k8s_pod else head_pat
            onb_svc, onb_env = onb_meta_by_tid.get(tid, ("", node_env))
            svc_assign_line = (
                f"svc = {_toml_str(onb_svc)}"
                if onb_svc
                else 'svc = if length(parts) > 4 && parts[3] == "logs" { parts[4] } else if length(parts) > 3 { parts[3] } else { "app" }'
            )
            lines.extend([
                f"# 任务 #{tid}: {t['name']}（文件采集 -> store_id={sid} {t['store_name']}）",
                f"[sources.{src_id}]",
                'type = "file"',
                f"include = {_toml_list(t['include'])}",
                f"exclude = {_toml_list(t['exclude'])}",
                'read_from = "end"',
                "ignore_older_secs = 86400",
                "glob_minimum_cooldown_ms = 10000",
                # 优化（yxl-0.020-ha-rc.1）：放宽单行读取上限至 256KB/512KB，避免长 JSON 报文与堆栈被静默丢弃
                "max_line_bytes = 262144",
                "max_read_bytes = 524288",
                # v0.4.6.5: 改用 checksum + 3 行内容指纹，避免 nohup > app.log 或 copytruncate 原地截断
                # 导致 Inode 不变、Vector 卡死旧偏移量长期漏采；同时避免 Vector 0.43 默认 lines=1 在多份
                # Spring Boot 日志均以首行空行(\n)开头时产生指纹碰撞、相互抢占采集句柄
                'fingerprint.strategy = "checksum"',
                "fingerprint.lines = 3",
                'data_dir = "/data/software/yxl/vector-data"',
                f"multiline.start_pattern = '{ml_pat}'",
                'multiline.mode = "halt_before"',
                f"multiline.condition_pattern = '{ml_pat}'",
                "multiline.timeout_ms = 1000",
                "",
                f"[transforms.{prep_id}]",
                'type = "remap"',
                f'inputs = ["{src_id}"]',
                "source = '''",
                'msg_in = to_string(.message) ?? ""',
                'if msg_in == "" || strip_whitespace(msg_in) == "" { abort }',
                'src = string!(.file)',
                'parts = split(src, "/")',
                svc_assign_line,
                'body_msg = msg_in',
                'if starts_with(src, "/var/log/pods/") {',
                "  pod_m, _ = parse_regex(src, r'^/var/log/pods/(?P<ns>[^_]+)_(?P<pod>.+)-[a-z0-9]{5,}-[a-z0-9]{5,}_[a-f0-9-]+/(?P<cname>[^/]+)/')",
                '  if exists(pod_m.cname) { svc = string!(pod_m.cname) }',
                "  cri_m, _ = parse_regex(msg_in, r'(?s)^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})\\s+(?:stdout|stderr)\\s+[FP]\\s+(?P<body>.*)$')",
                '  if exists(cri_m.body) {',
                '    body_msg = replace(string!(cri_m.body), r\'\\n\\d{4}-\\d{2}-\\d{2}T[^\\n]+?\\s+(?:stdout|stderr)\\s+[FP]\\s+\', "\\n")',
                '    if strip_whitespace(body_msg) == "" { abort }',
                '  }',
                '}',
                'if match(truncate(body_msg, 64), r\'^\\x1b\\[\') { body_msg = strip_ansi_escape_codes(body_msg) }',
                'raw = truncate(body_msg, 48000)',
                *_vrl_level_lines("raw"),
                *_vrl_timestamp_lines("body_msg"),
                *_vrl_trace_lines("body_msg"),
                '. = {',
                '  "message": raw,',
                '  "ts": ts_val,',
                '  "level": lvl,',
                '  "trace_id": trace_val,',
                '  "fields": {',
                f'    "env": {_toml_str(onb_env)},',
                '    "service": svc,',
                '    "service_name": svc,',
                f'    "host": {_toml_str(host)},',
                f'    "server_name": {_toml_str(host)},',
                '    "source_type": "file",',
                '    "source_path": src',
                '  }',
                '}',
                "'''",
                "",
            ])
            sink_inputs.append(prep_id)

        if t["source_kind"] in ("docker", "both") and t["containers"]:
            src_id = f"task_{tid}_docker"
            merge_id = f"merge_{tid}_docker"
            prep_id = f"prep_{tid}_docker"
            lines.extend([
                f"# 任务 #{tid}: {t['name']}（Docker 容器采集 -> store_id={sid} {t['store_name']}）",
                f"[sources.{src_id}]",
                'type = "docker_logs"',
                f"include_containers = {_toml_list(t['containers'])}",
                "",
                f"[transforms.{merge_id}]",
                'type = "reduce"',
                f'inputs = ["{src_id}"]',
                'group_by = ["container_name", "stream"]',
                "expire_after_ms = 1000",
                "max_events = 256",
                'merge_strategies.message = "concat_newline"',
                'starts_when.type = "vrl"',
                f"starts_when.source = '''match(to_string(.message) ?? \"\", r'{head_pat}')'''",
                "",
                f"[transforms.{prep_id}]",
                'type = "remap"',
                f'inputs = ["{merge_id}"]',
                "source = '''",
                'msg_in = to_string(.message) ?? ""',
                'if msg_in == "" || strip_whitespace(msg_in) == "" { abort }',
                'cname = to_string(.container_name) ?? "docker-app"',
                'if match(truncate(msg_in, 64), r\'^\\x1b\\[\') { msg_in = strip_ansi_escape_codes(msg_in) }',
                'raw = truncate(msg_in, 48000)',
                *_vrl_level_lines("raw"),
                *_vrl_timestamp_lines("raw"),
                *_vrl_trace_lines("raw"),
                '. = {',
                '  "message": raw,',
                '  "ts": ts_val,',
                '  "level": lvl,',
                '  "trace_id": trace_val,',
                '  "fields": {',
                f'    "env": {_toml_str(node_env)},',
                '    "service": cname,',
                '    "service_name": cname,',
                f'    "host": {_toml_str(host)},',
                f'    "server_name": {_toml_str(host)},',
                '    "source_type": "docker",',
                '    "container_name": cname,',
                '    "stream": to_string(.stream) ?? "stdout"',
                '  }',
                '}',
                "'''",
                "",
            ])
            sink_inputs.append(prep_id)

    for sid, inputs in sorted(sink_inputs_by_store.items()):
        if not inputs:
            continue
        raw_key = keys.get(sid, "")
        shown_key = "••••••••" if mask_secrets else (raw_key or "MISSING_STORE_KEY")
        lines.extend([
            f"[sinks.yxl_store_{sid}]",
            'type = "http"',
            f"inputs = {_toml_list(inputs)}",
            f"uri = {_toml_str(uri)}",
            'method = "post"',
            'encoding.codec = "json"',
            'compression = "gzip"',
            f'request.headers.X-YXL-Store-Id = "{sid}"',
            f'request.headers.X-YXL-Key = {_toml_str(shown_key)}',
            "request.timeout_secs = 30",
            "batch.max_events = 500",
            "batch.max_bytes = 2097152",
            "batch.timeout_secs = 3",
            'buffer.type = "disk"',
            "buffer.max_size = 536870912",
            'buffer.when_full = "block"',
            "",
        ])

    toml_text = "\n".join(lines)
    # 仅当存在已启用采集任务时生成正整数 revision；无任务时返回 0 避免覆盖节点现有默认配置
    rev = int(hashlib.sha256(toml_text.encode("utf-8")).hexdigest()[:8], 16) if tasks else 0
    return {"host": host, "revision": rev, "task_count": len(tasks), "toml": toml_text}


# ---------------------------------------------------------------------------
# Categraf 指标采集可视化配置 CRUD 与 TOML 配置包渲染器
# ---------------------------------------------------------------------------
def save_categraf_config(db, actor, body):
    logdata.require_admin(actor)
    cfg_id = body.get("id")
    name = logdata.text_field(body.get("name"), "配置名称", 96).strip()
    host = _clean_host(body.get("host"), allow_wildcard=True)
    plugins = _clean_str_list(body.get("plugins"), "指标插件")
    if not plugins:
        logdata.fail("至少选择一个 Categraf 指标插件")
    invalid = [p for p in plugins if p not in CATEGRAF_PLUGINS]
    if invalid:
        logdata.fail("不支持的 Categraf 插件：" + ", ".join(invalid))
    interval = logdata.integer(body.get("interval_sec", 15), "采集间隔（秒）", 5, 3600)
    rw_url = str(body.get("remote_write_url") or os.environ.get("YXL_VM_WRITE_URL", "http://victoriametrics:8428/api/v1/write")).strip()[:512]
    extra_toml = str(body.get("extra_toml") or "")[:8192]
    enabled = 1 if body.get("enabled", True) else 0
    now_ts = _now()

    if cfg_id not in (None, ""):
        cid = logdata.integer(cfg_id, "配置编号", 1)
        prev = db.execute("SELECT revision FROM collector_categraf_configs WHERE id=?", (cid,)).fetchone()
        if not prev:
            logdata.fail("Categraf 配置不存在", 404)
        rev = int(prev[0]) + 1
        db.execute(
            """UPDATE collector_categraf_configs
               SET name=?, host=?, plugins_json=?, interval_sec=?, remote_write_url=?,
                   extra_toml=?, enabled=?, revision=?, updated_at=?
               WHERE id=?""",
            (name, host, json.dumps(plugins), interval, rw_url, extra_toml, enabled, rev, now_ts, cid),
        )
        return {"id": cid, "name": name, "revision": rev}

    cur = db.execute(
        """INSERT INTO collector_categraf_configs(
            name, host, plugins_json, interval_sec, remote_write_url, extra_toml, enabled, revision, updated_at
        ) VALUES(?,?,?,?,?,?,?,1,?)""",
        (name, host, json.dumps(plugins), interval, rw_url, extra_toml, enabled, now_ts),
    )
    return {"id": cur.lastrowid, "name": name, "revision": 1}


def delete_categraf_config(db, actor, cfg_id):
    logdata.require_admin(actor)
    cid = logdata.integer(cfg_id, "配置编号", 1)
    db.execute("DELETE FROM collector_categraf_configs WHERE id=?", (cid,))
    return {"deleted": cid}


def list_categraf_configs(db):
    out = []
    for r in db.execute("SELECT * FROM collector_categraf_configs ORDER BY id"):
        item = dict(r)
        item["plugins"] = json.loads(item.pop("plugins_json") or "[]")
        item["enabled"] = bool(item["enabled"])
        out.append(item)
    return out


def _clean_http_targets(val):
    items = _clean_str_list(val, "拨测目标 URL", max_items=128)
    if not items:
        logdata.fail("至少填写一个 http:// 或 https:// 拨测目标 URL")
    bad = [u for u in items if not HTTP_URL_RE.fullmatch(u)]
    if bad:
        logdata.fail("URL 格式无效（须以 http:// 或 https:// 开头）：" + ", ".join(bad[:3]))
    return items


def _clean_kv_map(val, label, sep=":", key_re=None, max_items=32):
    if val is None or val == "":
        return {}
    out = {}
    if isinstance(val, dict):
        pairs = list(val.items())
    elif isinstance(val, str):
        pairs = []
        for raw in val.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if sep not in line:
                logdata.fail(f"{label} 格式错误，每行须为 Key{sep}Value：{line}")
            k, v = line.split(sep, 1)
            pairs.append((k, v))
    else:
        logdata.fail(f"{label} 须为对象或每行 Key{sep}Value 文本")
    if len(pairs) > max_items:
        logdata.fail(f"{label} 最多支持 {max_items} 项")
    for k, v in pairs:
        ks = str(k).strip()
        vs = str(v).strip()
        if not ks:
            continue
        if key_re and not key_re.fullmatch(ks):
            logdata.fail(f"{label} 键名无效（仅允许字母、数字、下划线且不能数字开头）：{ks}")
        if "\n" in ks or "\r" in ks or "\n" in vs or "\r" in vs:
            logdata.fail(f"{label} 不可包含换行符")
        out[ks[:64]] = vs[:512]
    return out


# ---------------------------------------------------------------------------
# Categraf HTTP / CDN / ESA 站点延迟拨测配置 CRUD
# ---------------------------------------------------------------------------
def save_http_probe(db, actor, body):
    logdata.require_admin(actor)
    probe_id = body.get("id")
    name = logdata.text_field(body.get("name"), "拨测任务名称", 96).strip()
    host = _clean_host(body.get("host"), allow_wildcard=True)
    category = str(body.get("category") or "cdn").strip().lower()
    if category not in PROBE_CATEGORIES:
        logdata.fail("不支持的拨测分类：" + category)
    targets = _clean_http_targets(body.get("targets"))
    method = str(body.get("method") or "GET").strip().upper()
    if method not in HTTP_METHODS:
        logdata.fail("不支持的请求方法：" + method)
    interval = logdata.integer(body.get("interval_sec", 30), "探测间隔（秒）", 5, 3600)
    timeout = logdata.integer(body.get("timeout_sec", 5), "超时时间（秒）", 1, 120)
    expect_code = logdata.integer(body.get("expect_code", 200), "期望状态码", 0, 599)
    follow_redirects = 1 if body.get("follow_redirects", True) else 0
    insecure_skip_verify = 1 if body.get("insecure_skip_verify", False) else 0
    headers = _clean_kv_map(body.get("headers"), "自定义请求头", sep=":")
    labels = _clean_kv_map(body.get("labels"), "自定义标签", sep="=", key_re=LABEL_KEY_RE)
    enabled = 1 if body.get("enabled", True) else 0
    now_ts = _now()

    if probe_id not in (None, ""):
        pid = logdata.integer(probe_id, "拨测编号", 1)
        prev = db.execute("SELECT revision FROM collector_http_probes WHERE id=?", (pid,)).fetchone()
        if not prev:
            logdata.fail("站点拨测任务不存在", 404)
        rev = int(prev[0]) + 1
        db.execute(
            """UPDATE collector_http_probes
               SET name=?, host=?, category=?, targets_json=?, method=?, interval_sec=?,
                   timeout_sec=?, expect_code=?, follow_redirects=?, insecure_skip_verify=?,
                   headers_json=?, labels_json=?, enabled=?, revision=?, updated_at=?
               WHERE id=?""",
            (
                name, host, category, json.dumps(targets), method, interval,
                timeout, expect_code, follow_redirects, insecure_skip_verify,
                json.dumps(headers), json.dumps(labels), enabled, rev, now_ts, pid,
            ),
        )
        try:
            import cockpit_bff
            cockpit_bff.clear_probe_deleted(host, targets)
        except Exception:
            pass
        return {"id": pid, "name": name, "revision": rev}

    cur = db.execute(
        """INSERT INTO collector_http_probes(
            name, host, category, targets_json, method, interval_sec,
            timeout_sec, expect_code, follow_redirects, insecure_skip_verify,
            headers_json, labels_json, enabled, revision, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)""",
        (
            name, host, category, json.dumps(targets), method, interval,
            timeout, expect_code, follow_redirects, insecure_skip_verify,
            json.dumps(headers), json.dumps(labels), enabled, now_ts,
        ),
    )
    try:
        import cockpit_bff
        cockpit_bff.clear_probe_deleted(host, targets)
    except Exception:
        pass
    return {"id": cur.lastrowid, "name": name, "revision": 1}


def delete_http_probe(db, actor, probe_id):
    logdata.require_admin(actor)
    pid = logdata.integer(probe_id, "拨测编号", 1)
    row = db.execute("SELECT host, targets_json FROM collector_http_probes WHERE id=?", (pid,)).fetchone()
    db.execute("DELETE FROM collector_http_probes WHERE id=?", (pid,))
    if row:
        try:
            import cockpit_bff
            targets = json.loads(row["targets_json"] or "[]")
            cockpit_bff.mark_probe_deleted(row["host"], targets)
        except Exception:
            pass
    return {"deleted": pid}


def list_http_probes(db):
    out = []
    for r in db.execute("SELECT * FROM collector_http_probes ORDER BY id"):
        item = dict(r)
        item["targets"] = json.loads(item.pop("targets_json") or "[]")
        item["headers"] = json.loads(item.pop("headers_json") or "{}")
        item["labels"] = json.loads(item.pop("labels_json") or "{}")
        item["follow_redirects"] = bool(item["follow_redirects"])
        item["insecure_skip_verify"] = bool(item["insecure_skip_verify"])
        item["enabled"] = bool(item["enabled"])
        out.append(item)
    return out


def _render_http_response_toml(host, probes):
    """渲染 Categraf 标准 input.http_response/http_response.toml 配置。"""
    base_interval = min(int(p["interval_sec"]) for p in probes)
    lines = [
        f"# 由 ObsHub 可视化采集中心自动生成 — host={host} plugin=http_response",
        "# 适用于阿里云 CDN / ESA / 业务前端访问延迟与可用性拨测",
        f"interval = {base_interval}",
        "",
    ]
    for p in probes:
        lines.append(f"# 任务：{p['name']}（分类：{p['category']}，节点：{p['host']}）")
        lines.append("[[instances]]")
        lines.append(f"targets = {_toml_list(p['targets'])}")
        if int(p["interval_sec"]) != base_interval:
            lines.append(f"interval_times = {max(1, round(int(p['interval_sec']) / base_interval))}")
        lines.append(f"method = {_toml_str(p['method'])}")
        lines.append(f'response_timeout = "{int(p["timeout_sec"])}s"')
        lines.append(f"follow_redirects = {'true' if p['follow_redirects'] else 'false'}")
        lines.append(f"insecure_skip_verify = {'true' if p['insecure_skip_verify'] else 'false'}")
        lines.append("trace = true")
        expect_code = int(p["expect_code"])
        if expect_code == 200:
            lines.append('expect_response_status_codes = "200|301|302"')
        elif expect_code > 0:
            lines.append(f"expect_response_status_code = {expect_code}")
        headers = p.get("headers") or {}
        if headers:
            flat_headers = []
            for k, v in headers.items():
                flat_headers.extend([k, v])
            lines.append(f"headers = {_toml_list(flat_headers)}")
        user_labels = dict(p.get("labels") or {})
        merged_labels = {
            "probe_name": p["name"],
            "probe": user_labels.get("probe") or p["name"],
            "compare_group": user_labels.get("compare_group") or p["name"],
            "category": p["category"],
        }
        for k, v in user_labels.items():
            merged_labels[k] = v
        lines.append("[instances.labels]")
        for k, v in merged_labels.items():
            lines.append(f"{k} = {_toml_str(v)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_categraf_bundle(db, host):
    """为指定主机渲染 Categraf 指标插件配置包（主机专属配置优先覆盖 * 全局配置，自动合并 http_response 拨测）。"""
    host = _clean_host(host, allow_wildcard=False)
    all_cfgs = [c for c in list_categraf_configs(db) if c["enabled"]]
    matched = [c for c in all_cfgs if c["host"] == host] or [c for c in all_cfgs if c["host"] == "*"]
    matched_probes = [
        p for p in list_http_probes(db)
        if p["enabled"] and p["host"] in ("*", host)
    ]
    if not matched and not matched_probes:
        return {"host": host, "revision": 0, "plugins": [], "interval_sec": 15, "remote_write_url": "", "files": {}}

    cfg = matched[-1] if matched else None
    interval = cfg["interval_sec"] if cfg else min(int(p["interval_sec"]) for p in matched_probes)
    rw_url = (
        cfg["remote_write_url"]
        if cfg
        else os.environ.get("YXL_VM_WRITE_URL", "http://victoriametrics:8428/api/v1/write")
    )
    plugins = list(cfg["plugins"]) if cfg else []
    files = {}
    for plugin in plugins:
        plugin_interval = max(int(interval), 30) if plugin == "docker" else interval
        body = [
            f"# 由 YXL 可视化采集中心自动生成 — host={host} plugin={plugin}",
            f"interval = {plugin_interval}",
        ]
        if plugin == "cpu":
            body.append("collect_per_cpu = false")
        elif plugin == "disk":
            body.append('ignore_fs = ["tmpfs", "devtmpfs", "devfs", "iso9660", "overlay", "aufs", "squashfs"]')
        elif plugin == "net":
            # v0.3.12: 仅采集物理/业务网卡，避免容器启停产生大量 veth*/br-* 导致 VictoriaMetrics 时序基数爆炸
            body.append("[[instances]]")
            body.append('interfaces = ["eth*", "ens*", "enp*", "eno*", "em*", "bond*"]')
        elif plugin == "docker":
            # 低基数低开销模板：关闭 container_id 碎片标签与镜像 LABEL 透传，剔除 blkio/net 冗余序列，降低 dockerd 与 VM 开销
            body.extend([
                "[[instances]]",
                'endpoint = "unix:///var/run/docker.sock"',
                "gather_services = false",
                "gather_extend_memstats = false",
                "container_id_label_enable = false",
                "container_id_label_short_style = false",
                "container_name_include = []",
                'container_name_exclude = ["runner-*"]',
                'timeout = "5s"',
                "perdevice_include = []",
                'total_include = ["cpu"]',
                "docker_label_include = []",
                'docker_label_exclude = ["*"]',
            ])
        elif plugin == "processes":
            body.append("force_refresh_interval = 60")
        files[f"input.{plugin}/{plugin}.toml"] = "\n".join(body) + "\n"

    if matched_probes:
        files["input.http_response/http_response.toml"] = _render_http_response_toml(host, matched_probes)
        if "http_response" not in plugins:
            plugins.append("http_response")
    else:
        try:
            import cockpit_bff
            if cockpit_bff.is_host_probe_tombstoned(host):
                files["input.http_response/http_response.toml"] = "# 由 ObsHub 自动清理：当前主机已无启用的 HTTP 拨测任务\n"
        except Exception:
            pass

    if cfg and cfg.get("extra_toml", "").strip():
        files["yxl_custom.toml"] = cfg["extra_toml"].strip() + "\n"

    payload_sig = json.dumps({"interval": interval, "rw_url": rw_url, "files": files}, sort_keys=True)
    rev = int(hashlib.sha256(payload_sig.encode("utf-8")).hexdigest()[:8], 16)
    return {
        "host": host,
        "revision": rev,
        "plugins": plugins,
        "interval_sec": interval,
        "remote_write_url": rw_url,
        "files": files,
    }


# ---------------------------------------------------------------------------
# v0.4.6.6: 采集健康巡检（只读）：检测重复采集、冗余轮转匹配、指纹碰撞、悬空句柄与超大单文件
# ---------------------------------------------------------------------------
def _container_excluded_in_files(container_name, excludes):
    """粗略判断某个容器名是否已在文件 exclude 规则中被排除（用于识别 Docker+File 双重采集）。"""
    token = re.sub(r"[-_](?:1|2|3|iam-1|api-1|backend)$", "", str(container_name or "").strip().lower())
    if not token or len(token) < 4:
        return False
    norm_token = token.replace("_", "-")
    for pat in (excludes or []):
        p = str(pat or "").lower().replace("_", "-")
        if norm_token in p:
            return True
    return False


def audit_collector_health(db):
    """只读巡检所有采集节点与 Vector 任务配置，输出分级风险与零中断优化建议。"""
    nodes = list_nodes(db)
    tasks = list_vector_tasks(db)
    findings = []

    def _add(severity, host, category, title, detail, suggestion):
        findings.append({
            "severity": severity,  # error | warn | info
            "host": host,
            "category": category,
            "title": title,
            "detail": detail,
            "suggestion": suggestion,
        })

    # 1. 节点在线态、校验报错与同步器上报的轻量只读健康指标
    for n in nodes:
        host = n["host"]
        if not n["online"]:
            _add(
                "error", host, "node_offline", "采集节点心跳超时离线",
                f"最后心跳时间：{n.get('last_seen') or 0}，当前 Vector 状态={n.get('vector_status')}",
                "登录节点检查 obshub-probe-sync 服务与网络连通性。",
            )
        if n.get("vector_error"):
            _add(
                "error", host, "vector_error", "Vector 配置同步/校验失败",
                str(n["vector_error"])[:240],
                "检查该节点关联的 Vector 采集任务配置并点击「预览 Vector 配置」排查语法。",
            )
        vh = (n.get("meta") or {}).get("vector_health")
        if isinstance(vh, dict):
            collisions = int(vh.get("fingerprint_collisions") or 0)
            if collisions > 0:
                _add(
                    "error", host, "fingerprint_collision",
                    f"Vector 出现 {collisions} 次文件指纹碰撞",
                    "多份日志文件前几行内容一致导致 Vector 相互抢占采集句柄、引发漏采。",
                    "确认节点已热同步最新的 fingerprint.strategy=checksum 且 fingerprint.lines>=3。",
                )
            deleted_fds = vh.get("deleted_open_logs") or []
            if deleted_fds:
                sample = "; ".join(
                    f"PID {x.get('pid')}({x.get('size_mb', 0)}MB)->{x.get('path', '')}"
                    for x in deleted_fds[:3]
                )
                _add(
                    "warn", host, "deleted_open_fd",
                    f"检测到 {len(deleted_fds)} 个已删除但仍被业务占用的日志句柄",
                    sample,
                    "严禁同时配置 -Dlogging.file.name=X 与 > X 2>&1；随下次正常发版修正启动脚本释放句柄。",
                )
            oversized = vh.get("oversized_logs") or []
            if oversized:
                sample = "; ".join(
                    f"{x.get('path', '')}({x.get('size_mb', 0)}MB)"
                    for x in oversized[:3]
                )
                _add(
                    "warn", host, "oversized_log",
                    f"存在 {len(oversized)} 个超大单文件日志（>200MB）",
                    sample,
                    "建议为业务启用 Logback 按天/按大小滚动切割，避免磁盘膨胀与截断断采风险。",
                )

    # 2. Vector 采集任务静态配置防呆（无业务中断，可在线热改）
    for t in tasks:
        if not t.get("enabled"):
            continue
        host = t["host"]
        name = t["name"]
        inc = t.get("include") or []
        exc = t.get("exclude") or []
        ctrs = t.get("containers") or []
        kind = t.get("source_kind") or "file"

        if not t.get("key_bound"):
            _add(
                "error", host, "missing_store_key",
                f"任务「{name}」未绑定日志库写入密钥",
                f"目标日志库 #{t.get('store_id')} ({t.get('store_name')}) 尚未绑定 API Key，节点无法下发 sink。",
                "在「Vector 日志采集」中编辑该任务并填写日志库 API Key。",
            )

        bad_inc = [p for p in inc if p.endswith(".log.last") or p.endswith(".bak")]
        if bad_inc:
            _add(
                "warn", host, "redundant_include",
                f"任务「{name}」包含冗余轮转备份路径",
                "include 中包含：" + ", ".join(bad_inc),
                "移除 *.log.last / *.bak，避免 mv 轮转后的历史备份文件被重复监听。",
            )

        # 检测 both 模式下容器挂载日志到 /data/application 且未被 exclude 的典型重复采集风险
        has_app_glob = any("/data/application" in str(p) for p in inc)
        if kind == "both" and has_app_glob and ctrs:
            # 重点检查常见的挂载落盘型容器名（如 iam、ten-agent 等），避免无意义误报
            suspect = [
                c for c in ctrs
                if any(k in c.lower() for k in ("iam", "ten-agent", "ten_agent"))
                and not _container_excluded_in_files(c, exc)
            ]
            if suspect:
                _add(
                    "warn", host, "duplicate_collection",
                    f"任务「{name}」疑似存在容器与宿主机文件双重重复采集",
                    f"容器 {', '.join(suspect)} 同时走 docker_logs 与 /data/application 文件采集且未在 exclude 中排除。",
                    "在任务 exclude 中排除对应挂载日志文件（如 **/enterprise-iam-*/logs/enterprise-iam.log），可立刻消除双倍入库。",
                )

    err_cnt = sum(1 for f in findings if f["severity"] == "error")
    warn_cnt = sum(1 for f in findings if f["severity"] == "warn")
    status = "error" if err_cnt else ("warn" if warn_cnt else "ok")
    return {
        "status": status,
        "checked_at": _now(),
        "summary": {
            "nodes_total": len(nodes),
            "nodes_online": sum(1 for n in nodes if n["online"]),
            "tasks_enabled": sum(1 for t in tasks if t.get("enabled")),
            "error_count": err_cnt,
            "warn_count": warn_cnt,
        },
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# 统一总览与 HTTP 路由分发
# ---------------------------------------------------------------------------
_HOST_TEST_RE = re.compile(r"(?:^|[-_])(test|dev\d*|dev|uat|staging|qa)(?:$|[-_])", re.I)
_HOST_PROD_RE = re.compile(r"(?:^|[-_])(prod|prd|erp\d*|lms\d*)(?:$|[-_])", re.I)


def _infer_node_env(host: str, host_group: str = "") -> str:
    hg = (host_group or "").strip().lower()
    if hg and hg not in ("default", "all", "*"):
        return hg
    h = (host or "").strip().lower()
    if h == "*":
        return "all"
    if _HOST_TEST_RE.search(h):
        return "test"
    if _HOST_PROD_RE.search(h):
        return "prod"
    return "default"


def _infer_name_env(name: str) -> str:
    s = (name or "").strip().lower()
    if not s:
        return ""
    if s.startswith("test-") or s.endswith("-test") or "-test-" in s:
        return "test"
    if s.startswith("prod-") or s.endswith("-prod") or "-prod-" in s:
        return "prod"
    return ""


def _fetch_external_vm_probes(http_probes: list[dict]) -> list[dict]:
    """Query VictoriaMetrics (2s budget, non-blocking fallback) for unmanaged static probes."""
    managed_targets = {
        str(t).strip().rstrip("/").lower()
        for p in (http_probes or [])
        for t in (p.get("targets") or [])
        if str(t).strip()
    }
    try:
        import urllib.parse
        import cockpit_bff

        qs = urllib.parse.urlencode({"query": "http_response_response_time"})
        data = cockpit_bff._http_get_json(
            f"{cockpit_bff._vm_base_url()}/api/v1/query?{qs}",
            headers=cockpit_bff._vm_auth_headers(),
            timeout=2.0,
        )
        raw = (data or {}).get("data", {}).get("result") or [] if (data or {}).get("status") == "success" else []
    except Exception:
        return []

    out = []
    seen = set()
    for item in raw:
        m = item.get("metric") or {}
        target = (m.get("target") or m.get("server") or "").strip()
        if not target:
            continue
        norm_target = target.rstrip("/").lower()
        if norm_target in managed_targets:
            continue
        host = (m.get("agent_hostname") or m.get("ident") or m.get("host") or "").strip()
        env_val = (m.get("env") or _infer_node_env(host)).strip().lower() or "default"
        probe_name = (m.get("probe") or m.get("probe_name") or m.get("compare_group") or target).strip()
        key = (env_val, host, norm_target)
        if key in seen:
            continue
        seen.add(key)
        try:
            rt_ms = round(float((item.get("value") or [0, 0])[1]) * 1000, 1)
        except Exception:
            rt_ms = None
        out.append({
            "env": env_val,
            "host": host,
            "probe_name": probe_name,
            "target": target,
            "latency_ms": rt_ms,
        })
    out.sort(key=lambda x: (x["env"], x["host"], x["probe_name"]))
    return out


def overview(db, actor):
    logdata.require_admin(actor)
    stores = [dict(r) for r in db.execute("SELECT id, name FROM rdlog_stores ORDER BY id")]
    store_map = {s["id"]: s["name"] for s in stores}
    tokens = [dict(r) for r in db.execute(
        "SELECT id, name, token_prefix, enabled, created_at FROM collector_tokens ORDER BY id DESC"
    )]
    nodes = list_nodes(db)
    node_env_map = {}
    for n in nodes:
        inferred = _infer_node_env(n.get("host", ""), n.get("host_group", ""))
        n["env"] = inferred
        if n.get("host"):
            node_env_map[n["host"]] = inferred

    vector_tasks = list_vector_tasks(db)
    for vt in vector_tasks:
        sname = store_map.get(vt.get("store_id"), "")
        vt["env"] = _infer_name_env(sname) or _infer_name_env(vt.get("name", "")) or node_env_map.get(vt.get("host", ""), "all" if vt.get("host") == "*" else "default")

    categraf_configs = list_categraf_configs(db)
    for cc in categraf_configs:
        cc["env"] = _infer_name_env(cc.get("name", "")) or node_env_map.get(cc.get("host", ""), "all" if cc.get("host") == "*" else "default")

    http_probes = list_http_probes(db)
    for hp in http_probes:
        lbl_env = str((hp.get("labels") or {}).get("env") or "").strip().lower()
        hp["env"] = lbl_env or _infer_name_env(hp.get("name", "")) or node_env_map.get(hp.get("host", ""), "all" if hp.get("host") == "*" else "default")

    try:
        env_resp = logdata.list_envs(db, actor, include_discovered=False) or {}
        envs = env_resp.get("items") or []
        default_env = str(env_resp.get("default_env") or "test").strip().lower() or "test"
    except Exception:
        envs = [
            {"code": "test", "name": "测试环境", "color": "blue", "sort_order": 1},
            {"code": "prod", "name": "生产环境", "color": "red", "sort_order": 2},
        ]
        default_env = "test"

    return {
        "nodes": nodes,
        "vector_tasks": vector_tasks,
        "categraf_configs": categraf_configs,
        "http_probes": http_probes,
        "external_probes": _fetch_external_vm_probes(http_probes),
        "envs": envs,
        "default_env": default_env,
        "tokens": tokens,
        "stores": stores,
        "health_audit": audit_collector_health(db),
        "available_plugins": list(CATEGRAF_PLUGINS),
        "default_excludes": list(DEFAULT_VECTOR_EXCLUDES),
        "default_ingest_uri": os.environ.get("YXL_COLLECTOR_INGEST_URI", "http://127.0.0.1:19881/rd/ingest"),
        "default_vm_url": os.environ.get("YXL_VM_WRITE_URL", "http://victoriametrics:8428/api/v1/write"),
    }


def sync_script_source():
    script_path = Path(__file__).resolve().parent / "tools" / "yxl_collector_sync.py"
    if not script_path.exists():
        logdata.fail("节点同步脚本缺失", 404)
    return script_path.read_text(encoding="utf-8")


def dispatch_node(db, method, path, query, body, headers):
    """处理免登录但需节点 Token 鉴权的同步与心跳接口。"""
    if path == "/rd/collectors/agent-sync.py" and method == "GET":
        return 200, {"script": sync_script_source()}
    token = authenticate_node_token(db, headers)
    if token is None:
        return 401, {"error": "无效的节点接入 Token"}
    if path == "/rd/collectors/heartbeat" and method == "POST":
        return 200, record_heartbeat(db, body if isinstance(body, dict) else {})
    if path == "/rd/collectors/sync" and method == "GET":
        host = _clean_host(query.get("host"), allow_wildcard=False)
        return 200, {
            "host": host,
            "vector": render_vector_toml(
                db, host,
                ingest_uri=query.get("ingest_uri") or None,
                api_addr=query.get("api_addr") or None,
                prom_addr=query.get("prom_addr") or None,
                mask_secrets=False,
            ),
            "categraf": render_categraf_bundle(db, host),
        }
    return None


def dispatch(db, method, path, query, body, actor):
    """处理管理端可视化配置接口（需管理员登录会话）。"""
    if not path.startswith("/rd/collectors"):
        return None
    tail = [p for p in path[len("/rd/collectors"):].split("/") if p]
    if tail == ["overview"] and method == "GET":
        return 200, overview(db, actor)
    if tail == ["health-audit"] and method == "GET":
        logdata.require_admin(actor)
        return 200, audit_collector_health(db)
    if tail == ["tokens"] and method == "POST":
        return 201, create_token(db, actor, body)
    if len(tail) == 2 and tail[0] == "tokens" and method == "DELETE":
        return 200, delete_token(db, actor, tail[1])
    if tail == ["store-keys"] and method == "POST":
        return 200, bind_store_key(db, actor, body.get("store_id"), body.get("api_key"))
    if tail == ["vector-tasks"] and method == "POST":
        return 200, save_vector_task(db, actor, body)
    if len(tail) == 2 and tail[0] == "vector-tasks" and method == "DELETE":
        return 200, delete_vector_task(db, actor, tail[1])
    if tail == ["vector-preview"] and method == "GET":
        logdata.require_admin(actor)
        host = _clean_host(query.get("host"), allow_wildcard=False)
        return 200, render_vector_toml(db, host, mask_secrets=True)
    if tail == ["categraf-configs"] and method == "POST":
        return 200, save_categraf_config(db, actor, body)
    if len(tail) == 2 and tail[0] == "categraf-configs" and method == "DELETE":
        return 200, delete_categraf_config(db, actor, tail[1])
    if tail == ["http-probes"] and method == "POST":
        return 200, save_http_probe(db, actor, body)
    if len(tail) == 2 and tail[0] == "http-probes" and method == "DELETE":
        return 200, delete_http_probe(db, actor, tail[1])
    if tail == ["categraf-preview"] and method == "GET":
        logdata.require_admin(actor)
        host = _clean_host(query.get("host"), allow_wildcard=False)
        return 200, render_categraf_bundle(db, host)
    return 404, {"error": "未找到对应的采集管理接口"}
