"""ObsHub Cockpit BFF v0.3.0 -> v0.4.13 — 4-Layer Observability Aggregation Layer.

Aggregates real-time telemetry with short-lived in-memory caching (SWR-style) for:
  1. Overview (KPIs, Actionable Risk Center, Business Group Summary, Active Alerts)
  2. Business (Business App Services, CDN/ESA Probes, SSL Expiry)
  3. Infrastructure (Hosts CPU/iowait/Mem/Disk / & /data, TCP states, Net bandwidth, Top processes)
  4. Middleware (Nginx, Nacos, Redis, RocketMQ, Kafka, MySQL, ES, Qdrant with fd_limit & uptime)
  5. v0.4.11 ~ v0.4.13: SSL 域名自动推荐/快速加入拨测/连通性预检（HEAD + 405->GET 回退）、<3 天临期证书徽标聚合、
     已删除探针 600s Tombstone 瞬时屏蔽与 CDN 多边缘 IP（remote_addr）PromQL avg by / max by 聚合。
"""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import requests
    from requests.adapters import HTTPAdapter
except Exception:
    requests = None  # type: ignore

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict]] = {}
_KEY_LOCKS: dict[str, threading.Lock] = {}
CACHE_TTL_SEC = 22.0
CACHE_TTL_ALERTS_LIVE = 10.0

_TOMBSTONE_LOCK = threading.Lock()
_DELETED_PROBE_TOMBSTONES: dict[tuple[str, str], float] = {}
_DELETED_PROBE_HOSTS: dict[str, float] = {}
_PROBE_TOMBSTONE_TTL_SEC = 600.0


def _norm_probe_target(target: str) -> str:
    return str(target or "").strip().rstrip("/").lower()


def mark_probe_deleted(host: str, targets: list[str] | tuple[str, ...]) -> None:
    """Record deleted managed probe targets (10m TTL > VM 5m lookback) & clear overview cache."""
    now = time.time()
    h = str(host or "*").strip() or "*"
    with _TOMBSTONE_LOCK:
        for t in (targets or []):
            nt = _norm_probe_target(t)
            if nt:
                _DELETED_PROBE_TOMBSTONES[(h, nt)] = now
        if h != "*":
            _DELETED_PROBE_HOSTS[h] = now
    with _CACHE_LOCK:
        _CACHE.clear()


def clear_probe_deleted(host: str, targets: list[str] | tuple[str, ...]) -> None:
    """Remove tombstones when a deleted probe target is re-created and clear overview cache."""
    h = str(host or "*").strip() or "*"
    with _TOMBSTONE_LOCK:
        for t in (targets or []):
            nt = _norm_probe_target(t)
            if nt:
                _DELETED_PROBE_TOMBSTONES.pop((h, nt), None)
                _DELETED_PROBE_TOMBSTONES.pop(("*", nt), None)
        _DELETED_PROBE_HOSTS.pop(h, None)
    with _CACHE_LOCK:
        _CACHE.clear()


def _is_probe_tombstoned(host: str, target: str) -> bool:
    nt = _norm_probe_target(target)
    if not nt:
        return False
    h = str(host or "").strip()
    now = time.time()
    with _TOMBSTONE_LOCK:
        expired = [k for k, ts in _DELETED_PROBE_TOMBSTONES.items() if (now - ts) >= _PROBE_TOMBSTONE_TTL_SEC]
        for k in expired:
            _DELETED_PROBE_TOMBSTONES.pop(k, None)
        for key in ((h, nt), ("*", nt)):
            ts = _DELETED_PROBE_TOMBSTONES.get(key)
            if ts is not None and (now - ts) < _PROBE_TOMBSTONE_TTL_SEC:
                return True
    return False


def is_host_probe_tombstoned(host: str) -> bool:
    h = str(host or "").strip()
    if not h:
        return False
    now = time.time()
    with _TOMBSTONE_LOCK:
        ts = _DELETED_PROBE_HOSTS.get(h)
        if ts is not None and (now - ts) < _PROBE_TOMBSTONE_TTL_SEC:
            return True
        if ts is not None:
            _DELETED_PROBE_HOSTS.pop(h, None)
    return False

def _resolve_vm_pool_size() -> int:
    raw = os.environ.get("OBSHUB_VM_POOL_SIZE", "12").strip()
    try:
        val = int(raw)
    except ValueError:
        return 12
    if val <= 0:
        return 12
    return max(2, min(val, 32))


_VM_POOL = ThreadPoolExecutor(max_workers=_resolve_vm_pool_size())

if requests is not None:
    _HTTP_SESSION = requests.Session()
    _adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
    _HTTP_SESSION.mount("http://", _adapter)
    _HTTP_SESSION.mount("https://", _adapter)
else:
    _HTTP_SESSION = None

_ENV_SAFE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}\Z")


def _normalize_env(env: str, default: str = "prod") -> str:
    e = (env or default).strip().lower()
    if e in ("", "all", "*"):
        return "all"
    if not _ENV_SAFE_RE.match(e):
        return default
    return e


def _cached_compute(cache_key: str, force: bool, compute_fn, ttl_sec: float = CACHE_TTL_SEC):
    """Single-flight cached computation preventing concurrent cache-miss stampedes."""
    now = time.time()
    if not force:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached and (now - cached[0]) < ttl_sec:
                payload = dict(cached[1])
                payload["cached"] = True
                return payload
            key_lock = _KEY_LOCKS.setdefault(cache_key, threading.Lock())
    else:
        with _CACHE_LOCK:
            key_lock = _KEY_LOCKS.setdefault(cache_key, threading.Lock())

    with key_lock:
        if not force:
            now2 = time.time()
            with _CACHE_LOCK:
                cached = _CACHE.get(cache_key)
                if cached and (now2 - cached[0]) < ttl_sec:
                    payload = dict(cached[1])
                    payload["cached"] = True
                    return payload
        result = compute_fn()
        ts = time.time()
        with _CACHE_LOCK:
            if len(_CACHE) > 96:
                expired = [k for k, (t, _) in _CACHE.items() if (ts - t) >= max(ttl_sec, CACHE_TTL_SEC) * 2]
                for k in expired:
                    _CACHE.pop(k, None)
            _CACHE[cache_key] = (ts, result)
        return result

RANGE_SPECS = {
    "15m": (15 * 60, 30),
    "1h": (60 * 60, 60),
    "6h": (6 * 3600, 300),
    "24h": (24 * 3600, 900),
}
PROBE_WINDOWS = ("1m", "3m", "5m", "15m")

_SSL_LINE_RE = re.compile(r'^obshub_ssl_cert_days_left\{([^}]*)\}\s+(-?\d+(?:\.\d+)?)')
_SSL_LABEL_RE = re.compile(r'(\w+)="((?:\\.|[^"\\])*)"')

_MW_KEYWORDS = (
    ("nginx", "网关代理"),
    ("nacos", "注册与配置中心"),
    ("xxl-job", "任务调度"),
    ("redis", "缓存服务"),
    ("rocketmq", "消息队列"),
    ("kafka", "消息队列"),
    ("mysql", "关系型数据库"),
    ("postgres", "关系型数据库"),
    ("elasticsearch", "搜索引擎"),
    ("qdrant", "向量数据库"),
    ("jenkins", "研发平台"),
    ("nexus", "研发平台"),
    ("confluence", "研发平台"),
)


def _vm_base_url() -> str:
    explicit = os.environ.get("OBSHUB_VM_QUERY_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    write_url = os.environ.get("YXL_VM_WRITE_URL", "http://victoriametrics:8428/api/v1/write").strip()
    if "/api/v1/write" in write_url:
        return write_url.split("/api/v1/write", 1)[0].rstrip("/")
    return write_url.rstrip("/")


def _n9e_base_url() -> str:
    return os.environ.get("N9E_BASE_URL", "http://obshub-n9e:17000").strip().rstrip("/")


def _ssl_base_url() -> str:
    return os.environ.get("OBSHUB_SSL_URL", "http://obshub-ssl-monitor:19690").strip().rstrip("/")


def _http_get_json(url: str, headers: dict | None = None, timeout: float = 4.0) -> dict | None:
    if _HTTP_SESSION is not None:
        try:
            resp = _HTTP_SESSION.get(url, headers=headers or {}, timeout=timeout)
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception:
            return None
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _http_get_text(url: str, timeout: float = 3.0) -> str | None:
    if _HTTP_SESSION is not None:
        try:
            resp = _HTTP_SESSION.get(url, timeout=timeout)
            if resp.status_code != 200:
                return None
            return resp.text
        except Exception:
            return None
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def _vm_auth_headers() -> dict[str, str]:
    user = os.environ.get("OBSHUB_VM_USER", "").strip()
    pwd = os.environ.get("OBSHUB_VM_PASS", "")
    if not user:
        return {}
    import base64
    tok = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {tok}"}


def _vm_query(promql: str) -> list[dict]:
    qs = urllib.parse.urlencode({"query": promql})
    data = _http_get_json(f"{_vm_base_url()}/api/v1/query?{qs}", headers=_vm_auth_headers(), timeout=4.0)
    if not data or data.get("status") != "success":
        return []
    return data.get("data", {}).get("result") or []


def _vm_query_range(promql: str, duration_sec: int, step_sec: int) -> list[dict]:
    end = int(time.time())
    start = end - duration_sec
    qs = urllib.parse.urlencode({
        "query": promql,
        "start": str(start),
        "end": str(end),
        "step": str(step_sec),
    })
    data = _http_get_json(f"{_vm_base_url()}/api/v1/query_range?{qs}", headers=_vm_auth_headers(), timeout=5.0)
    if not data or data.get("status") != "success":
        return []
    return data.get("data", {}).get("result") or []


def _env_matcher(env: str) -> str:
    e = (env or "prod").strip().lower()
    if e in ("", "all", "*"):
        return ""
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", e):
        return 'env="prod"'
    return f'env="{e}"'


def _with_matcher(metric: str, extra: str = "", env_sel: str = "") -> str:
    parts = [p for p in (env_sel, extra) if p]
    return f"{metric}{{{','.join(parts)}}}" if parts else metric


def _safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val)
    except Exception:
        return default


def _classify_middleware(svc: dict) -> tuple[bool, str]:
    name_l = (svc.get("service") or "").lower()
    for kw, kind in _MW_KEYWORDS:
        if kw in name_l:
            return True, kind
    if svc.get("layer") == "middleware" or svc.get("project") == "infrastructure":
        return True, "基础设施组件"
    return False, ""


