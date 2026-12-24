"""ObsHub SSL Certificate Expiry Monitor Service.

Supports BOTH:
  1. Importing .pem/.crt certificate files (or pasting PEM) -> instant expiry tracking
  2. Remote TLS probing by hostname:port -> scheduled 01:00 auto-check (3/5/7d + urgent daily fallback) & on-demand refresh
  3. Prometheus /metrics exporter (`obshub_ssl_cert_days_left`, `obshub_ssl_probe_success`, `obshub_ssl_san_match`)
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from cert_parser import check_san_match, compute_status, parse_pem_bytes, probe_remote_tls

ROOT = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("SSL_STATE_DIR", str(ROOT / "state")))
DB_LOCK = threading.Lock()
PROBE_LOCK = threading.Lock()
SCHEDULE_WAKE_EVENT = threading.Event()

LOCAL_TZ = ZoneInfo(os.environ.get("TZ", "Asia/Shanghai"))
PROBE_TICK_SEC = int(os.environ.get("SSL_PROBE_TICK_SEC", "30"))
PROBE_WORKERS = int(os.environ.get("SSL_PROBE_WORKERS", "6"))
ALLOWED_INTERVAL_DAYS = (1, 3, 5, 7)

DEFAULT_SCHEDULE = {
    "auto_check_enabled": True,
    "check_hour": 1,
    "check_minute": 0,
    "interval_days": 3,
    "urgent_daily_fallback": True,
    "last_auto_check_at": None,
    "last_urgent_check_at": None,
    "next_auto_check_at": None,
}

_SCHEDULER_STATE: dict = {
    "scheduler_running": False,
    "probe_in_progress": False,
    "last_global_check_at": None,
    "last_run_duration_ms": None,
    "last_probed_count": 0,
    "last_updated_count": 0,
    "last_error_count": 0,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS ssl_certs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source TEXT NOT NULL,              -- 'import' or 'probe'
  domain TEXT NOT NULL,
  port INTEGER NOT NULL DEFAULT 443,
  sni_name TEXT NOT NULL DEFAULT '',
  san_json TEXT NOT NULL DEFAULT '[]',
  issuer TEXT NOT NULL DEFAULT '',
  serial_number TEXT NOT NULL DEFAULT '',
  fingerprint_sha256 TEXT NOT NULL DEFAULT '',
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL,
  owner TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  last_checked_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_probe_status TEXT NOT NULL DEFAULT 'ok',
  last_probe_error TEXT NOT NULL DEFAULT '',
  san_match INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS ssl_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""

MIGRATIONS = [
    ("fingerprint_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("last_probe_status", "TEXT NOT NULL DEFAULT 'ok'"),
    ("last_probe_error", "TEXT NOT NULL DEFAULT ''"),
    ("san_match", "INTEGER NOT NULL DEFAULT 1"),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _compute_next_run(
    hour: int,
    minute: int,
    interval_days: int,
    after_dt: datetime | None = None,
    from_last_run: bool = False,
) -> str:
    now_local = datetime.now(LOCAL_TZ)
    if from_last_run and after_dt is not None:
        base_local = after_dt.astimezone(LOCAL_TZ)
        candidate_date = base_local.date() + timedelta(days=interval_days)
        candidate = datetime(
            candidate_date.year, candidate_date.month, candidate_date.day, hour, minute, 0, tzinfo=LOCAL_TZ
        )
        if candidate > now_local:
            return candidate.astimezone(timezone.utc).isoformat()

    today_slot = datetime(
        now_local.year, now_local.month, now_local.day, hour, minute, 0, tzinfo=LOCAL_TZ
    )
    if today_slot > now_local:
        return today_slot.astimezone(timezone.utc).isoformat()
    tomorrow_date = now_local.date() + timedelta(days=1)
    tomorrow_slot = datetime(
        tomorrow_date.year, tomorrow_date.month, tomorrow_date.day, hour, minute, 0, tzinfo=LOCAL_TZ
    )
    return tomorrow_slot.astimezone(timezone.utc).isoformat()


def open_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "ssl_monitor.db"), timeout=20.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _load_schedule_locked(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM ssl_settings WHERE key='schedule'").fetchone()
    cfg = dict(DEFAULT_SCHEDULE)
    if row:
        try:
            saved = json.loads(row["value"])
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    if cfg["auto_check_enabled"] and not cfg.get("next_auto_check_at"):
        cfg["next_auto_check_at"] = _compute_next_run(
            int(cfg["check_hour"]), int(cfg["check_minute"]), int(cfg["interval_days"])
        )
        _save_schedule_locked(conn, cfg)
    return cfg


def _save_schedule_locked(conn: sqlite3.Connection, cfg: dict) -> None:
    conn.execute(
        """INSERT INTO ssl_settings (key, value, updated_at)
           VALUES ('schedule', ?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (json.dumps(cfg, ensure_ascii=False), _now_iso()),
    )


