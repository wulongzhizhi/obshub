"""LCA-compatible MySQL platform internal log tables (login, audit, agent ops, alerts, AI)."""
import contextlib
import datetime
import json
import os
import re
import threading

CLOCK = datetime.timezone.utc
_REQ_LOCAL = threading.local()


@contextlib.contextmanager
def request_scope():
    prev = getattr(_REQ_LOCAL, "deferred", None)
    _REQ_LOCAL.deferred = []
    try:
        yield
    finally:
        _REQ_LOCAL.deferred = prev


def in_request_scope():
    return getattr(_REQ_LOCAL, "deferred", None) is not None


def defer_after_rollback(callback):
    queue = getattr(_REQ_LOCAL, "deferred", None)
    if queue is not None:
        queue.append(callback)


def flush_after_rollback(db):
    queue = getattr(_REQ_LOCAL, "deferred", None)
    if not queue:
        return
    pending = list(queue)
    queue.clear()
    for callback in pending:
        with contextlib.suppress(Exception):
            callback(db)

MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS `login_logs` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `user_id` bigint unsigned DEFAULT NULL,
      `username` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `ip` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `location` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `browser` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `os` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `status` tinyint DEFAULT '1' COMMENT '1-成功 0-失败',
      `msg` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `module` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT '后台',
      `created_at` datetime(3) DEFAULT NULL,
      PRIMARY KEY (`id`),
      KEY `idx_login_logs_user_id` (`user_id`),
      KEY `idx_login_logs_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `audit_logs` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `created_at` datetime(3) DEFAULT NULL,
      `updated_at` datetime(3) DEFAULT NULL,
      `deleted_at` datetime(3) DEFAULT NULL,
      `user_id` bigint unsigned NOT NULL,
      `username` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `action` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL,
      `resource` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `detail` text COLLATE utf8mb4_unicode_ci,
      `ip` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `user_agent` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `module` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      PRIMARY KEY (`id`),
      KEY `idx_audit_logs_deleted_at` (`deleted_at`),
      KEY `idx_audit_logs_user_id` (`user_id`),
      KEY `idx_audit_logs_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `agent_operation_logs` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `created_at` datetime(3) DEFAULT NULL,
      `agent_id` bigint unsigned NOT NULL DEFAULT '0',
      `skill_id` bigint unsigned DEFAULT NULL,
      `skill_name` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `risk_level` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `operator_id` bigint unsigned NOT NULL,
      `operator_name` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `command` text COLLATE utf8mb4_unicode_ci NOT NULL,
      `params` text COLLATE utf8mb4_unicode_ci COMMENT '执行参数JSON',
      `result` text COLLATE utf8mb4_unicode_ci COMMENT '执行结果JSON{stdout,stderr,exit_code}',
      `status` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT 'pending' COMMENT 'pending/running/success/failed/timeout',
      `reason` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '操作理由(dangerous级别必填)',
      `started_at` datetime(3) DEFAULT NULL,
      `finished_at` datetime(3) DEFAULT NULL,
      `duration_ms` bigint DEFAULT '0',
      PRIMARY KEY (`id`),
      KEY `idx_agent_operation_logs_agent_id` (`agent_id`),
      KEY `idx_agent_operation_logs_skill_id` (`skill_id`),
      KEY `idx_agent_operation_logs_operator_id` (`operator_id`),
      KEY `idx_agent_operation_logs_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `alert_histories` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `created_at` datetime(3) DEFAULT NULL,
      `updated_at` datetime(3) DEFAULT NULL,
      `deleted_at` datetime(3) DEFAULT NULL,
      `rule_id` bigint unsigned NOT NULL,
      `content` text COLLATE utf8mb4_unicode_ci,
      `status` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT 'firing' COMMENT 'firing/resolved',
      `rule_name` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `severity` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `store_name` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '触发告警的日志库名称',
      `raw_logs` longtext COLLATE utf8mb4_unicode_ci COMMENT '触发告警时的原始日志样本JSON',
      `root_cause` text COLLATE utf8mb4_unicode_ci COMMENT '根因分析',
      `resolution` text COLLATE utf8mb4_unicode_ci COMMENT '修复步骤(markdown)',
      `category` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '问题分类',
      PRIMARY KEY (`id`),
      KEY `idx_alert_histories_deleted_at` (`deleted_at`),
      KEY `idx_alert_histories_rule_id` (`rule_id`),
      KEY `idx_alert_histories_store_name` (`store_name`),
      KEY `idx_alert_histories_category` (`category`),
      KEY `idx_alert_histories_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `ai_conversations` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `created_at` datetime(3) DEFAULT NULL,
      `updated_at` datetime(3) DEFAULT NULL,
      `user_id` bigint unsigned NOT NULL,
      `title` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '会话标题(自动生成)',
      PRIMARY KEY (`id`),
      KEY `idx_ai_conv_user` (`user_id`),
      KEY `idx_ai_conv_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `ai_messages` (
      `id` bigint unsigned NOT NULL AUTO_INCREMENT,
      `created_at` datetime(3) DEFAULT NULL,
      `conversation_id` bigint unsigned NOT NULL,
      `role` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'user/assistant/tool',
      `content` longtext COLLATE utf8mb4_unicode_ci COMMENT '消息内容',
      `tool_calls` text COLLATE utf8mb4_unicode_ci COMMENT 'function calling JSON',
      `tool_name` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
      `export_data` longtext COLLATE utf8mb4_unicode_ci COMMENT '可导出的结构化数据JSON',
      PRIMARY KEY (`id`),
      KEY `idx_ai_msg_conv` (`conversation_id`),
      KEY `idx_ai_msg_created_at` (`created_at`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS `rd_lca_alert_map` (
      `kind` varchar(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
      `source_id` bigint NOT NULL,
      `history_id` bigint unsigned NOT NULL,
      PRIMARY KEY (`kind`, `source_id`),
      KEY `idx_rd_lca_alert_history` (`history_id`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS `rd_lca_thread_map` (
      `thread_id` bigint NOT NULL,
      `conv_id` bigint unsigned NOT NULL,
      PRIMARY KEY (`thread_id`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS login_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  username TEXT,
  ip TEXT,
  location TEXT,
  browser TEXT,
  os TEXT,
  status INTEGER DEFAULT 1,
  msg TEXT,
  module TEXT DEFAULT '后台',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT,
  updated_at TEXT,
  deleted_at TEXT,
  user_id INTEGER NOT NULL,
  username TEXT,
  action TEXT NOT NULL,
  resource TEXT,
  detail TEXT,
  ip TEXT,
  user_agent TEXT,
  module TEXT
);
CREATE TABLE IF NOT EXISTS agent_operation_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT,
  agent_id INTEGER NOT NULL DEFAULT 0,
  skill_id INTEGER,
  skill_name TEXT,
  risk_level TEXT,
  operator_id INTEGER NOT NULL,
  operator_name TEXT,
  command TEXT NOT NULL,
  params TEXT,
  result TEXT,
  status TEXT DEFAULT 'pending',
  reason TEXT,
  started_at TEXT,
  finished_at TEXT,
  duration_ms INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS alert_histories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT,
  updated_at TEXT,
  deleted_at TEXT,
  rule_id INTEGER NOT NULL,
  content TEXT,
  status TEXT DEFAULT 'firing',
  rule_name TEXT,
  severity TEXT,
  store_name TEXT,
  raw_logs TEXT,
  root_cause TEXT,
  resolution TEXT,
  category TEXT
);
CREATE TABLE IF NOT EXISTS ai_conversations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT,
  updated_at TEXT,
  user_id INTEGER NOT NULL,
  title TEXT
);
CREATE TABLE IF NOT EXISTS ai_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT,
  conversation_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT,
  tool_calls TEXT,
  tool_name TEXT,
  export_data TEXT
);
CREATE TABLE IF NOT EXISTS rd_lca_alert_map (
  kind TEXT NOT NULL,
  source_id INTEGER NOT NULL,
  history_id INTEGER NOT NULL,
  PRIMARY KEY (kind, source_id)
);
CREATE TABLE IF NOT EXISTS rd_lca_thread_map (
  thread_id INTEGER PRIMARY KEY,
  conv_id INTEGER NOT NULL
);
"""

SENSITIVE_KEYS = frozenset({
    "password", "old_password", "new_password", "passhash", "token", "api_key",
    "secret", "access_key", "secret_key", "oss_access_key_secret", "challenge", "answer",
})

MODULE_PREFIXES = (
    ("/rd/login", "认证"),
    ("/rd/logout", "认证"),
    ("/rd/profile", "个人中心"),
    ("/rd/system/users", "权限管理"),
    ("/rd/system/roles", "权限管理"),
    ("/rd/system/role-profiles", "权限管理"),
    ("/rd/system/menus", "权限管理"),
    ("/rd/system/departments", "权限管理"),
    ("/rd/system/posts", "权限管理"),
    ("/rd/system/", "系统监控"),
    ("/rd/stores", "日志管理"),
    ("/rd/fields", "日志管理"),
    ("/rd/packs", "日志管理"),
    ("/rd/saved-searches", "日志管理"),
    ("/rd/exports", "日志导出"),
    ("/rd/deadletters", "日志管理"),
    ("/rd/templates", "日志采集"),
    ("/rd/collect-tasks", "日志采集"),
    ("/rd/tasks", "日志采集"),
    ("/rd/syslog", "日志采集"),
    ("/rd/agents", "Agent管理"),
    ("/rd/agent-", "Agent管理"),
    ("/rd/monitor-config", "Agent管理"),
    ("/rd/skill-runs", "运维技能"),
    ("/rd/custom-skills", "运维技能"),
    ("/rd/nginx-changes", "运维技能"),
    ("/rd/mcp", "MCP服务"),
    ("/rd/schedules", "定时任务"),
    ("/rd/chat", "AI智能体"),
    ("/rd/conversations", "AI智能体"),
    ("/rd/ai-config", "AI智能体"),
    ("/rd/reports", "AI智能体"),
    ("/rd/boards", "数据分析"),
    ("/rd/flow/query", "数据分析"),
    ("/rd/flow/export", "数据分析"),
    ("/rd/alert-rules", "告警管理"),
    ("/rd/incidents", "告警管理"),
    ("/rd/channels", "告警管理"),
    ("/rd/deliveries", "告警管理"),
    ("/rd/vault/evidence", "合规留存"),
    ("/rd/vault/", "备份管理"),
    ("/rd/flow/", "备份管理"),
    ("/rd/es-restores", "备份管理"),
)


def install_mysql_tables(db):
    for ddl in MYSQL_DDL:
        db.execute_native(ddl)


def install_mysql_indexes(db):
    for table, name, ddl in (
        ("logins", "idx_logins_at", "CREATE INDEX idx_logins_at ON logins (at(32))"),
        ("logins", "idx_logins_user_at", "CREATE INDEX idx_logins_user_at ON logins (username(190), result(16), at(32))"),
        ("audit", "idx_audit_at", "CREATE INDEX idx_audit_at ON audit (at(32))"),
        ("ops_incidents", "idx_ops_incidents_store_opened", "CREATE INDEX idx_ops_incidents_store_opened ON ops_incidents (store_id, opened_at)"),
        ("ops_incidents", "idx_ops_incidents_opened_at", "CREATE INDEX idx_ops_incidents_opened_at ON ops_incidents (opened_at)"),
        ("ops_deliveries", "idx_ops_deliveries_status", "CREATE INDEX idx_ops_deliveries_status ON ops_deliveries (status(32), id)"),
        ("ops_skill_runs", "idx_ops_skill_runs_ts", "CREATE INDEX idx_ops_skill_runs_ts ON ops_skill_runs (ts)"),
        ("ops_task_runs", "idx_ops_task_runs_ts", "CREATE INDEX idx_ops_task_runs_ts ON ops_task_runs (ts)"),
    ):
        exists = db.execute_native(
            "SELECT 1 FROM information_schema.STATISTICS WHERE table_schema=DATABASE() AND table_name=? AND index_name=? LIMIT 1",
            (table, name),
        ).fetchone()
        if not exists:
            db.execute_native(ddl)


def install_mysql(db):
    install_mysql_tables(db)
    install_mysql_indexes(db)


def _is_mysql(db):
    return getattr(db, "dialect", None) == "mysql"


def _has_table(db, name):
    if _is_mysql(db):
        return True
    row = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return row is not None


def _exec(db, sql, params=()):
    if _is_mysql(db):
        if not db.in_transaction:
            db.begin()
        return db.execute_native(sql, params)
    return db.execute(sql, params)


def dt_str(epoch=None):
    when = datetime.datetime.now(CLOCK) if epoch is None else datetime.datetime.fromtimestamp(float(epoch), CLOCK)
    return when.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def parse_user_agent(ua):
    raw = (ua or "").strip()[:500]
    if not raw:
        return "", "", ""
    lower = raw.lower()
    browser = "Other"
    for marker, label in (
        ("edg/", "Edge"),
        ("opr/", "Opera"),
        ("chrome/", "Chrome"),
        ("firefox/", "Firefox"),
        ("safari/", "Safari"),
        ("curl/", "curl"),
        ("python", "Python"),
    ):
        if marker in lower:
            browser = label
            break
    os_name = "Other"
    for marker, label in (
        ("windows nt", "Windows"),
        ("mac os x", "macOS"),
        ("Macintosh".lower(), "macOS"),
        ("android", "Android"),
        ("iphone", "iOS"),
        ("ipad", "iOS"),
        ("linux", "Linux"),
    ):
        if marker in lower:
            os_name = label
            break
    return browser, os_name, raw


def extract_client_meta(headers, client_address):
    peer = str(client_address[0]) if client_address else ""
    ip = peer
    trust_proxy = os.environ.get("YXL_PUBLIC_HTTP") == "1" or peer in ("127.0.0.1", "::1") or peer.startswith(("10.", "172.", "192.168."))
    if headers and trust_proxy:
        xff = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        xri = (headers.get("X-Real-IP") or "").strip()
        candidate = xff or xri
        if candidate and len(candidate) <= 45 and re.fullmatch(r"[0-9A-Fa-f:.]+", candidate):
            ip = candidate
    location = "本机回环" if ip in ("127.0.0.1", "::1", "localhost") else ("内网地址" if ip.startswith(("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.30.", "172.31.")) else "")
    ua = headers.get("User-Agent", "") if headers else ""
    browser, os_name, clean_ua = parse_user_agent(ua)
    return {
        "ip": ip[:50],
        "location": location[:200],
        "browser": browser[:200],
        "os": os_name[:200],
        "user_agent": clean_ua[:500],
    }


def classify_module(path):
    if path == "登录":
        return "认证"
    for prefix, module in MODULE_PREFIXES:
        if path.startswith(prefix):
            return module
    return "系统操作"


def scrub_dict(data):
    if not isinstance(data, dict):
        return {}
    cleaned = {}
    for k, v in list(data.items())[:20]:
        key = str(k)
        if key.lower() in SENSITIVE_KEYS or any(tok in key.lower() for tok in ("secret", "password", "token", "key")):
            cleaned[key] = "[redacted]"
        elif isinstance(v, (int, float, bool)) or v is None:
            cleaned[key] = v
        elif isinstance(v, str):
            val = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._/+~-]+", r"\1[redacted]", v[:160])
            cleaned[key] = val
        elif isinstance(v, list):
            cleaned[key] = f"[{len(v)} items]"
        elif isinstance(v, dict):
            cleaned[key] = "{...}"
    return cleaned


def extract_resource(path, body=None, payload=None):
    parts = [p for p in str(path).strip("/").split("/") if p and p != "rd"]
    target = "/".join(parts[:3])
    for src in (body, payload):
        if isinstance(src, dict):
            for key in ("id", "store_id", "agent_id", "rule_id", "username", "name"):
                if src.get(key) not in (None, ""):
                    return f"{target}:{str(src[key])[:80]}"[:200]
    return target[:200]


def record_login(db, *, username, ok, msg, user_id=None, meta=None, module="后台", now=None):
    if not _has_table(db, "login_logs"):
        return None
    meta = meta or {}
    browser = meta.get("browser", "")
    os_name = meta.get("os", "")
    if not browser and meta.get("user_agent"):
        browser, os_name, _ = parse_user_agent(meta.get("user_agent"))
    stamp = dt_str(now)
    return _exec(
        db,
        """INSERT INTO login_logs(user_id,username,ip,location,browser,os,status,msg,module,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            user_id,
            str(username or "")[:50],
            str(meta.get("ip", ""))[:50],
            str(meta.get("location", ""))[:200],
            str(browser)[:200],
            str(os_name)[:200],
            1 if ok else 0,
            str(msg or ("登录成功" if ok else "登录失败"))[:500],
            str(module or "后台")[:50],
            stamp,
        ),
    ).lastrowid


def record_audit(db, *, user_id, username, action, detail="", resource="", module=None, meta=None, now=None):
    if not _has_table(db, "audit_logs"):
        return None
    meta = meta or {}
    stamp = dt_str(now)
    mod = module or classify_module(action.split(" ", 1)[-1])
    return _exec(
        db,
        """INSERT INTO audit_logs(created_at,updated_at,deleted_at,user_id,username,action,resource,detail,ip,user_agent,module)
           VALUES(?,?,NULL,?,?,?,?,?,?,?,?)""",
        (
            stamp,
            stamp,
            int(user_id or 0),
            str(username or "")[:50],
            str(action or "")[:100],
            str(resource or "")[:200],
            str(detail or "")[:4000],
            str(meta.get("ip", ""))[:50],
            str(meta.get("user_agent", ""))[:500],
            str(mod)[:100],
        ),
    ).lastrowid


def record_agent_operation(
    db, *, agent_id=0, skill_id=None, skill_name="", risk_level="safe",
    operator_id=0, operator_name="", command="", params=None, result=None,
    status="success", reason=None, started_at=None, finished_at=None, duration_ms=0,
):
    if not _has_table(db, "agent_operation_logs"):
        return None
    start_str = dt_str(started_at)
    end_str = dt_str(finished_at if finished_at is not None else started_at)
    params_text = json.dumps(params or {}, ensure_ascii=False) if not isinstance(params, str) else params
    if isinstance(result, dict) and {"stdout", "stderr", "exit_code"}.issubset(result):
        result_obj = result
    elif status == "success":
        result_obj = {"stdout": json.dumps(result, ensure_ascii=False) if not isinstance(result, str) else result, "stderr": "", "exit_code": 0}
    else:
        err_text = json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result or status)
        result_obj = {"stdout": "", "stderr": err_text, "exit_code": 1}
    return _exec(
        db,
        """INSERT INTO agent_operation_logs(
             created_at,agent_id,skill_id,skill_name,risk_level,operator_id,operator_name,
             command,params,result,status,reason,started_at,finished_at,duration_ms
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            start_str,
            int(agent_id or 0),
            int(skill_id) if skill_id is not None else None,
            str(skill_name or "")[:100],
            str(risk_level or "safe")[:20],
            int(operator_id or 0),
            str(operator_name or "")[:50],
            str(command or skill_name or "skill")[:4000],
            params_text[:4000],
            json.dumps(result_obj, ensure_ascii=False)[:16000],
            str(status)[:20],
            str(reason)[:500] if reason else None,
            start_str,
            end_str,
            max(0, int(round(duration_ms))),
        ),
    ).lastrowid


def persist_failed_agent_operation(*, skill_run=None, **kwargs):
    """Persist failed manual skill executions on an independent MySQL connection when available."""
    import runtime_mysql

    if not runtime_mysql.configured():
        return None
    import mysql_db

    conn = mysql_db.connect(runtime_mysql.read_profile())
    try:
        with conn:
            row_id = record_agent_operation(conn, **kwargs)
            if skill_run is not None:
                skill, ts, source, owner_id, department, output_json, agent_id, elapsed_ms, executor = skill_run
                run_id = conn.execute(
                    "INSERT INTO ops_skill_runs(skill,ts,source,owner_id,department,output) VALUES(?,?,?,?,?,?)",
                    (skill, ts, source, owner_id, department, output_json),
                ).lastrowid
                conn.execute("INSERT INTO ops_run_context VALUES(?,?,?,?)", (run_id, agent_id, elapsed_ms, executor))
        return row_id
    except Exception:
        return None
    finally:
        conn.close()


def record_alert_history(
    db, *, kind="rule", source_id, rule_id, rule_name, store_name,
    severity="warning", status="firing", content="", raw_logs=None,
    root_cause=None, resolution=None, category="log_rule", ts=None,
):
    if not _has_table(db, "alert_histories") or not _has_table(db, "rd_lca_alert_map"):
        return None
    stamp = dt_str(ts)
    raw_text = json.dumps(raw_logs if raw_logs is not None else [], ensure_ascii=False)
    existing = _exec(
        db, "SELECT history_id FROM rd_lca_alert_map WHERE kind=? AND source_id=?", (kind, int(source_id))
    ).fetchone()
    if existing:
        hid = existing[0]
        _exec(
            db,
            """UPDATE alert_histories SET updated_at=?,content=?,status=?,severity=?,raw_logs=?
               WHERE id=?""",
            (stamp, str(content or "")[:4000], str(status)[:20], str(severity or "warning")[:20], raw_text, hid),
        )
        return hid
    hid = _exec(
        db,
        """INSERT INTO alert_histories(
             created_at,updated_at,deleted_at,rule_id,content,status,rule_name,
             severity,store_name,raw_logs,root_cause,resolution,category
           ) VALUES(?,?,NULL,?,?,?,?,?,?,?,?,?,?)""",
        (
            stamp,
            stamp,
            int(rule_id or 0),
            str(content or "")[:4000],
            str(status or "firing")[:20],
            str(rule_name or "")[:100],
            str(severity or "warning")[:20],
            str(store_name or "")[:100],
            raw_text,
            str(root_cause)[:4000] if root_cause else None,
            str(resolution)[:4000] if resolution else None,
            str(category or kind)[:50],
        ),
    ).lastrowid
    _exec(
        db,
        "INSERT INTO rd_lca_alert_map(kind,source_id,history_id) VALUES(?,?,?)",
        (kind, int(source_id), hid),
    )
    return hid


def update_alert_status(db, *, kind="rule", source_id, status, ts=None):
    if not _has_table(db, "alert_histories") or not _has_table(db, "rd_lca_alert_map"):
        return
    row = _exec(db, "SELECT history_id FROM rd_lca_alert_map WHERE kind=? AND source_id=?", (kind, int(source_id))).fetchone()
    if row:
        _exec(db, "UPDATE alert_histories SET status=?,updated_at=? WHERE id=?", (str(status)[:20], dt_str(ts), row[0]))


def update_alert_diagnosis(db, *, source_id, root_cause=None, resolution=None, ts=None):
    if not _has_table(db, "alert_histories") or not _has_table(db, "rd_lca_alert_map"):
        return
    row = _exec(db, "SELECT history_id FROM rd_lca_alert_map WHERE kind='rule' AND source_id=?", (int(source_id),)).fetchone()
    if row:
        _exec(
            db,
            "UPDATE alert_histories SET updated_at=?,root_cause=COALESCE(?,root_cause),resolution=COALESCE(?,resolution) WHERE id=?",
            (
                dt_str(ts),
                str(root_cause)[:4000] if root_cause else None,
                str(resolution)[:4000] if resolution else None,
                row[0],
            ),
        )


def record_ai_conversation(db, *, thread_id, user_id, title, ts=None):
    if not _has_table(db, "ai_conversations") or not _has_table(db, "rd_lca_thread_map"):
        return None
    stamp = dt_str(ts)
    existing = _exec(db, "SELECT conv_id FROM rd_lca_thread_map WHERE thread_id=?", (int(thread_id),)).fetchone()
    if existing:
        return existing[0]
    cid = _exec(
        db,
        "INSERT INTO ai_conversations(created_at,updated_at,user_id,title) VALUES(?,?,?,?)",
        (stamp, stamp, int(user_id), str(title or "AI 会话")[:200]),
    ).lastrowid
    _exec(db, "INSERT INTO rd_lca_thread_map(thread_id,conv_id) VALUES(?,?)", (int(thread_id), cid))
    return cid


def record_ai_exchange(db, *, user_id, thread_id=None, thread_title=None, question, mode, source_stores, facts, answer, ts=None):
    if not _has_table(db, "ai_conversations") or not _has_table(db, "ai_messages"):
        return None
    stamp = dt_str(ts)
    conv_id = None
    if thread_id is not None and _has_table(db, "rd_lca_thread_map"):
        mapped = _exec(db, "SELECT conv_id FROM rd_lca_thread_map WHERE thread_id=?", (int(thread_id),)).fetchone()
        if mapped:
            conv_id = mapped[0]
            _exec(db, "UPDATE ai_conversations SET updated_at=? WHERE id=?", (stamp, conv_id))
        else:
            conv_id = record_ai_conversation(db, thread_id=thread_id, user_id=user_id, title=thread_title or question[:60], ts=ts)
    if conv_id is None:
        conv_id = _exec(
            db,
            "INSERT INTO ai_conversations(created_at,updated_at,user_id,title) VALUES(?,?,?,?)",
            (stamp, stamp, int(user_id), str(question or "单次对话")[:200]),
        ).lastrowid
    facts_json = json.dumps(facts, ensure_ascii=False)
    call_spec = json.dumps({"tool": mode, "store_ids": source_stores}, ensure_ascii=False)
    _exec(
        db,
        "INSERT INTO ai_messages(created_at,conversation_id,role,content,tool_calls,tool_name,export_data) VALUES(?,?,?,?,?,?,?)",
        (stamp, conv_id, "user", str(question), None, None, None),
    )
    _exec(
        db,
        "INSERT INTO ai_messages(created_at,conversation_id,role,content,tool_calls,tool_name,export_data) VALUES(?,?,?,?,?,?,?)",
        (stamp, conv_id, "tool", facts_json, call_spec, str(mode)[:50], facts_json),
    )
    _exec(
        db,
        "INSERT INTO ai_messages(created_at,conversation_id,role,content,tool_calls,tool_name,export_data) VALUES(?,?,?,?,?,?,?)",
        (stamp, conv_id, "assistant", str(answer), None, None, facts_json),
    )
    return conv_id