def _fetch_ssl_summary() -> dict:
    raw = _http_get_text(f"{_ssl_base_url()}/metrics", timeout=2.5)
    if not raw:
        return {"total": 0, "expired": 0, "expiring": 0, "ok": 0, "urgent": [], "available": False}
    certs = []
    for line in raw.splitlines():
        m = _SSL_LINE_RE.match(line.strip())
        if not m:
            continue
        labels = {k: v for k, v in _SSL_LABEL_RE.findall(m.group(1))}
        days = int(float(m.group(2)))
        certs.append({
            "name": labels.get("name") or labels.get("domain") or "unknown",
            "domain": labels.get("domain") or "",
            "days_left": days,
        })
    expired = sum(1 for c in certs if c["days_left"] <= 0)
    expiring = sum(1 for c in certs if 0 < c["days_left"] <= 30)
    urgent = sorted([c for c in certs if c["days_left"] <= 30], key=lambda x: x["days_left"])
    return {
        "total": len(certs),
        "expired": expired,
        "expiring": expiring,
        "ok": max(0, len(certs) - expired - expiring),
        "urgent": urgent,
        "certs": certs,
        "available": True,
    }


_SSL_3D_CACHE_LOCK = threading.Lock()
_SSL_3D_CACHE: tuple[float, dict] | None = None
_SSL_3D_TTL_SEC = 30.0


def _fetch_ssl_summary_cached(force: bool = False) -> dict:
    """30s cached SSL summary for lightweight sidebar <3d alert badge without extra load."""
    global _SSL_3D_CACHE
    now = time.time()
    if not force:
        with _SSL_3D_CACHE_LOCK:
            if _SSL_3D_CACHE and (now - _SSL_3D_CACHE[0]) < _SSL_3D_TTL_SEC:
                return _SSL_3D_CACHE[1]
    res = _fetch_ssl_summary()
    with _SSL_3D_CACHE_LOCK:
        _SSL_3D_CACHE = (time.time(), res)
    return res


def _fetch_n9e_alerts(auth_header: str) -> dict:
    if not auth_header:
        return {"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": False}
    headers = {"Authorization": auth_header, "Accept": "application/json"}
    data = _http_get_json(f"{_n9e_base_url()}/api/n9e/alert-cur-events/list?p=1&limit=30", headers=headers, timeout=3.0)
    if not data or data.get("err"):
        return {"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": False}
    dat = data.get("dat") or {}
    events = dat.get("list") if isinstance(dat, dict) else (dat if isinstance(dat, list) else [])
    total = int(dat.get("total", len(events))) if isinstance(dat, dict) else len(events)
    p1 = p2 = p3 = 0
    items = []
    for ev in events:
        sev = int(ev.get("severity") or 3)
        if sev == 1:
            p1 += 1
        elif sev == 2:
            p2 += 1
        else:
            p3 += 1
        items.append({
            "id": ev.get("id"),
            "rule_name": ev.get("rule_name") or "未命名告警",
            "severity": sev,
            "target_ident": ev.get("target_ident") or "",
            "target_note": ev.get("target_note") or "",
            "trigger_value": ev.get("trigger_value") or "",
            "trigger_time": int(ev.get("trigger_time") or 0),
            "group_name": ev.get("group_name") or "",
            "tags": ev.get("tags") or [],
        })
    return {"total": total, "p1": p1, "p2": p2, "p3": p3, "items": items[:20], "available": True}


def _fetch_n9e_targets(auth_header: str) -> dict[str, dict]:
    if not auth_header:
        return {}
    headers = {"Authorization": auth_header, "Accept": "application/json"}
    data = _http_get_json(f"{_n9e_base_url()}/api/n9e/targets?p=1&limit=200", headers=headers, timeout=3.0)
    if not data or data.get("err"):
        return {}
    dat = data.get("dat") or {}
    rows = dat.get("list") if isinstance(dat, dict) else (dat if isinstance(dat, list) else [])
    out = {}
    for row in rows:
        ident = row.get("ident")
        if ident:
            out[ident] = {
                "ip": row.get("host_ip") or "",
                "note": row.get("note") or "",
                "os": row.get("os") or "",
                "cpu_num": int(row.get("cpu_num") or 0),
                "target_up": int(row.get("target_up") or 0),
                "group_objs": [g.get("name") for g in (row.get("group_objs") or []) if g.get("name")],
            }
    return out


def _build_series_list(raw_series: list[dict], label_key: str = "agent_hostname") -> list[dict]:
    out = []
    for s in raw_series:
        name = (s.get("metric") or {}).get(label_key) or "unknown"
        pts = [[int(ts) * 1000, round(_safe_float(v), 2)] for ts, v in (s.get("values") or [])]
        if pts:
            out.append({"name": name, "points": pts})
    out.sort(key=lambda x: x["name"])
    return out


def get_overview(env: str, range_key: str, auth_header: str, force: bool = False, probe_window: str = "3m") -> dict:
    env_norm = _normalize_env(env, "prod")
    rng = range_key if range_key in RANGE_SPECS else "1h"
    pw = probe_window if probe_window in PROBE_WINDOWS else "3m"
    duration_sec, step_sec = RANGE_SPECS[rng]
    cache_key = f"{env_norm}:{rng}:{pw}"
    return _cached_compute(
        cache_key,
        force,
        lambda: _compute_overview(env_norm, rng, pw, auth_header, duration_sec, step_sec),
    )