def get_schedule() -> dict:
    with DB_LOCK:
        conn = open_db()
        try:
            cfg = _load_schedule_locked(conn)
            conn.commit()
            return cfg
        finally:
            conn.close()


def update_schedule(patch: dict) -> dict:
    with DB_LOCK:
        conn = open_db()
        try:
            cfg = _load_schedule_locked(conn)
            if "auto_check_enabled" in patch:
                cfg["auto_check_enabled"] = bool(patch["auto_check_enabled"])
            if "check_hour" in patch:
                h = int(patch["check_hour"])
                if not (0 <= h <= 23):
                    raise ValueError("check_hour 必须在 0~23 之间")
                cfg["check_hour"] = h
            if "check_minute" in patch:
                m = int(patch["check_minute"])
                if not (0 <= m <= 59):
                    raise ValueError("check_minute 必须在 0~59 之间")
                cfg["check_minute"] = m
            if "interval_days" in patch:
                days = int(patch["interval_days"])
                if days not in ALLOWED_INTERVAL_DAYS:
                    raise ValueError("自动检查周期仅支持 1、3、5、7 天")
                cfg["interval_days"] = days
            if "urgent_daily_fallback" in patch:
                cfg["urgent_daily_fallback"] = bool(patch["urgent_daily_fallback"])

            if cfg["auto_check_enabled"]:
                last_dt = _parse_iso(cfg.get("last_auto_check_at"))
                cfg["next_auto_check_at"] = _compute_next_run(
                    int(cfg["check_hour"]),
                    int(cfg["check_minute"]),
                    int(cfg["interval_days"]),
                    after_dt=last_dt,
                    from_last_run=bool(last_dt),
                )
            else:
                cfg["next_auto_check_at"] = None

            _save_schedule_locked(conn, cfg)
            conn.commit()
        finally:
            conn.close()
    SCHEDULE_WAKE_EVENT.set()
    return cfg


def init_db() -> None:
    with DB_LOCK:
        conn = open_db()
        try:
            conn.executescript(SCHEMA)
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(ssl_certs)").fetchall()}
            for col, col_def in MIGRATIONS:
                if col not in existing:
                    conn.execute(f"ALTER TABLE ssl_certs ADD COLUMN {col} {col_def}")
            _load_schedule_locked(conn)
            conn.commit()
        finally:
            conn.close()


