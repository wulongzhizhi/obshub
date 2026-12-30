"""yxl-slim entrypoint: Locally Fused Log Management & Log Collection Engine for Nightingale.

Zero external proxy, zero standalone YXL login screen:
  - Serves YXL's original UI (/view/*, /static/*) embedded directly inside Nightingale
  - Authenticates all /rd/* control-plane calls via Nightingale JWT (Authorization: Bearer ...)
    or HMAC-signed gateway headers (n9e_bridge/auth.py)
  - Exposes ONLY the 16 fused pages (9 日志管理 + 7 日志采集) via /rd/menu
  - Dispatches all /rd/* endpoints across local engine modules (logdata, sysinput, ops,
    dataflow, agent_setup, collector_hub) backed by local persistent DB
  - Machine ingestion (/api/v1/log/push, /rd/ingest, /rd/agent-*) authenticated by store api_key
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import sqlite3
import sys
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
ENGINE_DIR = ROOT / "engine"
STATIC_DIR = ROOT / "static"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import agent_setup  # noqa: E402
import ai_alert_diagnoser  # noqa: E402
import ai_chat_archive  # noqa: E402  # v0.4.2: AI 会话超 30 条自动归档与删除审计 BFF
import ai_log_explainer  # noqa: E402  # v0.4.5: 单日志轻量 AI 中文翻译与排查思路引擎（L1/L2 指纹缓存 + 无锁 LLM 调用）
import ai_trace_explainer  # noqa: E402  # v0.4.6: 分布式链路确定性卡点分析与 10 年 SRE 性能 AI 排查引擎
import alert_wizard  # noqa: E402
import catalog  # noqa: E402
import collector_hub  # noqa: E402
import cockpit_bff  # noqa: E402
import dashboard_stats  # noqa: E402
import dataflow  # noqa: E402
import log_error_metrics  # noqa: E402
import logdata  # noqa: E402
import mysql_db  # noqa: E402
import onboarding  # noqa: E402
import ops  # noqa: E402
import runtime_mysql  # noqa: E402
import self_healing  # noqa: E402
import sysinput  # noqa: E402
from n9e_bridge.auth import AuthError, authenticate_request  # noqa: E402
from n9e_bridge.datasource_sync import NightingaleSyncClient  # noqa: E402

VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").is_file() else "0.1.0-slim"
STATE_DIR = Path(os.environ.get("RD_STATE_DIR", str(ROOT / "state")))
DB_LOCK = threading.Lock()

FUSED_PAGE_IDS = {
    # 日志管理 (9)
    "stores", "search", "saved", "fields", "timeline", "packs", "exports", "deadletters", "es-search",
    # 日志采集 (7)
    "collectors", "tasks", "parsers", "templates", "runs", "syslog", "flow",
}
FUSED_PAGES = [p for p in catalog.PAGES if p["id"] in FUSED_PAGE_IDS]
# v0.4.6.4: 研发工程师角色（RD-Engineer）最小权限白名单：仅开放日志查询、导出任务、链路追踪及日志/链路 AI 排查分析
RD_SCOPED_ROLES = {"RD-Engineer", "研发工程师"}
RD_FUSED_PAGE_IDS = {"search", "exports"}


def _is_rd_scoped(actor: dict | None) -> bool:
    if not actor or actor.get("role") == "admin":
        return False
    roles = {str(r).strip() for r in (actor.get("roles") or []) if str(r).strip()}
    return bool(roles & RD_SCOPED_ROLES)


def _rd_scoped_path_allowed(path: str, method: str) -> bool:
    if path in (
        "/rd/session",
        "/rd/profile",
        "/rd/menu",
        "/rd/license",
        "/api/v1/bridge/whoami",
        "/rd/ai/log-explain",
        "/rd/ai/trace-explain",
        "/rd/ai/status",
        "/rd/correlate",
        "/rd/query",
        "/rd/trace/retention",
    ):
        return True
    if path == "/rd/search" or path.startswith("/rd/search/"):
        # 环境字典增删仍受 admin 限制
        if path.startswith("/rd/search/envs") and method != "GET":
            return False
        return True
    if path == "/rd/exports" or path.startswith("/rd/exports/"):
        return True
    return False

SLIM_MODULES = (logdata, sysinput, ops, dataflow, agent_setup, collector_hub)
AGENT_OPEN = {
    "/rd/agent-file-backup",
    "/rd/ingest",
    "/rd/agent-heartbeat",
    "/rd/agent-batch",
    "/rd/collectors/agent-sync.py",
    "/rd/collectors/heartbeat",
    "/rd/collectors/sync",
}

MINIMAL_CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, passhash TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'admin', scope TEXT NOT NULL DEFAULT 'all',
  department TEXT NOT NULL DEFAULT '', post TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1, nickname TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT ''
);
"""


def _use_external_mysql() -> bool:
    return bool(os.environ.get("RD_ROLES_CONFIG", "").strip())


def _db_guard():
    return contextlib.nullcontext() if _use_external_mysql() else DB_LOCK