def _compute_overview(env_norm: str, rng: str, pw: str, auth_header: str, duration_sec: int, step_sec: int) -> dict:
    now = time.time()

    env_sel = _env_matcher(env_norm)
    q_cpu = "100 - " + _with_matcher("cpu_usage_idle", 'cpu="cpu-total"', env_sel)
    q_iowait = _with_matcher("cpu_usage_iowait", 'cpu="cpu-total"', env_sel)
    q_mem = "100 - " + _with_matcher("mem_available_percent", "", env_sel)
    q_disk_all = _with_matcher("disk_used_percent", 'path=~"/|/data"', env_sel)
    q_load = _with_matcher("system_load5", "", env_sel)
    q_ncpu = _with_matcher("system_n_cpus", "", env_sel)
    q_uptime = _with_matcher("system_uptime", "", env_sel)
    q_tcp_est = _with_matcher("netstat_tcp_established", "", env_sel)
    q_tcp_cw = _with_matcher("netstat_tcp_close_wait", "", env_sel)
    q_net_rx = "sum by (agent_hostname) (rate(" + _with_matcher("net_bytes_recv", 'interface!~"lo|cali.*|veth.*|docker.*|br-.*"', env_sel) + "[2m])) / 1024"
    q_net_tx = "sum by (agent_hostname) (rate(" + _with_matcher("net_bytes_sent", 'interface!~"lo|cali.*|veth.*|docker.*|br-.*"', env_sel) + "[2m])) / 1024"

    q_proc_cnt = _with_matcher("procstat_lookup_count", "", env_sel)
    q_proc_cpu = _with_matcher("procstat_cpu_usage_total", "", env_sel)
    q_proc_mem = _with_matcher("procstat_mem_usage_total", "", env_sel)
    q_proc_fds = _with_matcher("procstat_num_fds_total", "", env_sel)
    q_proc_fd_lim = _with_matcher("procstat_rlimit_num_fds_soft_minimum", "", env_sel)
    q_proc_thr = _with_matcher("procstat_num_threads_total", "", env_sel)
    q_proc_up = _with_matcher("procstat_uptime_minimum", "", env_sel)

    _probe_grp = "agent_hostname, target, probe, probe_name, compare_group, category"
    q_http_rt = f"avg by ({_probe_grp}) (" + _with_matcher("http_response_response_time", "", env_sel) + ")"
    q_http_avg3m = f"avg by ({_probe_grp}) (avg_over_time(" + _with_matcher("http_response_response_time", "", env_sel) + f"[{pw}])) * 1000"
    q_http_max3m = f"max by ({_probe_grp}) (max_over_time(" + _with_matcher("http_response_response_time", "", env_sel) + f"[{pw}])) * 1000"
    q_http_rc = f"max by ({_probe_grp}) (" + _with_matcher("http_response_result_code", "", env_sel) + ")"
    q_http_sc = f"max by ({_probe_grp}) (" + _with_matcher("http_response_response_code", "", env_sel) + ")"
    q_http_fail3m = f"max by ({_probe_grp}) (max_over_time(" + _with_matcher("http_response_result_code", "", env_sel) + f"[{pw}]))"
    q_http_rt_rng = f"avg by ({_probe_grp}) (" + _with_matcher("http_response_response_time", "", env_sel) + ") * 1000"
    q_http_dns_rng = "avg(" + _with_matcher("http_response_dns_time", "", env_sel) + ") * 1000"
    q_http_tcp_rng = "avg(" + _with_matcher("http_response_connect_time", "", env_sel) + ") * 1000"
    q_http_tls_rng = "avg(" + _with_matcher("http_response_tls_time", "", env_sel) + ") * 1000"
    q_http_ttfb_rng = "avg(" + _with_matcher("http_response_first_response_time", "", env_sel) + ") * 1000"

    q_nginx_active = "sum(" + _with_matcher("nginx_active", "", env_sel) + ")"
    q_nginx_waiting = "sum(" + _with_matcher("nginx_waiting", "", env_sel) + ")"
    q_nginx_writing = "sum(" + _with_matcher("nginx_writing", "", env_sel) + ")"
    q_nginx_rps = "sum(rate(" + _with_matcher("nginx_requests", "", env_sel) + "[2m]))"

    q_redis_ops = "sum(" + _with_matcher("redis_instantaneous_ops_per_sec", "", env_sel) + ")"
    q_redis_clients = "sum(" + _with_matcher("redis_connected_clients", "", env_sel) + ")"
    q_redis_mem = "sum(" + _with_matcher("redis_used_memory", "", env_sel) + ") / 1048576"
    q_redis_hit = "avg(" + _with_matcher("redis_keyspace_hitrate", "", env_sel) + ") * 100"

    q_java_cpu_rng = _with_matcher("procstat_cpu_usage_total", 'layer="java"', env_sel)
    q_java_mem_rng = _with_matcher("procstat_mem_usage_total", 'layer="java"', env_sel)
    q_java_thr_rng = _with_matcher("procstat_num_threads_total", 'layer="java"', env_sel)

    with nullcontext(_VM_POOL) as pool:
        f_cpu = pool.submit(_vm_query, q_cpu)
        f_iowait = pool.submit(_vm_query, q_iowait)
        f_mem = pool.submit(_vm_query, q_mem)
        f_disk = pool.submit(_vm_query, q_disk_all)
        f_load = pool.submit(_vm_query, q_load)
        f_ncpu = pool.submit(_vm_query, q_ncpu)
        f_uptime = pool.submit(_vm_query, q_uptime)
        f_tcp_est = pool.submit(_vm_query, q_tcp_est)
        f_tcp_cw = pool.submit(_vm_query, q_tcp_cw)

        f_cpu_rng = pool.submit(_vm_query_range, q_cpu, duration_sec, step_sec)
        f_mem_rng = pool.submit(_vm_query_range, q_mem, duration_sec, step_sec)
        f_net_rx_rng = pool.submit(_vm_query_range, q_net_rx, duration_sec, step_sec)
        f_net_tx_rng = pool.submit(_vm_query_range, q_net_tx, duration_sec, step_sec)

        f_proc_cnt = pool.submit(_vm_query, q_proc_cnt)
        f_proc_cpu = pool.submit(_vm_query, q_proc_cpu)
        f_proc_mem = pool.submit(_vm_query, q_proc_mem)
        f_proc_fds = pool.submit(_vm_query, q_proc_fds)
        f_proc_fd_lim = pool.submit(_vm_query, q_proc_fd_lim)
        f_proc_thr = pool.submit(_vm_query, q_proc_thr)
        f_proc_up = pool.submit(_vm_query, q_proc_up)

        f_http_rt = pool.submit(_vm_query, q_http_rt)
        f_http_avg3m = pool.submit(_vm_query, q_http_avg3m)
        f_http_max3m = pool.submit(_vm_query, q_http_max3m)
        f_http_rc = pool.submit(_vm_query, q_http_rc)
        f_http_sc = pool.submit(_vm_query, q_http_sc)
        f_http_fail3m = pool.submit(_vm_query, q_http_fail3m)
        f_http_rt_rng = pool.submit(_vm_query_range, q_http_rt_rng, duration_sec, step_sec)
        f_http_dns_rng = pool.submit(_vm_query_range, q_http_dns_rng, duration_sec, step_sec)
        f_http_tcp_rng = pool.submit(_vm_query_range, q_http_tcp_rng, duration_sec, step_sec)
        f_http_tls_rng = pool.submit(_vm_query_range, q_http_tls_rng, duration_sec, step_sec)
        f_http_ttfb_rng = pool.submit(_vm_query_range, q_http_ttfb_rng, duration_sec, step_sec)

        f_nginx_active = pool.submit(_vm_query_range, q_nginx_active, duration_sec, step_sec)
        f_nginx_waiting = pool.submit(_vm_query_range, q_nginx_waiting, duration_sec, step_sec)
        f_nginx_writing = pool.submit(_vm_query_range, q_nginx_writing, duration_sec, step_sec)
        f_nginx_rps = pool.submit(_vm_query_range, q_nginx_rps, duration_sec, step_sec)

        f_redis_ops = pool.submit(_vm_query_range, q_redis_ops, duration_sec, step_sec)
        f_redis_clients = pool.submit(_vm_query_range, q_redis_clients, duration_sec, step_sec)
        f_redis_mem = pool.submit(_vm_query_range, q_redis_mem, duration_sec, step_sec)
        f_redis_hit = pool.submit(_vm_query_range, q_redis_hit, duration_sec, step_sec)

        f_java_cpu_rng = pool.submit(_vm_query_range, q_java_cpu_rng, duration_sec, step_sec)
        f_java_mem_rng = pool.submit(_vm_query_range, q_java_mem_rng, duration_sec, step_sec)
        f_java_thr_rng = pool.submit(_vm_query_range, q_java_thr_rng, duration_sec, step_sec)

        f_alerts = pool.submit(_fetch_n9e_alerts, auth_header)
        f_targets = pool.submit(_fetch_n9e_targets, auth_header)
        f_ssl = pool.submit(_fetch_ssl_summary)

        cpu_res = f_cpu.result()
        iowait_res = f_iowait.result()
        mem_res = f_mem.result()
        disk_res = f_disk.result()
        load_res = f_load.result()
        ncpu_res = f_ncpu.result()
        uptime_res = f_uptime.result()
        tcp_est_res = f_tcp_est.result()
        tcp_cw_res = f_tcp_cw.result()

        cpu_series = _build_series_list(f_cpu_rng.result())
        mem_series = _build_series_list(f_mem_rng.result())
        net_rx_series = _build_series_list(f_net_rx_rng.result())
        net_tx_series = _build_series_list(f_net_tx_rng.result())

        proc_cnt_res = f_proc_cnt.result()
        proc_cpu_res = f_proc_cpu.result()
        proc_mem_res = f_proc_mem.result()
        proc_fds_res = f_proc_fds.result()
        proc_fd_lim_res = f_proc_fd_lim.result()
        proc_thr_res = f_proc_thr.result()
        proc_up_res = f_proc_up.result()

        http_rt_res = f_http_rt.result()
        http_avg3m_res = f_http_avg3m.result()
        http_max3m_res = f_http_max3m.result()
        http_rc_res = f_http_rc.result()
        http_sc_res = f_http_sc.result()
        http_fail3m_res = f_http_fail3m.result()
        http_rt_rng_res = f_http_rt_rng.result()
        http_dns_rng_res = f_http_dns_rng.result()
        http_tcp_rng_res = f_http_tcp_rng.result()
        http_tls_rng_res = f_http_tls_rng.result()
        http_ttfb_rng_res = f_http_ttfb_rng.result()

        nginx_active_res = f_nginx_active.result()
        nginx_waiting_res = f_nginx_waiting.result()
        nginx_writing_res = f_nginx_writing.result()
        nginx_rps_res = f_nginx_rps.result()

        redis_ops_res = f_redis_ops.result()
        redis_clients_res = f_redis_clients.result()
        redis_mem_res = f_redis_mem.result()
        redis_hit_res = f_redis_hit.result()

        java_cpu_series = _build_series_list(f_java_cpu_rng.result(), "service")
        java_mem_series = _build_series_list(f_java_mem_rng.result(), "service")
        java_thr_series = _build_series_list(f_java_thr_rng.result(), "service")

        alerts_data = f_alerts.result()
        targets_map = f_targets.result()
        ssl_data = f_ssl.result()

    # 1) Assemble hosts
    hosts_map: dict[str, dict] = {}

    def _host(ident: str, env_val: str = "") -> dict:
        h = hosts_map.get(ident)
        if h is None:
            meta = targets_map.get(ident) or {}
            h = {
                "host": ident,
                "ip": meta.get("ip") or "",
                "note": meta.get("note") or "",
                "env": env_val or env_norm,
                "cpu_pct": None,
                "iowait_pct": None,
                "mem_pct": None,
                "disk_pct": None,
                "disk_root_pct": None,
                "disk_data_pct": None,
                "load5": None,
                "ncpus": meta.get("cpu_num") or 0,
                "uptime_sec": 0,
                "tcp_estab": None,
                "tcp_close_wait": None,
                "status": "online",
            }
            hosts_map[ident] = h
        elif env_val and not h.get("env"):
            h["env"] = env_val
        return h

    for item in cpu_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["cpu_pct"] = round(_safe_float(item["value"][1]), 1)
    for item in iowait_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["iowait_pct"] = round(_safe_float(item["value"][1]), 1)
    for item in mem_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["mem_pct"] = round(_safe_float(item["value"][1]), 1)
    for item in disk_res:
        m = item.get("metric") or {}
        hn = m.get("agent_hostname")
        if hn:
            h = _host(hn, m.get("env", ""))
            v = round(_safe_float(item["value"][1]), 1)
            path = m.get("path") or ""
            if path == "/":
                h["disk_root_pct"] = v
            elif path == "/data":
                h["disk_data_pct"] = v
            h["disk_pct"] = max(h["disk_pct"] or 0.0, v)
    for item in load_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["load5"] = round(_safe_float(item["value"][1]), 2)
    for item in ncpu_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["ncpus"] = int(_safe_float(item["value"][1]))
    for item in uptime_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["uptime_sec"] = int(_safe_float(item["value"][1]))
    for item in tcp_est_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["tcp_estab"] = int(_safe_float(item["value"][1]))
    for item in tcp_cw_res:
        m = item.get("metric") or {}
        if m.get("agent_hostname"):
            _host(m["agent_hostname"], m.get("env", ""))["tcp_close_wait"] = int(_safe_float(item["value"][1]))

    hosts = sorted(hosts_map.values(), key=lambda x: x["host"])
    for h in hosts:
        if (h["mem_pct"] or 0) >= 90 or (h["disk_pct"] or 0) >= 90 or (h["cpu_pct"] or 0) >= 90:
            h["health"] = "critical"
        elif (h["mem_pct"] or 0) >= 80 or (h["disk_pct"] or 0) >= 80 or (h["cpu_pct"] or 0) >= 80:
            h["health"] = "warn"
        else:
            h["health"] = "ok"

    # 2) Assemble services & split into Business vs Middleware
    svc_map: dict[tuple[str, str], dict] = {}
    for item in proc_cnt_res:
        m = item.get("metric") or {}
        host = m.get("agent_hostname") or ""
        service = m.get("service") or m.get("search_value") or ""
        if not host or not service or service == "java-total-summary":
            continue
        key = (host, service)
        cnt = int(_safe_float(item["value"][1]))
        svc_map[key] = {
            "host": host,
            "service": service,
            "project": m.get("project") or "default",
            "layer": m.get("layer") or "service",
            "env": m.get("env") or env_norm,
            "count": cnt,
            "cpu_pct": 0.0,
            "mem_pct": 0.0,
            "fds": 0,
            "fd_limit": 0,
            "fd_pct": 0.0,
            "threads": 0,
            "uptime_sec": 0,
            "status": "ok" if cnt > 0 else "down",
            "is_middleware": False,
            "mw_kind": "",
        }

    def _apply_proc(raw_list: list[dict], field: str, as_int: bool = False):
        for item in raw_list:
            m = item.get("metric") or {}
            key = (m.get("agent_hostname") or "", m.get("service") or m.get("search_value") or "")
            if key in svc_map:
                val = _safe_float(item["value"][1])
                svc_map[key][field] = int(val) if as_int else round(val, 1)

    _apply_proc(proc_cpu_res, "cpu_pct", False)
    _apply_proc(proc_mem_res, "mem_pct", False)
    _apply_proc(proc_fds_res, "fds", True)
    _apply_proc(proc_fd_lim_res, "fd_limit", True)
    _apply_proc(proc_thr_res, "threads", True)
    _apply_proc(proc_up_res, "uptime_sec", True)

    all_services = sorted(svc_map.values(), key=lambda x: (x["project"], x["service"], x["host"]))
    business_services = []
    middleware_services = []
    for s in all_services:
        if s["fd_limit"] > 0 and s["fds"] > 0:
            s["fd_pct"] = round(min(100.0, (s["fds"] / s["fd_limit"]) * 100.0), 1)
        if s["count"] <= 0:
            s["status"] = "down"
        elif s["cpu_pct"] >= 85 or s["fd_pct"] >= 80:
            s["status"] = "warn"
        else:
            s["status"] = "ok"
        is_mw, mw_kind = _classify_middleware(s)
        s["is_middleware"] = is_mw
        s["mw_kind"] = mw_kind
        if is_mw:
            middleware_services.append(s)
        else:
            business_services.append(s)

    # 3) Business line summary for Overview (with resource usage %)
    biz_groups_map: dict[str, dict] = {}
    for s in business_services:
        p = s["project"]
        g = biz_groups_map.setdefault(p, {
            "project": p, "total": 0, "up": 0, "down": 0, "warn": 0,
            "mem_pct": 0.0, "cpu_pct": 0.0, "hosts": set(),
        })
        g["total"] += 1
        g["hosts"].add(s["host"])
        g["mem_pct"] += float(s.get("mem_pct") or 0.0)
        g["cpu_pct"] += float(s.get("cpu_pct") or 0.0)
        if s["count"] <= 0:
            g["down"] += 1
        elif s["status"] == "warn":
            g["warn"] += 1
            g["up"] += 1
        else:
            g["up"] += 1
    biz_summary = []
    for g in sorted(biz_groups_map.values(), key=lambda x: (-x["down"], -x["warn"], -x["mem_pct"], x["project"])):
        g["hosts"] = sorted(g["hosts"])
        g["mem_pct"] = round(g["mem_pct"], 1)
        g["cpu_pct"] = round(g["cpu_pct"], 1)
        g["status"] = "crit" if g["down"] > 0 else ("warn" if g["warn"] > 0 else "ok")
        biz_summary.append(g)

    # 4) Assemble HTTP / CDN / ESA probes (Grafana v12 grade: 3m avg, 3m max, anomalies, phase breakdown)
    def _probe_label(m: dict) -> str:
        return m.get("probe") or m.get("probe_name") or m.get("compare_group") or m.get("service") or m.get("target") or "unknown"

    probe_map: dict[tuple[str, str], dict] = {}
    for item in http_rt_res:
        m = item.get("metric") or {}
        target = m.get("target") or m.get("server") or ""
        host = m.get("agent_hostname") or ""
        if not target or _is_probe_tombstoned(host, target):
            continue
        key = (host, _norm_probe_target(target) or target)
        rt_ms = round(_safe_float(item["value"][1]) * 1000.0, 1)
        if key not in probe_map:
            probe_map[key] = {
                "host": host,
                "target": target,
                "probe_name": _probe_label(m),
                "category": m.get("probe_type") or m.get("category") or "site",
                "latency_ms": rt_ms,
                "avg3m_ms": rt_ms,
                "max3m_ms": rt_ms,
                "status_code": 0,
                "result_code": 0,
                "fail3m": False,
                "ok": True,
                "_rt_cnt": 1,
                "_avg_cnt": 0,
            }
        else:
            p = probe_map[key]
            c = p["_rt_cnt"]
            p["latency_ms"] = round((p["latency_ms"] * c + rt_ms) / (c + 1), 1)
            p["avg3m_ms"] = p["latency_ms"]
            p["max3m_ms"] = max(p["max3m_ms"], rt_ms)
            p["_rt_cnt"] = c + 1
    for item in http_avg3m_res:
        m = item.get("metric") or {}
        key = (m.get("agent_hostname") or "", _norm_probe_target(m.get("target") or m.get("server") or ""))
        if key in probe_map:
            v = round(_safe_float(item["value"][1]), 1)
            p = probe_map[key]
            c = p["_avg_cnt"]
            p["avg3m_ms"] = round((p["avg3m_ms"] * c + v) / (c + 1), 1) if c else v
            p["_avg_cnt"] = c + 1
    for item in http_max3m_res:
        m = item.get("metric") or {}
        key = (m.get("agent_hostname") or "", _norm_probe_target(m.get("target") or m.get("server") or ""))
        if key in probe_map:
            v = round(_safe_float(item["value"][1]), 1)
            p = probe_map[key]
            p["max3m_ms"] = max(p["max3m_ms"], v) if p.get("_max_seen") else v
            p["_max_seen"] = True
    for item in http_rc_res:
        m = item.get("metric") or {}
        key = (m.get("agent_hostname") or "", _norm_probe_target(m.get("target") or m.get("server") or ""))
        if key in probe_map:
            rc = int(_safe_float(item["value"][1]))
            p = probe_map[key]
            if rc != 0:
                p["result_code"] = rc
                p["ok"] = False
    for item in http_fail3m_res:
        m = item.get("metric") or {}
        key = (m.get("agent_hostname") or "", _norm_probe_target(m.get("target") or m.get("server") or ""))
        if key in probe_map and int(_safe_float(item["value"][1])) != 0:
            probe_map[key]["fail3m"] = True
    for item in http_sc_res:
        m = item.get("metric") or {}
        key = (m.get("agent_hostname") or "", _norm_probe_target(m.get("target") or m.get("server") or ""))
        if key in probe_map:
            sc = int(_safe_float(item["value"][1]))
            if sc >= 400 or probe_map[key]["status_code"] == 0:
                probe_map[key]["status_code"] = sc
    for p in probe_map.values():
        p.pop("_rt_cnt", None)
        p.pop("_avg_cnt", None)
        p.pop("_max_seen", None)

    probes = sorted(probe_map.values(), key=lambda x: (x["ok"], -x["avg3m_ms"]))
    probes_ok = sum(1 for p in probes if p["ok"])
    probes_fail = len(probes) - probes_ok
    avg_latency_ms = round(sum(p["avg3m_ms"] for p in probes) / len(probes), 1) if probes else None

    probe_stats = {
        "avg_warn_500": sum(1 for p in probes if 500 < p["avg3m_ms"] <= 3000),
        "avg_crit_3000": sum(1 for p in probes if p["avg3m_ms"] > 3000),
        "max_warn_500": sum(1 for p in probes if 500 < p["max3m_ms"] <= 3000),
        "max_crit_3000": sum(1 for p in probes if p["max3m_ms"] > 3000),
        "fail3m_count": sum(1 for p in probes if p["fail3m"] or not p["ok"]),
    }

    # Probe latency trend series (dedup by probe_name, skipping deleted tombstones)
    probe_trend_series = []
    seen_probe_names: dict[str, int] = {}
    for s in http_rt_rng_res:
        m = s.get("metric") or {}
        thost = m.get("agent_hostname") or ""
        ttarget = m.get("target") or m.get("server") or ""
        if ttarget and _is_probe_tombstoned(thost, ttarget):
            continue
        pname = _probe_label(m)
        if pname in seen_probe_names:
            continue
        pts = [[int(ts) * 1000, round(_safe_float(v), 1)] for ts, v in (s.get("values") or [])]
        if pts:
            seen_probe_names[pname] = 1
            probe_trend_series.append({"name": pname, "points": pts})
    probe_trend_series.sort(key=lambda x: x["name"])

    def _single_named_series(raw_list: list[dict], label: str) -> dict | None:
        if not raw_list:
            return None
        pts = [[int(ts) * 1000, round(_safe_float(v), 2)] for ts, v in (raw_list[0].get("values") or [])]
        return {"name": label, "points": pts} if pts else None

    probe_phase_series = [
        x for x in (
            _single_named_series(http_dns_rng_res, "DNS解析"),
            _single_named_series(http_tcp_rng_res, "TCP连接"),
            _single_named_series(http_tls_rng_res, "TLS握手"),
            _single_named_series(http_ttfb_rng_res, "首包响应(TTFB)"),
        ) if x is not None
    ]

    nginx_conn_series = [
        x for x in (
            _single_named_series(nginx_active_res, "活跃连接"),
            _single_named_series(nginx_waiting_res, "等待连接"),
            _single_named_series(nginx_writing_res, "写响应连接"),
        ) if x is not None
    ]
    nginx_rps_series = [
        x for x in (_single_named_series(nginx_rps_res, "请求/秒 (req/s)"),) if x is not None
    ]
    redis_perf_series = [
        x for x in (
            _single_named_series(redis_ops_res, "每秒命令数 (OPS)"),
            _single_named_series(redis_clients_res, "当前连接数"),
        ) if x is not None
    ]
    redis_mem_series = [
        x for x in (
            _single_named_series(redis_mem_res, "已用内存 (MB)"),
            _single_named_series(redis_hit_res, "缓存命中率 (%)"),
        ) if x is not None
    ]

    # 5) Actionable Risk Center (plain-Chinese summary for non-experts)
    risks = []
    if alerts_data["total"] > 0:
        risks.append({
            "level": "crit" if alerts_data["p1"] > 0 else "warn",
            "title": f"当前有 {alerts_data['total']} 条活跃告警（P1 严重 {alerts_data['p1']} 条）",
            "action": "查看告警列表",
            "tab": "overview",
            "anchor": "alertPanel",
        })
    for s in all_services:
        if s["count"] <= 0:
            risks.append({
                "level": "crit",
                "title": f"{'中间件' if s['is_middleware'] else '业务服务'} {s['service']}（{s['host']}）进程数为 0，疑似已停止",
                "action": "立即排查",
                "tab": "middleware" if s["is_middleware"] else "business",
                "filter": s["service"],
            })
    for h in hosts:
        if (h["mem_pct"] or 0) >= 80:
            risks.append({
                "level": "crit" if h["mem_pct"] >= 90 else "warn",
                "title": f"服务器 {h['host']} 内存使用率达 {h['mem_pct']}%（偏高，点击查看最吃内存的进程）",
                "action": "看资源占用",
                "tab": "infra",
                "host": h["host"],
            })
        if (h["disk_pct"] or 0) >= 80:
            risks.append({
                "level": "crit" if h["disk_pct"] >= 90 else "warn",
                "title": f"服务器 {h['host']} 磁盘使用率达 {h['disk_pct']}%（建议清理日志）",
                "action": "看磁盘明细",
                "tab": "infra",
                "host": h["host"],
            })
        if (h["cpu_pct"] or 0) >= 85:
            risks.append({
                "level": "crit" if h["cpu_pct"] >= 95 else "warn",
                "title": f"服务器 {h['host']} CPU 使用率达 {h['cpu_pct']}%",
                "action": "看主机构成",
                "tab": "infra",
                "host": h["host"],
            })
    if probes_fail > 0:
        risks.append({
            "level": "crit",
            "title": f"外部 CDN/站点拨测有 {probes_fail} 个目标不可达或状态码异常",
            "action": "查看拨测",
            "tab": "business",
            "anchor": "probePanel",
        })
    ssl_risk = ssl_data["expired"] + ssl_data["expiring"]
    if ssl_risk > 0:
        risks.append({
            "level": "crit" if ssl_data["expired"] > 0 else "warn",
            "title": f"有 {ssl_risk} 张 SSL 证书将在 30 天内到期（已过期 {ssl_data['expired']} 张）",
            "action": "去处理证书",
            "nav_href": "/ssl-console",
        })
    risks.sort(key=lambda r: 0 if r["level"] == "crit" else 1)

    max_mem_host = max(hosts, key=lambda h: h["mem_pct"] or 0.0) if hosts else None
    biz_up = sum(1 for s in business_services if s["count"] > 0)
    mw_up = sum(1 for s in middleware_services if s["count"] > 0)

    result = {
        "env": env_norm,
        "range": rng,
        "generated_at": int(now),
        "cached": False,
        "kpis": {
            "hosts_total": len(hosts),
            "hosts_online": len(hosts),
            "biz_total": len(business_services),
            "biz_up": biz_up,
            "biz_down": len(business_services) - biz_up,
            "mw_total": len(middleware_services),
            "mw_up": mw_up,
            "mw_down": len(middleware_services) - mw_up,
            "alerts_total": alerts_data["total"],
            "alerts_p1": alerts_data["p1"],
            "alerts_p2": alerts_data["p2"],
            "alerts_p3": alerts_data["p3"],
            "max_mem_pct": max_mem_host["mem_pct"] if max_mem_host else None,
            "max_mem_host": max_mem_host["host"] if max_mem_host else "",
            "probes_total": len(probes),
            "probes_ok": probes_ok,
            "probes_fail": probes_fail,
            "probes_avg_ms": avg_latency_ms,
            "ssl_total": ssl_data["total"],
            "ssl_risk": ssl_risk,
        },
        "risks": risks[:12],
        "biz_summary": biz_summary,
        "hosts": hosts,
        "services": all_services,
        "business_services": business_services,
        "middleware_services": middleware_services,
        "probes": probes[:100],
        "probe_window": pw,
        "probe_stats": probe_stats,
        "alerts": alerts_data,
        "ssl": ssl_data,
        "trends": {
            "cpu": cpu_series,
            "mem": mem_series,
            "net_rx": net_rx_series,
            "net_tx": net_tx_series,
            "probe_latency": probe_trend_series[:12],
            "probe_phases": probe_phase_series,
            "nginx_conn": nginx_conn_series,
            "nginx_rps": nginx_rps_series,
            "redis_perf": redis_perf_series,
            "redis_mem": redis_mem_series,
            "java_cpu": java_cpu_series[:12],
            "java_mem": java_mem_series[:12],
            "java_threads": java_thr_series[:12],
        },
    }

    return result