def _enrich_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    san_list = json.loads(d.pop("san_json") or "[]")
    d["san_list"] = san_list
    valid_to = _parse_iso(d.get("valid_to")) or datetime.now(timezone.utc)
    total_sec = (valid_to - datetime.now(timezone.utc)).total_seconds()
    days_left = int(total_sec // 86400)
    hours_left = int(total_sec // 3600)
    d["days_left"] = days_left
    d["hours_left"] = hours_left
    d["status"] = compute_status(days_left)
    d.setdefault("fingerprint_sha256", "")
    d.setdefault("last_probe_status", "ok")
    d.setdefault("last_probe_error", "")
    if d.get("source") == "probe":
        d["san_match"] = bool(check_san_match(d.get("sni_name") or d.get("domain") or "", san_list))
    else:
        d["san_match"] = bool(d.get("san_match", 1))
    return d


def _prom_escape(val: str) -> str:
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _probe_single_record(row: dict) -> dict:
    """Run TLS probe outside DB_LOCK and return update payload."""
    cid = row["id"]
    host = row["domain"]
    port = int(row["port"] or 443)
    sni = (row.get("sni_name") or host).strip()
    old_serial = row.get("serial_number") or ""
    old_valid_to = row.get("valid_to") or ""
    try:
        parsed = probe_remote_tls(host, port=port, sni_name=sni)
        changed = (parsed["serial_number"] != old_serial) or (parsed["valid_to"] != old_valid_to)
        return {
            "id": cid,
            "ok": True,
            "changed": changed,
            "parsed": parsed,
            "checked_at": _now_iso(),
        }
    except Exception as exc:
        return {
            "id": cid,
            "ok": False,
            "changed": False,
            "error": str(exc),
            "checked_at": _now_iso(),
        }


def _apply_probe_results(results: list[dict]) -> None:
    if not results:
        return
    with DB_LOCK:
        conn = open_db()
        try:
            for res in results:
                if res["ok"]:
                    p = res["parsed"]
                    conn.execute(
                        """UPDATE ssl_certs
                           SET san_json=?, issuer=?, serial_number=?, fingerprint_sha256=?,
                               valid_from=?, valid_to=?, last_checked_at=?,
                               last_probe_status='ok', last_probe_error='', san_match=?
                           WHERE id=?""",
                        (
                            json.dumps(p["san_list"], ensure_ascii=False),
                            p["issuer"],
                            p["serial_number"],
                            p.get("fingerprint_sha256", ""),
                            p["valid_from"],
                            p["valid_to"],
                            res["checked_at"],
                            1 if p.get("san_match", True) else 0,
                            res["id"],
                        ),
                    )
                else:
                    conn.execute(
                        """UPDATE ssl_certs
                           SET last_checked_at=?, last_probe_status='error', last_probe_error=?
                           WHERE id=?""",
                        (res["checked_at"], res["error"][:500], res["id"]),
                    )
            conn.commit()
        finally:
            conn.close()


def probe_certs_by_ids(cert_ids: list[int] | None = None, only_urgent: bool = False) -> dict:
    """Concurrently probe target certs (all probe certs or urgent <=7d/error subset)."""
    with PROBE_LOCK:
        _SCHEDULER_STATE["probe_in_progress"] = True
        started = time.monotonic()
        try:
            with DB_LOCK:
                conn = open_db()
                try:
                    if cert_ids is not None:
                        placeholders = ",".join("?" for _ in cert_ids)
                        rows = [
                            dict(r)
                            for r in conn.execute(
                                f"SELECT * FROM ssl_certs WHERE source='probe' AND id IN ({placeholders})",
                                cert_ids,
                            ).fetchall()
                        ]
                    else:
                        rows = [
                            dict(r)
                            for r in conn.execute("SELECT * FROM ssl_certs WHERE source='probe' ORDER BY id ASC").fetchall()
                        ]
                finally:
                    conn.close()

            now_dt = datetime.now(timezone.utc)
            targets: list[dict] = []
            for r in rows:
                if not only_urgent:
                    targets.append(r)
                    continue
                valid_to = _parse_iso(r.get("valid_to"))
                days_left = int((valid_to - now_dt).total_seconds() // 86400) if valid_to else 999
                if r.get("last_probe_status") == "error" or days_left <= 7:
                    targets.append(r)

            if not targets:
                return {"probed": 0, "updated": 0, "failed": 0, "duration_ms": 0}

            results: list[dict] = []
            workers = min(PROBE_WORKERS, max(1, len(targets)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_probe_single_record, r) for r in targets]
                for fut in as_completed(futures):
                    results.append(fut.result())

            _apply_probe_results(results)
            duration_ms = int((time.monotonic() - started) * 1000)
            probed = len(results)
            updated = sum(1 for x in results if x["ok"] and x["changed"])
            failed = sum(1 for x in results if not x["ok"])
            _SCHEDULER_STATE.update(
                {
                    "last_global_check_at": _now_iso(),
                    "last_run_duration_ms": duration_ms,
                    "last_probed_count": probed,
                    "last_updated_count": updated,
                    "last_error_count": failed,
                }
            )
            return {
                "probed": probed,
                "updated": updated,
                "failed": failed,
                "duration_ms": duration_ms,
            }
        finally:
            _SCHEDULER_STATE["probe_in_progress"] = False


def _run_scheduled_tick() -> None:
    cfg = get_schedule()
    if not cfg.get("auto_check_enabled"):
        return

    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(LOCAL_TZ)
    hour = int(cfg.get("check_hour", 1))
    minute = int(cfg.get("check_minute", 0))
    interval_days = int(cfg.get("interval_days", 3))
    next_dt = _parse_iso(cfg.get("next_auto_check_at"))

    if next_dt and now_utc >= next_dt:
        res = probe_certs_by_ids(only_urgent=False)
        done_iso = _now_iso()
        next_iso = _compute_next_run(hour, minute, interval_days, after_dt=now_utc, from_last_run=True)
        with DB_LOCK:
            conn = open_db()
            try:
                latest = _load_schedule_locked(conn)
                latest["last_auto_check_at"] = done_iso
                latest["last_urgent_check_at"] = done_iso
                latest["next_auto_check_at"] = next_iso
                _save_schedule_locked(conn, latest)
                conn.commit()
            finally:
                conn.close()
        sys.stdout.write(
            f"[ssl-monitor] scheduled-full probed={res['probed']} updated={res['updated']} "
            f"failed={res['failed']} next={next_iso}\n"
        )
        sys.stdout.flush()
        return

    if cfg.get("urgent_daily_fallback"):
        today_slot_local = datetime(
            now_local.year, now_local.month, now_local.day, hour, minute, 0, tzinfo=LOCAL_TZ
        )
        last_urgent = _parse_iso(cfg.get("last_urgent_check_at"))
        if now_local >= today_slot_local and (last_urgent is None or last_urgent.astimezone(LOCAL_TZ) < today_slot_local):
            res = probe_certs_by_ids(only_urgent=True)
            done_iso = _now_iso()
            with DB_LOCK:
                conn = open_db()
                try:
                    latest = _load_schedule_locked(conn)
                    latest["last_urgent_check_at"] = done_iso
                    _save_schedule_locked(conn, latest)
                    conn.commit()
                finally:
                    conn.close()
            if res["probed"] > 0:
                sys.stdout.write(
                    f"[ssl-monitor] scheduled-urgent probed={res['probed']} updated={res['updated']} failed={res['failed']}\n"
                )
                sys.stdout.flush()


def _scheduler_loop(stop_event: threading.Event) -> None:
    _SCHEDULER_STATE["scheduler_running"] = True
    while not stop_event.is_set():
        try:
            _run_scheduled_tick()
        except Exception as exc:
            sys.stderr.write(f"[ssl-monitor] auto-probe error: {exc}\n")
            sys.stderr.flush()
        SCHEDULE_WAKE_EVENT.wait(timeout=PROBE_TICK_SEC)
        SCHEDULE_WAKE_EVENT.clear()


_AUTH_CACHE: dict[str, float] = {}


def _verify_n9e_jwt(headers) -> tuple[bool, str]:
    base_url = os.environ.get("N9E_BASE_URL", "").rstrip("/")
    if not base_url:
        return True, ""
    auth = (headers.get("Authorization") or "").strip()
    # v0.4.2: 统一面向用户的认证错误文案为 ObsHub（观澜）
    if not auth.lower().startswith("bearer "):
        return False, "请先登录 ObsHub"
    token = auth[7:].strip()
    if not token:
        return False, "缺少有效 ObsHub Token"
    now = time.time()
    if _AUTH_CACHE.get(token, 0) > now:
        return True, ""
    req = urllib.request.Request(
        f"{base_url}/api/n9e/self/profile",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data.get("err") or not (data.get("dat") or {}).get("username"):
                return False, "ObsHub 登录态无效"
            _AUTH_CACHE[token] = now + 30.0
            return True, ""
    except urllib.error.HTTPError:
        return False, "ObsHub 登录态已失效，请重新登录"
    except Exception as exc:
        return False, f"ObsHub 认证校验失败: {exc}"


class SSLHandler(BaseHTTPRequestHandler):
    server_version = "obshub-ssl-monitor/0.3.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stdout.write(f"[ssl-monitor] {self.address_string()} - {fmt % args}\n")
        sys.stdout.flush()

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体超过 2 MiB 限制")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _build_certs_payload(self) -> dict:
        with DB_LOCK:
            conn = open_db()
            try:
                items = [_enrich_row(r) for r in conn.execute("SELECT * FROM ssl_certs ORDER BY valid_to ASC").fetchall()]
                schedule = _load_schedule_locked(conn)
            finally:
                conn.close()
        summary = {
            "total": len(items),
            "expired": sum(1 for x in items if x["status"] == "expired"),
            "expiring_soon": sum(1 for x in items if x["status"] == "expiring_soon"),
            "normal": sum(1 for x in items if x["status"] == "normal"),
            "probe_error": sum(1 for x in items if x.get("last_probe_status") == "error"),
            "san_mismatch": sum(1 for x in items if x.get("source") == "probe" and not x.get("san_match", True)),
        }
        meta = dict(_SCHEDULER_STATE)
        meta["schedule"] = schedule
        return {"summary": summary, "meta": meta, "items": items}

    def _handle(self, method: str) -> None:
        path = urlsplit(self.path).path.rstrip("/") or "/"

        if path == "/health":
            self._send_json(200, {"status": "ok", "service": "obshub-ssl-monitor", "scheduler": _SCHEDULER_STATE})
            return

        if method == "GET" and path in ("/ssl-console", "/"):
            html = (ROOT / "console.html").read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
            return

        if method == "GET" and path == "/metrics":
            with DB_LOCK:
                conn = open_db()
                try:
                    rows = [_enrich_row(r) for r in conn.execute("SELECT * FROM ssl_certs ORDER BY id ASC").fetchall()]
                finally:
                    conn.close()
            lines = [
                "# HELP obshub_ssl_cert_days_left Days remaining until SSL certificate expiration",
                "# TYPE obshub_ssl_cert_days_left gauge",
            ]
            for r in rows:
                labels = (
                    f'name="{_prom_escape(r["name"])}",'
                    f'domain="{_prom_escape(r["domain"])}",'
                    f'source="{_prom_escape(r["source"])}",'
                    f'issuer="{_prom_escape(r["issuer"])}"'
                )
                lines.append(f"obshub_ssl_cert_days_left{{{labels}}} {r['days_left']}")

            lines.extend([
                "# HELP obshub_ssl_probe_success Whether the last SSL probe succeeded (1=ok, 0=error)",
                "# TYPE obshub_ssl_probe_success gauge",
            ])
            for r in rows:
                if r["source"] != "probe":
                    continue
                val = 0 if r.get("last_probe_status") == "error" else 1
                lines.append(
                    f'obshub_ssl_probe_success{{name="{_prom_escape(r["name"])}",domain="{_prom_escape(r["domain"])}"}} {val}'
                )

            lines.extend([
                "# HELP obshub_ssl_san_match Whether the probed certificate SAN matches the target domain (1=match, 0=mismatch)",
                "# TYPE obshub_ssl_san_match gauge",
            ])
            for r in rows:
                if r["source"] != "probe":
                    continue
                val = 1 if r.get("san_match", True) else 0
                lines.append(
                    f'obshub_ssl_san_match{{name="{_prom_escape(r["name"])}",domain="{_prom_escape(r["domain"])}"}} {val}'
                )

            lines.extend([
                "# HELP obshub_ssl_probe_last_timestamp_seconds Unix timestamp of last certificate check",
                "# TYPE obshub_ssl_probe_last_timestamp_seconds gauge",
            ])
            for r in rows:
                dt = _parse_iso(r.get("last_checked_at"))
                ts = int(dt.timestamp()) if dt else 0
                lines.append(
                    f'obshub_ssl_probe_last_timestamp_seconds{{name="{_prom_escape(r["name"])}",domain="{_prom_escape(r["domain"])}"}} {ts}'
                )

            self._send(200, ("\n".join(lines) + "\n").encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return

        try:
            ok, auth_err = _verify_n9e_jwt(self.headers)
            if not ok:
                self._send_json(401, {"error": auth_err})
                return

            if method == "GET" and path == "/api/v1/ssl/certs":
                self._send_json(200, self._build_certs_payload())
                return

            if method == "GET" and path == "/api/v1/ssl/schedule":
                self._send_json(200, get_schedule())
                return

            if method == "PUT" and path == "/api/v1/ssl/schedule":
                body = self._read_json()
                updated_cfg = update_schedule(body)
                self._send_json(200, updated_cfg)
                return

            if method == "POST" and path == "/api/v1/ssl/probe-all":
                stats = probe_certs_by_ids(only_urgent=False)
                payload = self._build_certs_payload()
                payload["probe_result"] = stats
                self._send_json(200, payload)
                return

            if method == "POST" and path.startswith("/api/v1/ssl/certs/") and path.endswith("/probe"):
                parts = path.split("/")
                cid = int(parts[-2])
                with DB_LOCK:
                    conn = open_db()
                    try:
                        row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cid,)).fetchone()
                    finally:
                        conn.close()
                if not row:
                    self._send_json(404, {"error": "证书记录不存在"})
                    return
                if row["source"] != "probe":
                    self._send_json(400, {"error": "导入的静态证书不支持远程探测"})
                    return
                stats = probe_certs_by_ids(cert_ids=[cid], only_urgent=False)
                with DB_LOCK:
                    conn = open_db()
                    try:
                        updated_row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cid,)).fetchone()
                    finally:
                        conn.close()
                enriched = _enrich_row(updated_row)
                enriched["probe_result"] = stats
                self._send_json(200, enriched)
                return

            if method == "POST" and path == "/api/v1/ssl/import":
                body = self._read_json()
                pem = body.get("pem") or ""
                parsed = parse_pem_bytes(pem)
                name = (body.get("name") or parsed["domain"]).strip()
                owner = (body.get("owner") or "").strip()
                note = (body.get("note") or "").strip()
                now = _now_iso()
                with DB_LOCK:
                    conn = open_db()
                    try:
                        cur = conn.execute(
                            """INSERT INTO ssl_certs
                               (name, source, domain, port, sni_name, san_json, issuer, serial_number,
                                fingerprint_sha256, valid_from, valid_to, owner, note, last_checked_at, created_at,
                                last_probe_status, last_probe_error, san_match)
                               VALUES(?, 'import', ?, 443, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', '', 1)""",
                            (
                                name,
                                parsed["domain"],
                                json.dumps(parsed["san_list"], ensure_ascii=False),
                                parsed["issuer"],
                                parsed["serial_number"],
                                parsed.get("fingerprint_sha256", ""),
                                parsed["valid_from"],
                                parsed["valid_to"],
                                owner,
                                note,
                                now,
                                now,
                            ),
                        )
                        conn.commit()
                        row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cur.lastrowid,)).fetchone()
                    finally:
                        conn.close()
                self._send_json(200, _enrich_row(row))
                return

            if method == "POST" and path == "/api/v1/ssl/probe":
                body = self._read_json()
                hostname = (body.get("hostname") or "").strip()
                port = int(body.get("port") or 443)
                sni_name = (body.get("sni_name") or hostname).strip()
                parsed = probe_remote_tls(hostname, port=port, sni_name=sni_name)
                name = (body.get("name") or f"{hostname}:{port}").strip()
                owner = (body.get("owner") or "").strip()
                note = (body.get("note") or "").strip()
                now = _now_iso()
                with DB_LOCK:
                    conn = open_db()
                    try:
                        existing = conn.execute(
                            "SELECT id FROM ssl_certs WHERE source='probe' AND domain=? AND port=? LIMIT 1",
                            (parsed["domain"], port),
                        ).fetchone()
                        if existing:
                            conn.execute(
                                """UPDATE ssl_certs
                                   SET name=?, sni_name=?, san_json=?, issuer=?, serial_number=?,
                                       fingerprint_sha256=?, valid_from=?, valid_to=?,
                                       owner=CASE WHEN ?!='' THEN ? ELSE owner END,
                                       note=CASE WHEN ?!='' THEN ? ELSE note END,
                                       last_checked_at=?, last_probe_status='ok', last_probe_error='', san_match=?
                                   WHERE id=?""",
                                (
                                    name,
                                    sni_name,
                                    json.dumps(parsed["san_list"], ensure_ascii=False),
                                    parsed["issuer"],
                                    parsed["serial_number"],
                                    parsed.get("fingerprint_sha256", ""),
                                    parsed["valid_from"],
                                    parsed["valid_to"],
                                    owner,
                                    owner,
                                    note,
                                    note,
                                    now,
                                    1 if parsed.get("san_match", True) else 0,
                                    existing["id"],
                                ),
                            )
                            conn.commit()
                            row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (existing["id"],)).fetchone()
                        else:
                            cur = conn.execute(
                                """INSERT INTO ssl_certs
                                   (name, source, domain, port, sni_name, san_json, issuer, serial_number,
                                    fingerprint_sha256, valid_from, valid_to, owner, note, last_checked_at, created_at,
                                    last_probe_status, last_probe_error, san_match)
                                   VALUES(?, 'probe', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', '', ?)""",
                                (
                                    name,
                                    parsed["domain"],
                                    port,
                                    sni_name,
                                    json.dumps(parsed["san_list"], ensure_ascii=False),
                                    parsed["issuer"],
                                    parsed["serial_number"],
                                    parsed.get("fingerprint_sha256", ""),
                                    parsed["valid_from"],
                                    parsed["valid_to"],
                                    owner,
                                    note,
                                    now,
                                    now,
                                    1 if parsed.get("san_match", True) else 0,
                                ),
                            )
                            conn.commit()
                            row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cur.lastrowid,)).fetchone()
                    finally:
                        conn.close()
                self._send_json(200, _enrich_row(row))
                return

            if method == "DELETE" and path.startswith("/api/v1/ssl/certs/"):
                cid = int(path.rsplit("/", 1)[-1])
                with DB_LOCK:
                    conn = open_db()
                    try:
                        conn.execute("DELETE FROM ssl_certs WHERE id=?", (cid,))
                        conn.commit()
                    finally:
                        conn.close()
                self._send_json(200, {"deleted": cid})
                return

            self._send_json(404, {"error": f"未找到路由: {method} {path}"})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


def main() -> None:
    parser = argparse.ArgumentParser(description="ObsHub SSL Certificate Monitor")
    parser.add_argument("--host", default=os.environ.get("SSL_MONITOR_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SSL_MONITOR_PORT", "19690")))
    args = parser.parse_args()

    init_db()
    stop_event = threading.Event()
    scheduler = threading.Thread(target=_scheduler_loop, args=(stop_event,), name="ssl-auto-probe", daemon=True)
    scheduler.start()

    httpd = ThreadingHTTPServer((args.host, args.port), SSLHandler)
    print(f"[obshub-ssl-monitor] listening on http://{args.host}:{args.port} (state={STATE_DIR})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        SCHEDULE_WAKE_EVENT.set()
        httpd.server_close()


if __name__ == "__main__":
    main()