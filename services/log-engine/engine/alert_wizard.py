"""ObsHub Zero-Code Alert Compiler, 24h Baseline Advisor & Uncovered Assets Inspector (v0.4.0 -> v0.4.14).

Turns declarative alert intents (no PromQL required) into valid Nightingale v9 alert rules:
  1. 6 built-in intents: process_down, trace_error_rate, trace_p95_latency, log_error_burst, host_resource_high, ssl_expiry_soon.
  2. Real 24h VictoriaMetrics historical baseline query with honest degradation when no data exists.
  3. Idempotent rule create/update/toggle/delete in Nightingale + local `rd_wizard_alert_bindings` mapping (v0.4.14 standalone CRUD).
  4. Non-blocking uncovered-assets inspection (`GET /rd/wizard/uncovered-assets`) & one-click standard protection pack.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import collector_hub
import logdata
import self_healing

try:
    import cockpit_bff
except ImportError:
    cockpit_bff = None  # type: ignore

try:
    import log_error_metrics
except ImportError:
    log_error_metrics = None  # type: ignore


SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_wizard_alert_bindings(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 binding_key TEXT NOT NULL UNIQUE,
 n9e_rule_id INTEGER NOT NULL DEFAULT 0,
 busi_group_id INTEGER NOT NULL DEFAULT 1,
 name TEXT NOT NULL,
 intent TEXT NOT NULL,
 target_type TEXT NOT NULL DEFAULT 'service',
 target_name TEXT NOT NULL,
 env TEXT NOT NULL DEFAULT '',
 params_json TEXT NOT NULL DEFAULT '{}',
 prom_ql TEXT NOT NULL DEFAULT '',
 severity INTEGER NOT NULL DEFAULT 2,
 enabled INTEGER NOT NULL DEFAULT 1,
 created_by TEXT NOT NULL DEFAULT '',
 created_at INTEGER NOT NULL DEFAULT 0,
 updated_at INTEGER NOT NULL DEFAULT 0
);
"""

MYSQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_wizard_alert_bindings (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  binding_key VARCHAR(190) NOT NULL UNIQUE,
  n9e_rule_id BIGINT NOT NULL DEFAULT 0,
  busi_group_id BIGINT NOT NULL DEFAULT 1,
  name VARCHAR(160) NOT NULL,
  intent VARCHAR(48) NOT NULL,
  target_type VARCHAR(32) NOT NULL DEFAULT 'service',
  target_name VARCHAR(128) NOT NULL,
  env VARCHAR(32) NOT NULL DEFAULT '',
  params_json TEXT NOT NULL,
  prom_ql TEXT NOT NULL,
  severity TINYINT NOT NULL DEFAULT 2,
  enabled TINYINT NOT NULL DEFAULT 1,
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at BIGINT NOT NULL DEFAULT 0,
  updated_at BIGINT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

INTENT_TEMPLATES: dict[str, dict] = {
    "trace_error_rate": {
        "id": "trace_error_rate",
        "title": "业务接口异常/5xx 比例过高",
        "target_type": "service",
        "unit": "%",
        "operator": ">",
        "default_threshold": 5.0,
        "min_threshold": 0.1,
        "max_threshold": 100.0,
        "step": 0.5,
        "default_duration_sec": 120,
        "default_severity": 2,
        "description": "基于 OTel spanmetrics 自动统计服务/端点近 5 分钟错误率",
    },
    "trace_p95_latency": {
        "id": "trace_p95_latency",
        "title": "业务接口 P95 响应变慢",
        "target_type": "service",
        "unit": "ms",
        "operator": ">",
        "default_threshold": 500.0,
        "min_threshold": 10.0,
        "max_threshold": 60000.0,
        "step": 10.0,
        "default_duration_sec": 120,
        "default_severity": 2,
        "description": "基于 OTel spanmetrics 直方图统计服务/端点 P95 响应耗时",
    },
    "log_error_burst": {
        "id": "log_error_burst",
        "title": "业务日志 ERROR / 关键词激增",
        "target_type": "service",
        "unit": "条/5m",
        "operator": ">",
        "default_threshold": 20.0,
        "min_threshold": 1.0,
        "max_threshold": 100000.0,
        "step": 1.0,
        "default_duration_sec": 60,
        "default_severity": 2,
        "description": "检测业务近 5 分钟内 ERROR 或指定异常关键词的突发增长",
    },
    "host_resource_high": {
        "id": "host_resource_high",
        "title": "服务器 CPU / 内存 / 磁盘使用率超限",
        "target_type": "host",
        "unit": "%",
        "operator": ">",
        "default_threshold": 85.0,
        "min_threshold": 10.0,
        "max_threshold": 99.0,
        "step": 1.0,
        "default_duration_sec": 180,
        "default_severity": 2,
        "description": "监测宿主机 CPU、内存或核心磁盘分区使用率持续超阈值",
    },
    "ssl_expiry_soon": {
        "id": "ssl_expiry_soon",
        "title": "SSL 证书剩余有效天数不足",
        "target_type": "domain",
        "unit": "天",
        "operator": "<",
        "default_threshold": 15.0,
        "min_threshold": 1.0,
        "max_threshold": 90.0,
        "step": 1.0,
        "default_duration_sec": 60,
        "default_severity": 2,
        "description": "监测 HTTPS 域名证书临期天数，提前预警防证书过期中断",
    },
    "process_down": {
        "id": "process_down",
        "title": "业务/中间件进程停止（进程数为 0）",
        "target_type": "service",
        "unit": "个",
        "operator": "==",
        "default_threshold": 0.0,
        "min_threshold": 0.0,
        "max_threshold": 100.0,
        "step": 1.0,
        "default_duration_sec": 60,
        "default_severity": 1,
        "description": "基于 Categraf procstat 监测业务或中间件进程存活，进程数归零时立刻触发 P1 告警",
    },
}

SAFE_LABEL_RE = re.compile(r"[^\x20-\x7e]")
N9E_RULE_NAME_FORBIDDEN_RE = re.compile(r'[<>\[\]/\\"\';$`*?]+')


def _sanitize_n9e_rule_name(raw: str) -> str:
    """Strip characters rejected by Nightingale's rule name validator (<, >, [, ], /, *, etc.)."""
    cleaned = N9E_RULE_NAME_FORBIDDEN_RE.sub(" ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned or "ObsHub 告警规则")[:155]


def _now() -> int:
    return int(time.time())


def _escape_prom_label(val: str) -> str:
    cleaned = SAFE_LABEL_RE.sub("", str(val or "").strip())
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(s[int(k)])
    return float(s[f] + (s[c] - s[f]) * (k - f))


def can_write_alerts(actor: dict | None) -> bool:
    """Only Nightingale Admins (or explicitly write-enabled actors) may mutate alert rules."""
    if not actor:
        return False
    if actor.get("role") == "admin":
        return True
    return False


def require_alert_write(actor: dict | None) -> None:
    if not can_write_alerts(actor):
        logdata.fail("权限不足：当前只读账号无权创建或修改告警规则，请联系管理员授权", 403)


def _build_base_query(intent: str, target_name: str, *, env: str = "", span_name: str = "", metric_kind: str = "cpu", keyword: str = "", host: str = "") -> str:
    t = _escape_prom_label(target_name)
    e = _escape_prom_label(env)
    sp = _escape_prom_label(span_name)
    h = _escape_prom_label(host)

    if intent == "trace_error_rate":
        labels = []
        if t and t != "*":
            labels.append(f'service_name="{t}"')
        if sp:
            labels.append(f'span_name="{sp}"')
        if e and e != "all":
            labels.append(f'deployment_environment="{e}"')
        base_sel = ",".join(labels)
        err_sel = ",".join(labels + ['status_code="STATUS_CODE_ERROR"'])
        return (
            f"100 * sum(rate(traces_span_metrics_calls_total{{{err_sel}}}[5m])) / "
            f"clamp_min(sum(rate(traces_span_metrics_calls_total{{{base_sel}}}[5m])), 0.001)"
        )

    if intent == "trace_p95_latency":
        labels = []
        if t and t != "*":
            labels.append(f'service_name="{t}"')
        if sp:
            labels.append(f'span_name="{sp}"')
        if e and e != "all":
            labels.append(f'deployment_environment="{e}"')
        sel = ",".join(labels)
        return f"histogram_quantile(0.95, sum by (le) (rate(traces_span_metrics_duration_milliseconds_bucket{{{sel}}}[5m])))"

    if intent == "log_error_burst":
        labels = []
        if t and t != "*":
            labels.append(f'service_name="{t}"')
        if e and e != "all":
            labels.append(f'env="{e}"')
        sel = ",".join(labels)
        return f"sum(increase(obshub_log_error_events_total{{{sel}}}[5m]))"

    if intent == "host_resource_high":
        mk = (metric_kind or "cpu").strip().lower()
        sel = f'ident="{t}"' if (t and t != "*") else ""
        if mk == "mem":
            return f"mem_used_percent{{{sel}}}" if sel else "mem_used_percent"
        if mk == "disk":
            dsel = f'{sel},path=~"/|/data.*"' if sel else 'path=~"/|/data.*"'
            return f"max by (ident, path) (disk_used_percent{{{dsel}}})"
        return f"cpu_usage_active{{{sel}}}" if sel else "cpu_usage_active"

    if intent == "ssl_expiry_soon":
        if t and t != "*":
            return f'obshub_ssl_cert_days_left{{domain="{t}"}}'
        return "obshub_ssl_cert_days_left"

    if intent == "process_down":
        labels = []
        if t and t != "*":
            labels.append(f'service="{t}"')
        if e and e != "all":
            labels.append(f'env="{e}"')
        if h and h != "*":
            labels.append(f'agent_hostname="{h}"')
        sel = ",".join(labels)
        return f"procstat_lookup_count{{{sel}}}" if sel else "procstat_lookup_count"

    logdata.fail(f"不支持的告警意图模板: {intent}", 400)
    return ""


def compile_alert_intent(params: dict) -> dict:
    """Compile a declarative zero-code alert form into PromQL + Nightingale rule JSON."""
    intent = str(params.get("intent") or "").strip()
    tpl = INTENT_TEMPLATES.get(intent)
    if tpl is None:
        logdata.fail(f"不支持的告警意图模板: {intent}", 400)

    target_name = str(params.get("target_name") or "").strip()
    if not target_name:
        logdata.fail("请选择或填写告警监控对象（服务名/主机名/域名）", 400)
    if len(target_name) > 128:
        logdata.fail("监控对象名称过长", 400)

    env = str(params.get("env") or "").strip().lower()
    host = str(params.get("host") or "").strip()[:128]
    if intent == "process_down" and re.search(r'["\'\{\}\r\n]', target_name):
        logdata.fail("监控对象名称包含非法字符", 400)
    span_name = str(params.get("span_name") or "").strip()[:160]
    keyword = str(params.get("keyword") or "").strip()[:120]
    metric_kind = str(params.get("metric_kind") or "cpu").strip().lower()
    if metric_kind not in ("cpu", "mem", "disk"):
        metric_kind = "cpu"

    try:
        threshold = float(params.get("threshold") if params.get("threshold") not in (None, "") else tpl["default_threshold"])
    except (TypeError, ValueError):
        logdata.fail("告警阈值必须为有效数字", 400)
    if threshold < tpl["min_threshold"] or threshold > tpl["max_threshold"]:
        logdata.fail(f"阈值须介于 {tpl['min_threshold']} 与 {tpl['max_threshold']} {tpl['unit']} 之间", 400)

    duration_sec = logdata.integer(
        params.get("duration_sec", tpl["default_duration_sec"]), "持续时长(秒)", 0, 86400
    )
    severity = logdata.integer(params.get("severity", tpl["default_severity"]), "告警级别", 1, 3)
    busi_group_id = logdata.integer(params.get("busi_group_id", 1), "业务组 ID", 1, 1_000_000_000)

    base_expr = _build_base_query(
        intent, target_name, env=env, span_name=span_name, metric_kind=metric_kind, keyword=keyword, host=host
    )
    op = tpl["operator"]
    prom_ql = f"{base_expr} {op} {_fmt_num(threshold)}"

    custom_name = str(params.get("name") or "").strip()
    safe_target_lbl = "全部域名" if (intent == "ssl_expiry_soon" and target_name == "*") else target_name
    if not custom_name:
        if intent == "host_resource_high":
            mk_label = {"cpu": "CPU", "mem": "内存", "disk": "磁盘"}.get(metric_kind, "CPU")
            custom_name = f"ObsHub {safe_target_lbl} {mk_label}使用率过高 (超{_fmt_num(threshold)}%)"
        elif intent == "ssl_expiry_soon":
            custom_name = f"ObsHub SSL证书临期 {safe_target_lbl} (低于{_fmt_num(threshold)}天)"
        elif intent == "process_down":
            host_part = f" {host}" if host else ""
            custom_name = f"ObsHub {safe_target_lbl}{host_part} 进程停止告警 (存活数为{_fmt_num(threshold)})"
        elif intent == "trace_p95_latency":
            ep_part = f" {span_name}" if span_name else ""
            custom_name = f"ObsHub {safe_target_lbl}{ep_part} P95耗时变慢 (超{_fmt_num(threshold)}ms)"
        elif intent == "trace_error_rate":
            ep_part = f" {span_name}" if span_name else ""
            custom_name = f"ObsHub {safe_target_lbl}{ep_part} 错误率过高 (超{_fmt_num(threshold)}%)"
        else:
            kw_part = f" {keyword}" if keyword else ""
            custom_name = f"ObsHub {safe_target_lbl}{kw_part} 日志ERROR激增 (超{_fmt_num(threshold)}条)"
    custom_name = _sanitize_n9e_rule_name(custom_name)

    extra_key = span_name or keyword or (metric_kind if intent == "host_resource_high" else (host if intent == "process_down" else ""))
    binding_key = f"{intent}:{tpl['target_type']}:{target_name}:{env or 'all'}:{extra_key}"[:190]

    notify_channels = params.get("notify_channels") if isinstance(params.get("notify_channels"), list) else []
    notify_groups = params.get("notify_groups") if isinstance(params.get("notify_groups"), list) else []
    notify_groups_str = [str(x) for x in notify_groups if str(x).strip()]

    note_parts = [f"由 ObsHub 零代码告警向导生成 · 意图={intent} · 对象={target_name}"]
    if env:
        note_parts.append(f"环境={env}")
    if span_name:
        note_parts.append(f"端点={span_name}")
    if keyword:
        note_parts.append(f"关键词={keyword}")

    ai_diagnose_enabled = bool(params.get("ai_diagnose_enabled", True))
    callbacks = list(params.get("callbacks") or []) if isinstance(params.get("callbacks"), list) else []
    if ai_diagnose_enabled:
        cb_url = os.environ.get("OBSHUB_AI_CALLBACK_URL", "http://obshub-log-engine:19680/rd/ai/alert-webhook").strip()
        if cb_url and cb_url not in callbacks:
            callbacks.append(cb_url)

    summary = f"{custom_name}，当前值 {{{{ $value }}}}"
    n9e_rule = {
        "group_id": busi_group_id,
        "name": custom_name,
        "note": " | ".join(note_parts),
        "prod": "metric",
        "cate": "prometheus",
        "cluster": "default",
        "disabled": 0 if params.get("enabled", True) else 1,
        "prom_eval_interval": 30,
        "prom_for_duration": duration_sec,
        "rule_config": {
            "queries": [
                {
                    "prom_ql": prom_ql,
                    "severity": severity,
                }
            ]
        },
        "notify_recovered": 1,
        "notify_repeat_step": 60,
        "recover_duration": 0,
        "enable_stime": "00:00",
        "enable_etime": "23:59",
        "enable_days_of_week": ["0", "1", "2", "3", "4", "5", "6"],
        "notify_channels": [str(c) for c in notify_channels if str(c).strip()],
        "notify_groups": notify_groups_str,
        "callbacks": callbacks,
        "annotations": {
            "summary": summary,
            "obshub_intent": intent,
            "obshub_target": target_name,
            "obshub_binding_key": binding_key,
            "obshub_ai_diagnose": "1" if ai_diagnose_enabled else "0",
        },
    }

    normalized_params = {
        "intent": intent,
        "target_type": tpl["target_type"],
        "target_name": target_name,
        "env": env,
        "span_name": span_name,
        "keyword": keyword,
        "metric_kind": metric_kind,
        "threshold": threshold,
        "duration_sec": duration_sec,
        "severity": severity,
        "busi_group_id": busi_group_id,
        "notify_channels": n9e_rule["notify_channels"],
        "notify_groups": notify_groups_str,
        "ai_diagnose_enabled": ai_diagnose_enabled,
        "enabled": bool(params.get("enabled", True)),
    }

    return {
        "binding_key": binding_key,
        "name": custom_name,
        "intent": intent,
        "target_type": tpl["target_type"],
        "target_name": target_name,
        "env": env,
        "unit": tpl["unit"],
        "operator": op,
        "base_expr": base_expr,
        "prom_ql": prom_ql,
        "params": normalized_params,
        "n9e_rule": n9e_rule,
    }


def _default_vm_query_range(promql: str, duration_sec: int, step_sec: int) -> list[dict]:
    if cockpit_bff is None:
        return []
    return cockpit_bff._vm_query_range(promql, duration_sec, step_sec)


def _default_vm_query(promql: str) -> list[dict]:
    if cockpit_bff is None:
        return []
    return cockpit_bff._vm_query(promql)


def compute_alert_baseline(
    qs: dict,
    *,
    vm_query_range_fn=None,
) -> dict:
    """Query past 24h VictoriaMetrics series to recommend a grounded threshold (or degrade honestly)."""
    intent = str(qs.get("intent") or "trace_p95_latency").strip()
    tpl = INTENT_TEMPLATES.get(intent)
    if tpl is None:
        logdata.fail(f"不支持的告警意图模板: {intent}", 400)

    target_name = str(qs.get("target_name") or "").strip()
    env = str(qs.get("env") or "").strip().lower()
    span_name = str(qs.get("span_name") or "").strip()
    metric_kind = str(qs.get("metric_kind") or "cpu").strip().lower()
    keyword = str(qs.get("keyword") or "").strip()

    if not target_name:
        return {
            "intent": intent,
            "target_name": "",
            "unit": tpl["unit"],
            "has_history": False,
            "query_error": False,
            "recommended_threshold": tpl["default_threshold"],
            "p95": None,
            "peak": None,
            "avg": None,
            "points": [],
            "message": "请选择监控对象后查看 24h 历史基线，当前为经验默认阈值",
        }

    base_expr = _build_base_query(
        intent, target_name, env=env, span_name=span_name, metric_kind=metric_kind, keyword=keyword
    )
    query_fn = vm_query_range_fn or _default_vm_query_range
    query_error = False
    series: list[dict] = []
    try:
        series = query_fn(base_expr, 24 * 3600, 900) or []
    except Exception:
        query_error = True
        series = []

    values: list[float] = []
    bucket_vals: dict[int, list[float]] = {}
    for item in series:
        for pair in item.get("values") or []:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            try:
                ts = int(float(pair[0]))
                v = float(pair[1])
            except (TypeError, ValueError):
                continue
            if math.isnan(v) or math.isinf(v):
                continue
            values.append(v)
            bucket_vals.setdefault(ts, []).append(v)

    if not values:
        msg = (
            "时序库查询超时或不可达，暂无 24h 历史数据，已填充行业经验默认阈值"
            if query_error
            else "暂无 24h 历史数据，已填充行业经验默认阈值"
        )
        return {
            "intent": intent,
            "target_name": target_name,
            "unit": tpl["unit"],
            "base_expr": base_expr,
            "has_history": False,
            "query_error": query_error,
            "recommended_threshold": tpl["default_threshold"],
            "p95": None,
            "peak": None,
            "avg": None,
            "points": [],
            "message": msg,
        }

    p95 = round(_percentile(values, 95), 2)
    peak = round(max(values), 2)
    avg = round(sum(values) / len(values), 2)

    if intent == "trace_p95_latency":
        rec = round(max(300.0, min(30000.0, p95 * 2.5)), 0)
    elif intent == "trace_error_rate":
        rec = round(max(2.0, min(50.0, max(peak * 1.5, p95 * 2.0, 2.0))), 1)
    elif intent == "host_resource_high":
        rec = round(max(80.0, min(95.0, p95 + 12.0)), 0)
    elif intent == "log_error_burst":
        rec = round(max(10.0, min(50000.0, p95 * 2.5)), 0)
    elif intent == "ssl_expiry_soon":
        rec = 15.0
    elif intent == "process_down":
        rec = 0.0
    else:
        rec = tpl["default_threshold"]

    # Downsample to at most 24 sparkline points (real timestamps + real aggregated values)
    sorted_ts = sorted(bucket_vals.keys())
    step = max(1, len(sorted_ts) // 24)
    points = []
    for ts in sorted_ts[::step][-24:]:
        arr = bucket_vals[ts]
        points.append({"ts": ts, "value": round(min(arr) if intent == "process_down" else max(arr), 2)})

    if intent == "process_down":
        min_live = round(min(values), 2)
        zero_cnt = sum(1 for v in values if v <= 0)
        msg = f"过去 24h 最小存活进程数={_fmt_num(min_live)}，归零采样 {zero_cnt} 次，建议阈值 {_fmt_num(rec)}{tpl['unit']}（P1 立即告警）"
    else:
        msg = f"基于过去 24h 真实指标（P95={_fmt_num(p95)}{tpl['unit']}，峰值={_fmt_num(peak)}{tpl['unit']}），建议阈值 {_fmt_num(rec)}{tpl['unit']}"

    return {
        "intent": intent,
        "target_name": target_name,
        "unit": tpl["unit"],
        "base_expr": base_expr,
        "has_history": True,
        "query_error": False,
        "recommended_threshold": rec,
        "p95": p95,
        "peak": peak,
        "avg": avg,
        "sample_count": len(values),
        "points": points,
        "message": msg,
    }


def _n9e_base_url() -> str:
    return os.environ.get("N9E_BASE_URL", "http://obshub-n9e:17000").strip().rstrip("/")


def _n9e_request(method: str, path: str, *, auth_header: str = "", payload=None, timeout: float = 5.0) -> tuple[int, dict]:
    url = f"{_n9e_base_url()}{path}"
    headers = {"Accept": "application/json"}
    if auth_header:
        headers["Authorization"] = auth_header
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = {"err": raw[:300]}
        return exc.code, body
    except Exception as exc:
        return 503, {"err": str(exc)}


def _resolve_vm_datasource_id(auth_header: str, n9e_req_fn=_n9e_request) -> int:
    st, res = n9e_req_fn("POST", "/api/n9e/datasource/list", auth_header=auth_header, payload={})
    if st == 200:
        for ds in res.get("dat") or []:
            if isinstance(ds, dict) and str(ds.get("plugin_type") or "").lower() == "prometheus" and ds.get("id"):
                return int(ds["id"])
    return 1


def _list_n9e_rules(auth_header: str, busi_group_ids: list[int], n9e_req_fn=_n9e_request) -> list[dict]:
    rules: list[dict] = []
    gids = busi_group_ids or [1]
    seen_ids: set[int] = set()
    for bg in gids[:10]:
        st, res = n9e_req_fn("GET", f"/api/n9e/busi-group/{bg}/alert-rules", auth_header=auth_header)
        if st == 200:
            for r in res.get("dat") or []:
                if isinstance(r, dict):
                    rid = int(r.get("id") or 0)
                    if rid and rid in seen_ids:
                        continue
                    if rid:
                        seen_ids.add(rid)
                    rules.append(r)
    return rules


def list_n9e_metadata(auth_header: str, actor: dict, n9e_req_fn=_n9e_request) -> dict:
    busi_groups = []
    st_bg, res_bg = n9e_req_fn("GET", "/api/n9e/busi-groups?limit=100", auth_header=auth_header)
    if st_bg == 200:
        for g in res_bg.get("dat") or []:
            if isinstance(g, dict) and g.get("id"):
                busi_groups.append({"id": int(g["id"]), "name": str(g.get("name") or f"Group #{g['id']}")})
    if not busi_groups:
        busi_groups = [{"id": 1, "name": "Default Busi Group"}]

    notify_groups = []
    st_ug, res_ug = n9e_req_fn("GET", "/api/n9e/user-groups?limit=100", auth_header=auth_header)
    if st_ug == 200:
        for ug in res_ug.get("dat") or []:
            if isinstance(ug, dict) and ug.get("id"):
                notify_groups.append({"id": str(ug["id"]), "name": str(ug.get("name") or f"Team #{ug['id']}")})

    notify_channels = []
    st_ch, res_ch = n9e_req_fn("GET", "/api/n9e/notify-channels", auth_header=auth_header)
    if st_ch == 200 and isinstance(res_ch.get("dat"), list):
        for ch in res_ch["dat"]:
            if isinstance(ch, str) and ch.strip():
                notify_channels.append(ch.strip())
            elif isinstance(ch, dict) and ch.get("ident"):
                notify_channels.append(str(ch["ident"]))

    return {
        "templates": list(INTENT_TEMPLATES.values()),
        "busi_groups": busi_groups,
        "notify_groups": notify_groups,
        "notify_channels": notify_channels or ["dingtalk", "feishu", "wecom", "email"],
        "heal_playbooks": list(self_healing.WHITELIST_PLAYBOOKS.values()),
        "can_write": can_write_alerts(actor),
    }


def save_wizard_alert(
    db,
    actor: dict,
    body: dict,
    *,
    auth_header: str = "",
    n9e_req_fn=_n9e_request,
) -> dict:
    """Idempotently compile & persist a zero-code alert rule into Nightingale and rd_wizard_alert_bindings."""
    require_alert_write(actor)
    compiled = compile_alert_intent(body)
    binding_key = compiled["binding_key"]
    bg_id = compiled["params"]["busi_group_id"]
    rule_payload = dict(compiled["n9e_rule"])

    ds_id = _resolve_vm_datasource_id(auth_header, n9e_req_fn=n9e_req_fn)
    rule_payload["datasource_ids"] = [ds_id]

    existing_row = db.execute(
        "SELECT id, n9e_rule_id FROM rd_wizard_alert_bindings WHERE binding_key=?",
        (binding_key,),
    ).fetchone()
    existing_n9e_id = int(existing_row["n9e_rule_id"]) if existing_row else 0

    n9e_rule_id = existing_n9e_id
    action = "created"

    if existing_n9e_id > 0:
        st, res = n9e_req_fn(
            "PUT",
            f"/api/n9e/busi-group/{bg_id}/alert-rule/{existing_n9e_id}",
            auth_header=auth_header,
            payload=rule_payload,
        )
        if st == 200 and not res.get("err"):
            action = "updated"
        else:
            # Rule may have been deleted manually in N9E; recreate cleanly
            existing_n9e_id = 0

    if existing_n9e_id == 0:
        # Check whether an identical rule name already exists in N9E to guarantee idempotency
        cur_rules = _list_n9e_rules(auth_header, [bg_id], n9e_req_fn=n9e_req_fn)
        matched = next(
            (
                r for r in cur_rules
                if r.get("name") == rule_payload["name"]
                or (isinstance(r.get("annotations"), dict) and r["annotations"].get("obshub_binding_key") == binding_key)
            ),
            None,
        )
        if matched and matched.get("id"):
            n9e_rule_id = int(matched["id"])
            st, res = n9e_req_fn(
                "PUT",
                f"/api/n9e/busi-group/{bg_id}/alert-rule/{n9e_rule_id}",
                auth_header=auth_header,
                payload=rule_payload,
            )
            if st != 200 or res.get("err"):
                logdata.fail(f"更新夜莺告警规则失败: {res.get('err') or f'HTTP {st}'}", 502)
            action = "updated"
        else:
            st, res = n9e_req_fn(
                "POST",
                f"/api/n9e/busi-group/{bg_id}/alert-rules",
                auth_header=auth_header,
                payload=[rule_payload],
            )
            if st != 200 or res.get("err"):
                logdata.fail(f"创建夜莺告警规则失败: {res.get('err') or f'HTTP {st}'}", 502)
            dat = res.get("dat")
            if isinstance(dat, dict):
                # N9E returns {rule_name: error_msg} where empty string means success
                err_val = dat.get(rule_payload["name"])
                if err_val:
                    logdata.fail(f"夜莺校验告警规则失败: {err_val}", 400)
            # Re-fetch to resolve created n9e_rule_id
            after_rules = _list_n9e_rules(auth_header, [bg_id], n9e_req_fn=n9e_req_fn)
            created_r = next((r for r in after_rules if r.get("name") == rule_payload["name"]), None)
            n9e_rule_id = int(created_r["id"]) if created_r and created_r.get("id") else 0
            action = "created"

    now_ts = _now()
    params_json = json.dumps(compiled["params"], ensure_ascii=False)
    if existing_row is not None:
        bid = int(existing_row["id"])
        db.execute(
            """UPDATE rd_wizard_alert_bindings
               SET n9e_rule_id=?, busi_group_id=?, name=?, intent=?, target_type=?, target_name=?,
                   env=?, params_json=?, prom_ql=?, severity=?, enabled=?, created_by=?, updated_at=?
               WHERE id=?""",
            (
                n9e_rule_id,
                bg_id,
                compiled["name"],
                compiled["intent"],
                compiled["target_type"],
                compiled["target_name"],
                compiled["env"],
                params_json,
                compiled["prom_ql"],
                compiled["params"]["severity"],
                1 if compiled["params"]["enabled"] else 0,
                str(actor.get("username") or ""),
                now_ts,
                bid,
            ),
        )
    else:
        cur = db.execute(
            """INSERT INTO rd_wizard_alert_bindings(
                binding_key, n9e_rule_id, busi_group_id, name, intent, target_type, target_name,
                env, params_json, prom_ql, severity, enabled, created_by, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                binding_key,
                n9e_rule_id,
                bg_id,
                compiled["name"],
                compiled["intent"],
                compiled["target_type"],
                compiled["target_name"],
                compiled["env"],
                params_json,
                compiled["prom_ql"],
                compiled["params"]["severity"],
                1 if compiled["params"]["enabled"] else 0,
                str(actor.get("username") or ""),
                now_ts,
                now_ts,
            ),
        )
        bid = int(cur.lastrowid)

    heal_result = None
    heal_level = str(body.get("heal_level") or "").strip().upper()
    heal_playbook = str(body.get("heal_playbook_id") or "").strip()
    if heal_level in ("L1", "L2", "L3") and (heal_level == "L1" or heal_playbook):
        heal_params = body.get("heal_params") if isinstance(body.get("heal_params"), dict) else {}
        heal_result = self_healing.save_policy(
            db,
            actor,
            {
                "rule_id": n9e_rule_id,
                "binding_key": binding_key,
                "target_type": compiled["target_type"],
                "target_name": compiled["target_name"],
                "service_name": compiled["target_name"] if compiled["target_type"] == "service" else "",
                "env": compiled["env"],
                "level": heal_level,
                "playbook_id": heal_playbook,
                "params": heal_params,
                "cooldown_sec": body.get("heal_cooldown_sec", self_healing.DEFAULT_COOLDOWN_SEC),
                "blast_radius_pct": body.get("heal_blast_radius_pct", self_healing.DEFAULT_BLAST_RADIUS_PCT),
                "require_forensics": body.get("heal_require_forensics", True),
            },
        )

    return {
        "id": bid,
        "action": action,
        "binding_key": binding_key,
        "n9e_rule_id": n9e_rule_id,
        "name": compiled["name"],
        "intent": compiled["intent"],
        "prom_ql": compiled["prom_ql"],
        "params": compiled["params"],
        "heal_policy": heal_result["policy"] if heal_result else None,
    }


def list_bindings(db) -> list[dict]:
    rows = db.execute("SELECT * FROM rd_wizard_alert_bindings ORDER BY updated_at DESC, id DESC LIMIT 200").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["params"] = json.loads(d.pop("params_json") or "{}")
        except Exception:
            d["params"] = {}
        d["enabled"] = bool(d.get("enabled"))
        out.append(d)
    return out


def _rule_covers_target(rule: dict, target: str) -> bool:
    tl = target.lower()
    if not tl:
        return False
    name = str(rule.get("name") or "").lower()
    if tl in name:
        return True
    ann = rule.get("annotations") or {}
    if isinstance(ann, dict) and str(ann.get("obshub_target") or "").lower() == tl:
        return True
    rc = rule.get("rule_config") or {}
    if isinstance(rc, dict):
        for q in rc.get("queries") or []:
            pql = str((q or {}).get("prom_ql") or "").lower()
            if f'"{tl}"' in pql or f"'{tl}'" in pql:
                return True
    pql_top = str(rule.get("prom_ql") or "").lower()
    if f'"{tl}"' in pql_top:
        return True
    return False


def inspect_uncovered_assets(
    db,
    actor: dict,
    *,
    auth_header: str = "",
    vm_query_fn=None,
    n9e_req_fn=_n9e_request,
) -> dict:
    """Compare observed services/log stores/hosts against existing N9E rules & wizard bindings."""
    query_vm = vm_query_fn or _default_vm_query
    bg_ids = list(actor.get("busi_group_ids") or []) or [1]
    n9e_rules = _list_n9e_rules(auth_header, bg_ids, n9e_req_fn=n9e_req_fn)
    bindings = list_bindings(db)

    bound_targets = {(b["target_type"], b["target_name"].lower()) for b in bindings if b.get("enabled", True)}

    # 1. Discover services from onboarding records, log stores, VM trace/procstat/log metrics & vector tasks
    services: dict[str, dict] = {}
    try:
        for r in db.execute("SELECT service_name, env, store_id, trace_enabled FROM rd_onboarding_records").fetchall():
            svc = str(r["service_name"]).strip()
            if svc:
                services[svc] = {
                    "name": svc,
                    "env": str(r["env"] or "test"),
                    "sources": ["onboarding"],
                    "has_trace": bool(r["trace_enabled"]),
                    "has_log": True,
                    "has_procstat": False,
                }
    except Exception:
        pass

    def _upsert_service(name: str, source: str, *, env: str = "", has_trace: bool = False, has_log: bool = False, has_procstat: bool = False) -> None:
        svc_name = str(name or "").strip()
        if not svc_name:
            return
        entry = services.setdefault(
            svc_name,
            {"name": svc_name, "env": "", "sources": [], "has_trace": False, "has_log": False, "has_procstat": False},
        )
        if env and not entry["env"]:
            entry["env"] = env
        if has_trace:
            entry["has_trace"] = True
        if has_log:
            entry["has_log"] = True
        if has_procstat:
            entry["has_procstat"] = True
        if source and source not in entry["sources"]:
            entry["sources"].append(source)

    try:
        for r in db.execute("SELECT id, name FROM rdlog_stores").fetchall():
            sname = str(r["name"] or "").strip()
            if not sname or sname.startswith("rd_internal"):
                continue
            # Strip trailing -test / -prod / -dev suffix if matches an onboarded service
            base = re.sub(r"-(prod|test|dev|staging|uat)$", "", sname)
            key = base if base in services else sname
            _upsert_service(key, "log_store", has_log=True)
    except Exception:
        pass

    try:
        vm_svcs = query_vm("count by (service_name, deployment_environment) (traces_span_metrics_calls_total)") or []
        for s in vm_svcs:
            m = s.get("metric") or {}
            svc = str(m.get("service_name") or "").strip()
            env_val = str(m.get("deployment_environment") or "").strip().lower()
            _upsert_service(svc, "trace", env=env_val, has_trace=True)
    except Exception:
        pass

    try:
        vm_procs = query_vm("count by (service, env) (procstat_lookup_count)") or []
        for s in vm_procs:
            m = s.get("metric") or {}
            svc = str(m.get("service") or "").strip()
            if not svc or svc == "java-total-summary":
                continue
            env_val = str(m.get("env") or "").strip().lower()
            _upsert_service(svc, "procstat", env=env_val, has_procstat=True)
    except Exception:
        pass

    try:
        vm_log_err = query_vm("count by (service_name, env) (obshub_log_error_events_total)") or []
        for s in vm_log_err:
            m = s.get("metric") or {}
            svc = str(m.get("service_name") or "").strip()
            env_val = str(m.get("env") or "").strip().lower()
            _upsert_service(svc, "log_metric", env=env_val, has_log=True)
    except Exception:
        pass

    if vm_query_fn is None and log_error_metrics is not None:
        try:
            for item in log_error_metrics.list_recent_error_services() or []:
                _upsert_service(
                    str(item.get("service_name") or ""),
                    "log_es",
                    env=str(item.get("env") or "").strip().lower(),
                    has_log=True,
                )
        except Exception:
            pass

    try:
        host_envs = {
            str(r["host"] or "").strip(): str(r["host_group"] or "").strip().lower()
            for r in db.execute("SELECT host, host_group FROM collector_nodes").fetchall()
        }
        for r in db.execute("SELECT host, containers_json FROM collector_vector_tasks WHERE enabled=1").fetchall():
            h = str(r["host"] or "").strip()
            raw_c = str(r["containers_json"] or "[]")
            try:
                c_list = json.loads(raw_c)
            except Exception:
                c_list = []
            if not isinstance(c_list, list):
                continue
            hg = host_envs.get(h, "")
            inferred_env = hg if hg in ("prod", "test", "dev", "staging", "uat") else ""
            for cname in c_list:
                cs = str(cname or "").strip()
                if cs:
                    _upsert_service(cs, "collector_task", env=inferred_env, has_log=True)
    except Exception:
        pass

    # 2. Discover hosts from collector_nodes and N9E targets
    hosts: dict[str, dict] = {}
    for node in collector_hub.list_nodes(db):
        h = str(node.get("host") or "").strip()
        if h:
            hosts[h] = {"name": h, "ip": str(node.get("ip") or ""), "online": bool(node.get("online")), "source": "collector"}

    st_t, res_t = n9e_req_fn("GET", "/api/n9e/targets?p=1&limit=100", auth_header=auth_header)
    if st_t == 200:
        for t in (res_t.get("dat") or {}).get("list") or []:
            ident = str(t.get("ident") or "").strip()
            if ident and ident not in hosts:
                hosts[ident] = {"name": ident, "ip": str(t.get("host_ip") or ""), "online": True, "source": "n9e_target"}

    def _recommend_service_intents(meta: dict) -> list[str]:
        intents: list[str] = []
        if meta.get("has_procstat"):
            intents.append("process_down")
        if meta.get("has_trace"):
            intents.extend(["trace_error_rate", "trace_p95_latency"])
        if meta.get("has_log"):
            intents.append("log_error_burst")
        return intents or ["log_error_burst"]

    uncovered_services: list[dict] = []
    for svc, meta in sorted(services.items()):
        covered = ("service", svc.lower()) in bound_targets or any(_rule_covers_target(r, svc) for r in n9e_rules)
        if not covered:
            uncovered_services.append({
                **meta,
                "target_type": "service",
                "recommended_intents": _recommend_service_intents(meta),
            })

    uncovered_hosts: list[dict] = []
    for h, meta in sorted(hosts.items()):
        covered = ("host", h.lower()) in bound_targets or any(_rule_covers_target(r, h) for r in n9e_rules)
        if not covered:
            uncovered_hosts.append({
                **meta,
                "target_type": "host",
                "recommended_intents": ["host_resource_high"],
            })

    return {
        "uncovered_count": len(uncovered_services) + len(uncovered_hosts),
        "uncovered_services": uncovered_services,
        "uncovered_hosts": uncovered_hosts,
        "total_services": len(services),
        "total_hosts": len(hosts),
        "can_write": can_write_alerts(actor),
        "checked_at": _now(),
    }


def apply_standard_pack(
    db,
    actor: dict,
    body: dict,
    *,
    auth_header: str = "",
    n9e_req_fn=_n9e_request,
    vm_query_range_fn=None,
) -> dict:
    """Idempotently enable a standard protection alert pack for one or more services/hosts."""
    require_alert_write(actor)
    bg_id = logdata.integer(body.get("busi_group_id", 1), "业务组 ID", 1, 1_000_000_000)
    notify_channels = body.get("notify_channels") if isinstance(body.get("notify_channels"), list) else []
    notify_groups = body.get("notify_groups") if isinstance(body.get("notify_groups"), list) else []
    targets = body.get("targets")
    if not isinstance(targets, list) or not targets:
        # Convenience single-target mode
        single_name = str(body.get("target_name") or "").strip()
        single_type = str(body.get("target_type") or "service").strip()
        if not single_name:
            logdata.fail("请至少选择一个待防护的业务或主机", 400)
        targets = [{"target_type": single_type, "target_name": single_name, "env": body.get("env") or ""}]

    results: list[dict] = []
    created_cnt = 0
    updated_cnt = 0

    for item in targets[:20]:
        if not isinstance(item, dict):
            continue
        ttype = str(item.get("target_type") or "service").strip()
        tname = str(item.get("target_name") or "").strip()
        tenv = str(item.get("env") or "").strip()
        if not tname:
            continue

        if ttype == "host":
            specs = [
                {"intent": "host_resource_high", "metric_kind": "cpu", "threshold": 85},
                {"intent": "host_resource_high", "metric_kind": "mem", "threshold": 85},
                {"intent": "host_resource_high", "metric_kind": "disk", "threshold": 85},
            ]
        else:
            raw_intents = item.get("intents") if isinstance(item.get("intents"), list) else body.get("intents")
            allowed_intents = {str(x).strip() for x in (raw_intents or []) if str(x).strip()}
            need_p95 = (not allowed_intents) or ("trace_p95_latency" in allowed_intents)
            bl_p95 = (
                compute_alert_baseline(
                    {"intent": "trace_p95_latency", "target_name": tname, "env": tenv},
                    vm_query_range_fn=vm_query_range_fn,
                )
                if need_p95
                else {"recommended_threshold": 500}
            )
            default_specs = [
                {"intent": "process_down", "threshold": 0},
                {"intent": "trace_error_rate", "threshold": 5},
                {"intent": "trace_p95_latency", "threshold": bl_p95["recommended_threshold"]},
                {"intent": "log_error_burst", "threshold": 20},
            ]
            specs = [sp for sp in default_specs if (not allowed_intents or sp["intent"] in allowed_intents)]
            if not specs:
                specs = [{"intent": "log_error_burst", "threshold": 20}]

        for sp in specs:
            res = save_wizard_alert(
                db,
                actor,
                {
                    "intent": sp["intent"],
                    "target_name": tname,
                    "env": tenv,
                    "metric_kind": sp.get("metric_kind", "cpu"),
                    "threshold": sp["threshold"],
                    "busi_group_id": bg_id,
                    "notify_channels": notify_channels,
                    "notify_groups": notify_groups,
                },
                auth_header=auth_header,
                n9e_req_fn=n9e_req_fn,
            )
            if res["action"] == "created":
                created_cnt += 1
            else:
                updated_cnt += 1
            results.append(res)

    return {
        "ok": True,
        "created": created_cnt,
        "updated": updated_cnt,
        "total": len(results),
        "rules": results,
    }


def toggle_wizard_alert(
    db,
    actor: dict,
    binding_id,
    body: dict | None = None,
    *,
    auth_header: str = "",
    n9e_req_fn=_n9e_request,
) -> dict:
    """Enable or disable a wizard-managed alert rule both in Nightingale and rd_wizard_alert_bindings."""
    require_alert_write(actor)
    bid = logdata.integer(binding_id, "规则绑定 ID", 1, 1_000_000_000)
    row = db.execute("SELECT * FROM rd_wizard_alert_bindings WHERE id=?", (bid,)).fetchone()
    if row is None:
        logdata.fail(f"告警规则绑定 #{bid} 不存在", 404)
    try:
        params = json.loads(row["params_json"] or "{}")
        if not isinstance(params, dict):
            params = {}
    except Exception:
        params = {}
    current_enabled = bool(row["enabled"])
    next_enabled = bool((body or {}).get("enabled")) if isinstance(body, dict) and "enabled" in body else (not current_enabled)
    params.update({
        "intent": params.get("intent") or row["intent"],
        "target_name": params.get("target_name") or row["target_name"],
        "env": params.get("env") if "env" in params else row["env"],
        "busi_group_id": int(params.get("busi_group_id") or row["busi_group_id"] or 1),
        "name": row["name"],
        "enabled": next_enabled,
    })
    res = save_wizard_alert(db, actor, params, auth_header=auth_header, n9e_req_fn=n9e_req_fn)
    res["enabled"] = next_enabled
    return res


def delete_wizard_alert(
    db,
    actor: dict,
    binding_id,
    *,
    auth_header: str = "",
    n9e_req_fn=_n9e_request,
) -> dict:
    """Delete a wizard-managed binding and best-effort remove its Nightingale alert rule."""
    require_alert_write(actor)
    bid = logdata.integer(binding_id, "规则绑定 ID", 1, 1_000_000_000)
    row = db.execute(
        "SELECT id, binding_key, n9e_rule_id, busi_group_id, name FROM rd_wizard_alert_bindings WHERE id=?",
        (bid,),
    ).fetchone()
    if row is None:
        logdata.fail(f"告警规则绑定 #{bid} 不存在", 404)

    n9e_rule_id = int(row["n9e_rule_id"] or 0)
    bg_id = int(row["busi_group_id"] or 1)
    binding_key = str(row["binding_key"] or "")
    n9e_deleted = False
    n9e_error = ""
    if n9e_rule_id > 0:
        st, res = n9e_req_fn(
            "DELETE",
            f"/api/n9e/busi-group/{bg_id}/alert-rules",
            auth_header=auth_header,
            payload={"ids": [n9e_rule_id]},
        )
        n9e_deleted = (st == 200 and not res.get("err"))
        if not n9e_deleted:
            n9e_error = str(res.get("err") or f"HTTP {st}")

    db.execute("DELETE FROM rd_wizard_alert_bindings WHERE id=?", (bid,))
    if binding_key:
        try:
            db.execute(
                "UPDATE rd_heal_playbooks SET enabled=0, rule_id=0, binding_key='', updated_at=? WHERE binding_key=?",
                (_now(), binding_key),
            )
        except Exception:
            pass

    return {
        "deleted": bid,
        "name": str(row["name"] or ""),
        "n9e_rule_id": n9e_rule_id,
        "n9e_deleted": n9e_deleted,
        "n9e_error": n9e_error,
    }


def dispatch(db, method: str, path: str, qs: dict, body: dict, actor, *, auth_header: str = ""):
    if method == "GET" and path == "/rd/wizard/alert-meta":
        return (200, list_n9e_metadata(auth_header, actor))
    if method == "GET" and path == "/rd/wizard/alert-baseline":
        return (200, compute_alert_baseline(qs))
    if method == "POST" and path == "/rd/wizard/alert-preview":
        return (200, compile_alert_intent(body))
    if method == "GET" and path == "/rd/wizard/alerts":
        return (200, {"items": list_bindings(db), "can_write": can_write_alerts(actor)})
    if method == "POST" and path == "/rd/wizard/alerts":
        return (200, save_wizard_alert(db, actor, body, auth_header=auth_header))
    m_tog = re.fullmatch(r"/rd/wizard/alerts/(\d+)/toggle", path)
    if m_tog and method == "POST":
        return (200, toggle_wizard_alert(db, actor, m_tog.group(1), body, auth_header=auth_header))
    m_del = re.fullmatch(r"/rd/wizard/alerts/(\d+)", path)
    if m_del and method == "DELETE":
        return (200, delete_wizard_alert(db, actor, m_del.group(1), auth_header=auth_header))
    if method == "GET" and path == "/rd/wizard/uncovered-assets":
        return (200, inspect_uncovered_assets(db, actor, auth_header=auth_header))
    if method == "POST" and path == "/rd/wizard/alerts/pack":
        return (200, apply_standard_pack(db, actor, body, auth_header=auth_header))
    return None