def get_service_detail(env: str, host: str, service: str, range_key: str) -> dict:
    rng = range_key if range_key in RANGE_SPECS else "6h"
    duration_sec, step_sec = RANGE_SPECS[rng]
    safe_host = re.sub(r'[^A-Za-z0-9._-]', '', host or '')
    safe_svc = re.sub(r'[^A-Za-z0-9._-]', '', service or '')
    if not safe_host or not safe_svc:
        return {"error": "缺少有效的 host 或 service 参数"}

    sel = f'agent_hostname="{safe_host}",service="{safe_svc}"'
    with nullcontext(_VM_POOL) as pool:
        f_cpu = pool.submit(_vm_query_range, f"procstat_cpu_usage_total{{{sel}}}", duration_sec, step_sec)
        f_mem = pool.submit(_vm_query_range, f"procstat_mem_usage_total{{{sel}}}", duration_sec, step_sec)
        f_cnt = pool.submit(_vm_query_range, f"procstat_lookup_count{{{sel}}}", duration_sec, step_sec)
        cpu_pts = _build_series_list(f_cpu.result(), "service")
        mem_pts = _build_series_list(f_mem.result(), "service")
        cnt_pts = _build_series_list(f_cnt.result(), "service")

    return {
        "host": safe_host,
        "service": safe_svc,
        "range": rng,
        "cpu": cpu_pts[0]["points"] if cpu_pts else [],
        "mem_pct": mem_pts[0]["points"] if mem_pts else [],
        "count": cnt_pts[0]["points"] if cnt_pts else [],
    }


