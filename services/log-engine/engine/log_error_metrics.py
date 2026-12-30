"""Low-overhead ES -> VictoriaMetrics log ERROR counter sync & service discovery (v0.4.16).

Closes two platform gaps without adding load to collector nodes:
  1. Periodically aggregates `level="ERROR"` counts per `(env, service_name)` via native ES
     `doc_values` (`composite` agg with `size: 0`, no scripts, no `_source`) over a settled
     sliding window `[last_end, now - lag_sec]`, then pushes monotonic counter samples for
     `obshub_log_error_events_total{env=...,service_name=...}` to VictoriaMetrics so
     `alert_wizard`'s `log_error_burst` rules & Nightingale Rule #17 work end to end.
  2. Exposes a lightweight cached `list_recent_error_services()` lookup for
     `alert_wizard.inspect_uncovered_assets()` so services without OTel traces (including ACK
     Kubernetes pods such as `im-meeting-prod` and `im-easemob-webhook-prod`) are visible.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import re
import threading
import time
import urllib.request

import cockpit_bff
import dataflow

METRIC_NAME = "obshub_log_error_events_total"
DEFAULT_INTERVAL_SEC = 60
DEFAULT_LAG_SEC = 35
MAX_LOOKBACK_SEC = 300
HEARTBEAT_TTL_SEC = 3600.0
MAX_TRACKED_SERIES = 1000
MAX_AGG_PAGES = 20
DISCOVERY_CACHE_TTL_SEC = 300.0

_PROM_LABEL_CTRL_RE = re.compile(r"[\r\n\x00-\x1f]")


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, val))


def is_enabled() -> bool:
    flag = os.environ.get("OBSHUB_LOG_ERROR_METRIC_ENABLED", "1").strip().lower()
    ingest_mode = os.environ.get("RD_INGEST_MODE", "local").strip().lower()
    return flag not in ("0", "false", "no", "off") and ingest_mode == "kafka"


def _vm_import_url() -> str:
    return cockpit_bff._vm_base_url().rstrip("/") + "/api/v1/import/prometheus"


def _clean_str(val) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _escape_prom_val(val: str) -> str:
    cleaned = _PROM_LABEL_CTRL_RE.sub("", str(val or "").strip())
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _iso_utc(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _active_utc_days(start_ms: int, end_ms: int) -> list[str]:
    d0 = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).date()
    d1 = datetime.fromtimestamp(end_ms / 1000.0, tz=timezone.utc).date()
    days: list[str] = []
    cur = d0
    while cur <= d1 and len(days) < 3:
        days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days


def _build_index_path(ns: str, days: list[str]) -> str:
    patterns = [f"{ns}-s*-{d}" for d in days]
    return "/" + ",".join(patterns) + "/_search"


def _default_vm_post(url: str, payload: bytes, headers: dict[str, str]) -> int:
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=4.0) as resp:
        return int(getattr(resp, "status", 204) or 204)


def _format_prom_line(env_val: str, svc_name: str, value: int, ts_ms: int) -> str:
    labels = [f'service_name="{_escape_prom_val(svc_name)}"']
    if env_val:
        labels.insert(0, f'env="{_escape_prom_val(env_val)}"')
    return f"{METRIC_NAME}{{{','.join(labels)}}} {int(value)} {int(ts_ms)}"


def _load_namespace_and_stores(open_db_fn) -> tuple[str, dict[int, str]]:
    conn = open_db_fn()
    try:
        ns = dataflow.namespace(conn)
        store_names: dict[int, str] = {}
        try:
            for row in conn.execute("SELECT id, name FROM rdlog_stores").fetchall():
                sid = int(row["id"]) if hasattr(row, "keys") else int(row[0])
                sname = str(row["name"] if hasattr(row, "keys") else row[1]).strip()
                if sname:
                    store_names[sid] = sname
        except Exception:
            pass
        return ns, store_names
    finally:
        conn.close()


def _query_es_error_buckets(es_fn, index_path: str, start_iso: str, end_iso: str, store_names: dict[int, str]) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    after_key = None
    params = {
        "ignore_unavailable": "true",
        "allow_no_indices": "true",
        "allow_partial_search_results": "true",
    }
    for _ in range(MAX_AGG_PAGES):
        composite: dict = {
            "size": 200,
            "sources": [
                {"env": {"terms": {"field": "fields.env", "missing_bucket": True}}},
                {"svc": {"terms": {"field": "fields.service", "missing_bucket": True}}},
                {"svc_name": {"terms": {"field": "fields.service_name", "missing_bucket": True}}},
                {"store": {"terms": {"field": "store_id", "missing_bucket": True}}},
            ],
        }
        if after_key is not None:
            composite["after"] = after_key
        body = {
            "size": 0,
            "track_total_hits": False,
            "timeout": "3s",
            "query": {
                "bool": {
                    "filter": [
                        {"range": {"ts": {"gt": start_iso, "lte": end_iso}}},
                        {"term": {"level": "ERROR"}},
                    ]
                }
            },
            "aggs": {"by_svc": {"composite": composite}},
        }
        resp = es_fn("POST", index_path, body, params=params, timeout=5)
        if not isinstance(resp, dict):
            break
        agg = (resp.get("aggregations") or {}).get("by_svc") or {}
        buckets = agg.get("buckets") or []
        for bucket in buckets:
            cnt = int(bucket.get("doc_count") or 0)
            if cnt <= 0:
                continue
            key = bucket.get("key") or {}
            env_val = _clean_str(key.get("env"))
            svc_val = _clean_str(key.get("svc_name")) or _clean_str(key.get("svc"))
            if not svc_val and key.get("store") is not None:
                try:
                    svc_val = store_names.get(int(key["store"]), "")
                except (TypeError, ValueError):
                    svc_val = ""
            if not svc_val:
                continue
            pair = (env_val, svc_val)
            counts[pair] = counts.get(pair, 0) + cnt
        after_key = agg.get("after_key")
        if not after_key or len(buckets) < 200:
            break
    return counts


class LogErrorMetricsSyncer:
    """Thread-safe monotonic accumulator syncing ES ERROR counts into VictoriaMetrics."""

    def __init__(
        self,
        open_db_fn,
        *,
        es_fn=dataflow.es,
        vm_post_fn=_default_vm_post,
        now_fn=time.time,
        interval_sec: int | None = None,
        lag_sec: int | None = None,
    ) -> None:
        self._open_db_fn = open_db_fn
        self._es_fn = es_fn
        self._vm_post_fn = vm_post_fn
        self._now_fn = now_fn
        self._interval_sec = interval_sec if interval_sec is not None else _int_env("OBSHUB_LOG_ERROR_METRIC_INTERVAL_SEC", DEFAULT_INTERVAL_SEC, 15, 300)
        self._lag_sec = lag_sec if lag_sec is not None else _int_env("OBSHUB_LOG_ERROR_METRIC_LAG_SEC", DEFAULT_LAG_SEC, 10, 120)
        self._lock = threading.Lock()
        self._namespace: str | None = None
        self._store_names: dict[int, str] = {}
        self._last_end_ms: int | None = None
        self._totals: dict[tuple[str, str], int] = {}
        self._last_active: dict[tuple[str, str], float] = {}
        self._discovery_cache_at: float = 0.0
        self._discovery_cache: list[dict] = []

    def _ensure_metadata(self, *, refresh_stores: bool = False) -> tuple[str, dict[int, str]]:
        if self._namespace is None or refresh_stores:
            ns, stores = _load_namespace_and_stores(self._open_db_fn)
            self._namespace = ns
            self._store_names = stores
        return self._namespace, self._store_names

    def sync_once(self) -> dict:
        with self._lock:
            now_sec = float(self._now_fn())
            now_ms = int(now_sec * 1000)
            end_ms = now_ms - self._lag_sec * 1000
            min_start_ms = end_ms - MAX_LOOKBACK_SEC * 1000
            if self._last_end_ms is None:
                start_ms = end_ms - self._interval_sec * 1000
            else:
                start_ms = max(self._last_end_ms, min_start_ms)

            if end_ms <= start_ms:
                return {"ok": True, "skipped": True, "reason": "window_empty", "series_pushed": 0}

            try:
                ns, store_names = self._ensure_metadata()
                days = _active_utc_days(start_ms, end_ms)
                index_path = _build_index_path(ns, days)
                deltas = _query_es_error_buckets(
                    self._es_fn,
                    index_path,
                    _iso_utc(start_ms),
                    _iso_utc(end_ms),
                    store_names,
                )
            except Exception as exc:
                logging.warning("obshub_log_error_events_total ES query skipped: %s: %s", type(exc).__name__, exc)
                return {"ok": False, "stage": "es", "error": str(exc), "series_pushed": 0}

            next_totals = dict(self._totals)
            next_active = dict(self._last_active)
            first_seen: set[tuple[str, str]] = set()
            total_delta = 0

            for key, inc in deltas.items():
                if inc <= 0:
                    continue
                if key not in next_totals:
                    first_seen.add(key)
                next_totals[key] = next_totals.get(key, 0) + inc
                next_active[key] = now_sec
                total_delta += inc

            lines: list[str] = []
            series_keys: list[tuple[str, str]] = []
            for key, val in sorted(next_totals.items()):
                last_seen = next_active.get(key, 0.0)
                if (now_sec - last_seen) > HEARTBEAT_TTL_SEC and key not in deltas:
                    continue
                env_val, svc_name = key
                if key in first_seen:
                    lines.append(_format_prom_line(env_val, svc_name, 0, end_ms - 60_000))
                lines.append(_format_prom_line(env_val, svc_name, val, end_ms))
                series_keys.append(key)

            if lines:
                payload = ("\n".join(lines) + "\n").encode("utf-8")
                headers = {"Content-Type": "text/plain; charset=utf-8", **cockpit_bff._vm_auth_headers()}
                try:
                    status = self._vm_post_fn(_vm_import_url(), payload, headers)
                    if status // 100 != 2:
                        logging.warning("obshub_log_error_events_total VM import returned HTTP %s", status)
                        return {"ok": False, "stage": "vm", "status": status, "series_pushed": 0}
                except Exception as exc:
                    logging.warning("obshub_log_error_events_total VM push skipped: %s: %s", type(exc).__name__, exc)
                    return {"ok": False, "stage": "vm", "error": str(exc), "series_pushed": 0}

            # Evict oldest stale entries if tracked service cardinality grows large
            stale_keys = [k for k, ts in next_active.items() if (now_sec - ts) > HEARTBEAT_TTL_SEC]
            for k in stale_keys:
                next_totals.pop(k, None)
                next_active.pop(k, None)
            if len(next_totals) > MAX_TRACKED_SERIES:
                ordered = sorted(next_active.items(), key=lambda item: item[1])
                for k, _ in ordered[: len(next_totals) - MAX_TRACKED_SERIES]:
                    next_totals.pop(k, None)
                    next_active.pop(k, None)

            self._totals = next_totals
            self._last_active = next_active
            self._last_end_ms = end_ms
            return {
                "ok": True,
                "skipped": False,
                "series_pushed": len(series_keys),
                "total_delta": total_delta,
                "window_end_ms": end_ms,
            }

    def list_recent_error_services(self, force: bool = False) -> list[dict]:
        """Return services seen in ES ERROR logs over the past 24h (5m cached, fail-open)."""
        now_sec = float(self._now_fn())
        with self._lock:
            if not force and self._discovery_cache and (now_sec - self._discovery_cache_at) < DISCOVERY_CACHE_TTL_SEC:
                return list(self._discovery_cache)
            try:
                ns, store_names = self._ensure_metadata()
                end_ms = int(now_sec * 1000)
                start_ms = end_ms - 24 * 3600 * 1000
                days = _active_utc_days(start_ms, end_ms)
                index_path = _build_index_path(ns, days)
                buckets = _query_es_error_buckets(
                    self._es_fn,
                    index_path,
                    _iso_utc(start_ms),
                    _iso_utc(end_ms),
                    store_names,
                )
            except Exception as exc:
                logging.warning("list_recent_error_services ES query skipped: %s: %s", type(exc).__name__, exc)
                return [{"service_name": svc, "env": env} for env, svc in sorted(self._totals.keys())]

            seen: dict[tuple[str, str], int] = {}
            for (env_val, svc_name), cnt in buckets.items():
                pair = (env_val, svc_name)
                seen[pair] = seen.get(pair, 0) + cnt
            for (env_val, svc_name) in self._totals.keys():
                seen.setdefault((env_val, svc_name), 0)

            out = [
                {"env": env_val, "service_name": svc_name, "error_count_24h": cnt}
                for (env_val, svc_name), cnt in sorted(seen.items(), key=lambda kv: (kv[0][1].lower(), kv[0][0]))
            ]
            self._discovery_cache = out
            self._discovery_cache_at = now_sec
            return list(out)


_SYNCER_LOCK = threading.Lock()
_DEFAULT_SYNCER: LogErrorMetricsSyncer | None = None


def get_default_syncer(open_db_fn=None) -> LogErrorMetricsSyncer | None:
    global _DEFAULT_SYNCER
    with _SYNCER_LOCK:
        if _DEFAULT_SYNCER is None and open_db_fn is not None:
            _DEFAULT_SYNCER = LogErrorMetricsSyncer(open_db_fn)
        return _DEFAULT_SYNCER


def list_recent_error_services(open_db_fn=None) -> list[dict]:
    if not is_enabled():
        return []
    syncer = get_default_syncer(open_db_fn)
    if syncer is None:
        return []
    return syncer.list_recent_error_services()


def start_background_sync(open_db_fn) -> threading.Event | None:
    """Start the 60s daemon thread if enabled in Kafka mode; returns stop Event."""
    if not is_enabled():
        return None
    syncer = get_default_syncer(open_db_fn)
    assert syncer is not None
    stop_event = threading.Event()
    interval = syncer._interval_sec

    def _loop() -> None:
        # Small startup delay so DB/Kafka/ES init settles before the first poll
        if stop_event.wait(5.0):
            return
        while not stop_event.is_set():
            try:
                syncer.sync_once()
            except Exception as exc:
                logging.warning("log_error_metrics background tick failed: %s", exc)
            if stop_event.wait(float(interval)):
                break

    threading.Thread(target=_loop, name="obshub-log-error-metrics", daemon=True).start()
    return stop_event
