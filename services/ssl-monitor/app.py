"""ObsHub SSL Certificate Expiry Monitor Service.

Supports BOTH:
  1. Importing .pem/.crt certificate files (or pasting PEM) -> instant expiry tracking
  2. Remote TLS probing by hostname:port -> automated expiry tracking
  3. Prometheus /metrics exporter (`obshub_ssl_cert_days_left`) for native Nightingale alerting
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
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from cert_parser import compute_status, parse_pem_bytes, probe_remote_tls

ROOT = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("SSL_STATE_DIR", str(ROOT / "state")))
DB_LOCK = threading.Lock()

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
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL,
  owner TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  last_checked_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def open_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "ssl_monitor.db"), timeout=20.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _normalize_host(raw: str, default_port: int = 443) -> tuple[str, int]:
    s = (raw or "").strip().lower()
    if "://" in s:
        s = s.split("://", 1)[1]
    s = s.split("/", 1)[0].strip()
    port = default_port
    if ":" in s and not s.startswith("["):
        host_part, port_part = s.rsplit(":", 1)
        if port_part.isdigit():
            s = host_part.strip()
            port = int(port_part)
    if not s:
        raise ValueError("请输入有效的域名或 IP")
    if port <= 0 or port > 65535:
        raise ValueError("端口必须在 1-65535 之间")
    return s, port


def init_db() -> None:
    with DB_LOCK:
        conn = open_db()
        try:
            conn.executescript(SCHEMA)
            # Normalize existing domains & deduplicate historical duplicates (keep latest id)
            conn.execute("UPDATE ssl_certs SET domain = LOWER(TRIM(domain)) WHERE domain != LOWER(TRIM(domain))")
            conn.execute(
                """DELETE FROM ssl_certs
                   WHERE id NOT IN (
                     SELECT MAX(id) FROM ssl_certs GROUP BY source, domain, port
                   )"""
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_ssl_certs_target ON ssl_certs(source, domain, port)"
            )
            conn.commit()
        finally:
            conn.close()


def _enrich_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["san_list"] = json.loads(d.pop("san_json") or "[]")
    valid_to = datetime.fromisoformat(d["valid_to"])
    if valid_to.tzinfo is None:
        valid_to = valid_to.replace(tzinfo=timezone.utc)
    days_left = int((valid_to - datetime.now(timezone.utc)).total_seconds() // 86400)
    d["days_left"] = days_left
    d["status"] = compute_status(days_left)
    return d


def _prom_escape(val: str) -> str:
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


_AUTH_CACHE: dict[str, float] = {}


def _verify_n9e_jwt(headers) -> tuple[bool, str]:
    base_url = os.environ.get("N9E_BASE_URL", "").rstrip("/")
    if not base_url:
        return True, ""
    auth = (headers.get("Authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        return False, "请先登录夜莺"
    token = auth[7:].strip()
    if not token:
        return False, "缺少有效夜莺 Token"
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
                return False, "夜莺登录态无效"
            _AUTH_CACHE[token] = now + 30.0
            return True, ""
    except urllib.error.HTTPError:
        return False, "夜莺登录态已失效，请重新登录"
    except Exception as exc:
        return False, f"夜莺认证校验失败: {exc}"


class SSLHandler(BaseHTTPRequestHandler):
    server_version = "obshub-ssl-monitor/0.2.4"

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

    def _handle(self, method: str) -> None:
        path = urlsplit(self.path).path.rstrip("/") or "/"

        if path == "/health":
            self._send_json(200, {"status": "ok", "service": "obshub-ssl-monitor"})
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
            self._send(200, ("\n".join(lines) + "\n").encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return

        try:
            ok, auth_err = _verify_n9e_jwt(self.headers)
            if not ok:
                self._send_json(401, {"error": auth_err})
                return

            if method == "GET" and path == "/api/v1/ssl/certs":
                with DB_LOCK:
                    conn = open_db()
                    try:
                        items = [_enrich_row(r) for r in conn.execute("SELECT * FROM ssl_certs ORDER BY valid_to ASC").fetchall()]
                    finally:
                        conn.close()
                summary = {
                    "total": len(items),
                    "expired": sum(1 for x in items if x["status"] == "expired"),
                    "expiring_soon": sum(1 for x in items if x["status"] == "expiring_soon"),
                    "normal": sum(1 for x in items if x["status"] == "normal"),
                }
                self._send_json(200, {"summary": summary, "items": items})
                return

            if method == "POST" and path == "/api/v1/ssl/import":
                body = self._read_json()
                pem = body.get("pem") or ""
                parsed = parse_pem_bytes(pem)
                domain = (parsed["domain"] or "").strip().lower()
                name = (body.get("name") or domain).strip()
                owner = (body.get("owner") or "").strip()
                note = (body.get("note") or "").strip()
                now = _now_iso()
                updated = False
                with DB_LOCK:
                    conn = open_db()
                    try:
                        existing = conn.execute(
                            "SELECT * FROM ssl_certs WHERE source='import' AND domain=? AND port=443",
                            (domain,),
                        ).fetchone()
                        if existing is not None:
                            if existing["serial_number"] == parsed["serial_number"]:
                                self._send_json(
                                    409,
                                    {
                                        "error": f"证书 {domain}（相同序列号）已存在，无需重复导入",
                                        "existing_id": existing["id"],
                                    },
                                )
                                return
                            conn.execute(
                                """UPDATE ssl_certs
                                   SET name=?, san_json=?, issuer=?, serial_number=?,
                                       valid_from=?, valid_to=?, owner=?, note=?, last_checked_at=?
                                   WHERE id=?""",
                                (
                                    name or existing["name"],
                                    json.dumps(parsed["san_list"], ensure_ascii=False),
                                    parsed["issuer"],
                                    parsed["serial_number"],
                                    parsed["valid_from"],
                                    parsed["valid_to"],
                                    owner or existing["owner"],
                                    note or existing["note"],
                                    now,
                                    existing["id"],
                                ),
                            )
                            conn.commit()
                            row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (existing["id"],)).fetchone()
                            updated = True
                        else:
                            cur = conn.execute(
                                """INSERT INTO ssl_certs
                                   (name, source, domain, port, sni_name, san_json, issuer, serial_number,
                                    valid_from, valid_to, owner, note, last_checked_at, created_at)
                                   VALUES(?, 'import', ?, 443, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                (
                                    name,
                                    domain,
                                    json.dumps(parsed["san_list"], ensure_ascii=False),
                                    parsed["issuer"],
                                    parsed["serial_number"],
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
                res_obj = _enrich_row(row)
                res_obj["updated"] = updated
                self._send_json(200, res_obj)
                return

            if method == "POST" and path == "/api/v1/ssl/probe":
                body = self._read_json()
                raw_port = int(body.get("port") or 443)
                hostname, port = _normalize_host(body.get("hostname") or "", default_port=raw_port)
                sni_name = (body.get("sni_name") or hostname).strip().lower()
                with DB_LOCK:
                    conn = open_db()
                    try:
                        existing = conn.execute(
                            "SELECT id FROM ssl_certs WHERE source='probe' AND domain=? AND port=?",
                            (hostname, port),
                        ).fetchone()
                    finally:
                        conn.close()
                if existing is not None:
                    self._send_json(
                        409,
                        {
                            "error": f"域名 {hostname}:{port} 已在监控列表中，无需重复添加（可在列表行点击「检测」刷新）",
                            "existing_id": existing["id"],
                        },
                    )
                    return
                parsed = probe_remote_tls(hostname, port=port, sni_name=sni_name)
                name = (body.get("name") or f"{hostname}:{port}").strip()
                owner = (body.get("owner") or "").strip()
                note = (body.get("note") or "").strip()
                now = _now_iso()
                with DB_LOCK:
                    conn = open_db()
                    try:
                        cur = conn.execute(
                            """INSERT INTO ssl_certs
                               (name, source, domain, port, sni_name, san_json, issuer, serial_number,
                                valid_from, valid_to, owner, note, last_checked_at, created_at)
                               VALUES(?, 'probe', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                name,
                                hostname,
                                port,
                                sni_name,
                                json.dumps(parsed["san_list"], ensure_ascii=False),
                                parsed["issuer"],
                                parsed["serial_number"],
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
                    except sqlite3.IntegrityError:
                        self._send_json(
                            409,
                            {"error": f"域名 {hostname}:{port} 已在监控列表中，无需重复添加"},
                        )
                        return
                    finally:
                        conn.close()
                self._send_json(200, _enrich_row(row))
                return

            if method == "POST" and path.startswith("/api/v1/ssl/certs/") and path.endswith("/check"):
                cid = int(path.split("/")[-2])
                with DB_LOCK:
                    conn = open_db()
                    try:
                        row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cid,)).fetchone()
                    finally:
                        conn.close()
                if row is None:
                    self._send_json(404, {"error": "证书记录不存在"})
                    return
                if row["source"] != "probe":
                    self._send_json(400, {"error": "导入的离线证书不支持远程探测，请直接重新导入新证书覆盖更新"})
                    return
                parsed = probe_remote_tls(row["domain"], port=int(row["port"]), sni_name=row["sni_name"] or row["domain"])
                now = _now_iso()
                with DB_LOCK:
                    conn = open_db()
                    try:
                        conn.execute(
                            """UPDATE ssl_certs
                               SET san_json=?, issuer=?, serial_number=?, valid_from=?, valid_to=?, last_checked_at=?
                               WHERE id=?""",
                            (
                                json.dumps(parsed["san_list"], ensure_ascii=False),
                                parsed["issuer"],
                                parsed["serial_number"],
                                parsed["valid_from"],
                                parsed["valid_to"],
                                now,
                                cid,
                            ),
                        )
                        conn.commit()
                        updated_row = conn.execute("SELECT * FROM ssl_certs WHERE id=?", (cid,)).fetchone()
                    finally:
                        conn.close()
                self._send_json(200, _enrich_row(updated_row))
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

    def do_DELETE(self) -> None:
        self._handle("DELETE")


def main() -> None:
    parser = argparse.ArgumentParser(description="ObsHub SSL Certificate Monitor")
    parser.add_argument("--host", default=os.environ.get("SSL_MONITOR_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SSL_MONITOR_PORT", "19690")))
    args = parser.parse_args()

    init_db()
    httpd = ThreadingHTTPServer((args.host, args.port), SSLHandler)
    print(f"[obshub-ssl-monitor] listening on http://{args.host}:{args.port} (state={STATE_DIR})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