def _single_named_series_stats(raw_list: list[dict], label: str) -> dict | None:
    if not raw_list:
        return None
    pts = [[int(ts) * 1000, round(_safe_float(v), 2)] for ts, v in (raw_list[0].get("values") or [])]
    if not pts:
        return None
    vals = [p[1] for p in pts]
    return {"name": label, "points": pts, "last": round(vals[-1], 2), "max": round(max(vals), 2)}


def get_infra_detail(env: str, host: str, range_key: str, auth_header: str, force: bool = False) -> dict:
    """Dedicated Grafana-parity Linux Infrastructure telemetry aggregation."""
    env_norm = _normalize_env(env, "prod")
    safe_host = re.sub(r"[^A-Za-z0-9._-]", "", host or "")
    if safe_host in ("", "all", "*"):
        safe_host = "all"
    rng = range_key if range_key in RANGE_SPECS else "1h"
    duration_sec, step_sec = RANGE_SPECS[rng]
    cache_key = f"infra:{env_norm}:{safe_host}:{rng}"
    return _cached_compute(
        cache_key,
        force,
        lambda: _compute_infra_detail(env_norm, safe_host, rng, auth_header, duration_sec, step_sec),
    )


def _compute_infra_detail(env_norm: str, safe_host: str, rng: str, auth_header: str, duration_sec: int, step_sec: int) -> dict:
    now = time.time()

    env_sel = _env_matcher(env_norm)
    host_extra = f'agent_hostname="{safe_host}"' if safe_host != "all" else ""
    base_extra = host_extra

    def _m(metric: str, extra: str = "", use_host: bool = True) -> str:
        parts = [p for p in (env_sel, host_extra if use_host else "", extra) if p]
        return f"{metric}{{{','.join(parts)}}}" if parts else metric

    net_if_filter = 'interface!~"lo|cali.*|veth.*|docker.*|br-.*"'
    disk_dev_filter = 'name!~"loop.*|ram.*"'

    # Instant queries for the full host overview table (always env-wide so user can click any host)
    q_t_cpu = "100 - " + _m("cpu_usage_idle", 'cpu="cpu-total"', False)
    q_t_iowait = _m("cpu_usage_iowait", 'cpu="cpu-total"', False)
    q_t_mem = "100 - " + _m("mem_available_percent", "", False)
    q_t_mem_tot = _m("mem_total", "", False)
    q_t_ncpu = _m("system_n_cpus", "", False)
    q_t_load1 = _m("system_load1", "", False)
    q_t_up = _m("system_uptime", "", False)
    q_t_disk = _m("disk_used_percent", 'fstype!~"tmpfs|devtmpfs|overlay|squashfs"', False)
    q_t_ioutil = "max by (agent_hostname) (" + _m("diskio_io_util", disk_dev_filter, False) + ")"
    q_t_dr = "sum by (agent_hostname) (rate(" + _m("diskio_read_bytes", disk_dev_filter, False) + "[2m])) / 1048576"
    q_t_dw = "sum by (agent_hostname) (rate(" + _m("diskio_write_bytes", disk_dev_filter, False) + "[2m])) / 1048576"
    q_t_thr = _m("processes_total_threads", "", False)
    q_t_tw = _m("netstat_tcp_tw", "", False)
    q_t_inuse = _m("netstat_tcp_inuse", "", False)
    q_t_rx = "sum by (agent_hostname) (rate(" + _m("net_bytes_recv", net_if_filter, False) + "[2m])) / 1048576"
    q_t_tx = "sum by (agent_hostname) (rate(" + _m("net_bytes_sent", net_if_filter, False) + "[2m])) / 1048576"

    # Range queries for the 9 Grafana-style panels (scoped to safe_host if selected)
    q_r_cpu = "avg(100 - " + _m("cpu_usage_idle", 'cpu="cpu-total"') + ")"
    q_r_iowait = "avg(" + _m("cpu_usage_iowait", 'cpu="cpu-total"') + ")"
    q_r_mem_used = "avg(100 - " + _m("mem_available_percent") + ")"
    q_r_mem_avail = "avg(" + _m("mem_available_percent") + ")"
    q_r_dr = "sum(rate(" + _m("diskio_read_bytes", disk_dev_filter) + "[2m])) / 1048576"
    q_r_dw = "sum(rate(" + _m("diskio_write_bytes", disk_dev_filter) + "[2m])) / 1048576"
    q_r_rx = "sum(rate(" + _m("net_bytes_recv", net_if_filter) + "[2m])) / 1048576"
    q_r_tx = "sum(rate(" + _m("net_bytes_sent", net_if_filter) + "[2m])) / 1048576"
    q_r_err_in = "sum(rate(" + _m("net_err_in", net_if_filter) + "[2m]))"
    q_r_err_out = "sum(rate(" + _m("net_err_out", net_if_filter) + "[2m]))"
    q_r_drop_in = "sum(rate(" + _m("net_drop_in", net_if_filter) + "[2m]))"
    q_r_l1 = "avg(" + _m("system_load1") + ")"
    q_r_l5 = "avg(" + _m("system_load5") + ")"
    q_r_l15 = "avg(" + _m("system_load15") + ")"
    q_r_ptot = "avg(" + _m("processes_total") + ")"
    q_r_pthr = "avg(" + _m("processes_total_threads") + ")"
    q_r_pzom = "avg(" + _m("processes_zombies") + ")"
    q_r_iou_avg = "avg(" + _m("diskio_io_util", disk_dev_filter) + ")"
    q_r_iou_max = "max(" + _m("diskio_io_util", disk_dev_filter) + ")"
    q_r_tw = "avg(" + _m("netstat_tcp_tw") + ")"
    q_r_inuse = "avg(" + _m("netstat_tcp_inuse") + ")"

    # Docker container instant queries (scoped to safe_host if selected)
    q_dk_cpu = _m("docker_container_cpu_usage_percent")
    q_dk_mem = _m("docker_container_mem_usage")
    q_dk_mem_pct = _m("docker_container_mem_usage_percent")
    q_dk_restarts = _m("docker_container_status_restart_count")
    q_dk_oom = _m("docker_container_status_oomkilled")
    q_dk_up = _m("docker_container_status_uptime")

    with nullcontext(_VM_POOL) as pool:
        f_targets = pool.submit(_fetch_n9e_targets, auth_header)
        ft_cpu = pool.submit(_vm_query, q_t_cpu)
        ft_iowait = pool.submit(_vm_query, q_t_iowait)
        ft_mem = pool.submit(_vm_query, q_t_mem)
        ft_mem_tot = pool.submit(_vm_query, q_t_mem_tot)
        ft_ncpu = pool.submit(_vm_query, q_t_ncpu)
        ft_load1 = pool.submit(_vm_query, q_t_load1)
        ft_up = pool.submit(_vm_query, q_t_up)
        ft_disk = pool.submit(_vm_query, q_t_disk)
        ft_ioutil = pool.submit(_vm_query, q_t_ioutil)
        ft_dr = pool.submit(_vm_query, q_t_dr)
        ft_dw = pool.submit(_vm_query, q_t_dw)
        ft_thr = pool.submit(_vm_query, q_t_thr)
        ft_tw = pool.submit(_vm_query, q_t_tw)
        ft_inuse = pool.submit(_vm_query, q_t_inuse)
        ft_rx = pool.submit(_vm_query, q_t_rx)
        ft_tx = pool.submit(_vm_query, q_t_tx)

        fr_cpu = pool.submit(_vm_query_range, q_r_cpu, duration_sec, step_sec)
        fr_iowait = pool.submit(_vm_query_range, q_r_iowait, duration_sec, step_sec)
        fr_mem_used = pool.submit(_vm_query_range, q_r_mem_used, duration_sec, step_sec)
        fr_mem_avail = pool.submit(_vm_query_range, q_r_mem_avail, duration_sec, step_sec)
        fr_dr = pool.submit(_vm_query_range, q_r_dr, duration_sec, step_sec)
        fr_dw = pool.submit(_vm_query_range, q_r_dw, duration_sec, step_sec)
        fr_rx = pool.submit(_vm_query_range, q_r_rx, duration_sec, step_sec)
        fr_tx = pool.submit(_vm_query_range, q_r_tx, duration_sec, step_sec)
        fr_err_in = pool.submit(_vm_query_range, q_r_err_in, duration_sec, step_sec)
        fr_err_out = pool.submit(_vm_query_range, q_r_err_out, duration_sec, step_sec)
        fr_drop_in = pool.submit(_vm_query_range, q_r_drop_in, duration_sec, step_sec)
        fr_l1 = pool.submit(_vm_query_range, q_r_l1, duration_sec, step_sec)
        fr_l5 = pool.submit(_vm_query_range, q_r_l5, duration_sec, step_sec)
        fr_l15 = pool.submit(_vm_query_range, q_r_l15, duration_sec, step_sec)
        fr_ptot = pool.submit(_vm_query_range, q_r_ptot, duration_sec, step_sec)
        fr_pthr = pool.submit(_vm_query_range, q_r_pthr, duration_sec, step_sec)
        fr_pzom = pool.submit(_vm_query_range, q_r_pzom, duration_sec, step_sec)
        fr_iou_avg = pool.submit(_vm_query_range, q_r_iou_avg, duration_sec, step_sec)
        fr_iou_max = pool.submit(_vm_query_range, q_r_iou_max, duration_sec, step_sec)
        fr_tw = pool.submit(_vm_query_range, q_r_tw, duration_sec, step_sec)
        fr_inuse = pool.submit(_vm_query_range, q_r_inuse, duration_sec, step_sec)

        fdk_cpu = pool.submit(_vm_query, q_dk_cpu)
        fdk_mem = pool.submit(_vm_query, q_dk_mem)
        fdk_mem_pct = pool.submit(_vm_query, q_dk_mem_pct)
        fdk_restarts = pool.submit(_vm_query, q_dk_restarts)
        fdk_oom = pool.submit(_vm_query, q_dk_oom)
        fdk_up = pool.submit(_vm_query, q_dk_up)

        targets_map = f_targets.result()
        hosts_map: dict[str, dict] = {}

        def _h(ident: str) -> dict:
            h = hosts_map.get(ident)
            if h is None:
                meta = targets_map.get(ident) or {}
                h = {
                    "host": ident,
                    "ip": meta.get("ip") or "",
                    "note": meta.get("note") or "",
                    "uptime_days": 0.0,
                    "mem_total_gib": 0.0,
                    "ncpus": meta.get("cpu_num") or 0,
                    "load1": 0.0,
                    "cpu_pct": 0.0,
                    "iowait_pct": 0.0,
                    "mem_pct": 0.0,
                    "ioutil_pct": 0.0,
                    "disk_max_pct": 0.0,
                    "disk_read_mbs": 0.0,
                    "disk_write_mbs": 0.0,
                    "threads": 0,
                    "tcp_tw": 0,
                    "tcp_inuse": 0,
                    "net_rx_mbs": 0.0,
                    "net_tx_mbs": 0.0,
                    "health_score": 100.0,
                }
                hosts_map[ident] = h
            return h

        def _apply_h(items: list[dict], key: str, scale: float = 1.0, ndigits: int = 1, as_int: bool = False):
            for it in items:
                hn = (it.get("metric") or {}).get("agent_hostname")
                if hn:
                    v = _safe_float(it["value"][1]) * scale
                    _h(hn)[key] = int(v) if as_int else round(v, ndigits)

        _apply_h(ft_cpu.result(), "cpu_pct", 1.0, 1)
        _apply_h(ft_iowait.result(), "iowait_pct", 1.0, 1)
        _apply_h(ft_mem.result(), "mem_pct", 1.0, 1)
        _apply_h(ft_mem_tot.result(), "mem_total_gib", 1.0 / 1073741824.0, 1)
        _apply_h(ft_ncpu.result(), "ncpus", 1.0, 0, True)
        _apply_h(ft_load1.result(), "load1", 1.0, 2)
        _apply_h(ft_up.result(), "uptime_days", 1.0 / 86400.0, 1)
        _apply_h(ft_ioutil.result(), "ioutil_pct", 1.0, 1)
        _apply_h(ft_dr.result(), "disk_read_mbs", 1.0, 2)
        _apply_h(ft_dw.result(), "disk_write_mbs", 1.0, 2)
        _apply_h(ft_thr.result(), "threads", 1.0, 0, True)
        _apply_h(ft_tw.result(), "tcp_tw", 1.0, 0, True)
        _apply_h(ft_inuse.result(), "tcp_inuse", 1.0, 0, True)
        _apply_h(ft_rx.result(), "net_rx_mbs", 1.0, 2)
        _apply_h(ft_tx.result(), "net_tx_mbs", 1.0, 2)

        disk_parts = []
        seen_dp = set()
        for it in ft_disk.result():
            m = it.get("metric") or {}
            hn, path = m.get("agent_hostname") or "", m.get("path") or ""
            if not hn or not path:
                continue
            v = round(_safe_float(it["value"][1]), 1)
            h = _h(hn)
            if v > h["disk_max_pct"]:
                h["disk_max_pct"] = v
            if (safe_host == "all" or hn == safe_host) and (hn, path) not in seen_dp:
                seen_dp.add((hn, path))
                disk_parts.append({"host": hn, "path": path, "label": f"{hn} : {path}" if safe_host == "all" else path, "pct": v})

        hosts = sorted(hosts_map.values(), key=lambda x: x["host"])
        for h in hosts:
            penalty = (
                max(0.0, h["cpu_pct"] - 50.0) * 0.35
                + max(0.0, h["mem_pct"] - 65.0) * 0.55
                + max(0.0, h["disk_max_pct"] - 70.0) * 0.6
                + max(0.0, h["ioutil_pct"] - 40.0) * 0.35
            )
            h["health_score"] = round(max(10.0, min(100.0, 100.0 - penalty)), 1)

        scoped_hosts = hosts if safe_host == "all" else [h for h in hosts if h["host"] == safe_host]
        cpu_top = sorted([{"label": h["host"], "pct": h["cpu_pct"]} for h in scoped_hosts], key=lambda x: -x["pct"])[:10]
        mem_top = sorted([{"label": h["host"], "pct": h["mem_pct"]} for h in scoped_hosts], key=lambda x: -x["pct"])[:10]
        disk_top = sorted(disk_parts, key=lambda x: -x["pct"])[:10]

        def _pack(*items):
            return [x for x in items if x is not None]

        charts = {
            "cpu": _pack(
                _single_named_series_stats(fr_cpu.result(), "平均 CPU 使用率"),
                _single_named_series_stats(fr_iowait.result(), "平均 IOwait"),
            ),
            "mem": _pack(
                _single_named_series_stats(fr_mem_used.result(), "平均已用内存%"),
                _single_named_series_stats(fr_mem_avail.result(), "平均可用内存%"),
            ),
            "disk_io": _pack(
                _single_named_series_stats(fr_dr.result(), "总磁盘读取 (MB/s)"),
                _single_named_series_stats(fr_dw.result(), "总磁盘写入 (MB/s)"),
            ),
            "net_bw": _pack(
                _single_named_series_stats(fr_rx.result(), "总下载带宽 (MB/s)"),
                _single_named_series_stats(fr_tx.result(), "总上传带宽 (MB/s)"),
            ),
            "net_err": _pack(
                _single_named_series_stats(fr_err_in.result(), "收包错误"),
                _single_named_series_stats(fr_err_out.result(), "发包错误"),
                _single_named_series_stats(fr_drop_in.result(), "收包丢弃"),
            ),
            "load": _pack(
                _single_named_series_stats(fr_l1.result(), "平均 Load1"),
                _single_named_series_stats(fr_l5.result(), "平均 Load5"),
                _single_named_series_stats(fr_l15.result(), "平均 Load15"),
            ),
            "procs": _pack(
                _single_named_series_stats(fr_ptot.result(), "总进程数"),
                _single_named_series_stats(fr_pthr.result(), "总线程数"),
                _single_named_series_stats(fr_pzom.result(), "僵尸进程数"),
            ),
            "ioutil": _pack(
                _single_named_series_stats(fr_iou_avg.result(), "平均 IOUtil%"),
                _single_named_series_stats(fr_iou_max.result(), "最高 IOUtil%"),
            ),
            "tcp": _pack(
                _single_named_series_stats(fr_tw.result(), "TimeWait (TCP_tw)"),
                _single_named_series_stats(fr_inuse.result(), "活跃连接 (TCP_inuse)"),
            ),
        }

        # Assemble Docker containers table
        dk_map: dict[tuple[str, str], dict] = {}

        def _dk(m: dict) -> dict | None:
            hn = m.get("agent_hostname") or ""
            cname = m.get("container_name") or ""
            if not hn or not cname:
                return None
            key = (hn, cname)
            item = dk_map.get(key)
            if item is None:
                img = m.get("container_image") or ""
                if "/" in img:
                    img = img.split("/")[-1]
                item = {
                    "host": hn,
                    "name": cname,
                    "image": img,
                    "status": m.get("container_status") or "running",
                    "cpu_pct": 0.0,
                    "mem_mb": 0.0,
                    "mem_pct": 0.0,
                    "restarts": 0,
                    "oom_killed": 0,
                    "uptime_sec": 0,
                }
                dk_map[key] = item
            return item

        for it in fdk_cpu.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["cpu_pct"] = round(_safe_float(it["value"][1]), 2)
        for it in fdk_mem.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["mem_mb"] = round(_safe_float(it["value"][1]) / 1048576.0, 1)
        for it in fdk_mem_pct.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["mem_pct"] = round(_safe_float(it["value"][1]), 2)
        for it in fdk_restarts.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["restarts"] = int(_safe_float(it["value"][1]))
        for it in fdk_oom.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["oom_killed"] = int(_safe_float(it["value"][1]))
        for it in fdk_up.result():
            obj = _dk(it.get("metric") or {})
            if obj:
                obj["uptime_sec"] = int(_safe_float(it["value"][1]))

        containers = sorted(
            dk_map.values(),
            key=lambda x: (
                0 if (x["status"] != "running" or x["oom_killed"] > 0 or x["restarts"] > 0) else 1,
                -x["mem_mb"],
            ),
        )

    result = {
        "env": env_norm,
        "host": safe_host,
        "range": rng,
        "generated_at": int(now),
        "cached": False,
        "hosts": hosts,
        "top": {"cpu": cpu_top, "mem": mem_top, "disk": disk_top},
        "charts": charts,
        "containers": containers,
    }
    return result