def open_db():
    if _use_external_mysql():
        return mysql_db.connect(runtime_mysql.read_profile())
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    db_path = STATE_DIR / "yxl_slim.db"
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    if _use_external_mysql():
        # Reuse existing YXL RDS MySQL schema as-is, only ensuring newly added ObsHub tables exist
        with DB_LOCK:
            conn = open_db()
            try:
                conn.execute("SELECT 1").fetchone()
                ddl = """
                CREATE TABLE IF NOT EXISTS collector_http_probes (
                  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                  name VARCHAR(96) NOT NULL UNIQUE,
                  host VARCHAR(128) NOT NULL,
                  category VARCHAR(32) NOT NULL DEFAULT 'cdn',
                  targets_json TEXT NOT NULL,
                  method VARCHAR(16) NOT NULL DEFAULT 'GET',
                  interval_sec INT NOT NULL DEFAULT 30,
                  timeout_sec INT NOT NULL DEFAULT 5,
                  expect_code INT NOT NULL DEFAULT 200,
                  follow_redirects TINYINT NOT NULL DEFAULT 1,
                  insecure_skip_verify TINYINT NOT NULL DEFAULT 0,
                  headers_json TEXT NOT NULL,
                  labels_json TEXT NOT NULL,
                  enabled TINYINT NOT NULL DEFAULT 1,
                  revision INT NOT NULL DEFAULT 1,
                  updated_at BIGINT NOT NULL DEFAULT 0
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
                if hasattr(conn, "execute_native"):
                    conn.execute_native(ddl)
                else:
                    conn.execute(ddl)
                # v0.3.16: 自定义运行环境配置表（MySQL 模式自动建表）
                env_ddl = """
                CREATE TABLE IF NOT EXISTS rdlog_envs (
                  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                  code VARCHAR(32) NOT NULL UNIQUE,
                  name VARCHAR(64) NOT NULL,
                  color VARCHAR(24) NOT NULL DEFAULT 'blue',
                  sort_order INT NOT NULL DEFAULT 10,
                  is_default TINYINT NOT NULL DEFAULT 0,
                  created_at VARCHAR(48) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
                if hasattr(conn, "execute_native"):
                    conn.execute_native(env_ddl)
                    conn.execute_native(onboarding.MYSQL_SCHEMA)
                    conn.execute_native(alert_wizard.MYSQL_SCHEMA)
                    conn.execute_native(ai_alert_diagnoser.MYSQL_SCHEMA)
                    conn.execute_native(ai_log_explainer.MYSQL_SCHEMA)
                    conn.execute_native(ai_trace_explainer.MYSQL_SCHEMA)
                    for arch_ddl in ai_chat_archive.MYSQL_SCHEMAS:
                        conn.execute_native(arch_ddl)
                    for heal_ddl in self_healing.MYSQL_SCHEMAS:
                        conn.execute_native(heal_ddl)
                else:
                    conn.execute(env_ddl)
                    conn.execute(onboarding.MYSQL_SCHEMA)
                    conn.execute(alert_wizard.MYSQL_SCHEMA)
                    conn.execute(ai_alert_diagnoser.MYSQL_SCHEMA)
                    conn.execute(ai_log_explainer.MYSQL_SCHEMA)
                    conn.execute(ai_trace_explainer.MYSQL_SCHEMA)
                    for arch_ddl in ai_chat_archive.MYSQL_SCHEMAS:
                        conn.execute(arch_ddl)
                    for heal_ddl in self_healing.MYSQL_SCHEMAS:
                        conn.execute(heal_ddl)
                try:
                    conn.execute("SELECT busi_group_id FROM rdlog_stores LIMIT 1").fetchone()
                except Exception:
                    alter_sql = "ALTER TABLE rdlog_stores ADD COLUMN busi_group_id BIGINT NOT NULL DEFAULT 0"
                    if hasattr(conn, "execute_native"):
                        conn.execute_native(alter_sql)
                    else:
                        conn.execute(alter_sql)
                conn.commit()
            finally:
                conn.close()
        return
    with DB_LOCK:
        conn = open_db()
        try:
            conn.executescript(MINIMAL_CORE_SCHEMA)
            for mod in (logdata, sysinput, ops, agent_setup, collector_hub, dashboard_stats, onboarding, alert_wizard, ai_alert_diagnoser, ai_log_explainer, ai_trace_explainer, ai_chat_archive, self_healing):
                if hasattr(mod, "SCHEMA"):
                    conn.executescript(mod.SCHEMA)
            if hasattr(dataflow, "ensure_schema"):
                with contextlib.suppress(Exception):
                    dataflow.ensure_schema(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(rdlog_stores)").fetchall()}
            if "busi_group_id" not in cols:
                conn.execute("ALTER TABLE rdlog_stores ADD COLUMN busi_group_id INTEGER NOT NULL DEFAULT 0")
            # Seed a default root user row so legacy FK/joins stay happy
            conn.execute(
                "INSERT OR IGNORE INTO users(id,username,role,scope,department,nickname) VALUES(1,'root','admin','all','','Nightingale Admin')"
            )
            conn.commit()
        finally:
            conn.close()


def _read_json_body(handler: BaseHTTPRequestHandler, allow_list: bool = False):
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length <= 0:
        return {}
    if length > 10 * 1024 * 1024:
        raise logdata.Problem("请求体超过 10 MiB 上限", 413)
    raw = handler.rfile.read(length)
    if (handler.headers.get("Content-Encoding") or "").strip().lower() == "gzip":
        try:
            raw = gzip.decompress(raw)
        except Exception as exc:
            raise logdata.Problem("gzip 解压失败", 400) from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise logdata.Problem("请求体不是合法 JSON", 400) from exc
    if isinstance(data, list) and allow_list:
        return data
    if not isinstance(data, dict):
        raise logdata.Problem("JSON 顶层必须是对象", 400)
    return data


def _is_internal_ip(addr: str) -> bool:
    raw = (addr or "").strip()
    if not raw:
        return False
    try:
        ip = ipaddress.ip_address(raw)
        return bool(ip.is_loopback or ip.is_private)
    except ValueError:
        return False


def _authorize_ai_webhook(handler: BaseHTTPRequestHandler, qs: dict) -> tuple[bool, dict | None]:
    """Allow Nightingale JWT/HMAC, matching OBSHUB_AI_WEBHOOK_TOKEN, or trusted internal Docker/loopback callers."""
    # 1. Standard user JWT or gateway HMAC takes precedence if headers present
    if handler.headers.get("Authorization") or handler.headers.get("X-ObsHub-Sig") or handler.headers.get("X-N9E-Sig"):
        try:
            actor_obj = authenticate_request(handler.headers)
            actor = actor_obj.to_legacy_actor()
            actor.setdefault("nickname", actor["username"])
            return True, actor
        except AuthError:
            pass

    # 2. Explicit webhook shared token when configured
    expected = os.environ.get("OBSHUB_AI_WEBHOOK_TOKEN", "").strip()
    provided = (
        handler.headers.get("X-ObsHub-Webhook-Token")
        or handler.headers.get("X-Webhook-Token")
        or qs.get("token")
        or ""
    ).strip()
    if expected:
        if provided and hmac.compare_digest(provided, expected):
            return True, {"id": 1, "username": "n9e-webhook", "role": "admin", "scope": "all", "nickname": "N9E Webhook"}
        return False, None

    # 3. Default internal cluster call (Nightingale -> obshub-log-engine on Docker bridge / loopback)
    peer_ip = (handler.client_address[0] if handler.client_address else "")
    fwd_ip = (handler.headers.get("X-Real-IP") or "").strip()
    if _is_internal_ip(peer_ip) and (not fwd_ip or _is_internal_ip(fwd_ip)):
        return True, {"id": 1, "username": "n9e-webhook", "role": "admin", "scope": "all", "nickname": "N9E Webhook"}
    return False, None


def _extract_error(exc: Exception) -> tuple[int, str]:
    status = getattr(exc, "status", None)
    msg = getattr(exc, "message", None) or (exc.args[0] if exc.args else str(exc))
    if isinstance(status, int) and 400 <= status < 600:
        return status, str(msg)
    return 500, str(exc)


def _extract_error_payload(exc: Exception) -> tuple[int, dict]:
    st, msg = _extract_error(exc)
    payload: dict = {"error": msg}
    field = getattr(exc, "field", None)
    code = getattr(exc, "code", None)
    errors = getattr(exc, "errors", None)
    existing = getattr(exc, "existing", None)
    conflicts = getattr(exc, "conflicts", None)
    if field:
        payload["field"] = field
    if code:
        payload["code"] = code
    if errors:
        payload["errors"] = errors
    if existing is not None:
        payload["existing"] = existing
    if conflicts is not None:
        payload["conflicts"] = conflicts
    return st, payload


_EXPORT_DOWNLOAD_RE = re.compile(r"^/rd/exports/[1-9][0-9]{0,18}/download$")


def _headers_with_cookie_token(headers) -> dict:
    """Fall back to obshub_n9e_token cookie when Authorization header is absent."""
    hdrs = dict(headers)
    if not hdrs.get("Authorization") and not hdrs.get("authorization"):
        raw_cookie = headers.get("Cookie", "")
        if "obshub_n9e_token=" in raw_cookie:
            ck = SimpleCookie()
            try:
                ck.load(raw_cookie)
                if "obshub_n9e_token" in ck and ck["obshub_n9e_token"].value:
                    hdrs["Authorization"] = "Bearer " + unquote(ck["obshub_n9e_token"].value)
            except Exception:
                pass
    return hdrs


def _build_attachment_disposition(filename: str) -> str:
    clean_name = (filename or "export.csv").replace("\r", "").replace("\n", "").strip() or "export.csv"
    ascii_fallback = clean_name.encode("ascii", "ignore").decode("ascii").replace('"', "_")
    if not ascii_fallback:
        ascii_fallback = "export.csv"
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(clean_name)}"


def _run_async_export_job(export_id: int, actor_snapshot: dict, query_body: dict) -> None:
    """Execute async log export in obshub-log-engine so RD_FLOW_ENABLED=0 and legacy transfer nodes cannot hijack new formats."""
    c = open_db()
    try:
        def _progress(count: int) -> None:
            with contextlib.suppress(Exception):
                c.execute("UPDATE rdlog_exports SET row_count=? WHERE id=?", (count, export_id))
                c.commit()

        try:
            res = logdata.export_csv(c, actor_snapshot, query_body, existing=export_id, progress_cb=_progress)
            status, error = "complete", str(res.get("notice") or "")
        except logdata.Problem as err:
            status, error = "failed", str(err)
        except Exception as err:
            status, error = "failed", f"导出执行异常：{type(err).__name__}"
        c.execute("UPDATE rdlog_export_queue SET state=?,error=? WHERE export_id=?", (status, error, export_id))
        c.commit()
    finally:
        c.close()


class SlimHandler(BaseHTTPRequestHandler):
    server_version = f"yxl-slim/{VERSION}"

    def log_message(self, fmt: str, *args) -> None:
        sys.stdout.write(f"[yxl-slim] {self.address_string()} - {fmt % args}\n")
        sys.stdout.flush()

    def _send_bytes(self, status: int, raw: bytes, content_type: str, extra_headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _send_export_payload(self, payload: dict, head_only: bool = False) -> bool:
        """Stream an export file or inline fallback bytes as an attachment download."""
        if not isinstance(payload, dict) or ("file_path" not in payload and "data" not in payload):
            return False
        filename = str(payload.get("filename") or f"export-{payload.get('id', 'logs')}.csv")
        content_type = str(payload.get("content_type") or "application/octet-stream")
        disposition = _build_attachment_disposition(filename)

        if "file_path" in payload:
            export_dir = logdata._export_dir()
            if export_dir is None:
                self._send_json(410, {"error": "导出目录不可用，请重新导出"})
                return True
            try:
                base_dir = export_dir.resolve()
                target = Path(str(payload["file_path"])).resolve()
            except OSError:
                self._send_json(404, {"error": "导出文件不存在"})
                return True
            if not target.is_relative_to(base_dir) or not target.is_file():
                self._send_json(410, {"error": "导出文件已过期清理，请重新导出"})
                return True
            try:
                size = target.stat().st_size
            except OSError:
                self._send_json(410, {"error": "导出文件已过期清理，请重新导出"})
                return True
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", disposition)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                try:
                    with target.open("rb") as fh:
                        while True:
                            chunk = fh.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return True

        raw_data = payload.get("data")
        raw_bytes = raw_data.encode("utf-8-sig") if isinstance(raw_data, str) else bytes(raw_data or b"")
        self._send_bytes(
            200,
            raw_bytes,
            content_type,
            {
                "Content-Disposition": disposition,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )
        return True

    def _send_json(self, status: int, payload) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _send_static_file(self, file_path: Path, content_type: str | None = None) -> None:
        if not file_path.is_file():
            self._send_json(404, {"error": f"{file_path.name} not found"})
            return
        ct = content_type or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        if ct.startswith("text/") or ct in ("application/javascript", "application/json"):
            ct += "; charset=utf-8"
        self._send_bytes(200, file_path.read_bytes(), ct)

    def _handle(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = {k: v[-1] for k, v in parse_qs(parsed.query).items()}

        # 0) Health & static assets
        if path == "/health":
            self._send_json(200, {"status": "ok", "service": "yxl-slim", "role": self.server.role})
            return
        if path == "/version":
            self._send_json(200, {"version": VERSION, "mode": "slim-fused-nightingale"})
            return
        if method == "GET" and path == "/_auth/n9e":
            hdrs = _headers_with_cookie_token(self.headers)
            try:
                authenticate_request(hdrs)
                self._send_json(200, {"ok": True})
            except AuthError as exc:
                self._send_json(exc.status, {"error": exc.message})
            return
        if method == "GET" and path == "/n9e-yxl-menu.js":
            self._send_static_file(ROOT / "n9e_yxl_menu.js", "application/javascript")
            return
        if method == "GET" and path == "/yxl-embed.css":
            self._send_static_file(ROOT / "yxl_embed.css", "text/css")
            return
        if method == "GET" and path in ("/yxl-console", "/console"):
            self._send_static_file(ROOT / "console.html", "text/html")
            return
        if method == "GET" and path == "/fusion":
            self._send_static_file(ROOT / "fusion.html", "text/html")
            return
        # Standalone static workspaces (cockpit / onboarding / alert-wizard / self-healing)
        if method == "GET" and path == "/view/cockpit":
            self._send_static_file(STATIC_DIR / "cockpit.html", "text/html")
            return
        if method == "GET" and path == "/view/onboarding":
            self._send_static_file(STATIC_DIR / "onboarding.html", "text/html")
            return
        if method == "GET" and path == "/view/alert-wizard":
            self._send_static_file(STATIC_DIR / "alert-wizard.html", "text/html")
            return
        if method == "GET" and path == "/view/self-healing":
            self._send_static_file(STATIC_DIR / "self-healing.html", "text/html")
            return
        if method == "GET" and (path.startswith("/view/") or path == "/view" or path == "/dashboard"):
            self._send_static_file(STATIC_DIR / "index.html", "text/html")
            return
        if method == "GET" and path.startswith("/static/"):
            rel = path[len("/static/"):]
            if "/" in rel or ".." in rel:
                self._send_json(404, {"error": "invalid asset"})
                return
            self._send_static_file(STATIC_DIR / rel)
            return

        # 1) Machine data-plane ingestion (api_key authenticated, NO user JWT needed)
        if method == "POST" and path in ("/api/v1/log/push", "/rd/ingest"):
            try:
                body = _read_json_body(self, allow_list=True)
                api_key = self.headers.get("X-YXL-Key") or self.headers.get("X-Api-Key")
                hdr_sid = self.headers.get("X-YXL-Store-Id")
                if isinstance(body, list):
                    events = body
                    store_id = int(hdr_sid) if hdr_sid and str(hdr_sid).isdigit() else None
                    template_id = None
                else:
                    api_key = api_key or body.get("api_key")
                    store_id = body.get("store_id") or (int(hdr_sid) if hdr_sid and str(hdr_sid).isdigit() else None)
                    events = body.get("events")
                    if events is None and "event" in body:
                        events = [body["event"]]
                    template_id = body.get("template_id")
                if events is None:
                    raise logdata.Problem("缺少 event 或 events 字段", 400)
                # v0.3.12: 使用 _db_guard()，在外部 MySQL+Kafka 模式下避免全局 SQLite 锁串行阻塞多节点日志上报
                with _db_guard():
                    conn = open_db()
                    try:
                        if store_id is None and api_key:
                            row = conn.execute(
                                "SELECT id FROM rdlog_stores WHERE key_hash=?",
                                (logdata.digest(api_key),),
                            ).fetchone()
                            if row is None:
                                raise logdata.Problem("无效采集密钥 (api_key)", 401)
                            store_id = row["id"]
                        res = logdata.ingest_batch(
                            conn,
                            store_id,
                            events,
                            api_key=api_key,
                            template_id=template_id,
                            receipt=True,
                        )
                        conn.commit()
                    finally:
                        conn.close()
                self._send_json(200, res)
            except Exception as exc:
                st, err_payload = _extract_error_payload(exc)
                self._send_json(st, err_payload)
            return

        # 2) Control-plane routes: require Nightingale JWT or Gateway HMAC headers
        actor_obj = None
        actor = None
        if method == "POST" and path == "/rd/ai/alert-webhook":
            ok_wh, wh_actor = _authorize_ai_webhook(self, qs)
            if not ok_wh:
                self._send_json(401, {"error": "AI 告警诊断回调鉴权失败"})
                return
            actor = wh_actor
        elif path not in AGENT_OPEN:
            auth_headers = (
                _headers_with_cookie_token(self.headers)
                if method in ("GET", "HEAD") and _EXPORT_DOWNLOAD_RE.fullmatch(path)
                else self.headers
            )
            try:
                actor_obj = authenticate_request(auth_headers)
            except AuthError as exc:
                self._send_json(exc.status, {"error": exc.message})
                return
            actor = actor_obj.to_legacy_actor()
            actor.setdefault("nickname", actor["username"])
            actor.setdefault("email", "")
            actor.setdefault("department", "")
            actor.setdefault("post", "")

        # 3) Built-in YXL session / menu / license endpoints for static/app.js (ZERO login box!)
        if _is_rd_scoped(actor) and not _rd_scoped_path_allowed(path, method):
            self._send_json(403, {"error": "当前研发账号仅授权日志查询、导出任务、链路追踪及 AI 排查分析"})
            return
        if path in ("/rd/session", "/rd/profile") and method == "GET":
            self._send_json(200, actor)
            return
        if path == "/rd/menu" and method == "GET":
            pages_out = [p for p in FUSED_PAGES if p["id"] in RD_FUSED_PAGE_IDS] if _is_rd_scoped(actor) else FUSED_PAGES
            self._send_json(200, {"items": pages_out})
            return
        if path == "/rd/license" and method == "GET":
            self._send_json(200, {"status": "valid", "mode": "nightingale-fused", "edition": "slim"})
            return
        if path == "/api/v1/bridge/whoami" and method == "GET":
            sync_client = NightingaleSyncClient()
            self._send_json(
                200,
                {
                    "actor": actor,
                    "sql_scope": actor_obj.sql_scope_clause()[0],
                    "n9e_sync_enabled": sync_client.enabled,
                },
            )
            return

        if path.startswith("/rd/cockpit") and path not in (
            "/rd/cockpit/probe-candidates",
            "/rd/cockpit/probes/quick-add",
            "/rd/cockpit/probes/test",
        ):
            try:
                res = cockpit_bff.dispatch(method, path, qs, self.headers)
                if res is None:
                    self._send_json(404, {"error": f"接口不存在: {method} {path}"})
                else:
                    self._send_json(res[0], res[1])
            except Exception as exc:
                st, err_payload = _extract_error_payload(exc)
                self._send_json(st, err_payload)
            return

        # 4) Dispatch all /rd/* routes through real YXL engine modules (16 fused pages!)
        if path.startswith("/rd/"):
            if method == "POST" and path == "/rd/cockpit/probes/test":
                try:
                    body = _read_json_body(self)
                    res = cockpit_bff.test_probe_connectivity(actor, body if isinstance(body, dict) else {})
                    self._send_json(200, res)
                except Exception as exc:
                    st, err_payload = _extract_error_payload(exc)
                    self._send_json(st, err_payload)
                return
            # v0.4.5/v0.4.6: 单日志与单链路 AI 解读接口独立于全局 _db_guard() 之外执行，
            # 仅在极短缓存/配置读写时短暂持锁，确保外部只读证据与 LLM HTTP I/O 绝不阻塞日志查询与入库线程。
            if method == "POST" and path in ("/rd/ai/log-explain", "/rd/ai/trace-explain"):
                try:
                    body = _read_json_body(self)
                    auth_hdr = self.headers.get("Authorization", "")

                    def _short_db_runner(fn):
                        with _db_guard():
                            c = open_db()
                            try:
                                return fn(c)
                            finally:
                                c.close()

                    if path == "/rd/ai/log-explain":
                        res = ai_log_explainer.explain_log(
                            body if isinstance(body, dict) else {},
                            db_runner=_short_db_runner,
                            auth_header=auth_hdr,
                        )
                    else:
                        res = ai_trace_explainer.explain_trace(
                            body if isinstance(body, dict) else {},
                            db_runner=_short_db_runner,
                            auth_header=auth_hdr,
                        )
                    self._send_json(200, res)
                except Exception as exc:
                    st, err_payload = _extract_error_payload(exc)
                    self._send_json(st, err_payload)
                return
            try:
                body = _read_json_body(self, allow_list=(path == "/rd/ai/alert-webhook")) if method not in ("GET", "HEAD") else {}
                with _db_guard():
                    conn = open_db()
                    try:
                        # Ensure Nightingale user exists in local SQLite users table for FK consistency
                        if actor is not None and not _use_external_mysql():
                            conn.execute(
                                "INSERT OR IGNORE INTO users(id,username,role,scope,nickname) VALUES(?,?,?,?,?)",
                                (actor["id"], actor["username"], actor["role"], actor["scope"], actor["nickname"]),
                            )
                        dispatched = None
                        if path in ("/rd/collectors/agent-sync.py", "/rd/collectors/heartbeat", "/rd/collectors/sync"):
                            dispatched = collector_hub.dispatch_node(conn, method, path, qs, body, self.headers)
                            if dispatched is not None and path == "/rd/collectors/agent-sync.py":
                                status, payload = dispatched
                                if status == 200 and isinstance(payload, dict) and "script" in payload:
                                    self._send_bytes(200, payload["script"].encode("utf-8"), "text/x-python; charset=utf-8")
                                    return
                        if dispatched is None and path == "/rd/trace/retention" and method == "GET":
                            dispatched = (200, log_error_metrics.get_retention_boundaries(open_db).get("trace", {"earliest_date": None, "retention_days": None}))
                        if dispatched is None and path == "/rd/cockpit/probe-candidates" and method == "GET":
                            dispatched = (200, cockpit_bff.get_probe_candidates(conn))
                        if dispatched is None and path == "/rd/cockpit/probes/quick-add" and method == "POST":
                            dispatched = (200, cockpit_bff.quick_add_probes(conn, actor, body))
                        if dispatched is None and path.startswith("/rd/ai/chat-archives"):
                            # v0.4.2: AI 会话归档与删除审计接口（按 JWT 登录用户强隔离）
                            dispatched = ai_chat_archive.dispatch(conn, method, path, qs, body, actor)
                        if dispatched is None and path.startswith("/rd/ai/"):
                            auth_hdr = self.headers.get("Authorization", "")
                            host_hdr = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "")
                            dispatched = ai_alert_diagnoser.dispatch(
                                conn,
                                method,
                                path,
                                qs,
                                body,
                                actor,
                                auth_header=auth_hdr,
                                request_host=host_hdr,
                            )
                            # Bridge firing alert webhook directly into graduated self-healing state machine
                            if (
                                dispatched is not None
                                and method == "POST"
                                and path == "/rd/ai/alert-webhook"
                                and isinstance(dispatched, tuple)
                                and dispatched[0] == 200
                                and isinstance(dispatched[1], dict)
                                and not dispatched[1].get("skipped")
                                and dispatched[1].get("id")
                            ):
                                try:
                                    diag_rec = dispatched[1]
                                    op_ip = (self.headers.get("X-Real-IP") or (self.client_address[0] if self.client_address else "")).strip()
                                    heal_res = self_healing.trigger_self_healing(
                                        conn,
                                        {
                                            "diagnosis_id": diag_rec.get("id", 0),
                                            "event_hash": diag_rec.get("event_hash", ""),
                                            "rule_id": diag_rec.get("rule_id", 0),
                                            "rule_name": diag_rec.get("rule_name", ""),
                                            "target_name": diag_rec.get("target_name", ""),
                                            "service_name": diag_rec.get("target_name", "") if diag_rec.get("target_type") == "service" else "",
                                            "env": diag_rec.get("env", ""),
                                            "binding_key": str((body if isinstance(body, dict) else {}).get("binding_key") or ""),
                                            "cluster_status": (body if isinstance(body, dict) else {}).get("cluster_status"),
                                        },
                                        actor=actor,
                                        operator_ip=op_ip,
                                        auth_header=auth_hdr,
                                    )
                                    dispatched[1]["self_healing"] = heal_res
                                except Exception as heal_exc:
                                    _, h_msg = _extract_error(heal_exc)
                                    dispatched[1]["self_healing"] = {"matched": False, "error": h_msg}
                        if dispatched is None and path.startswith("/rd/heal/"):
                            auth_hdr = self.headers.get("Authorization", "")
                            op_ip = (self.headers.get("X-Real-IP") or (self.client_address[0] if self.client_address else "")).strip()
                            dispatched = self_healing.dispatch(
                                conn,
                                method,
                                path,
                                qs,
                                body,
                                actor,
                                auth_header=auth_hdr,
                                operator_ip=op_ip,
                            )
                        if dispatched is None and path.startswith("/rd/wizard/"):
                            auth_hdr = self.headers.get("Authorization", "")
                            host_hdr = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "")
                            dispatched = onboarding.dispatch(
                                conn, method, path, qs, body, actor, request_host=host_hdr, auth_header=auth_hdr
                            )
                            if (
                                dispatched is not None
                                and method == "POST"
                                and path == "/rd/wizard/onboarding"
                                and isinstance(dispatched, tuple)
                                and dispatched[0] == 200
                                and isinstance(dispatched[1], dict)
                                and body.get("default_alerts_enabled")
                            ):
                                try:
                                    rec = dispatched[1].get("record") or {}
                                    pack_res = alert_wizard.apply_standard_pack(
                                        conn,
                                        actor,
                                        {
                                            "target_type": "service",
                                            "target_name": rec.get("service_name", ""),
                                            "env": rec.get("env", ""),
                                            "busi_group_id": rec.get("busi_group_id", 1),
                                        },
                                        auth_header=auth_hdr,
                                    )
                                    dispatched[1]["alert_pack"] = pack_res
                                except Exception as pack_exc:
                                    _, pack_msg = _extract_error(pack_exc)
                                    dispatched[1]["alert_pack"] = {"ok": False, "error": pack_msg}
                            if dispatched is None:
                                dispatched = alert_wizard.dispatch(
                                    conn, method, path, qs, body, actor, auth_header=auth_hdr
                                )
                        if dispatched is None:
                            for module in SLIM_MODULES:
                                result = module.dispatch(conn, method, path, qs, body, None if path in AGENT_OPEN else actor)
                                if result is not None:
                                    dispatched = result
                                    break
                        if (
                            path == "/rd/search/stores"
                            and method == "GET"
                            and isinstance(dispatched, tuple)
                            and dispatched[0] == 200
                            and isinstance(dispatched[1], dict)
                            and isinstance(dispatched[1].get("items"), list)
                        ):
                            try:
                                bounds = log_error_metrics.get_retention_boundaries(open_db).get("stores") or {}
                                for st_item in dispatched[1]["items"]:
                                    if isinstance(st_item, dict) and st_item.get("id") is not None:
                                        b = bounds.get(int(st_item["id"])) or {}
                                        st_item.setdefault("earliest_date", b.get("earliest_date"))
                                        st_item.setdefault("retention_days", b.get("retention_days"))
                            except Exception:
                                pass
                        if dispatched is None:
                            self._send_json(404, {"error": f"接口不存在: {method} {path}"})
                            return
                        if (
                            path == "/rd/exports"
                            and method == "POST"
                            and isinstance(dispatched, tuple)
                            and dispatched[0] == 202
                            and isinstance(dispatched[1], dict)
                            and dispatched[1].get("id")
                        ):
                            exp_id = int(dispatched[1]["id"])
                            conn.execute(
                                "UPDATE rdlog_export_queue SET state='running',error='' WHERE export_id=?",
                                (exp_id,),
                            )
                            dispatched[1]["status"] = "running"
                            conn.commit()
                            threading.Thread(
                                target=_run_async_export_job,
                                args=(exp_id, dict(actor or {}), dict(body) if isinstance(body, dict) else {}),
                                name=f"rd-export-{exp_id}",
                                daemon=True,
                            ).start()
                        elif method not in ("GET", "HEAD") or path.endswith("/verify"):
                            conn.commit()
                    finally:
                        conn.close()

                # Support both (status, json_obj) and (status, raw_bytes, content_type, filename)
                if isinstance(dispatched, tuple) and len(dispatched) == 2:
                    st, payload = dispatched
                    if (
                        st == 200
                        and method in ("GET", "HEAD")
                        and _EXPORT_DOWNLOAD_RE.fullmatch(path)
                        and self._send_export_payload(payload, head_only=(method == "HEAD"))
                    ):
                        return
                    if isinstance(payload, (bytes, bytearray)):
                        self._send_bytes(st, bytes(payload), "application/octet-stream")
                    else:
                        # Auto-sync newly created store to Nightingale ES Index Pattern
                        if path == "/rd/stores" and method == "POST" and st == 200 and isinstance(payload, dict) and payload.get("name"):
                            sync_res = NightingaleSyncClient().sync_index_pattern(
                                store_name=payload["name"],
                                index_pattern=f"yxl-{payload['name']}-*",
                                busi_group_id=int(payload.get("busi_group_id") or 0),
                            )
                            payload["n9e_sync"] = {"ok": sync_res.ok, "detail": sync_res.detail}
                        self._send_json(st, payload)
                elif isinstance(dispatched, tuple) and len(dispatched) >= 3:
                    st, raw, ct = dispatched[0], dispatched[1], dispatched[2]
                    extra = {}
                    if len(dispatched) >= 4 and dispatched[3]:
                        extra["Content-Disposition"] = f'attachment; filename="{dispatched[3]}"'
                    self._send_bytes(st, raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8"), ct, extra)
                else:
                    self._send_json(200, dispatched)
            except Exception as exc:
                st, err_payload = _extract_error_payload(exc)
                self._send_json(st, err_payload)
            return

        # 5) Keep clean /api/v1/* endpoints for external integrations & console.html
        try:
            with DB_LOCK:
                conn = open_db()
                try:
                    if method == "GET" and path == "/api/v1/stores":
                        where, args = logdata.scope_clause(actor)
                        rows = conn.execute(
                            f"""SELECT s.id, s.name, s.owner_id, s.busi_group_id, s.quota_daily,
                                       s.sample_rate, s.created_at,
                                       (SELECT COUNT(*) FROM rdlog_events e WHERE e.store_id=s.id) AS event_count,
                                       (SELECT COUNT(*) FROM rdlog_deadletters d WHERE d.store_id=s.id) AS deadletter_count
                                FROM rdlog_stores s WHERE {where} ORDER BY s.id DESC""",
                            args,
                        ).fetchall()
                        self._send_json(200, {"items": [dict(r) for r in rows]})
                        return
                    if method == "POST" and path == "/api/v1/stores":
                        body = _read_json_body(self)
                        created = logdata.create_store(conn, body, actor)
                        conn.commit()
                        self._send_json(200, created)
                        return
                    if method == "GET" and path == "/api/v1/stats":
                        where, args = logdata.scope_clause(actor)
                        store_cnt = conn.execute(f"SELECT COUNT(*) FROM rdlog_stores s WHERE {where}", args).fetchone()[0]
                        event_cnt = conn.execute(
                            f"SELECT COUNT(*) FROM rdlog_events e JOIN rdlog_stores s ON s.id=e.store_id WHERE {where}", args
                        ).fetchone()[0]
                        dl_cnt = conn.execute(
                            f"SELECT COUNT(*) FROM rdlog_deadletters d JOIN rdlog_stores s ON s.id=d.store_id WHERE {where}", args
                        ).fetchone()[0]
                        self._send_json(200, {"stores": store_cnt, "events": event_cnt, "deadletters": dl_cnt, "auth_mode": actor_obj.auth_mode})
                        return
                finally:
                    conn.close()
            self._send_json(404, {"error": f"未找到路由: {method} {path}"})
        except Exception as exc:
            st, msg = _extract_error(exc)
            self._send_json(st, {"error": msg})

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


def _start_kafka_flow_if_needed(role: str) -> threading.Event | None:
    """Provision Kafka intake topics if needed and start transfer/flow worker when enabled."""
    ingest_mode = os.environ.get("RD_INGEST_MODE", "local").strip().lower()
    flow_enabled = role in ("flow", "transfer") or os.environ.get("RD_FLOW_ENABLED", "0") == "1"

    if ingest_mode == "kafka":
        def _provision_loop() -> None:
            import time
            import kafka_ingest

            partitions = int(os.environ.get("RD_KAFKA_INTAKE_PARTITIONS", "6"))
            brokers = [b for b in os.environ.get("RD_KAFKA_BROKERS", "").split(",") if b.strip()]
            replicas = int(os.environ.get("RD_KAFKA_INTAKE_REPLICAS", str(min(3, max(1, len(brokers))) if brokers else 1)))
            for _ in range(30):
                try:
                    conn = open_db()
                    try:
                        ns = dataflow.namespace(conn)
                    finally:
                        conn.close()
                    kafka_ingest.provision(ns, partitions, replicas)
                    print(f"[yxl-slim] Kafka intake topic provisioned for namespace={ns}")
                    break
                except Exception as exc:
                    print(f"[yxl-slim] waiting for Kafka topic provision: {type(exc).__name__}: {exc}")
                    time.sleep(3)

        threading.Thread(target=_provision_loop, name="rd-kafka-provision", daemon=True).start()

    if flow_enabled:
        return dataflow.start(open_db, lambda: (200, {"status": "ok", "mode": os.environ.get("RD_LICENSE_MODE", "local")}))
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="ObsHub log-engine (yxl-slim) for Nightingale")
    parser.add_argument("--role", choices=["admin", "ingest", "flow", "transfer", "syslog"], default="admin")
    parser.add_argument("--host", default=os.environ.get("YXL_SLIM_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("YXL_SLIM_PORT", "19680")))
    args = parser.parse_args()

    init_db()
    stop_flow = _start_kafka_flow_if_needed(args.role)
    stop_log_metrics = log_error_metrics.start_background_sync(open_db) if args.role == "admin" else None
    httpd = ThreadingHTTPServer((args.host, args.port), SlimHandler)
    httpd.role = args.role
    print(f"[yxl-slim {VERSION}] role={args.role} listening on http://{args.host}:{args.port} (state={STATE_DIR})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if stop_log_metrics is not None:
            stop_log_metrics.set()
        if stop_flow is not None:
            stop_flow.set()
        httpd.server_close()


if __name__ == "__main__":
    main()
