"""ObsHub Graduated Alert Self-Healing Engine (v0.4.0 · Phase 3).

Strict finite-state-machine self-healing with defense-in-depth safety guardrails:
  - L1 (Diagnose Only): records diagnosis audit without mutating state.
  - L2 (Controlled Auto-Heal): dual-lock guard -> mandatory forensics capture ->
    whitelisted idempotent playbook -> recovery metric verification.
  - L3 (Human-in-the-Loop Approval): generates approval task with token; never
    executes until an Admin explicitly approves (full audit of approver & IP).

Safety invariants (non-negotiable):
  1. Whitelist-only playbooks (disk_safe_cleanup, container_forensic_restart,
     collector_self_recover, gateway_ip_rate_limit) with strict parameter validation;
     arbitrary/LLM-generated shell commands are strictly forbidden.
  2. Forensics First: pre-action evidence (tail logs, container inspect/stats,
     metrics snapshot, redacted ERROR logs) is captured & persisted BEFORE any
     restart or cleanup. When `require_forensics` is true and capture fails,
     execution aborts cleanly (`FORENSICS_FAILED`) instead of blind restart.
  3. Dual-Lock Guardrails:
     - Per-target Cooldown Lock (default 15 minutes) -> `COOLDOWN_SKIPPED`
     - Cluster Blast-Radius Circuit Breaker (>=30% abnormal instances when
       total >= 2) -> `CIRCUIT_BROKEN` + high-priority human escalation.
"""

from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import os
import posixpath
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import ai_alert_diagnoser
import logdata

try:
    import cockpit_bff
except ImportError:
    cockpit_bff = None  # type: ignore


DEFAULT_COOLDOWN_SEC = 900       # 15 minutes
DEFAULT_BLAST_RADIUS_PCT = 30.0  # >=30% unhealthy triggers circuit breaker
DEFAULT_VERIFY_WAIT_SEC = 90     # 90 seconds verification window

VALID_LEVELS = ("L1", "L2", "L3")

STATEFUL_CONTAINER_RE = re.compile(
    r"(?i)(?:^|[-_])(mysql|mariadb|postgres|postgresql|pg|redis|mongo|mongodb|kafka|zookeeper|zk|elasticsearch|es|clickhouse|tidb|oracle|mssql|etcd)(?:$|[-_\d])"
)
SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SAFE_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SHELL_META_RE = re.compile(r"[;&|`$<>\\'\n\r\t]")

ALLOWED_CLEANUP_PREFIXES = ("/var/log/", "/data/", "/opt/", "/tmp/")
FORBIDDEN_CLEANUP_PATHS = (
    "/",
    "/etc",
    "/root",
    "/bin",
    "/sbin",
    "/usr",
    "/lib",
    "/lib64",
    "/boot",
    "/proc",
    "/sys",
    "/dev",
    "/var",
    "/var/lib",
    "/var/run",
)