def get_live_alerts(env: str, auth_header: str, force: bool = False) -> dict:
    """Lightweight real-time critical alert aggregation (10s single-flight cache) for global shell popups."""
    env_norm = _normalize_env(env, "prod")
    cache_key = f"alerts_live:{env_norm}"
    return _cached_compute(
        cache_key,
        force,
        lambda: _compute_live_alerts(env_norm, auth_header, force=force),
        ttl_sec=CACHE_TTL_ALERTS_LIVE,
    )


_ALERT_DOMAIN_LABELS = {
    "infra": "基础设施",
    "business": "业务监控",
    "middleware": "中间件监控",
    "overview": "监控总屏",
}
_MW_ALERT_KEYWORDS = (
    "mysql", "mysqld", "redis", "kafka", "elasticsearch", "es_", "nginx",
    "postgres", "postgresql", "qdrant", "zookeeper", "nacos", "mongodb",
    "rabbitmq", "minio", "victoriametrics", "jaeger",
)
_BIZ_ALERT_KEYWORDS = (
    "http_response", "probe", "procstat", "log_error", "trace", "latency",
    "5xx", "qps", "error_rate", "apdex", "拨测", "业务",
)
_INFRA_ALERT_KEYWORDS = (
    "mem", "memory", "cpu", "disk", "load", "iowait", "filesystem", "inode",
    "net_", "machine", "host", "node_", "swap", "oom", "内存", "磁盘", "负载",
)


def _classify_alert_domain(ev: dict, ev_host: str) -> tuple[str, str, str, str]:
    """根据告警规则名与标签自动判定归属监控域，返回 (domain, action_tab, action_filter, service)（v0.4.21）。"""
    rule_low = str(ev.get("rule_name") or "").strip().lower()
    tags = ev.get("tags") or []
    svc_name = ""
    probe_target = ""
    tag_blob_parts = [rule_low]
    for tg in tags:
        if not isinstance(tg, str) or "=" not in tg:
            continue
        k, v = tg.split("=", 1)
        k_low = k.strip().lower()
        v_str = v.strip()
        tag_blob_parts.append(f"{k_low}={v_str.lower()}")
        if k_low in ("service_name", "service") and v_str and not svc_name:
            svc_name = v_str
        elif k_low in ("target", "server", "url") and v_str and not probe_target:
            probe_target = v_str
    blob = " ".join(tag_blob_parts)

    # 1) 中间件域优先（避免中间件所在主机名被误归为基础设施）
    for kw in _MW_ALERT_KEYWORDS:
        if kw in blob:
            mw_filter = svc_name or kw.rstrip("_")
            return "middleware", "middleware", mw_filter, svc_name or mw_filter

    # 2) 业务域（带明确 service_name/service 标签或命中业务/拨测/链路关键词）
    if svc_name:
        is_mw, _ = _classify_middleware({"service": svc_name})
        if is_mw:
            return "middleware", "middleware", svc_name, svc_name
        return "business", "business", svc_name, svc_name
    if any(kw in blob for kw in _BIZ_ALERT_KEYWORDS):
        return "business", "business", probe_target or ev_host, probe_target

    # 3) 基础设施域（主机内存/CPU/磁盘/负载告警，或明确带 target_ident 主机）
    if any(kw in blob for kw in _INFRA_ALERT_KEYWORDS) or ev_host:
        return "infra", "infra", ev_host, ""

    return "overview", "overview", "", ""


def _compute_live_alerts(env_norm: str, auth_header: str, force: bool = False) -> dict:
    now = time.time()
    env_sel = _env_matcher(env_norm)
    q_proc_down = _with_matcher("procstat_lookup_count", "", env_sel) + " == 0"
    q_probe_fail = _with_matcher("http_response_result_code", "", env_sel) + " != 0"

    vm_degraded = False
    n9e_degraded = False
    proc_down_res: list[dict] = []
    probe_fail_res: list[dict] = []
    alerts_data: dict = {"total": 0, "p1": 0, "p2": 0, "p3": 0, "items": [], "available": False}
    ssl_data: dict = {"total": 0, "certs": [], "available": False}

    with nullcontext(_VM_POOL) as pool:
        f_proc = pool.submit(_vm_query, q_proc_down)
        f_probe = pool.submit(_vm_query, q_probe_fail)
        f_alerts = pool.submit(_fetch_n9e_alerts, auth_header)
        f_ssl = pool.submit(_fetch_ssl_summary_cached, force)
        try:
            proc_down_res = f_proc.result() or []
        except Exception:
            vm_degraded = True
        try:
            probe_fail_res = f_probe.result() or []
        except Exception:
            vm_degraded = True
        try:
            alerts_data = f_alerts.result() or alerts_data
            if auth_header and not alerts_data.get("available"):
                n9e_degraded = True
        except Exception:
            n9e_degraded = True
        try:
            ssl_data = f_ssl.result() or ssl_data
        except Exception:
            ssl_data = {"total": 0, "certs": [], "available": False}

    items: list[dict] = []
    seen_fp: set[str] = set()

    # 1) Stopped business / middleware processes (procstat_lookup_count == 0)
    for row in proc_down_res:
        m = row.get("metric") or {}
        host = (m.get("agent_hostname") or "").strip()
        service = (m.get("service") or m.get("search_value") or "").strip()
        if not host or not service or service == "java-total-summary":
            continue
        item_env = (m.get("env") or env_norm or "prod").strip().lower()
        is_mw, mw_kind = _classify_middleware({"service": service, "layer": m.get("layer") or "", "project": m.get("project") or ""})
        fp = f"proc_down:{item_env}:{host}:{service}"
        if fp in seen_fp:
            continue
        seen_fp.add(fp)
        role_lbl = "中间件" if is_mw else "业务服务"
        domain = "middleware" if is_mw else "business"
        items.append({
            "fingerprint": fp,
            "kind": "process_down",
            "level": "crit",
            "title": f"{role_lbl} {service} 已停止",
            "detail": f"主机 {host} 进程数为 0（{mw_kind or m.get('project') or '业务应用'}），疑似异常停止",
            "service": service,
            "host": host,
            "env": item_env,
            "is_middleware": is_mw,
            "domain": domain,
            "domain_label": _ALERT_DOMAIN_LABELS[domain],
            "action_tab": domain,
            "action_filter": service,
            "first_seen": int(now),
        })

    # 2) Failing HTTP / CDN / site probes
    for row in probe_fail_res:
        m = row.get("metric") or {}
        host = (m.get("agent_hostname") or "").strip()
        target = (m.get("target") or m.get("server") or "").strip()
        if not target or _is_probe_tombstoned(host, target):
            continue
        item_env = (m.get("env") or env_norm or "prod").strip().lower()
        pname = m.get("probe") or m.get("probe_name") or target
        fp = f"probe_fail:{item_env}:{host}:{target}"
        if fp in seen_fp:
            continue
        seen_fp.add(fp)
        items.append({
            "fingerprint": fp,
            "kind": "probe_fail",
            "level": "crit",
            "title": f"站点拨测异常：{pname}",
            "detail": f"探测目标 {target}（节点 {host or '-'}）不可达或返回异常状态码",
            "service": str(pname),
            "host": host,
            "env": item_env,
            "is_middleware": False,
            "domain": "business",
            "domain_label": _ALERT_DOMAIN_LABELS["business"],
            "action_tab": "business",
            "action_filter": str(pname),
            "first_seen": int(now),
        })

    # 3) Nightingale active alert events (P1 -> crit, P2/P3 -> warn)
    for ev in (alerts_data.get("items") or [])[:20]:
        sev = int(ev.get("severity") or 3)
        tags = ev.get("tags") or []
        ev_env = ""
        ev_host = (ev.get("target_ident") or "").strip()
        for tg in tags:
            if isinstance(tg, str) and tg.startswith("env="):
                ev_env = tg.split("=", 1)[1].strip().lower()
            elif isinstance(tg, str) and tg.startswith("agent_hostname=") and not ev_host:
                ev_host = tg.split("=", 1)[1].strip()
        if env_norm != "all" and ev_env and ev_env != env_norm:
            continue
        eid = ev.get("id") or ev.get("rule_name") or "alert"
        fp = f"n9e_alert:{eid}:{ev_host or ev.get('group_name') or ''}"
        if fp in seen_fp:
            continue
        seen_fp.add(fp)
        domain, action_tab, action_filter, ev_svc = _classify_alert_domain(ev, ev_host)
        items.append({
            "fingerprint": fp,
            "kind": "n9e_alert",
            "level": "crit" if sev == 1 else "warn",
            "severity": sev,
            "title": f"[P{sev}] {ev.get('rule_name') or '未命名告警'}",
            "detail": f"对象 {ev_svc or ev_host or ev.get('group_name') or '-'} · 触发值 {ev.get('trigger_value') or '-'}",
            "service": ev_svc,
            "host": ev_host,
            "env": ev_env or env_norm,
            "is_middleware": domain == "middleware",
            "domain": domain,
            "domain_label": _ALERT_DOMAIN_LABELS.get(domain, "监控总屏"),
            "action_tab": action_tab,
            "action_filter": action_filter,
            "first_seen": int(ev.get("trigger_time") or now),
        })

    ssl_3d_certs = [
        c for c in (ssl_data.get("certs") or [])
        if c.get("days_left") is not None and int(c.get("days_left")) < 3
    ]
    ssl_3d_certs.sort(key=lambda x: int(x.get("days_left") or 0))
    ssl_urgent_3d = {
        "count": len(ssl_3d_certs),
        "domains": [(c.get("domain") or c.get("name") or "") for c in ssl_3d_certs[:10]],
        "available": bool(ssl_data.get("available")),
    }

    items.sort(key=lambda x: (0 if x["level"] == "crit" else 1, 0 if x["kind"] == "process_down" else 1, -int(x.get("first_seen") or 0)))
    crit_cnt = sum(1 for x in items if x["level"] == "crit")
    warn_cnt = len(items) - crit_cnt
    domain_counts = {
        "infra": {"total": 0, "crit": 0, "warn": 0},
        "business": {"total": 0, "crit": 0, "warn": 0},
        "middleware": {"total": 0, "crit": 0, "warn": 0},
    }
    for it in items:
        dom = it.get("domain")
        if dom in domain_counts:
            domain_counts[dom]["total"] += 1
            if it.get("level") == "crit":
                domain_counts[dom]["crit"] += 1
            else:
                domain_counts[dom]["warn"] += 1
    return {
        "env": env_norm,
        "generated_at": int(now),
        "cached": False,
        "degraded": {"vm": vm_degraded, "n9e": n9e_degraded},
        "counts": {"crit": crit_cnt, "warn": warn_cnt, "total": len(items)},
        "domain_counts": domain_counts,
        "ssl_urgent_3d": ssl_urgent_3d,
        "items": items[:30],
    }