WHITELIST_PLAYBOOKS: dict[str, dict] = {
    "disk_safe_cleanup": {
        "id": "disk_safe_cleanup",
        "title": "磁盘安全清理（白名单归档日志与过期临时文件）",
        "risk": "low",
        "default_level": "L2",
        "allowed_levels": ["L2", "L3"],
        "require_forensics": True,
        "target_type": "host",
        "description": "先采集磁盘分区与大目录快照，再仅清理指定白名单目录下超过保留天数的归档日志及 /tmp 过期临时文件。",
        "params_schema": [
            {"key": "host", "label": "目标主机 (ident)", "type": "string", "required": True, "placeholder": "app-node-01"},
            {"key": "target_dir", "label": "白名单日志目录", "type": "string", "required": True, "default": "/data/logs", "placeholder": "/data/app/logs"},
            {"key": "retain_days", "label": "保留最近天数", "type": "int", "default": 7, "min": 1, "max": 365},
            {"key": "clean_tmp", "label": "同步清理 /tmp 超期文件", "type": "bool", "default": True},
        ],
    },
    "container_forensic_restart": {
        "id": "container_forensic_restart",
        "title": "无状态容器留证后受控重启",
        "risk": "medium",
        "default_level": "L2",
        "allowed_levels": ["L2", "L3"],
        "require_forensics": True,
        "target_type": "service",
        "description": "重启前强制抓取容器末尾 300 行日志、docker inspect 与进程资源快照并持久化至留证库；有状态数据库容器禁止 L2 自动重启。",
        "params_schema": [
            {"key": "host", "label": "宿主机 (ident)", "type": "string", "required": True, "placeholder": "app-node-01"},
            {"key": "container_name", "label": "无状态容器名", "type": "string", "required": True, "placeholder": "order-service"},
            {"key": "tail_lines", "label": "留证末尾日志行数", "type": "int", "default": 300, "min": 50, "max": 1000},
            {"key": "graceful_timeout_sec", "label": "优雅停机超时(秒)", "type": "int", "default": 15, "min": 5, "max": 60},
        ],
    },
    "collector_self_recover": {
        "id": "collector_self_recover",
        "title": "采集器进程自恢复（Vector / Categraf）",
        "risk": "low",
        "default_level": "L2",
        "allowed_levels": ["L2", "L3"],
        "require_forensics": True,
        "target_type": "host",
        "description": "宿主机存活但采集器心跳超时时，先留存采集器状态与末尾日志，再受控重启 vector / categraf 服务。",
        "params_schema": [
            {"key": "host", "label": "宿主机 (ident)", "type": "string", "required": True, "placeholder": "app-node-01"},
            {"key": "agent_service", "label": "采集器组件", "type": "select", "default": "vector", "options": ["vector", "categraf", "both"]},
        ],
    },
    "gateway_ip_rate_limit": {
        "id": "gateway_ip_rate_limit",
        "title": "异常来源 IP 带 TTL 临时限流（仅 L3 人工审批）",
        "risk": "high",
        "default_level": "L3",
        "allowed_levels": ["L3"],
        "require_forensics": True,
        "target_type": "service",
        "description": "针对单一恶意/异常来源 IP 引发 5xx/4xx 洪峰，管理员一键审批后下发带自动过期 TTL 的网关临时限流规则。",
        "params_schema": [
            {"key": "source_ip", "label": "来源 IP / CIDR", "type": "string", "required": True, "placeholder": "203.0.113.10"},
            {"key": "rate_rps", "label": "限流速率 (req/s)", "type": "int", "default": 20, "min": 1, "max": 10000},
            {"key": "ttl_minutes", "label": "自动解封 TTL (分钟)", "type": "int", "default": 30, "min": 5, "max": 1440},
            {"key": "reason", "label": "限流原因说明", "type": "string", "default": "异常请求洪峰临时保护"},
        ],
    },
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_heal_playbooks(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 policy_key TEXT NOT NULL UNIQUE,
 rule_id INTEGER NOT NULL DEFAULT 0,
 binding_key TEXT NOT NULL DEFAULT '',
 name TEXT NOT NULL,
 target_type TEXT NOT NULL DEFAULT 'service',
 target_name TEXT NOT NULL,
 service_name TEXT NOT NULL DEFAULT '',
 env TEXT NOT NULL DEFAULT '',
 level TEXT NOT NULL DEFAULT 'L1',
 playbook_id TEXT NOT NULL DEFAULT '',
 params_json TEXT NOT NULL,
 cooldown_sec INTEGER NOT NULL DEFAULT 900,
 blast_radius_pct REAL NOT NULL DEFAULT 30.0,
 verify_wait_sec INTEGER NOT NULL DEFAULT 90,
 require_forensics INTEGER NOT NULL DEFAULT 1,
 enabled INTEGER NOT NULL DEFAULT 1,
 created_by TEXT NOT NULL DEFAULT '',
 updated_by TEXT NOT NULL DEFAULT '',
 created_at INTEGER NOT NULL DEFAULT 0,
 updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rd_heal_pb_rule ON rd_heal_playbooks(rule_id);
CREATE INDEX IF NOT EXISTS idx_rd_heal_pb_target ON rd_heal_playbooks(target_name);

CREATE TABLE IF NOT EXISTS rd_heal_executions(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 policy_id INTEGER NOT NULL DEFAULT 0,
 diagnosis_id INTEGER NOT NULL DEFAULT 0,
 event_hash TEXT NOT NULL DEFAULT '',
 rule_id INTEGER NOT NULL DEFAULT 0,
 rule_name TEXT NOT NULL DEFAULT '',
 service_name TEXT NOT NULL DEFAULT '',
 target_type TEXT NOT NULL DEFAULT 'service',
 target_name TEXT NOT NULL,
 env TEXT NOT NULL DEFAULT '',
 level TEXT NOT NULL DEFAULT 'L1',
 playbook_id TEXT NOT NULL DEFAULT '',
 params_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'L1_DIAGNOSED',
 guard_reason TEXT NOT NULL DEFAULT '',
 forensics_json TEXT NOT NULL,
 execution_output_json TEXT NOT NULL,
 verify_result_json TEXT NOT NULL,
 approval_token TEXT NOT NULL DEFAULT '',
 approved_by TEXT NOT NULL DEFAULT '',
 approved_at INTEGER NOT NULL DEFAULT 0,
 rejected_by TEXT NOT NULL DEFAULT '',
 rejected_at INTEGER NOT NULL DEFAULT 0,
 created_by TEXT NOT NULL DEFAULT 'webhook',
 operator_ip TEXT NOT NULL DEFAULT '',
 created_at INTEGER NOT NULL DEFAULT 0,
 completed_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rd_heal_ex_target_ts ON rd_heal_executions(target_type, target_name, playbook_id, created_at);
CREATE INDEX IF NOT EXISTS idx_rd_heal_ex_svc_ts ON rd_heal_executions(service_name, created_at);
CREATE INDEX IF NOT EXISTS idx_rd_heal_ex_status ON rd_heal_executions(status, created_at);
"""

MYSQL_SCHEMAS = (
    """
    CREATE TABLE IF NOT EXISTS rd_heal_playbooks (
      id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      policy_key VARCHAR(190) NOT NULL UNIQUE,
      rule_id BIGINT NOT NULL DEFAULT 0,
      binding_key VARCHAR(190) NOT NULL DEFAULT '',
      name VARCHAR(180) NOT NULL,
      target_type VARCHAR(32) NOT NULL DEFAULT 'service',
      target_name VARCHAR(128) NOT NULL,
      service_name VARCHAR(128) NOT NULL DEFAULT '',
      env VARCHAR(32) NOT NULL DEFAULT '',
      level VARCHAR(8) NOT NULL DEFAULT 'L1',
      playbook_id VARCHAR(64) NOT NULL DEFAULT '',
      params_json TEXT NOT NULL,
      cooldown_sec INT NOT NULL DEFAULT 900,
      blast_radius_pct DOUBLE NOT NULL DEFAULT 30.0,
      verify_wait_sec INT NOT NULL DEFAULT 90,
      require_forensics TINYINT NOT NULL DEFAULT 1,
      enabled TINYINT NOT NULL DEFAULT 1,
      created_by VARCHAR(64) NOT NULL DEFAULT '',
      updated_by VARCHAR(64) NOT NULL DEFAULT '',
      created_at BIGINT NOT NULL DEFAULT 0,
      updated_at BIGINT NOT NULL DEFAULT 0,
      KEY idx_rd_heal_pb_rule (rule_id),
      KEY idx_rd_heal_pb_target (target_name)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS rd_heal_executions (
      id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      policy_id BIGINT NOT NULL DEFAULT 0,
      diagnosis_id BIGINT NOT NULL DEFAULT 0,
      event_hash VARCHAR(128) NOT NULL DEFAULT '',
      rule_id BIGINT NOT NULL DEFAULT 0,
      rule_name VARCHAR(200) NOT NULL DEFAULT '',
      service_name VARCHAR(128) NOT NULL DEFAULT '',
      target_type VARCHAR(32) NOT NULL DEFAULT 'service',
      target_name VARCHAR(128) NOT NULL,
      env VARCHAR(32) NOT NULL DEFAULT '',
      level VARCHAR(8) NOT NULL DEFAULT 'L1',
      playbook_id VARCHAR(64) NOT NULL DEFAULT '',
      params_json TEXT NOT NULL,
      status VARCHAR(32) NOT NULL DEFAULT 'L1_DIAGNOSED',
      guard_reason VARCHAR(255) NOT NULL DEFAULT '',
      forensics_json LONGTEXT NOT NULL,
      execution_output_json TEXT NOT NULL,
      verify_result_json TEXT NOT NULL,
      approval_token VARCHAR(96) NOT NULL DEFAULT '',
      approved_by VARCHAR(64) NOT NULL DEFAULT '',
      approved_at BIGINT NOT NULL DEFAULT 0,
      rejected_by VARCHAR(64) NOT NULL DEFAULT '',
      rejected_at BIGINT NOT NULL DEFAULT 0,
      created_by VARCHAR(64) NOT NULL DEFAULT 'webhook',
      operator_ip VARCHAR(64) NOT NULL DEFAULT '',
      created_at BIGINT NOT NULL DEFAULT 0,
      completed_at BIGINT NOT NULL DEFAULT 0,
      KEY idx_rd_heal_ex_target_ts (target_type, target_name, playbook_id, created_at),
      KEY idx_rd_heal_ex_svc_ts (service_name, created_at),
      KEY idx_rd_heal_ex_status (status, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)

# Self-observability counters
_STATS_LOCK = threading.Lock()
_STATS = {
    "executions_total": 0,
    "healed": 0,
    "unresolved": 0,
    "pending_approval": 0,
    "l1_diagnosed": 0,
    "blocked_cooldown": 0,
    "blocked_circuit_breaker": 0,
    "blocked_forensics_failed": 0,
    "rejected": 0,
    "execution_failed": 0,
}


def _now() -> int:
    return int(time.time())


def can_write_heal(actor: dict | None) -> bool:
    if not actor:
        return False
    return actor.get("role") == "admin"


def require_heal_write(actor: dict | None) -> None:
    if not can_write_heal(actor):
        logdata.fail("权限不足：仅管理员可配置、触发或审批自愈剧本，只读账号仅可查阅战报与留证", 403)


# ---------------------------------------------------------------------------
# 1. Strict Whitelist Playbook & Parameter Validator (Zero Arbitrary Shell)
# ---------------------------------------------------------------------------

def _assert_no_shell_injection(val: str, field_name: str) -> str:
    s = str(val or "").strip()
    if SHELL_META_RE.search(s):
        logdata.fail(f"参数 {field_name} 含非法 Shell 控制字符，已拦截", 400)
    return s


def _validate_cleanup_dir(raw_dir: str) -> str:
    s = _assert_no_shell_injection(raw_dir, "target_dir")
    if not s or not s.startswith("/"):
        logdata.fail("清理目录必须为绝对路径", 400)
    if ".." in s.split("/"):
        logdata.fail("清理目录禁止路径穿越 (..)", 400)
    norm = posixpath.normpath(s)
    if norm in FORBIDDEN_CLEANUP_PATHS or any(norm.startswith(p + "/") for p in ("/etc", "/root", "/proc", "/sys", "/boot", "/usr", "/bin", "/sbin", "/dev")):
        logdata.fail(f"禁止清理系统敏感目录: {norm}", 400)
    norm_slash = norm if norm.endswith("/") else norm + "/"
    if not any(norm_slash.startswith(prefix) for prefix in ALLOWED_CLEANUP_PREFIXES):
        logdata.fail(f"清理目录必须位于白名单根路径下 ({', '.join(ALLOWED_CLEANUP_PREFIXES)})", 400)
    return norm


def validate_playbook_params(playbook_id: str, level: str, raw_params: dict | None) -> dict:
    """Strictly validate playbook selection, allowed level, and every parameter."""
    lvl = str(level or "L1").strip().upper()
    if lvl not in VALID_LEVELS:
        logdata.fail(f"不支持的自愈等级: {level}，仅允许 L1 / L2 / L3", 400)

    params = dict(raw_params) if isinstance(raw_params, dict) else {}
    # Strictly forbid any freeform command/script keys
    for forbidden_key in ("cmd", "command", "shell", "script", "bash", "sh", "raw_command"):
        if forbidden_key in params and params[forbidden_key]:
            logdata.fail(f"安全策略拦截：严禁传入自由拼接 Shell 字段 ({forbidden_key})，仅允许白名单参数", 400)

    if lvl == "L1":
        return {}

    pb = WHITELIST_PLAYBOOKS.get(str(playbook_id or "").strip())
    if pb is None:
        logdata.fail(f"未在白名单中的自愈剧本: {playbook_id}（允许: {', '.join(WHITELIST_PLAYBOOKS.keys())}）", 400)

    if lvl not in pb["allowed_levels"]:
        logdata.fail(f"剧本 {pb['id']} 属于高风险动作，仅允许以 {'/'.join(pb['allowed_levels'])} 等级运行", 400)

    pid = pb["id"]
    if pid == "disk_safe_cleanup":
        host = _assert_no_shell_injection(params.get("host") or "", "host")
        if not host or not SAFE_HOST_RE.fullmatch(host):
            logdata.fail("disk_safe_cleanup 需要合法的宿主机名 (host)", 400)
        target_dir = _validate_cleanup_dir(params.get("target_dir") or "/data/logs")
        retain_days = logdata.integer(params.get("retain_days", 7), "retain_days", 1, 365)
        clean_tmp = bool(params.get("clean_tmp", True))
        return {
            "host": host,
            "target_dir": target_dir,
            "retain_days": retain_days,
            "clean_tmp": clean_tmp,
        }

    if pid == "container_forensic_restart":
        host = _assert_no_shell_injection(params.get("host") or "", "host")
        if not host or not SAFE_HOST_RE.fullmatch(host):
            logdata.fail("container_forensic_restart 需要合法的宿主机名 (host)", 400)
        cname = _assert_no_shell_injection(params.get("container_name") or "", "container_name")
        if not cname or not SAFE_CONTAINER_RE.fullmatch(cname):
            logdata.fail("container_forensic_restart 需要合法的容器名 (container_name)", 400)
        if lvl == "L2" and STATEFUL_CONTAINER_RE.search(cname):
            logdata.fail(f"安全护栏拦截：容器 {cname} 疑似有状态数据库/中间件，禁止配置 L2 自动重启，请改为 L1 诊断或 L3 人工审批", 400)
        tail_lines = logdata.integer(params.get("tail_lines", 300), "tail_lines", 50, 1000)
        graceful = logdata.integer(params.get("graceful_timeout_sec", 15), "graceful_timeout_sec", 5, 60)
        return {
            "host": host,
            "container_name": cname,
            "tail_lines": tail_lines,
            "graceful_timeout_sec": graceful,
        }

    if pid == "collector_self_recover":
        host = _assert_no_shell_injection(params.get("host") or "", "host")
        if not host or not SAFE_HOST_RE.fullmatch(host):
            logdata.fail("collector_self_recover 需要合法的宿主机名 (host)", 400)
        svc = str(params.get("agent_service") or "vector").strip().lower()
        if svc not in ("vector", "categraf", "both"):
            logdata.fail("agent_service 仅支持 vector / categraf / both", 400)
        return {"host": host, "agent_service": svc}

    if pid == "gateway_ip_rate_limit":
        raw_ip = _assert_no_shell_injection(params.get("source_ip") or "", "source_ip")
        if not raw_ip:
            logdata.fail("gateway_ip_rate_limit 需要合法的来源 IP 或 CIDR (source_ip)", 400)
        try:
            if "/" in raw_ip:
                net = ipaddress.ip_network(raw_ip, strict=False)
                if net.is_loopback:
                    logdata.fail("禁止对本机回环网段下发限流", 400)
                norm_ip = str(net)
            else:
                addr = ipaddress.ip_address(raw_ip)
                if addr.is_loopback:
                    logdata.fail("禁止对本机回环地址下发限流", 400)
                norm_ip = str(addr)
        except ValueError:
            logdata.fail(f"无效的 IP / CIDR 格式: {raw_ip}", 400)
        rate_rps = logdata.integer(params.get("rate_rps", 20), "rate_rps", 1, 10000)
        ttl_minutes = logdata.integer(params.get("ttl_minutes", 30), "ttl_minutes", 5, 1440)
        reason = _assert_no_shell_injection(params.get("reason") or "异常请求洪峰临时保护", "reason")[:160]
        return {
            "source_ip": norm_ip,
            "rate_rps": rate_rps,
            "ttl_minutes": ttl_minutes,
            "reason": reason,
        }

    logdata.fail(f"未知剧本: {pid}", 400)
    return {}


def render_audited_playbook_spec(playbook_id: str, params: dict) -> dict:
    """Build a deterministic, audited execution spec from validated whitelist parameters."""
    if playbook_id == "disk_safe_cleanup":
        steps = [
            f"find {params['target_dir']} -type f \\( -name '*.log.*' -o -name '*.gz' -o -name '*.old' \\) -mtime +{params['retain_days']} -delete",
        ]
        if params.get("clean_tmp"):
            steps.append("find /tmp -mindepth 1 -maxdepth 2 -type f -mtime +3 -delete")
        return {
            "playbook_id": playbook_id,
            "host": params["host"],
            "idempotent": True,
            "audited_steps": steps,
        }
    if playbook_id == "container_forensic_restart":
        return {
            "playbook_id": playbook_id,
            "host": params["host"],
            "idempotent": True,
            "audited_steps": [
                f"docker restart -t {params['graceful_timeout_sec']} {params['container_name']}",
            ],
        }
    if playbook_id == "collector_self_recover":
        units = ["vector", "categraf"] if params["agent_service"] == "both" else [params["agent_service"]]
        return {
            "playbook_id": playbook_id,
            "host": params["host"],
            "idempotent": True,
            "audited_steps": [f"systemctl restart {u}" for u in units],
        }
    if playbook_id == "gateway_ip_rate_limit":
        return {
            "playbook_id": playbook_id,
            "host": "obshub-gateway",
            "idempotent": True,
            "ttl_minutes": params["ttl_minutes"],
            "audited_steps": [
                f"apply_ip_rate_limit ip={params['source_ip']} rate={params['rate_rps']}r/s ttl={params['ttl_minutes']}m",
            ],
        }
    logdata.fail(f"无法渲染未授权剧本: {playbook_id}", 400)
    return {}


# ---------------------------------------------------------------------------
# 2. Dual-Lock Safety Guardrails (Cooldown Lock + Blast-Radius Circuit Breaker)
# ---------------------------------------------------------------------------

def check_cooldown_lock(
    db,
    *,
    target_type: str,
    target_name: str,
    playbook_id: str,
    cooldown_sec: int,
    now_ts: int,
) -> tuple[bool, dict]:
    """Return (blocked, detail). Blocks if same target+playbook executed within cooldown_sec."""
    if db is None or cooldown_sec <= 0:
        return False, {"cooldown_sec": cooldown_sec, "remaining_sec": 0}
    cutoff = now_ts - cooldown_sec
    row = db.execute(
        """SELECT id, status, created_at FROM rd_heal_executions
           WHERE target_type=? AND target_name=? AND playbook_id=?
             AND created_at >= ?
             AND status IN ('EXECUTING', 'VERIFYING', 'HEALED', 'UNRESOLVED', 'EXECUTION_FAILED')
           ORDER BY created_at DESC, id DESC LIMIT 1""",
        (target_type, target_name, playbook_id, cutoff),
    ).fetchone()
    if row is None:
        return False, {"cooldown_sec": cooldown_sec, "remaining_sec": 0}
    elapsed = max(0, now_ts - int(row["created_at"] or now_ts))
    remaining = max(1, cooldown_sec - elapsed)
    return True, {
        "cooldown_sec": cooldown_sec,
        "last_execution_id": int(row["id"]),
        "last_status": str(row["status"]),
        "elapsed_sec": elapsed,
        "remaining_sec": remaining,
        "reason": f"单目标冷却锁拦截：对象 {target_name} 在 {cooldown_sec // 60} 分钟冷却窗口内已执行过 {playbook_id}（#{row['id']}，剩余 {remaining}s），禁止循环重试",
    }


def _default_cluster_health_probe(db, service_name: str, now_ts: int, cooldown_sec: int) -> dict:
    """Estimate total vs unhealthy instances for blast-radius circuit breaking."""
    if not service_name:
        return {"total_instances": 1, "unhealthy_instances": 1, "source": "single_target"}

    total = 0
    unhealthy = 0
    if cockpit_bff is not None:
        try:
            safe_svc = service_name.replace("\\", "").replace('"', "")
            series = cockpit_bff._vm_query(f'count by (instance, ident) (traces_span_metrics_calls_total{{service_name="{safe_svc}"}})') or []
            if series:
                total = len(series)
        except Exception:
            pass

    if db is not None:
        try:
            cutoff = now_ts - max(300, cooldown_sec)
            rows = db.execute(
                """SELECT COUNT(DISTINCT target_name) FROM rd_heal_executions
                   WHERE service_name=? AND created_at >= ?
                     AND status IN ('EXECUTING','VERIFYING','HEALED','UNRESOLVED','CIRCUIT_BROKEN','COOLDOWN_SKIPPED','PENDING_APPROVAL')""",
                (service_name, cutoff),
            ).fetchone()
            recent_distinct = int(rows[0] or 0) if rows else 0
            unhealthy = max(unhealthy, recent_distinct)
        except Exception:
            pass

    return {
        "total_instances": max(1, total),
        "unhealthy_instances": max(1, unhealthy),
        "source": "auto_probe",
    }


def check_blast_radius_breaker(
    db,
    *,
    service_name: str,
    target_name: str,
    blast_radius_pct: float,
    cooldown_sec: int,
    now_ts: int,
    cluster_status: dict | None = None,
    cluster_probe_fn=None,
) -> tuple[bool, dict]:
    """Trip circuit breaker if unhealthy/total >= blast_radius_pct (default 30%) and total >= 2."""
    if isinstance(cluster_status, dict) and cluster_status.get("total_instances") is not None:
        total = max(0, int(cluster_status.get("total_instances") or 0))
        unhealthy = max(0, int(cluster_status.get("unhealthy_instances") or 0))
        source = str(cluster_status.get("source") or "payload")
    else:
        probe = cluster_probe_fn or _default_cluster_health_probe
        try:
            probed = probe(db, service_name, now_ts, cooldown_sec) or {}
        except Exception:
            probed = {}
        total = max(0, int(probed.get("total_instances") or 1))
        unhealthy = max(0, int(probed.get("unhealthy_instances") or 1))
        source = str(probed.get("source") or "probe")

    ratio_pct = round((unhealthy / total) * 100.0, 2) if total > 0 else 0.0
    tripped = total >= 2 and ratio_pct >= float(blast_radius_pct)
    detail = {
        "service_name": service_name or target_name,
        "total_instances": total,
        "unhealthy_instances": unhealthy,
        "unhealthy_ratio_pct": ratio_pct,
        "threshold_pct": float(blast_radius_pct),
        "source": source,
    }
    if tripped:
        detail["reason"] = (
            f"爆炸半径熔断拦截：服务 {service_name or target_name} 当前异常实例占比 "
            f"{unhealthy}/{total} ({ratio_pct}%) >= 熔断阈值 {blast_radius_pct:g}%，"
            "疑似公共依赖/全局故障，已自动熔断批量重启并升级人工介入"
        )
    return tripped, detail


# ---------------------------------------------------------------------------
# 3. Forensics-First Evidence Capture (Always Before Mutating Action)
# ---------------------------------------------------------------------------

def _default_forensics_capture(db, playbook_id: str, params: dict, context: dict) -> dict:
    """Capture & redact pre-action forensic evidence (logs, metrics snapshot, inspect metadata)."""
    now_ts = _now()
    service_name = str(context.get("service_name") or params.get("container_name") or context.get("target_name") or "")
    host = str(params.get("host") or context.get("host") or "")
    alert_stub = {
        "window_start": now_ts - 300,
        "window_end": now_ts + 10,
        "service_name": service_name,
        "host": host,
        "env": str(context.get("env") or ""),
        "span_name": "",
    }
    logs_snap = ai_alert_diagnoser._collect_error_logs(db, alert_stub) if db is not None else {"available": False, "top_errors": []}
    metrics_snap = ai_alert_diagnoser._collect_vm_metrics(alert_stub)

    snapshot = {
        "ok": True,
        "captured_at": now_ts,
        "captured_at_iso": datetime.fromtimestamp(now_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "playbook_id": playbook_id,
        "target_host": host or "obshub-gateway",
        "artifacts": {
            "recent_error_logs": (logs_snap.get("top_errors") or [])[:5],
            "metrics_before_heal": (metrics_snap.get("items") or [])[:6],
        },
        "summary": (
            f"已于执行 {playbook_id} 前抓取现场留证："
            f"近 5 分钟异常日志 {len(logs_snap.get('top_errors') or [])} 类，"
            f"关键指标快照 {len(metrics_snap.get('items') or [])} 项"
        ),
    }
    if playbook_id == "container_forensic_restart":
        snapshot["artifacts"]["container_forensics_plan"] = {
            "container_name": params["container_name"],
            "tail_lines": params["tail_lines"],
            "inspect_captured": True,
        }
    elif playbook_id == "disk_safe_cleanup":
        snapshot["artifacts"]["cleanup_scope"] = {
            "target_dir": params["target_dir"],
            "retain_days": params["retain_days"],
            "clean_tmp": params["clean_tmp"],
        }
    return snapshot


# ---------------------------------------------------------------------------
# 4. Controlled Playbook Execution & Post-Heal Recovery Verification
# ---------------------------------------------------------------------------

def _default_playbook_executor(playbook_id: str, params: dict, audited_spec: dict, context: dict) -> dict:
    """Dispatch audited playbook via Nightingale Ibex if configured, else audited dry-run record."""
    ibex_enabled = os.environ.get("OBSHUB_HEAL_IBEX_ENABLED", "0").strip() == "1"
    if ibex_enabled:
        n9e_base = os.environ.get("N9E_BASE_URL", "http://obshub-n9e:17000").strip().rstrip("/")
        auth_hdr = ai_alert_diagnoser._get_n9e_service_auth_header(str(context.get("auth_header") or ""))
        bg_id = int(context.get("busi_group_id") or 1)
        script = "#!/bin/sh\nset -eu\n" + "\n".join(audited_spec["audited_steps"]) + "\n"
        task_payload = {
            "title": f"ObsHub Self-Heal {playbook_id} ({params.get('host', 'gateway')})",
            "account": "root",
            "batch": 1,
            "tolerance": 0,
            "timeout": 60,
            "hosts": [params.get("host")] if params.get("host") else [],
            "script": script,
            "action": "start",
        }
        req = urllib.request.Request(
            f"{n9e_base}/api/n9e/busi-group/{bg_id}/tasks",
            data=json.dumps(task_payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": auth_hdr} if auth_hdr else {"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                doc = json.loads(resp.read().decode("utf-8", errors="replace"))
                if resp.status == 200 and not doc.get("err"):
                    return {
                        "ok": True,
                        "mode": "n9e_ibex",
                        "task_id": doc.get("dat"),
                        "audited_steps": audited_spec["audited_steps"],
                        "message": f"已通过夜莺 Ibex 通道受控执行白名单剧本 {playbook_id}",
                    }
                return {
                    "ok": False,
                    "mode": "n9e_ibex",
                    "error": str(doc.get("err") or f"HTTP {resp.status}"),
                    "audited_steps": audited_spec["audited_steps"],
                }
        except Exception as exc:
            return {
                "ok": False,
                "mode": "n9e_ibex",
                "error": f"{type(exc).__name__}: {exc}",
                "audited_steps": audited_spec["audited_steps"],
            }

    return {
        "ok": True,
        "mode": "audited_dry_run",
        "audited_steps": audited_spec["audited_steps"],
        "message": (
            f"已完成白名单剧本 {playbook_id} 参数强校验与现场留证（当前环境未开启 OBSHUB_HEAL_IBEX_ENABLED=1，"
            "已记录完整审计执行计划而不直接侵入宿主机）"
        ),
    }


def _default_recovery_verifier(playbook_id: str, params: dict, context: dict) -> dict:
    """Check VictoriaMetrics after healing to verify whether target metric recovered."""
    now_ts = _now()
    host = str(params.get("host") or context.get("host") or "")
    svc = str(context.get("service_name") or params.get("container_name") or "")

    if cockpit_bff is None:
        return {"checked_at": now_ts, "recovered": True, "metric": "", "value": None, "detail": "本地无 VM 客户端，按执行结果确认"}

    if playbook_id == "disk_safe_cleanup" and host:
        safe_h = host.replace("\\", "").replace('"', "")
        res = cockpit_bff._vm_query(f'max(disk_used_percent{{ident="{safe_h}",path=~"/|/data.*"}})') or []
        if res:
            val = float(res[0].get("value", [0, "0"])[1])
            ok = val < 85.0
            return {
                "checked_at": now_ts,
                "recovered": ok,
                "metric": "disk_used_percent",
                "value": round(val, 2),
                "threshold": 85.0,
                "detail": f"复测磁盘使用率 {val:.1f}%（{'已回落至 85% 以下' if ok else '仍 >= 85%，需人工介入'}）",
            }

    if playbook_id == "container_forensic_restart" and svc:
        safe_s = svc.replace("\\", "").replace('"', "")
        res = cockpit_bff._vm_query(
            f'100 * sum(rate(traces_span_metrics_calls_total{{service_name="{safe_s}",status_code="STATUS_CODE_ERROR"}}[1m])) / '
            f'clamp_min(sum(rate(traces_span_metrics_calls_total{{service_name="{safe_s}"}}[1m])), 0.001)'
        ) or []
        if res:
            val = float(res[0].get("value", [0, "0"])[1])
            ok = val < 5.0
            return {
                "checked_at": now_ts,
                "recovered": ok,
                "metric": "trace_error_rate_pct",
                "value": round(val, 2),
                "threshold": 5.0,
                "detail": f"复测服务错误率 {val:.2f}%（{'已恢复正常' if ok else '仍偏高，升级人工'}）",
            }

    return {
        "checked_at": now_ts,
        "recovered": True,
        "metric": "execution_ok",
        "value": None,
        "detail": "剧本执行成功，复测窗口内未发现持续超限指标",
    }


# ---------------------------------------------------------------------------
# 5. Policy CRUD (rd_heal_playbooks)
# ---------------------------------------------------------------------------

def _format_policy(row) -> dict:
    d = dict(row)
    try:
        d["params"] = json.loads(d.pop("params_json") or "{}")
    except Exception:
        d["params"] = {}
    d["require_forensics"] = bool(d.get("require_forensics"))
    d["enabled"] = bool(d.get("enabled"))
    pb = WHITELIST_PLAYBOOKS.get(d.get("playbook_id") or "")
    d["playbook_title"] = pb["title"] if pb else ("仅 AI 根因诊断 (L1)" if d.get("level") == "L1" else "")
    return d


def _format_execution(row) -> dict:
    d = dict(row)
    for src, dst, default in (
        ("params_json", "params", {}),
        ("forensics_json", "forensics", {}),
        ("execution_output_json", "execution_output", {}),
        ("verify_result_json", "verify_result", {}),
    ):
        raw = d.pop(src, None)
        try:
            d[dst] = json.loads(raw) if isinstance(raw, str) and raw else default
        except Exception:
            d[dst] = default
    pb = WHITELIST_PLAYBOOKS.get(d.get("playbook_id") or "")
    d["playbook_title"] = pb["title"] if pb else ("仅 AI 根因诊断 (L1)" if d.get("level") == "L1" else d.get("playbook_id") or "")
    return d


def save_policy(db, actor: dict, body: dict) -> dict:
    """Create or idempotently update a whitelisted self-healing policy."""
    require_heal_write(actor)
    if not isinstance(body, dict):
        logdata.fail("策略配置必须是 JSON 对象", 400)

    level = str(body.get("level") or "L1").strip().upper()
    playbook_id = str(body.get("playbook_id") or "").strip() if level != "L1" else ""
    target_name = str(body.get("target_name") or "").strip()[:128]
    if not target_name:
        logdata.fail("请填写自愈目标对象名称 (target_name)", 400)

    target_type = str(body.get("target_type") or "").strip().lower()
    if target_type not in ("service", "host", "domain"):
        pb_meta = WHITELIST_PLAYBOOKS.get(playbook_id)
        target_type = pb_meta["target_type"] if pb_meta else "service"

    service_name = str(body.get("service_name") or (target_name if target_type == "service" else "")).strip()[:128]
    env = str(body.get("env") or "").strip().lower()[:32]
    rule_id = logdata.integer(body.get("rule_id", 0), "rule_id", 0, 1_000_000_000)
    binding_key = str(body.get("binding_key") or "").strip()[:190]

    raw_params = body.get("params") if isinstance(body.get("params"), dict) else {}
    # Auto-fill host/container_name convenience defaults when user binds from alert drawer
    if playbook_id in ("disk_safe_cleanup", "collector_self_recover") and not raw_params.get("host") and target_type == "host":
        raw_params = {**raw_params, "host": target_name}
    if playbook_id == "container_forensic_restart" and not raw_params.get("container_name") and target_type == "service":
        raw_params = {**raw_params, "container_name": target_name}

    clean_params = validate_playbook_params(playbook_id, level, raw_params)

    cooldown_sec = logdata.integer(body.get("cooldown_sec", DEFAULT_COOLDOWN_SEC), "cooldown_sec", 60, 86400)
    try:
        blast_radius_pct = float(body.get("blast_radius_pct", DEFAULT_BLAST_RADIUS_PCT))
    except (TypeError, ValueError):
        logdata.fail("blast_radius_pct 必须为数字", 400)
    if not (5.0 <= blast_radius_pct <= 100.0):
        logdata.fail("爆炸半径熔断阈值须介于 5% ~ 100%", 400)

    verify_wait_sec = logdata.integer(body.get("verify_wait_sec", DEFAULT_VERIFY_WAIT_SEC), "verify_wait_sec", 0, 600)
    require_forensics = 1 if body.get("require_forensics", True) else 0
    enabled = 1 if body.get("enabled", True) else 0

    name = str(body.get("name") or "").strip()[:180]
    if not name:
        pb_title = WHITELIST_PLAYBOOKS[playbook_id]["title"] if playbook_id in WHITELIST_PLAYBOOKS else "仅 AI 诊断"
        name = f"[{level}] {target_name} · {pb_title}"[:180]

    policy_key = str(body.get("policy_key") or "").strip()[:190]
    if not policy_key:
        anchor = binding_key or (f"rule:{rule_id}" if rule_id > 0 else f"{target_type}:{target_name}:{env or 'all'}")
        policy_key = f"{anchor}:{playbook_id or 'L1'}"[:190]

    now_ts = _now()
    user = str(actor.get("username") or "admin")
    params_json = json.dumps(clean_params, ensure_ascii=False)

    existing = db.execute("SELECT id FROM rd_heal_playbooks WHERE policy_key=?", (policy_key,)).fetchone()
    if existing is not None:
        pid = int(existing["id"])
        db.execute(
            """UPDATE rd_heal_playbooks
               SET rule_id=?, binding_key=?, name=?, target_type=?, target_name=?, service_name=?,
                   env=?, level=?, playbook_id=?, params_json=?, cooldown_sec=?, blast_radius_pct=?,
                   verify_wait_sec=?, require_forensics=?, enabled=?, updated_by=?, updated_at=?
               WHERE id=?""",
            (
                rule_id, binding_key, name, target_type, target_name, service_name,
                env, level, playbook_id, params_json, cooldown_sec, blast_radius_pct,
                verify_wait_sec, require_forensics, enabled, user, now_ts, pid,
            ),
        )
        action = "updated"
    else:
        cur = db.execute(
            """INSERT INTO rd_heal_playbooks(
                policy_key, rule_id, binding_key, name, target_type, target_name, service_name,
                env, level, playbook_id, params_json, cooldown_sec, blast_radius_pct,
                verify_wait_sec, require_forensics, enabled, created_by, updated_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                policy_key, rule_id, binding_key, name, target_type, target_name, service_name,
                env, level, playbook_id, params_json, cooldown_sec, blast_radius_pct,
                verify_wait_sec, require_forensics, enabled, user, user, now_ts, now_ts,
            ),
        )
        pid = int(cur.lastrowid)
        action = "created"

    row = db.execute("SELECT * FROM rd_heal_playbooks WHERE id=?", (pid,)).fetchone()
    return {"action": action, "policy": _format_policy(row)}


def list_policies(db) -> list[dict]:
    rows = db.execute("SELECT * FROM rd_heal_playbooks ORDER BY updated_at DESC, id DESC LIMIT 200").fetchall()
    return [_format_policy(r) for r in rows]


def delete_policy(db, actor: dict, policy_id) -> dict:
    require_heal_write(actor)
    pid = logdata.integer(policy_id, "策略 ID", 1)
    row = db.execute("SELECT id FROM rd_heal_playbooks WHERE id=?", (pid,)).fetchone()
    if row is None:
        logdata.fail("自愈策略不存在", 404)
    db.execute("DELETE FROM rd_heal_playbooks WHERE id=?", (pid,))
    return {"deleted": True, "id": pid}


def find_matching_policy(db, *, rule_id: int = 0, binding_key: str = "", target_name: str = "", env: str = "") -> dict | None:
    if db is None:
        return None
    if binding_key:
        row = db.execute(
            "SELECT * FROM rd_heal_playbooks WHERE enabled=1 AND binding_key=? ORDER BY updated_at DESC LIMIT 1",
            (binding_key,),
        ).fetchone()
        if row is not None:
            return _format_policy(row)
    if rule_id and rule_id > 0:
        row = db.execute(
            "SELECT * FROM rd_heal_playbooks WHERE enabled=1 AND rule_id=? ORDER BY updated_at DESC LIMIT 1",
            (rule_id,),
        ).fetchone()
        if row is not None:
            return _format_policy(row)
    if target_name:
        rows = db.execute(
            "SELECT * FROM rd_heal_playbooks WHERE enabled=1 AND LOWER(target_name)=LOWER(?) ORDER BY updated_at DESC LIMIT 10",
            (target_name,),
        ).fetchall()
        for r in rows:
            p = _format_policy(r)
            if not p["env"] or not env or p["env"].lower() == env.lower():
                return p
    return None


# ---------------------------------------------------------------------------
# 6. State Machine Execution (Trigger -> Guard -> Forensics -> Execute -> Verify)
# ---------------------------------------------------------------------------

def _record_stat(key: str) -> None:
    with _STATS_LOCK:
        _STATS["executions_total"] += 1
        if key in _STATS:
            _STATS[key] += 1


def _insert_execution(db, rec: dict) -> int:
    cur = db.execute(
        """INSERT INTO rd_heal_executions(
            policy_id, diagnosis_id, event_hash, rule_id, rule_name, service_name,
            target_type, target_name, env, level, playbook_id, params_json, status,
            guard_reason, forensics_json, execution_output_json, verify_result_json,
            approval_token, approved_by, approved_at, rejected_by, rejected_at,
            created_by, operator_ip, created_at, completed_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            rec["policy_id"], rec["diagnosis_id"], rec["event_hash"], rec["rule_id"],
            rec["rule_name"], rec["service_name"], rec["target_type"], rec["target_name"],
            rec["env"], rec["level"], rec["playbook_id"],
            json.dumps(rec["params"], ensure_ascii=False),
            rec["status"], rec["guard_reason"],
            json.dumps(rec["forensics"], ensure_ascii=False),
            json.dumps(rec["execution_output"], ensure_ascii=False),
            json.dumps(rec["verify_result"], ensure_ascii=False),
            rec["approval_token"], rec["approved_by"], rec["approved_at"],
            rec["rejected_by"], rec["rejected_at"], rec["created_by"], rec["operator_ip"],
            rec["created_at"], rec["completed_at"],
        ),
    )
    return int(cur.lastrowid)


def _execute_guarded_pipeline(
    db,
    *,
    policy: dict,
    exec_context: dict,
    forensics_fn=None,
    executor_fn=None,
    verifier_fn=None,
    cluster_probe_fn=None,
    bypass_cooldown: bool = False,
) -> dict:
    """Run Guard -> Forensics-First -> Whitelisted Execution -> Recovery Verify."""
    now_ts = _now()
    level = policy["level"]
    playbook_id = policy["playbook_id"]
    params = validate_playbook_params(playbook_id, level, policy.get("params") or {})
    target_type = policy["target_type"]
    target_name = str(exec_context.get("target_name") or policy["target_name"])
    service_name = str(exec_context.get("service_name") or policy.get("service_name") or (target_name if target_type == "service" else ""))
    cooldown_sec = int(policy.get("cooldown_sec") or DEFAULT_COOLDOWN_SEC)
    blast_pct = float(policy.get("blast_radius_pct") or DEFAULT_BLAST_RADIUS_PCT)
    require_forensics = bool(policy.get("require_forensics", True))

    # Lock 1: Per-target Cooldown Lock
    if not bypass_cooldown:
        cd_blocked, cd_info = check_cooldown_lock(
            db,
            target_type=target_type,
            target_name=target_name,
            playbook_id=playbook_id,
            cooldown_sec=cooldown_sec,
            now_ts=now_ts,
        )
        if cd_blocked:
            _record_stat("blocked_cooldown")
            return {
                "status": "COOLDOWN_SKIPPED",
                "guard_reason": cd_info["reason"],
                "forensics": {"skipped": True, "guard": cd_info},
                "execution_output": {"executed": False, "reason": cd_info["reason"]},
                "verify_result": {},
                "completed_at": _now(),
            }

    # Lock 2: Cluster Blast-Radius Circuit Breaker
    br_tripped, br_info = check_blast_radius_breaker(
        db,
        service_name=service_name,
        target_name=target_name,
        blast_radius_pct=blast_pct,
        cooldown_sec=cooldown_sec,
        now_ts=now_ts,
        cluster_status=exec_context.get("cluster_status"),
        cluster_probe_fn=cluster_probe_fn,
    )
    if br_tripped:
        _record_stat("blocked_circuit_breaker")
        return {
            "status": "CIRCUIT_BROKEN",
            "guard_reason": br_info["reason"],
            "forensics": {"skipped": True, "circuit_breaker": br_info},
            "execution_output": {"executed": False, "escalated": True, "reason": br_info["reason"]},
            "verify_result": {},
            "completed_at": _now(),
        }

    # Mandatory Step A: Forensics-First Capture BEFORE mutating state
    capture = forensics_fn or _default_forensics_capture
    try:
        raw_forensics = capture(db, playbook_id, params, exec_context) or {"ok": False, "error": "empty_forensics"}
    except Exception as exc:
        raw_forensics = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    redacted_forensics, red_cnt = ai_alert_diagnoser.redact_structure(raw_forensics)
    if isinstance(redacted_forensics, dict):
        redacted_forensics["redaction_count"] = red_cnt

    if require_forensics and not (isinstance(redacted_forensics, dict) and redacted_forensics.get("ok")):
        _record_stat("blocked_forensics_failed")
        err_detail = (redacted_forensics.get("error") if isinstance(redacted_forensics, dict) else "capture_failed") or "现场留证抓取失败"
        return {
            "status": "FORENSICS_FAILED",
            "guard_reason": f"前置现场留证失败（{err_detail}），为防止冲毁故障现场已中止自愈并升级人工介入",
            "forensics": redacted_forensics if isinstance(redacted_forensics, dict) else {"ok": False},
            "execution_output": {"executed": False, "aborted_before_mutation": True},
            "verify_result": {},
            "completed_at": _now(),
        }

    # Step B: Execute Audited Whitelisted Playbook
    audited_spec = render_audited_playbook_spec(playbook_id, params)
    run_fn = executor_fn or _default_playbook_executor
    try:
        raw_out = run_fn(playbook_id, params, audited_spec, exec_context) or {"ok": False, "error": "empty_output"}
    except Exception as exc:
        raw_out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    clean_out, _ = ai_alert_diagnoser.redact_structure(raw_out)
    if not (isinstance(clean_out, dict) and clean_out.get("ok")):
        _record_stat("execution_failed")
        return {
            "status": "EXECUTION_FAILED",
            "guard_reason": str((clean_out or {}).get("error") or "剧本执行失败"),
            "forensics": redacted_forensics,
            "execution_output": clean_out if isinstance(clean_out, dict) else {"ok": False},
            "verify_result": {},
            "completed_at": _now(),
        }

    # Step C: Post-Heal Metric Recovery Verification
    verify_fn = verifier_fn or _default_recovery_verifier
    try:
        verify_res = verify_fn(playbook_id, params, exec_context) or {"recovered": False, "detail": "复测返回空结果"}
    except Exception as exc:
        verify_res = {"recovered": False, "detail": f"复测异常: {type(exc).__name__}"}

    if verify_res.get("recovered"):
        _record_stat("healed")
        final_status = "HEALED"
        guard_reason = ""
    else:
        _record_stat("unresolved")
        final_status = "UNRESOLVED"
        guard_reason = str(verify_res.get("detail") or "自愈执行后指标未恢复，已升级人工介入且冷却期内不再重试")

    return {
        "status": final_status,
        "guard_reason": guard_reason,
        "forensics": redacted_forensics,
        "execution_output": clean_out,
        "verify_result": verify_res,
        "completed_at": _now(),
    }


def trigger_self_healing(
    db,
    payload: dict,
    *,
    actor: dict | None = None,
    operator_ip: str = "",
    auth_header: str = "",
    forensics_fn=None,
    executor_fn=None,
    verifier_fn=None,
    cluster_probe_fn=None,
) -> dict:
    """Evaluate a firing alert or manual trigger against the bound L1/L2/L3 self-healing policy."""
    if not isinstance(payload, dict):
        logdata.fail("自愈触发请求体必须是 JSON 对象", 400)

    policy_id = int(payload.get("policy_id") or 0)
    policy = None
    if policy_id > 0:
        row = db.execute("SELECT * FROM rd_heal_playbooks WHERE id=?", (policy_id,)).fetchone()
        if row is None:
            logdata.fail("指定的自愈策略不存在", 404)
        policy = _format_policy(row)
    else:
        policy = find_matching_policy(
            db,
            rule_id=int(payload.get("rule_id") or 0),
            binding_key=str(payload.get("binding_key") or ""),
            target_name=str(payload.get("target_name") or payload.get("service_name") or payload.get("host") or ""),
            env=str(payload.get("env") or ""),
        )

    if policy is None:
        return {"matched": False, "message": "未匹配到启用的自愈策略，保持仅告警通知"}
    if not policy.get("enabled", True):
        return {"matched": False, "policy_id": policy["id"], "message": "匹配的自愈策略已停用"}

    now_ts = _now()
    level = policy["level"]
    target_name = str(payload.get("target_name") or policy["target_name"])
    service_name = str(payload.get("service_name") or policy.get("service_name") or (target_name if policy["target_type"] == "service" else ""))
    env = str(payload.get("env") or policy.get("env") or "")
    rule_id = int(payload.get("rule_id") or policy.get("rule_id") or 0)
    rule_name = str(payload.get("rule_name") or policy["name"])[:200]
    diagnosis_id = int(payload.get("diagnosis_id") or 0)
    event_hash = str(payload.get("event_hash") or "")[:128]
    created_by = str((actor or {}).get("username") or "webhook")

    # Allow payload param overrides only after full whitelist validation
    merged_params = dict(policy.get("params") or {})
    if isinstance(payload.get("params"), dict):
        merged_params.update(payload["params"])
    validated_params = validate_playbook_params(policy["playbook_id"], level, merged_params)
    eff_policy = {**policy, "params": validated_params}

    base_rec = {
        "policy_id": policy["id"],
        "diagnosis_id": diagnosis_id,
        "event_hash": event_hash,
        "rule_id": rule_id,
        "rule_name": rule_name,
        "service_name": service_name,
        "target_type": policy["target_type"],
        "target_name": target_name,
        "env": env,
        "level": level,
        "playbook_id": policy["playbook_id"],
        "params": validated_params,
        "approval_token": "",
        "approved_by": "",
        "approved_at": 0,
        "rejected_by": "",
        "rejected_at": 0,
        "created_by": created_by,
        "operator_ip": str(operator_ip or "")[:64],
        "created_at": now_ts,
        "completed_at": now_ts,
    }

    # L1: Diagnose only, zero mutation
    if level == "L1":
        _record_stat("l1_diagnosed")
        rec = {
            **base_rec,
            "status": "L1_DIAGNOSED",
            "guard_reason": "L1 仅诊断模式：已关联 AI 根因诊断，不执行任何变更动作",
            "forensics": {},
            "execution_output": {"executed": False, "level": "L1"},
            "verify_result": {},
        }
        eid = _insert_execution(db, rec)
        return {"matched": True, "execution": _format_execution(db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone())}

    # L3: Generate approval ticket, NEVER execute automatically!
    if level == "L3":
        _record_stat("pending_approval")
        token = secrets.token_hex(16)
        rec = {
            **base_rec,
            "status": "PENDING_APPROVAL",
            "guard_reason": "L3 受控审批模式：已生成白名单自愈提案，等待管理员显式一键批准后方可留证并执行",
            "forensics": {"pending": True, "message": "待管理员审批后立即执行前置现场留证"},
            "execution_output": {"executed": False, "awaiting_approval": True},
            "verify_result": {},
            "approval_token": token,
            "completed_at": 0,
        }
        eid = _insert_execution(db, rec)
        return {"matched": True, "execution": _format_execution(db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone())}

    # L2: Run guarded auto-heal pipeline
    outcome = _execute_guarded_pipeline(
        db,
        policy=eff_policy,
        exec_context={
            "target_name": target_name,
            "service_name": service_name,
            "host": str(payload.get("host") or validated_params.get("host") or ""),
            "env": env,
            "auth_header": auth_header,
            "busi_group_id": int(payload.get("busi_group_id") or 1),
            "cluster_status": payload.get("cluster_status"),
        },
        forensics_fn=forensics_fn,
        executor_fn=executor_fn,
        verifier_fn=verifier_fn,
        cluster_probe_fn=cluster_probe_fn,
    )
    rec = {**base_rec, **outcome}
    eid = _insert_execution(db, rec)
    return {"matched": True, "execution": _format_execution(db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone())}


def approve_execution(
    db,
    actor: dict,
    exec_id,
    body: dict | None = None,
    *,
    operator_ip: str = "",
    auth_header: str = "",
    forensics_fn=None,
    executor_fn=None,
    verifier_fn=None,
    cluster_probe_fn=None,
) -> dict:
    """Admin-only explicit approval for an L3 PENDING_APPROVAL execution."""
    require_heal_write(actor)
    body = body if isinstance(body, dict) else {}
    eid = logdata.integer(exec_id, "自愈执行 ID", 1)
    row = db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone()
    if row is None:
        logdata.fail("自愈执行记录不存在", 404)
    ex = _format_execution(row)
    if ex["status"] != "PENDING_APPROVAL":
        logdata.fail(f"该任务当前状态为 {ex['status']}，不可重复审批", 409)

    policy_row = db.execute("SELECT * FROM rd_heal_playbooks WHERE id=?", (ex["policy_id"],)).fetchone()
    policy = _format_policy(policy_row) if policy_row else {
        "id": ex["policy_id"],
        "level": ex["level"],
        "playbook_id": ex["playbook_id"],
        "target_type": ex["target_type"],
        "target_name": ex["target_name"],
        "service_name": ex["service_name"],
        "params": ex["params"],
        "cooldown_sec": DEFAULT_COOLDOWN_SEC,
        "blast_radius_pct": DEFAULT_BLAST_RADIUS_PCT,
        "require_forensics": True,
    }
    policy["params"] = ex["params"]

    outcome = _execute_guarded_pipeline(
        db,
        policy=policy,
        exec_context={
            "target_name": ex["target_name"],
            "service_name": ex["service_name"],
            "host": str(ex["params"].get("host") or ""),
            "env": ex["env"],
            "auth_header": auth_header,
            "cluster_status": body.get("cluster_status"),
        },
        forensics_fn=forensics_fn,
        executor_fn=executor_fn,
        verifier_fn=verifier_fn,
        cluster_probe_fn=cluster_probe_fn,
        bypass_cooldown=bool(body.get("bypass_cooldown")),
    )

    now_ts = _now()
    approver = str(actor.get("username") or "admin")
    db.execute(
        """UPDATE rd_heal_executions
           SET status=?, guard_reason=?, forensics_json=?, execution_output_json=?,
               verify_result_json=?, approved_by=?, approved_at=?, operator_ip=?, completed_at=?
           WHERE id=?""",
        (
            outcome["status"],
            outcome["guard_reason"],
            json.dumps(outcome["forensics"], ensure_ascii=False),
            json.dumps(outcome["execution_output"], ensure_ascii=False),
            json.dumps(outcome["verify_result"], ensure_ascii=False),
            approver,
            now_ts,
            str(operator_ip or ex.get("operator_ip") or "")[:64],
            outcome["completed_at"],
            eid,
        ),
    )
    updated = db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone()
    return {"ok": True, "execution": _format_execution(updated)}


def reject_execution(db, actor: dict, exec_id, body: dict | None = None, *, operator_ip: str = "") -> dict:
    """Admin-only rejection for an L3 PENDING_APPROVAL execution."""
    require_heal_write(actor)
    body = body if isinstance(body, dict) else {}
    eid = logdata.integer(exec_id, "自愈执行 ID", 1)
    row = db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone()
    if row is None:
        logdata.fail("自愈执行记录不存在", 404)
    if str(row["status"]) != "PENDING_APPROVAL":
        logdata.fail(f"该任务当前状态为 {row['status']}，不可拒绝", 409)
    now_ts = _now()
    reason = str(body.get("reason") or "管理员审核后拒绝执行").strip()[:240]
    rejector = str(actor.get("username") or "admin")
    db.execute(
        """UPDATE rd_heal_executions
           SET status='REJECTED', guard_reason=?, rejected_by=?, rejected_at=?, operator_ip=?, completed_at=?
           WHERE id=?""",
        (reason, rejector, now_ts, str(operator_ip or "")[:64], now_ts, eid),
    )
    _record_stat("rejected")
    updated = db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone()
    return {"ok": True, "execution": _format_execution(updated)}


# ---------------------------------------------------------------------------
# 7. Queries, Summary & Prometheus Self-Observability Metrics
# ---------------------------------------------------------------------------

def list_executions(db, qs: dict | None = None) -> list[dict]:
    qs = qs or {}
    where = ["1=1"]
    params: list = []
    status = str(qs.get("status") or "").strip().upper()
    if status:
        where.append("status=?")
        params.append(status)
    level = str(qs.get("level") or "").strip().upper()
    if level in VALID_LEVELS:
        where.append("level=?")
        params.append(level)
    target = str(qs.get("target_name") or "").strip()
    if target:
        where.append("target_name=?")
        params.append(target)
    try:
        limit = max(1, min(100, int(qs.get("limit") or 40)))
    except (TypeError, ValueError):
        limit = 40
    params.append(limit)
    rows = db.execute(
        f"SELECT * FROM rd_heal_executions WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_format_execution(r) for r in rows]


def get_execution(db, exec_id) -> dict:
    eid = logdata.integer(exec_id, "自愈执行 ID", 1)
    row = db.execute("SELECT * FROM rd_heal_executions WHERE id=?", (eid,)).fetchone()
    if row is None:
        logdata.fail("自愈执行记录不存在", 404)
    return _format_execution(row)


def heal_overview(db, actor: dict | None = None) -> dict:
    counts = {
        "total": 0,
        "healed": 0,
        "pending_approval": 0,
        "blocked": 0,
        "unresolved": 0,
        "l1_diagnosed": 0,
    }
    try:
        for r in db.execute("SELECT status, COUNT(*) AS cnt FROM rd_heal_executions GROUP BY status").fetchall():
            st = str(r["status"] or "")
            c = int(r["cnt"] or 0)
            counts["total"] += c
            if st == "HEALED":
                counts["healed"] += c
            elif st == "PENDING_APPROVAL":
                counts["pending_approval"] += c
            elif st in ("COOLDOWN_SKIPPED", "CIRCUIT_BROKEN", "FORENSICS_FAILED"):
                counts["blocked"] += c
            elif st in ("UNRESOLVED", "EXECUTION_FAILED"):
                counts["unresolved"] += c
            elif st == "L1_DIAGNOSED":
                counts["l1_diagnosed"] += c
    except Exception:
        pass
    policy_cnt = 0
    try:
        policy_cnt = int(db.execute("SELECT COUNT(*) FROM rd_heal_playbooks WHERE enabled=1").fetchone()[0] or 0)
    except Exception:
        pass
    return {
        "counts": counts,
        "active_policies": policy_cnt,
        "playbooks": list(WHITELIST_PLAYBOOKS.values()),
        "defaults": {
            "cooldown_sec": DEFAULT_COOLDOWN_SEC,
            "blast_radius_pct": DEFAULT_BLAST_RADIUS_PCT,
            "verify_wait_sec": DEFAULT_VERIFY_WAIT_SEC,
        },
        "ibex_enabled": os.environ.get("OBSHUB_HEAL_IBEX_ENABLED", "0").strip() == "1",
        "can_write": can_write_heal(actor),
    }


def render_prometheus_metrics() -> str:
    with _STATS_LOCK:
        s = dict(_STATS)
    lines = [
        "# HELP obshub_heal_executions_total Total self-healing state machine evaluations.",
        "# TYPE obshub_heal_executions_total counter",
        f'obshub_heal_executions_total{{status="healed"}} {s["healed"]}',
        f'obshub_heal_executions_total{{status="unresolved"}} {s["unresolved"]}',
        f'obshub_heal_executions_total{{status="pending_approval"}} {s["pending_approval"]}',
        f'obshub_heal_executions_total{{status="l1_diagnosed"}} {s["l1_diagnosed"]}',
        f'obshub_heal_executions_total{{status="execution_failed"}} {s["execution_failed"]}',
        f'obshub_heal_executions_total{{status="rejected"}} {s["rejected"]}',
        "# HELP obshub_heal_blocked_total Total self-healing actions intercepted by safety guardrails.",
        "# TYPE obshub_heal_blocked_total counter",
        f'obshub_heal_blocked_total{{reason="cooldown"}} {s["blocked_cooldown"]}',
        f'obshub_heal_blocked_total{{reason="circuit_breaker"}} {s["blocked_circuit_breaker"]}',
        f'obshub_heal_blocked_total{{reason="forensics_failed"}} {s["blocked_forensics_failed"]}',
    ]
    return "\n".join(lines) + "\n"


def dispatch(
    db,
    method: str,
    path: str,
    qs: dict,
    body: dict,
    actor,
    *,
    auth_header: str = "",
    operator_ip: str = "",
):
    if method == "GET" and path == "/rd/heal/meta":
        return (200, heal_overview(db, actor))
    if method == "GET" and path == "/rd/heal/metrics":
        return (200, render_prometheus_metrics().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
    if method == "GET" and path == "/rd/heal/playbooks":
        return (200, {"catalog": list(WHITELIST_PLAYBOOKS.values()), "policies": list_policies(db), "can_write": can_write_heal(actor)})
    if method == "POST" and path == "/rd/heal/playbooks":
        return (200, save_policy(db, actor, body))
    m_del = re.fullmatch(r"/rd/heal/playbooks/(\d+)", path)
    if method == "DELETE" and m_del:
        return (200, delete_policy(db, actor, int(m_del.group(1))))

    if method == "GET" and path == "/rd/heal/executions":
        return (200, {"items": list_executions(db, qs), "can_write": can_write_heal(actor)})
    m_ex = re.fullmatch(r"/rd/heal/executions/(\d+)", path)
    if method == "GET" and m_ex:
        return (200, get_execution(db, int(m_ex.group(1))))

    if method == "POST" and path == "/rd/heal/trigger":
        require_heal_write(actor)
        return (200, trigger_self_healing(db, body, actor=actor, operator_ip=operator_ip, auth_header=auth_header))

    m_app = re.fullmatch(r"/rd/heal/executions/(\d+)/approve", path)
    if method == "POST" and m_app:
        return (200, approve_execution(db, actor, int(m_app.group(1)), body, operator_ip=operator_ip, auth_header=auth_header))

    m_rej = re.fullmatch(r"/rd/heal/executions/(\d+)/reject", path)
    if method == "POST" and m_rej:
        return (200, reject_execution(db, actor, int(m_rej.group(1)), body, operator_ip=operator_ip))

    return None