def _extract_hostname(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        host = (urllib.parse.urlsplit(s).hostname or "").strip().lower()
    except Exception:
        return ""
    return host


def _is_recommendable_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    if not d or "*" in d or "." not in d:
        return False
    if d in ("localhost", "127.0.0.1", "0.0.0.0"):
        return False
    return True


def get_probe_candidates(db) -> dict:
    """Return SSL-monitored domains suitable for one-click HTTP probe onboarding."""
    import collector_hub

    ssl_data = _fetch_ssl_summary()
    existing = collector_hub.list_http_probes(db)
    monitored_hosts: set[str] = set()
    for p in existing:
        for t in p.get("targets") or []:
            h = _extract_hostname(str(t))
            if h:
                monitored_hosts.add(h)

    nodes = collector_hub.list_nodes(db)
    online_hosts = [n["host"] for n in nodes if n.get("online") and n.get("host")]
    all_hosts = [n["host"] for n in nodes if n.get("host")]
    hosts = online_hosts or all_hosts or ["*"]
    default_host = next((h for h in hosts if "erp" in h.lower()), hosts[0])

    seen_domains: set[str] = set()
    candidates = []
    for cert in ssl_data.get("certs") or []:
        raw_domain = (cert.get("domain") or "").strip().lower()
        if not _is_recommendable_domain(raw_domain) or raw_domain in seen_domains:
            continue
        seen_domains.add(raw_domain)
        cert_name = (cert.get("name") or "").strip()
        suggested_name = cert_name if (cert_name and cert_name.lower() != raw_domain) else raw_domain.split(".")[0]
        candidates.append({
            "domain": raw_domain,
            "suggested_name": suggested_name[:64],
            "suggested_url": f"https://{raw_domain}/",
            "source": "ssl_monitor",
            "days_left": cert.get("days_left"),
            "already_monitored": raw_domain in monitored_hosts,
        })

    candidates.sort(key=lambda c: (bool(c["already_monitored"]), c["domain"]))
    return {
        "candidates": candidates,
        "ssl_available": bool(ssl_data.get("available")),
        "ssl_total": int(ssl_data.get("total") or 0),
        "hosts": hosts,
        "default_host": default_host,
        "existing_probes": [
            {
                "id": p["id"],
                "name": p["name"],
                "host": p["host"],
                "targets": p["targets"],
                "enabled": p["enabled"],
            }
            for p in existing
        ],
    }


def quick_add_probes(db, actor, body: dict) -> dict:
    """Batch-create HTTP probes from cockpit quick-add drawer (admin only)."""
    import collector_hub
    import logdata

    logdata.require_admin(actor)
    if not isinstance(body, dict):
        logdata.fail("请求体格式错误")
    items = body.get("items")
    if not isinstance(items, list) or not items:
        logdata.fail("请至少选择一个域名或填写一个探测项")
    if len(items) > 20:
        logdata.fail("单次批量添加最多支持 20 项")

    host = str(body.get("host") or "*").strip() or "*"
    default_method = str(body.get("method") or "HEAD").strip().upper()
    if default_method not in ("HEAD", "GET"):
        default_method = "HEAD"
    target_env = str(body.get("env") or "").strip().lower()
    base_labels = {"env": target_env} if (target_env and target_env != "all" and _ENV_SAFE_RE.match(target_env)) else {}
    interval_sec = body.get("interval_sec", 30)
    timeout_sec = body.get("timeout_sec", 5)
    expect_code = body.get("expect_code", 200)

    existing = collector_hub.list_http_probes(db)
    used_names = {str(p["name"]).strip().lower() for p in existing}
    used_urls = {str(t).strip().rstrip("/").lower() for p in existing for t in (p.get("targets") or [])}

    created = []
    skipped = []
    failed = []
    for idx, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            failed.append({"index": idx, "error": "条目格式无效"})
            continue
        url = str(raw_item.get("url") or "").strip()
        base_name = str(raw_item.get("name") or "").strip() or _extract_hostname(url) or f"probe-{idx + 1}"
        norm_url = url.rstrip("/").lower()
        if norm_url and norm_url in used_urls:
            skipped.append({"name": base_name, "url": url, "reason": "目标地址已存在拨测任务"})
            continue

        cand_name = base_name[:90]
        suffix = 2
        while cand_name.lower() in used_names:
            cand_name = f"{base_name[:84]}-{suffix}"
            suffix += 1

        try:
            res = collector_hub.save_http_probe(
                db,
                actor,
                {
                    "name": cand_name,
                    "host": host,
                    "category": str(raw_item.get("category") or "cdn"),
                    "targets": [url],
                    "method": str(raw_item.get("method") or default_method).strip().upper(),
                    "interval_sec": interval_sec,
                    "timeout_sec": timeout_sec,
                    "expect_code": expect_code,
                    "labels": dict(base_labels),
                    "enabled": True,
                },
            )
            used_names.add(cand_name.lower())
            if norm_url:
                used_urls.add(norm_url)
            created.append({"id": res["id"], "name": res["name"], "url": url})
        except Exception as exc:
            failed.append({"name": cand_name, "url": url, "error": str(exc)})

    with _CACHE_LOCK:
        _CACHE.clear()
    return {"created": created, "skipped": skipped, "failed": failed}


def test_probe_connectivity(actor, body: dict) -> dict:
    """Perform a single lightweight HTTP probe check for cockpit preflight (admin only)."""
    import logdata

    logdata.require_admin(actor)
    url = str((body or {}).get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        logdata.fail("探测地址必须以 http:// 或 https:// 开头")
    parsed = urllib.parse.urlsplit(url)
    if not parsed.hostname:
        logdata.fail("探测地址缺少有效域名或主机名")

    req_method = str((body or {}).get("method") or "HEAD").strip().upper()
    if req_method not in ("HEAD", "GET"):
        req_method = "HEAD"

    def _run_once(m: str) -> tuple[bool, int, float, str]:
        t0 = time.time()
        try:
            if _HTTP_SESSION is not None:
                resp = _HTTP_SESSION.request(m, url, timeout=3.0, allow_redirects=True)
                code = int(resp.status_code)
            else:
                req = urllib.request.Request(url, method=m)
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    code = int(resp.status)
            lat = round((time.time() - t0) * 1000, 1)
            return (200 <= code < 400), code, lat, ""
        except urllib.error.HTTPError as exc:
            lat = round((time.time() - t0) * 1000, 1)
            return False, int(exc.code), lat, f"HTTP {exc.code}"
        except Exception as exc:
            lat = round((time.time() - t0) * 1000, 1)
            return False, 0, lat, str(exc)

    ok, code, latency_ms, err = _run_once(req_method)
    fallback_method = ""
    if not ok and code == 405 and req_method == "HEAD":
        ok2, code2, lat2, err2 = _run_once("GET")
        if ok2:
            return {
                "ok": True,
                "status_code": code2,
                "latency_ms": lat2,
                "method_used": "GET",
                "fallback_method": "GET",
                "error": "",
            }
        fallback_method = "GET"
    return {
        "ok": ok,
        "status_code": code,
        "latency_ms": latency_ms,
        "method_used": req_method,
        "fallback_method": fallback_method,
        "error": err,
    }


def dispatch(method: str, path: str, query: dict, headers) -> tuple[int, dict] | None:
    if not path.startswith("/rd/cockpit"):
        return None
    if method != "GET":
        return 405, {"error": "仅支持 GET 查询"}
    auth_header = (headers.get("Authorization") or "").strip() if headers else ""
    if path == "/rd/cockpit/overview":
        env = query.get("env", "prod")
        rng = query.get("range", "1h")
        pw = query.get("probe_window", "3m")
        force = query.get("refresh") in ("1", "true")
        return 200, get_overview(env, rng, auth_header, force=force, probe_window=pw)
    if path == "/rd/cockpit/alerts-live":
        env = query.get("env", "prod")
        force = query.get("refresh") in ("1", "true")
        return 200, get_live_alerts(env, auth_header, force=force)
    if path == "/rd/cockpit/infra":
        env = query.get("env", "prod")
        host = query.get("host", "all")
        rng = query.get("range", "1h")
        force = query.get("refresh") in ("1", "true")
        return 200, get_infra_detail(env, host, rng, auth_header, force=force)
    if path == "/rd/cockpit/service-detail":
        return 200, get_service_detail(
            query.get("env", "prod"),
            query.get("host", ""),
            query.get("service", ""),
            query.get("range", "6h"),
        )
    return 404, {"error": "未找到对应的驾驶舱接口"}
