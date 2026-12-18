"""Local log snapshots and scoped administration for the portal."""
import base64
import datetime as dt
import gzip
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import mysql_db
import tempfile
import time
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

import logdata
import orgadmin

SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_policies (
 store_id INTEGER PRIMARY KEY, interval_minutes INTEGER NOT NULL,
 slo_minutes INTEGER NOT NULL, enabled INTEGER NOT NULL, next_run INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vault_jobs (
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL, kind TEXT NOT NULL,
 started INTEGER NOT NULL, ended INTEGER, state TEXT NOT NULL, error TEXT,
 snapshot_id INTEGER, target_store INTEGER, rows_count INTEGER);
CREATE TABLE IF NOT EXISTS vault_snapshots (
 id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL, created INTEGER NOT NULL,
 filename TEXT UNIQUE NOT NULL, size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL,
 rows_count INTEGER NOT NULL, rows_sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS vault_snapshots_store ON vault_snapshots(store_id, created);
CREATE TABLE IF NOT EXISTS vault_drill_reports (
 job_id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL, snapshot_id INTEGER NOT NULL,
 at INTEGER NOT NULL, state TEXT NOT NULL, rows_count INTEGER, rows_sha256 TEXT);
CREATE TABLE IF NOT EXISTS vault_retention (
 store_id INTEGER PRIMARY KEY, keep_last INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vault_failure_targets (
 store_id INTEGER PRIMARY KEY, window_minutes INTEGER NOT NULL, max_percent REAL NOT NULL);
CREATE INDEX IF NOT EXISTS vault_jobs_rate ON vault_jobs(store_id,ended,state);
CREATE TABLE IF NOT EXISTS vault_agent_files (
 id INTEGER PRIMARY KEY,agent_id INTEGER NOT NULL,task_id INTEGER NOT NULL,store_id INTEGER NOT NULL,
 request_id TEXT NOT NULL,filename TEXT NOT NULL,size_bytes INTEGER NOT NULL,sha256 TEXT NOT NULL,
 created INTEGER NOT NULL,duration_ms REAL NOT NULL,content BLOB,UNIQUE(agent_id,request_id));
CREATE TABLE IF NOT EXISTS vault_deleted_uploads (
 agent_id INTEGER NOT NULL,request_id TEXT NOT NULL,PRIMARY KEY(agent_id,request_id));
CREATE INDEX IF NOT EXISTS vault_agent_file_store ON vault_agent_files(store_id,id);
CREATE TABLE IF NOT EXISTS vault_gc (filename TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS vault_replicas (
 snapshot_id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL, verified INTEGER NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vault_audit (
 audit_id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL, job_id INTEGER);
CREATE TABLE IF NOT EXISTS vault_evidence_packs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL REFERENCES users(id),
 title TEXT NOT NULL, created INTEGER NOT NULL, finished INTEGER,
 status TEXT NOT NULL CHECK(status IN ('pending','done','failed')), error TEXT,
 request_json TEXT NOT NULL, owner_scope TEXT NOT NULL, department TEXT NOT NULL,
 store_ids TEXT NOT NULL, requires_global INTEGER NOT NULL DEFAULT 0,
 size_bytes INTEGER, sha256 TEXT, content BLOB);
CREATE INDEX IF NOT EXISTS vault_evidence_owner ON vault_evidence_packs(owner_id,id);
CREATE INDEX IF NOT EXISTS vault_evidence_pending ON vault_evidence_packs(id) WHERE status='pending';
"""


def install_mysql(db):
    col = db.execute_native(
        """SELECT IS_NULLABLE FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='vault_agent_files' AND COLUMN_NAME='content'"""
    ).fetchone()
    if col and col[0] == "NO":
        db.execute_native("ALTER TABLE vault_agent_files MODIFY COLUMN content LONGBLOB NULL")
EVENT_COLS = ("ts", "level", "message", "trace_id", "fields_json", "bytes")
KINDS = ("snapshot", "scheduled", "restore", "rehydrate", "drill", "replicate")
ALL_ACTIONS = {"vault." + k + "." + state for k in KINDS for state in ("ok", "failed")}
ALL_ACTIONS.update({"vault.policy.updated","vault.agentfile.saved","vault.agentfile.deleted"})
EVIDENCE_MODULES = ("backup", "alerts", "exports", "platform")
EVIDENCE_PACK_PATH = "/rd/vault/evidence-packs"


class Problem(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code
        super().__init__(code)


def positive(value, limit=2**63-1):
    if type(value) is not int or not 1 <= value <= limit:
        raise Problem(400, "expected_positive_integer")
    return value


def visible(db, actor, table, columns, extra="1=1", params=(), tail="", *, execute=None):
    guard, args = logdata.scope_clause(actor)
    return (execute or db.execute)("SELECT " + columns + " FROM " + table +
                      " JOIN rdlog_stores s ON s.id=v.store_id WHERE (" + guard +
                      ") AND (" + extra + ") " + tail, (*args, *params))


def rows(cursor):
    return [dict(r) for r in cursor]


def require_store(db, actor, sid):
    guard, args = logdata.scope_clause(actor)
    store = db.execute("SELECT s.id,s.name,s.quota_daily,s.sample_rate,s.drop_json FROM rdlog_stores s WHERE s.id=? AND (" +
                       guard + ")", (positive(sid), *args)).fetchone()
    if not store:
        raise Problem(404, "store_not_found")
    return store


def require_snapshot(db, actor, sid):
    snap = visible(db, actor, "vault_snapshots v", "v.*", "v.id=?", (positive(sid),)).fetchone()
    if not snap:
        raise Problem(404, "snapshot_not_found")
    return snap


def storage_dir(db):
    configured = os.environ.get("RD_VAULT_DIR")
    if configured:
        path = Path(configured)
    elif getattr(db, "dialect", None) == "mysql":
        state = Path(os.environ.get("RD_STATE_DIR", Path(__file__).resolve().parent / "state"))
        path = state / "rd-vault"
    else:
        main_db = next(r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main")
        if not main_db:
            raise Problem(503, "local_snapshot_directory_unconfigured")
        path = Path(main_db).parent / "rd-vault"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise Problem(503, "local_snapshot_directory_unavailable")
    return path


@contextmanager
def atomic(db):
    name = "vault_" + uuid.uuid4().hex
    owns_transaction = getattr(db, "dialect", None) == "mysql" and not db.in_transaction
    db.execute("SAVEPOINT " + name)
    try:
        yield
    except BaseException:
        if owns_transaction:
            db.rollback()
        else:
            db.execute("ROLLBACK TO " + name)
            db.execute("RELEASE SAVEPOINT " + name)
        raise
    else:
        db.execute("RELEASE SAVEPOINT " + name)
        if owns_transaction:
            db.commit()


def json_line(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def event_rows(db, sid):
    if getattr(db, "dialect", None) != "mysql":
        yield from db.execute("SELECT " + ",".join(EVENT_COLS) +
                              " FROM rdlog_events WHERE store_id=? ORDER BY id", (sid,))
        return
    after = None
    while True:
        where = " AND id>?" if after is not None else ""
        params = (sid, after) if after is not None else (sid,)
        page = db.execute("SELECT id," + ",".join(EVENT_COLS) + " FROM rdlog_events WHERE store_id=?"
                          + where + " ORDER BY id LIMIT 64", params).fetchall()
        for row in page:
            yield tuple(row)[1:]
        if len(page) < 64:
            return
        after = page[-1][0]


def sha256_stream(f):
    digest = hashlib.sha256()
    for block in iter(lambda: f.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def make_snapshot(db, store):
    folder = storage_dir(db)
    name = uuid.uuid4().hex + ".jsonl.gz"
    created = int(time.time())
    count = 0
    row_hash = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".snapshot-", delete=False) as out:
        tmp = Path(out.name)
        try:
            with gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as gz:
                policy = {"quota_daily": store["quota_daily"], "sample_rate": store["sample_rate"],
                          "drop_fields": json.loads(store["drop_json"])}
                if db.execute("SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?", (store["id"],)).fetchone():
                    policy["redaction"] = "credential-fields-v1"
                gz.write(json_line({"format": "rd-vault/1", "store_id": store["id"],
                                    "name": store["name"], "created": created, "columns": EVENT_COLS,
                                    "policy": policy}))
                for row in event_rows(db, store["id"]):
                    line = json_line(list(row))
                    row_hash.update(line)
                    gz.write(line)
                    count += 1
            out.flush()
            os.fsync(out.fileno())
            with tmp.open("rb") as readback:
                digest = sha256_stream(readback)
            size = tmp.stat().st_size
            os.link(tmp, folder / name)
            try:
                parent_fd = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)
                snap_id = db.execute(
                    "INSERT INTO vault_snapshots(store_id,created,filename,size_bytes,sha256,"
                    "rows_count,rows_sha256) VALUES(?,?,?,?,?,?,?)",
                    (store["id"], created, name, size, digest, count, row_hash.hexdigest())).lastrowid
            except BaseException:
                (folder / name).unlink()
                raise
        finally:
            tmp.unlink(missing_ok=True)
    return {"snapshot_id": snap_id, "filename": name, "sha256": digest,
            "size_bytes": size, "rows_count": count}


def utc_time(value):
    if not isinstance(value, str) or len(value) > 64:
        raise Problem(400, "require_iso8601_with_offset")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.timestamp()
    except (ValueError, OverflowError):
        raise Problem(400, "require_iso8601_with_offset") from None


def replay_snapshot(db, snap, target, window):
    name = snap["filename"]
    if not re.fullmatch(r"[0-9a-f]{32}\.jsonl\.gz", name):
        raise Problem(409, "invalid_snapshot_filename")
    try:
        fd = os.open(storage_dir(db) / name, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise Problem(409, "snapshot_file_unavailable") from None
    total = kept = 0
    full_hash = hashlib.sha256()
    restored_hash = hashlib.sha256()
    insert = ("INSERT INTO rdlog_events(store_id," + ",".join(EVENT_COLS) +
              ") VALUES(?,?,?,?,?,?,?)")
    with os.fdopen(fd, "rb") as raw:
        if sha256_stream(raw) != snap["sha256"]:
            raise Problem(409, "snapshot_checksum_mismatch")
        raw.seek(0)
        with gzip.GzipFile(fileobj=raw) as gz:
            head = json.loads(gz.readline())
            if (head.get("format") != "rd-vault/1" or head.get("store_id") != snap["store_id"]
                    or head.get("columns") != list(EVENT_COLS)):
                raise Problem(409, "snapshot_format_mismatch")
            policy = logdata.policies(head["policy"])
            redaction = head["policy"].get("redaction")
            if redaction is not None:
                if redaction != "credential-fields-v1":
                    raise Problem(409, "snapshot_redaction_profile_unsupported")
                db.execute("INSERT INTO rdlog_redacted_stores VALUES(?)", (target,))
            db.execute("UPDATE rdlog_stores SET quota_daily=?,sample_rate=?,drop_json=? WHERE id=?",
                       (*policy, target))
            for line in gz:
                event = json.loads(line)
                if not isinstance(event, list) or len(event) != len(EVENT_COLS):
                    raise Problem(409, "snapshot_row_malformed")
                total += 1
                full_hash.update(line)
                if window and not window[0] <= utc_time(event[0]) < window[1]:
                    continue
                db.execute(insert, (target, *event))
                restored_hash.update(line)
                kept += 1
    if total != snap["rows_count"] or full_hash.hexdigest() != snap["rows_sha256"]:
        raise Problem(409, "snapshot_content_mismatch")
    readback = hashlib.sha256()
    actual = 0
    for row in event_rows(db, target):
        actual += 1
        readback.update(json_line(list(row)))
    if actual != kept or readback.digest() != restored_hash.digest():
        raise Problem(409, "restored_data_mismatch")
    return {"rows_count": kept, "rows_sha256": readback.hexdigest(), "snapshot_id": snap["id"]}


def recover(db, snap, actor, body, kind):
    drill = kind == "drill"
    name = "drill-" + uuid.uuid4().hex if drill else body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 96:
        raise Problem(400, "invalid_destination_name")
    if db.execute("SELECT 1 FROM rdlog_stores WHERE name=?", (name.strip(),)).fetchone():
        raise Problem(409, "destination_name_in_use")
    window = None
    if kind == "rehydrate":
        window = (utc_time(body.get("from")), utc_time(body.get("to")))
        if window[0] >= window[1]:
            raise Problem(400, "invalid_time_window")
    with atomic(db):
        if drill:
            db.execute("SAVEPOINT drill_restore")
        store = logdata.create_store(db, {"name": name}, actor)
        result = replay_snapshot(db, snap, store["id"], window)
        if drill:
            db.execute("ROLLBACK TO drill_restore")
            db.execute("RELEASE SAVEPOINT drill_restore")
            result["verified"] = True
        else:
            result["target_store"] = store["id"]
    return result


def audit(db, actor, sid, action, job_id=None):
    at = dt.datetime.now(dt.timezone.utc).isoformat()
    details = json.dumps({"store_id": sid, "job_id": job_id}, separators=(",", ":"))
    aid = db.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (at, str(actor.get("username", "scheduler")), action, details)).lastrowid
    db.execute("INSERT INTO vault_audit VALUES(?,?,?)", (aid, sid, job_id))
    import lca_audit_logs
    lca_audit_logs.record_audit(
        db,
        user_id=actor.get("id", 0),
        username=str(actor.get("username", "scheduler")),
        action=action,
        detail=details,
        resource=f"store:{sid}" + (f"/job:{job_id}" if job_id is not None else ""),
        module="备份管理",
    )


def run_job(db, actor, sid, kind, work, snapshot_id=None):
    with atomic(db):
        job = db.execute("INSERT INTO vault_jobs(store_id,kind,started,state,snapshot_id) "
                         "VALUES(?,?,?,'running',?)", (sid, kind, int(time.time()), snapshot_id)).lastrowid
    # A standalone API operation publishes its start before opening the work transaction.
    # A caller that owns a larger transaction retains control of that transaction.
    with atomic(db):
        # Reserve the writer before reading a snapshot. WAL readers can still observe
        # the committed running job while concurrent writers wait for the operation.
        db.execute("UPDATE vault_jobs SET state='running' WHERE id=?",(job,))
        try:
            with atomic(db):
                result = work()
                if kind in ("snapshot","scheduled"):
                    expire_old(db, sid)
            code, state, error = 200, "ok", None
        except (Problem, mysql_db.Error, OSError, ValueError, EOFError) as exc:
            code = exc.status if isinstance(exc, Problem) else 503
            error = exc.code if isinstance(exc, Problem) else "vault_operation_failed"
            state, result = "failed", {"error": error}
        db.execute("UPDATE vault_jobs SET ended=?,state=?,error=?,snapshot_id=?,target_store=?,"
                   "rows_count=? WHERE id=?", (int(time.time()), state, error, result.get("snapshot_id", snapshot_id),
                   result.get("target_store"), result.get("rows_count"), job))
        if kind == "drill":
            db.execute("INSERT INTO vault_drill_reports VALUES(?,?,?,?,?,?,?)",
                       (job, sid, snapshot_id, int(time.time()), state, result.get("rows_count"),
                        result.get("rows_sha256")))
        audit(db, actor, sid, "vault." + kind + "." + state, job)
    return code, dict(result, job_id=job)


def expire_old(db, sid):
    policy = db.execute("SELECT keep_last FROM vault_retention WHERE store_id=?", (sid,)).fetchone()
    if not policy or not policy[0]:
        return
    old = db.execute("SELECT id,filename FROM vault_snapshots WHERE store_id=? "
                     "ORDER BY created DESC,id DESC LIMIT 9223372036854775807 OFFSET ?", (sid, policy[0])).fetchall()
    for snap in old:
        db.execute("INSERT OR IGNORE INTO vault_gc VALUES(?)", (snap["filename"],))
        db.execute("DELETE FROM vault_snapshots WHERE id=?", (snap["id"],))


def collect_files(db):
    # Only reclaim files previously queued by committed snapshot-retirement transactions.
    pending = db.execute("SELECT filename FROM vault_gc WHERE NOT EXISTS "
        "(SELECT 1 FROM vault_snapshots s WHERE s.filename=vault_gc.filename) LIMIT 20").fetchall()
    for row in pending:
        name = row[0]
        if re.fullmatch(r"[0-9a-f]{32}\.jsonl\.gz", name):
            (storage_dir(db) / name).unlink(missing_ok=True)
            db.execute("DELETE FROM vault_gc WHERE filename=?", (name,))


S3_FIELDS = ("ENDPOINT", "BUCKET", "REGION", "ACCESS_KEY", "SECRET_KEY")


def s3_configured():
    return all(os.environ.get("RD_VAULT_S3_" + e) for e in S3_FIELDS)


def s3_request(method, cfg, path, digest, stream=None, size=0):
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    url = urlsplit(cfg["ENDPOINT"])
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.path not in ("", "/")):
        raise Problem(503, "s3_endpoint_requires_https_origin")
    host = url.netloc
    region = cfg["REGION"]
    hdr = {"host": host, "x-amz-content-sha256": digest, "x-amz-date": stamp}
    token = os.environ.get("RD_VAULT_S3_SESSION_TOKEN")
    if token:
        hdr["x-amz-security-token"] = token
    names = ";".join(sorted(hdr))
    canonical_headers = "".join(k + ":" + hdr[k] + "\n" for k in sorted(hdr))
    req = "\n".join((method, path, "", canonical_headers, names, digest))
    scope = day + "/" + region + "/s3/aws4_request"
    to_sign = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(req.encode()).hexdigest()))
    key = ("AWS4" + cfg["SECRET_KEY"]).encode()
    for component in (day, region, "s3", "aws4_request"):
        key = hmac.digest(key, component.encode(), "sha256")
    signature = hmac.new(key, to_sign.encode(), "sha256").hexdigest()
    hdr["Authorization"] = ("AWS4-HMAC-SHA256 Credential=" + cfg["ACCESS_KEY"] + "/" + scope +
                             ", SignedHeaders=" + names + ", Signature=" + signature)
    if method == "PUT":
        hdr["Content-Length"] = str(size)
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=12)
    try:
        conn.request(method, path, body=stream, headers=hdr)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise Problem(502, "remote_snapshot_request_rejected")
        if method == "GET":
            result = hashlib.sha256()
            remaining = size
            while remaining > 0:
                chunk = response.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                result.update(chunk)
                remaining -= len(chunk)
            if remaining or response.read(1):
                raise Problem(502, "remote_snapshot_size_mismatch")
            return result.hexdigest()
    except (http.client.HTTPException, OSError):
        raise Problem(502, "remote_snapshot_unavailable") from None
    finally:
        conn.close()


def replicate(db, snap):
    if not s3_configured():
        raise Problem(503, "s3_replica_unconfigured")
    cfg = {k: os.environ["RD_VAULT_S3_" + k] for k in S3_FIELDS}
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", cfg["BUCKET"])
            or not re.fullmatch(r"[a-z0-9-]{1,63}", cfg["REGION"])):
        raise Problem(503, "s3_configuration_invalid")
    name = snap["filename"]
    if not re.fullmatch(r"[0-9a-f]{32}\.jsonl\.gz", name):
        raise Problem(409, "invalid_snapshot_filename")
    path = "/" + cfg["BUCKET"] + "/rd-vault/" + name
    fd = os.open(storage_dir(db) / name, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        if sha256_stream(f) != snap["sha256"]:
            raise Problem(409, "snapshot_checksum_mismatch")
        f.seek(0)
        s3_request("PUT", cfg, path, snap["sha256"], f, snap["size_bytes"])
    digest = s3_request("GET", cfg, path, hashlib.sha256(b"").hexdigest(), size=snap["size_bytes"])
    if digest != snap["sha256"]:
        raise Problem(502, "remote_snapshot_checksum_mismatch")
    db.execute("INSERT OR REPLACE INTO vault_replicas VALUES(?,?,?,?)",
               (snap["id"], snap["store_id"], int(time.time()), digest))
    return {"snapshot_id": snap["id"], "verified": True, "sha256": digest}


def slo(db, actor):
    policies = visible(db, actor, "vault_policies v", "v.*,s.name", tail="ORDER BY v.store_id")
    now = int(time.time())
    result = []
    for row in policies:
        last = db.execute("SELECT MAX(created) FROM vault_snapshots WHERE store_id=?",
                          (row["store_id"],)).fetchone()[0]
        age = None if last is None else max(now - last, 0)
        keep = db.execute("SELECT keep_last FROM vault_retention WHERE store_id=?", (row["store_id"],)).fetchone()
        target = db.execute("SELECT window_minutes,max_percent FROM vault_failure_targets WHERE store_id=?",
                            (row["store_id"],)).fetchone()
        window, max_percent = (target[0], target[1]) if target else (1440, 5.0)
        done, failures = db.execute("SELECT count(*),coalesce(sum(state='failed'),0) FROM vault_jobs "
                                    "WHERE store_id=? AND kind IN ('snapshot','scheduled','replicate') AND ended>? AND ended<=? AND state IN ('ok','failed')",
                                    (row["store_id"], now-window*60, now)).fetchone()
        rate = 100*failures/done if done else None
        failure_state = ("disabled" if not row["enabled"] else "no_runs" if not done else
                         "breached" if rate > max_percent else "met")
        result.append(dict(row, failure_window_minutes=window, max_failure_percent=max_percent,
                           completed_jobs=done, failed_jobs=failures, failure_percent=rate, failure_state=failure_state,
                           last_snapshot=last, age_seconds=age, keep_last=keep[0] if keep else 0,
                           state=("disabled" if not row["enabled"] else
                                  "no_snapshot" if age is None else
                                  "met" if age <= row["slo_minutes"] * 60 else "breached")))
    return result


def tick(db):
    collect_files(db)
    now = int(time.time())
    # A terminated process may have published a start without reaching its final update.
    # A current writer holds SQLite's writer lock and cannot race this conditional update.
    stale = db.execute("SELECT id FROM vault_jobs WHERE state='running' AND started<?",(now-86400,)).fetchall()
    if stale:
        db.executemany("UPDATE vault_jobs SET state='failed',ended=?,error='worker_interrupted' "
                       "WHERE id=? AND state='running'", [(now, row[0]) for row in stale])
    due = db.execute("SELECT store_id,interval_minutes FROM vault_policies WHERE enabled=1 AND "
                     "next_run<=? ORDER BY next_run LIMIT 2", (now,)).fetchall()
    scheduler = {"username": "scheduler", "role": "admin", "scope": "all"}
    for p in due:
        with atomic(db):
            claimed = db.execute("UPDATE vault_policies SET next_run=? WHERE store_id=? "
                                 "AND enabled=1 AND next_run<=?",
                                 (now + p["interval_minutes"] * 60, p["store_id"], now)).rowcount
            if claimed:
                store = db.execute("SELECT id,name,quota_daily,sample_rate,drop_json FROM rdlog_stores WHERE id=?", (p["store_id"],)).fetchone()
                if store:
                    run_job(db, scheduler, store["id"], "scheduled", lambda: make_snapshot(db, store))


def view_audit(db, actor, limit=200):
    return rows(visible(db, actor, "vault_audit v JOIN audit a ON a.id=v.audit_id",
                        "v.audit_id,v.store_id,v.job_id,a.at,a.action",
                        tail="ORDER BY v.audit_id DESC LIMIT " + str(limit)))


def drill_reports(db, actor, limit=200):
    return rows(visible(db, actor, "vault_drill_reports v", "v.*",
                        tail="ORDER BY v.job_id DESC LIMIT " + str(limit)))


def incident_evidence(db, actor, iid, sid, start, end):
    incident = visible(db,actor,"ops_incidents v","v.id,v.store_id,v.rule_id,v.opened_at,v.updated_at,v.hits",
                       "v.id=?",(positive(iid),)).fetchone()
    if not incident or (sid is not None and incident["store_id"] != sid):
        raise Problem(404,"incident_not_found")
    if (start is not None and incident["opened_at"] < start) or (end is not None and incident["opened_at"] >= end):
        return None
    raw = db.execute("SELECT evidence FROM ops_evidence WHERE incident_id=?",(iid,)).fetchone()
    if not raw:
        raise Problem(409,"incident_snapshot_unavailable")
    snap = json.loads(raw[0])
    rule = snap["rule"]
    # In the portable ZIP, free-form rule/field values and raw log text are represented by digests.
    # Actual source rows and the full trigger-time rule remain available via the scope-checked console.
    safe_rule = {k:rule[k] for k in ("id","store_id","threshold","window_min") if type(rule.get(k)) is int}
    safe_rule["level"] = rule.get("level") if rule.get("level") in logdata.LEVELS | {"ANY"} else "unknown"
    safe_rule["match_mode"] = rule.get("match_mode") if rule.get("match_mode") in ("all","any") else None
    safe_rule["sha256"] = hashlib.sha256(json_line(rule)).hexdigest()
    samples = [{"event_id":r["id"],"ts":r["ts"],
                "level":r["level"] if r["level"] in logdata.LEVELS else "unknown",
                "trace_sha256":hashlib.sha256(str(r.get("trace_id","")).encode()).hexdigest(),
                "redacted_message_sha256":hashlib.sha256(str(r.get("message","")).encode()).hexdigest()}
               for r in snap.get("samples",[]) if type(r.get("id")) is int]
    traces=sorted({r["trace_id"] for r in snap.get("samples",[]) if isinstance(r.get("trace_id"),str) and r["trace_id"]})
    related = []
    if traces:
        parts=["EXISTS (SELECT 1 FROM json_each(o.evidence,'$.samples') sample "
               "WHERE json_extract(sample.value,'$.trace_id') IN (" + ",".join("?" for _ in traces) + "))"]
        args=list(traces)
        for clause,value in (("v.store_id=?",sid),("v.opened_at>=?",start),("v.opened_at<?",end)):
            if value is not None:
                parts.append(clause)
                args.append(value)
        related=rows(visible(db,actor,"ops_incidents v JOIN ops_evidence o ON o.incident_id=v.id",
                             "v.id,v.rule_id,v.store_id,v.opened_at,v.updated_at"," AND ".join(parts),args,
                             "ORDER BY v.opened_at,v.id LIMIT 100"))
    return {"incident":dict(incident),"triggered_rule":safe_rule,"source_samples":samples,
            "related_timeline":related,"related_limit":100}


@dataclass(frozen=True)
class EvidenceRequest:
    store_id: int | None
    from_input: str | None
    to_input: str | None
    start: float | None
    end: float | None
    modules: tuple[str, ...]
    incident_id: int | None


def evidence_request(db, actor, filters, *, archive=False):
    spec = filters or {}
    fields = {"store_id", "from", "to", "incident_id"}
    if set(spec) - (fields | ({"modules", "title"} if archive else {"module"})):
        raise Problem(400, "unknown_evidence_filter")
    if archive and (not spec.get("from") or not spec.get("to")):
        raise Problem(400, "require_evidence_time_window")
    sid = require_store(db, actor, spec["store_id"])["id"] if spec.get("store_id") not in (None, "") else None
    start = utc_time(spec["from"]) if spec.get("from") else None
    end = utc_time(spec["to"]) if spec.get("to") else None
    if start is not None and end is not None and start >= end:
        raise Problem(400, "invalid_time_window")
    iid = spec.get("incident_id")
    if iid is not None:
        positive(iid)
    if archive:
        selected = spec.get("modules", ["alerts"] if iid is not None else list(EVIDENCE_MODULES))
        if (not isinstance(selected, list) or not 1 <= len(selected) <= len(EVIDENCE_MODULES)
                or any(module not in EVIDENCE_MODULES for module in selected)):
            raise Problem(400, "invalid_evidence_module")
        modules = tuple(module for module in EVIDENCE_MODULES if module in selected)
        if len(modules) != len(selected):
            raise Problem(400, "invalid_evidence_module")
        if iid is not None and modules != ("alerts",):
            raise Problem(400, "incident_requires_alerts_module")
    else:
        if iid is not None:
            if spec.get("module") not in (None, "", "all", "alerts"):
                raise Problem(400, "incident_requires_alerts_module")
            module = "alerts"
        else:
            module = spec.get("module") or "all"
        if module not in ("all", *EVIDENCE_MODULES):
            raise Problem(400, "invalid_evidence_module")
        modules = EVIDENCE_MODULES if module == "all" else (module,)
    return EvidenceRequest(sid, spec.get("from"), spec.get("to"), start, end, modules, iid)


def mysql_stored_epoch(column):
    # Stored audit/export values can be UTC with Z, offset ISO, or old dates.
    # Decode the offset explicitly so the SQL matches the application's time-window semantics.
    date = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
    clock_time = "[T ][0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?"
    zone = "[+-]([0-1][0-9]|2[0-3])(:?[0-5][0-9])?"
    offset = f"REGEXP_SUBSTR(SUBSTRING({column},11), '{zone}$')"
    clock = f"REPLACE(REGEXP_SUBSTR({column}, '^{date}({clock_time})?'), 'T', ' ')"
    minutes = f"RIGHT(REPLACE({offset}, ':', ''), 2)"
    difference = (f"CASE WHEN {offset} IS NULL THEN 0 ELSE "
                  f"(CASE WHEN LEFT({offset},1)='-' THEN -1 ELSE 1 END) * "
                  f"(CAST(SUBSTRING({offset},2,2) AS SIGNED)*3600 + "
                  f"CASE WHEN CHAR_LENGTH({offset})>3 THEN CAST({minutes} AS SIGNED)*60 ELSE 0 END) END")
    return (f"(CASE WHEN {column} REGEXP '^{date}({clock_time}(Z|{zone})?)?$' THEN "
            f"TIMESTAMPDIFF(MICROSECOND, '1970-01-01 00:00:00', CAST({clock} AS DATETIME(6)))*0.000001"
            f" - ({difference}) END)")


def store_id_rows(source, mysql):
    if mysql:
        return f"JSON_TABLE({source}, '$[*]' COLUMNS (`value` BIGINT PATH '$')) AS ids"
    return f"json_each({source}) ids"


def build_evidence(db, actor, request, *, archive=None):
    # Filter before applying each per-file limit; unrelated recent activity cannot hide a matching entry.
    sid, start, end, iid = request.store_id, request.start, request.end, request.incident_id
    stores = {sid} if sid is not None else set()
    requires_global = False
    def stored_epoch(value):
        # Audit/export history also includes old date-only UTC strings.
        try:
            when=dt.datetime.fromisoformat(str(value).replace("Z","+00:00"))
            return (when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)).timestamp()
        except (ValueError,OverflowError):
            return None
    mysql = getattr(db, "dialect", None) == "mysql"
    execute = db.execute_native if mysql else db.execute
    if not mysql and (start is not None or end is not None):
        db.create_function("vault_utc_epoch",1,stored_epoch,deterministic=True)
    def audit_epoch(column):
        return mysql_stored_epoch(column) if mysql else f"vault_utc_epoch({column})"
    def window(expr):
        clauses, args = [], []
        for op, value in ((">=", start), ("<", end)):
            if value is not None:
                clauses.append(expr + op + "?")
                args.append(value)
        return clauses, args
    def select(table, columns, when, order):
        parts,args=window(when)
        if sid is not None:
            parts.append("v.store_id=?")
            args.append(sid)
        return rows(visible(db, actor, table, columns, " AND ".join(parts) or "1=1", args,
                            "ORDER BY "+order+" DESC LIMIT 1000", execute=execute))
    filters = {"store_id": sid, "from": request.from_input, "to": request.to_input, "incident_id": iid}
    manifest = {"format": "rd-vault-evidence/1", "created": int(time.time()), "scope": actor["scope"],
                "limit_per_set": 1000, "filters": filters}
    if archive is None:
        filters["module"] = "all" if request.modules == EVIDENCE_MODULES else request.modules[0]
    else:
        filters["modules"] = request.modules
        manifest["archive"] = archive
    files = {"manifest.json": manifest}
    selected = select("vault_audit v JOIN audit a ON a.id=v.audit_id",
                      "v.audit_id,v.store_id,v.job_id,a.at,a.action", audit_epoch("a.at"),
                      "v.audit_id") if "backup" in request.modules else []
    files["audit.json"]=[{**row,"action":row["action"] if row["action"] in ALL_ACTIONS else "other"}
                         for row in selected]
    if actor["scope"]=="all" and sid is None and "platform" in request.modules:
        groups={"登录":"login","/rd/vault/":"backup","/rd/system/":"administration",
                "/rd/auth/":"authentication","/rd/stores":"stores","/rd/events":"events",
                "/rd/ops/":"operations","/rd/alerts":"alerts"}
        parts,args=window(audit_epoch("at"))
        query="SELECT id,at,action FROM audit WHERE "+(" AND ".join(parts) or "1=1")+" ORDER BY id DESC LIMIT 1000"
        files["platform-audit.json"]=[{"id":r["id"],"at":r["at"],
            "category":next((v for k,v in groups.items() if r["action"].startswith(k)),"other")} for r in execute(query,args)]
        requires_global = bool(files["platform-audit.json"])
    files["snapshots.json"]=select("vault_snapshots v","v.id,v.store_id,v.created,v.size_bytes,v.sha256,v.rows_count",
                                   "v.created","v.id") if "backup" in request.modules else []
    files["drills.json"]=select("vault_drill_reports v","v.*","v.at","v.job_id") if "backup" in request.modules else []
    files["alerts.json"]=select("ops_incidents v","v.id,v.rule_id,v.store_id,v.opened_at,v.updated_at,v.hits",
                                "v.opened_at","v.id") if "alerts" in request.modules else []
    if iid is not None:
        item=incident_evidence(db,actor,iid,sid,start,end)
        files["incident.json"]=item
        files["alerts.json"]=[item["incident"]] if item else []
        if item:
            stores.update(row["store_id"] for row in item["related_timeline"])
    for name in ("audit.json", "snapshots.json", "drills.json", "alerts.json"):
        stores.update(row["store_id"] for row in files[name])
    files["exports.json"]=[]
    if "exports" in request.modules:
        parts,args=window(audit_epoch("x.created_at"))
        if actor["scope"]!="all":
            guard,gargs=logdata.scope_clause(actor)
            parts.extend(["x.owner_id=?","NOT EXISTS (SELECT 1 FROM " + store_id_rows("x.store_ids", mysql) + " "
                         "WHERE NOT EXISTS (SELECT 1 FROM rdlog_stores s WHERE s.id=ids.value AND ("+guard+")))"])
            args.extend([actor["id"],*gargs])
        if sid is not None:
            # A multi-library export cannot be truthfully reduced to one library's row count.
            parts.extend(["JSON_LENGTH(x.store_ids)=1" if mysql else "json_array_length(x.store_ids)=1",
                          "CAST(JSON_UNQUOTE(JSON_EXTRACT(x.store_ids,'$[0]')) AS SIGNED)=?" if mysql
                          else "json_extract(x.store_ids,'$[0]')=?"])
            args.append(sid)
        query=("SELECT id,created_at,store_ids,row_count,owner_id FROM rdlog_exports x WHERE "+(" AND ".join(parts) or "1=1")+
               " ORDER BY x.id DESC LIMIT 1000")
        for row in execute(query, args):
            export_stores = json.loads(row["store_ids"])
            stores.update(export_stores)
            requires_global = requires_global or row["owner_id"] != actor["id"]
            files["exports.json"].append({"id": row["id"], "created_at": row["created_at"],
                                          "row_count": row["row_count"], "store_ids": export_stores})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, item in files.items():
            z.writestr(name, json_line(item))
    return out.getvalue(), sorted(stores), requires_global


def evidence(db, actor, filters=None):
    data, _, _ = build_evidence(db, actor, evidence_request(db, actor, filters))
    return {"filename": "rd-vault-evidence.zip", "content_type": "application/zip",
            "sha256": hashlib.sha256(data).hexdigest(),
            "base64": base64.b64encode(data).decode("ascii")}


EVIDENCE_PACK_COLUMNS = ("p.id,p.title,p.created,p.finished,p.status,p.error,p.request_json,"
                         "p.size_bytes,p.sha256")


def evidence_pack_metadata(row):
    item = dict(row)
    request = json.loads(item.pop("request_json"))
    return dict(item, store_id=request["store_id"], modules=request["modules"],
                incident_id=request["incident_id"], **{"from": request["from_input"], "to": request["to_input"]})


def evidence_pack_scope(actor, mysql=False):
    owner = (actor["id"],)
    if actor["scope"] == "all":
        return "p.owner_id=?", owner
    if actor["scope"] not in ("self", "department") or (actor["scope"] == "department" and not actor["department"]):
        return "0", ()
    guard, args = logdata.scope_clause(actor)
    return ("p.owner_id=? AND p.requires_global=0 AND NOT EXISTS ("
            "SELECT 1 FROM " + store_id_rows("p.store_ids", mysql) + " WHERE NOT EXISTS ("
            "SELECT 1 FROM rdlog_stores s WHERE s.id=ids.value AND (" + guard + ")))", (*owner, *args))


def enqueue_evidence_pack(db, actor, body):
    if actor["scope"] not in ("all", "self", "department") or (actor["scope"] == "department" and not actor["department"]):
        raise Problem(403, "evidence_pack_scope_unavailable")
    request = evidence_request(db, actor, body, archive=True)
    title = body.get("title", "")
    if not isinstance(title, str) or len(title) > 200:
        raise Problem(400, "invalid_evidence_pack_title")
    sid = request.store_id
    pack_id = db.execute(
        "INSERT INTO vault_evidence_packs(owner_id,title,created,status,request_json,owner_scope,department,store_ids) "
        "VALUES(?,?,?,'pending',?,?,?,?)",
        (actor["id"], title.strip() or "合规证据包", int(time.time()), json_line(asdict(request)).decode(),
         actor["scope"], actor.get("department", ""), json.dumps([] if sid is None else [sid]))).lastrowid
    row = db.execute("SELECT " + EVIDENCE_PACK_COLUMNS + " FROM vault_evidence_packs p WHERE p.id=?",
                     (pack_id,)).fetchone()
    return evidence_pack_metadata(row)


def _blob_dir(db, kind):
    try:
        root = storage_dir(db) / kind
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or not root.is_dir():
            return None
        return root
    except Problem:
        return None


def _write_blob_file(target, data):
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:12]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def evidence_pack_dispatch(db, method, path, query, body, actor):
    if path == EVIDENCE_PACK_PATH and method == "POST" and isinstance(body, dict):
        return 202, enqueue_evidence_pack(db, actor, body)
    mysql = getattr(db, "dialect", None) == "mysql"
    execute = db.execute_native if mysql else db.execute
    guard, args = evidence_pack_scope(actor, mysql)
    if path == EVIDENCE_PACK_PATH and method == "GET":
        before = query.get("before")
        if before is not None:
            if not isinstance(before, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", before):
                raise Problem(400, "invalid_evidence_pack_cursor")
            guard += " AND p.id<?"
            args = (*args, positive(int(before)))
        selected = execute("SELECT " + EVIDENCE_PACK_COLUMNS + " FROM vault_evidence_packs p WHERE " + guard +
                              " ORDER BY p.id DESC LIMIT 51", args).fetchall()
        items = [evidence_pack_metadata(row) for row in selected[:50]]
        return 200, {"items": items, "next_before": items[-1]["id"] if len(selected) > 50 else None}
    match = re.fullmatch(EVIDENCE_PACK_PATH + r"/([1-9][0-9]{0,18})(/download)?", path)
    if not match or method != ("GET" if match[2] else "DELETE"):
        raise Problem(404, "vault_endpoint_not_found")
    pack_id = positive(int(match[1]))
    if not match[2]:
        if mysql:
            db.execute("BEGIN IMMEDIATE")
        prior = execute("SELECT p.sha256 FROM vault_evidence_packs p WHERE p.id=? AND (" + guard + ")",
                        (pack_id, *args)).fetchone()
        deleted = execute("DELETE FROM vault_evidence_packs AS p WHERE p.id=? AND (" + guard + ")",
                          (pack_id, *args)).rowcount
        if not deleted:
            raise Problem(404, "evidence_pack_not_found")
        folder = _blob_dir(db, "evidence-packs")
        if folder is not None and prior and prior["sha256"]:
            (folder / f"pack-{pack_id}-{prior['sha256'][:16]}.zip").unlink(missing_ok=True)
        return 200, {"id": pack_id, "deleted": True}
    row = execute("SELECT p.status,p.content,p.size_bytes,p.sha256 FROM vault_evidence_packs p "
                     "WHERE p.id=? AND (" + guard + ")", (pack_id, *args)).fetchone()
    if row is None:
        raise Problem(404, "evidence_pack_not_found")
    if row["status"] != "done":
        raise Problem(409, "evidence_pack_not_ready")
    data = bytes(row["content"]) if row["content"] is not None else None
    if data is None and row["sha256"]:
        folder = _blob_dir(db, "evidence-packs")
        target = folder / f"pack-{pack_id}-{row['sha256'][:16]}.zip" if folder is not None else None
        if target is not None and target.is_file() and not target.is_symlink():
            data = target.read_bytes()
    if (data is None or len(data) != row["size_bytes"]
            or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), row["sha256"] or "")):
        raise Problem(409, "evidence_pack_digest_mismatch")
    return 200, {"filename": f"rd-vault-evidence-{pack_id}.zip", "data": data}


def evidence_pack_actor(db, pack):
    account = db.execute("SELECT id,username,role,scope,department FROM users WHERE id=? AND enabled=1",
                         (pack["owner_id"],)).fetchone()
    identity = orgadmin.resolve_identity(db, account)
    if identity:
        actor = identity.actor
        if (actor["role"] == "admin" and actor["scope"] == pack["owner_scope"]
                and (actor["scope"] != "department" or actor["department"] == pack["department"])):
            return actor
    raise Problem(403, "evidence_pack_owner_scope_changed")


def pending_evidence(db):
    return db.execute("SELECT 1 FROM vault_evidence_packs WHERE status='pending' LIMIT 1").fetchone() is not None


def tick_evidence(db):
    # Read a consistent source snapshot before obtaining the final write lock.
    with atomic(db):
        pack = db.execute("SELECT id,owner_id,title,request_json,owner_scope,department FROM vault_evidence_packs "
                          "WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
        if pack is None:
            return
        request = EvidenceRequest(**json.loads(pack["request_json"]))
        failure = None
        try:
            actor = evidence_pack_actor(db, pack)
            if request.store_id is not None:
                require_store(db, actor, request.store_id)
            data, stores, requires_global = build_evidence(db, actor, request,
                                                          archive={"id": pack["id"], "title": pack["title"]})
            digest = hashlib.sha256(data).hexdigest()
        except Problem as exc:
            failure = exc.code

    # Keep the write transaction short and condition publication on the original pending record.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not failure:
            try:
                actor = evidence_pack_actor(db, pack)
                if actor["scope"] != "all":
                    guard, args = logdata.scope_clause(actor)
                    mysql = getattr(db, "dialect", None) == "mysql"
                    execute = db.execute_native if mysql else db.execute
                    missing = execute("SELECT 1 FROM " + store_id_rows("?", mysql) + " WHERE NOT EXISTS ("
                                      "SELECT 1 FROM rdlog_stores s WHERE s.id=ids.value AND (" + guard + ")) LIMIT 1",
                                      (json.dumps(stores), *args)).fetchone()
                    if missing:
                        raise Problem(403, "evidence_pack_store_scope_changed")
            except Problem as exc:
                failure = exc.code
        if failure:
            db.execute("UPDATE vault_evidence_packs SET status='failed',finished=?,error=? "
                       "WHERE id=? AND status='pending'", (int(time.time()), failure, pack["id"]))
        else:
            folder = _blob_dir(db, "evidence-packs")
            inline_blob = data
            disk_file = None
            if folder is not None:
                disk_file = folder / f"pack-{pack['id']}-{digest[:16]}.zip"
                _write_blob_file(disk_file, data)
                inline_blob = None
            updated = db.execute("UPDATE vault_evidence_packs SET status='done',finished=?,store_ids=?,requires_global=?,"
                                 "size_bytes=?,sha256=?,content=? WHERE id=? AND status='pending'",
                                 (int(time.time()), json.dumps(stores), requires_global, len(data), digest, inline_blob, pack["id"])).rowcount
            if not updated and disk_file is not None:
                disk_file.unlink(missing_ok=True)


AGENT_FILE_COLUMNS = "v.id,v.agent_id,v.task_id,v.store_id,v.request_id,v.filename,v.size_bytes,v.sha256,v.created,v.duration_ms"


def accept_agent_file(db, body):
    import ops
    # The ordinary Agent token, task owner and current scopes are rechecked for every upload.
    aid = ops.agent_auth(db, body)
    tid = positive(body.get("task_id"))
    task = db.execute("SELECT t.path,t.store_id,t.owner_id FROM ops_tasks t LEFT JOIN ops_task_modes m ON m.task_id=t.id "
                      "WHERE t.id=? AND t.enabled=1 AND coalesce(m.deleted,0)=0 AND (t.agent_id=? OR m.mode='all')",
                      (tid,aid)).fetchone()
    if not task:
        raise Problem(404,"assigned_task_not_found")
    owner = ops.job_owner(db,task["owner_id"])
    if not ops.job_may_access(db,owner,"rdlog_stores",task["store_id"]) or not ops.job_may_access(db,owner,"ops_agents",aid):
        raise Problem(403,"task_owner_out_of_scope")
    path = body.get("path")
    if not isinstance(path,str) or path!=task["path"] or any(c in path for c in "*?["):
        raise Problem(400,"exact_assigned_file_required")
    filename = path.replace(chr(92),"/").rsplit("/",1)[-1]
    if not filename or filename in (".","..") or len(filename)>255 or any(ord(c)<32 or ord(c)==127 for c in filename):
        raise Problem(400,"invalid_filename")
    request_id = body.get("request_id")
    try:
        if str(uuid.UUID(request_id))!=request_id:
            raise ValueError()
    except (ValueError,AttributeError,TypeError):
        raise Problem(400,"invalid_request_id") from None
    size, encoded, digest, duration = (body.get(k) for k in ("size_bytes","data","sha256","duration_ms"))
    if type(size) is not int or not 0<=size<=1024*1024 or not isinstance(encoded,str) or len(encoded)>1398104:
        raise Problem(400,"invalid_file_size")
    if type(duration) not in (int,float) or not 0<=duration<=86400000:
        raise Problem(400,"invalid_duration")
    try:
        data = base64.b64decode(encoded,validate=True)
    except (ValueError,TypeError):
        raise Problem(400,"invalid_base64") from None
    if len(data)!=size or hashlib.sha256(data).hexdigest()!=digest:
        raise Problem(400,"file_digest_mismatch")
    folder = _blob_dir(db, "agent-files")
    inline_blob = None if folder is not None else data
    with atomic(db):
        cur=db.execute("INSERT INTO vault_agent_files(agent_id,task_id,store_id,request_id,filename,size_bytes,sha256,created,duration_ms,content) "
                       "SELECT ?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM vault_deleted_uploads WHERE agent_id=? AND request_id=?) "
                       "ON CONFLICT(agent_id,request_id) DO NOTHING",
                       (aid,tid,task["store_id"],request_id,filename,size,digest,int(time.time()),duration,inline_blob,aid,request_id))
        row=db.execute("SELECT id,task_id,store_id,filename,size_bytes,sha256,created,duration_ms FROM vault_agent_files "
                       "WHERE agent_id=? AND request_id=?",(aid,request_id)).fetchone()
        if row is None:
            raise Problem(410,"agent_backup_deleted")
        if row["task_id"]!=tid or row["store_id"]!=task["store_id"] or row["sha256"]!=digest or row["filename"]!=filename:
            raise Problem(409,"request_id_conflict")
        if cur.rowcount:
            if folder is not None:
                _write_blob_file(folder / f"agent-{aid}-{request_id}.bin", data)
            audit(db,{"username":"agent-"+str(aid)},task["store_id"],"vault.agentfile.saved")
    return dict(row,status="saved",duplicate=cur.rowcount==0)


def agent_files(db, actor, file_id=None, content=False, agent_id=None):
    import ops
    scope,args = ops.scope(actor,"a")
    query = "v.id=? AND ("+scope+")" if file_id is not None else scope
    params = (file_id,*args) if file_id is not None else args
    if agent_id is not None:
        query="("+query+") AND v.agent_id=?"
        params=(*params,agent_id)
    return visible(db,actor,"vault_agent_files v JOIN ops_agents a ON a.id=v.agent_id",
                   AGENT_FILE_COLUMNS + (",v.content" if content else ""),query,params,"ORDER BY v.id DESC LIMIT 500")


def dispatch(db, method, path, query, body, actor):
    if path == "/rd/agent-file-backup":
        import ops
        if method!="POST" or not isinstance(body,dict):
            return 405,{"error":"post_required"}
        try:
            return 200,accept_agent_file(db,body)
        except (Problem,ops.Problem) as exc:
            return exc.status,{"error":exc.code}
    if path != "/rd/vault" and not path.startswith("/rd/vault/"):
        return None
    if not actor or actor.get("role") != "admin":
        return 403, {"error": "administrator_required"}
    try:
        if path == EVIDENCE_PACK_PATH or path.startswith(EVIDENCE_PACK_PATH + "/"):
            return evidence_pack_dispatch(db, method, path, query, body, actor)
        if method=="GET" and path=="/rd/vault/agent-files":
            items = []
            for r in agent_files(db,actor,agent_id=logdata.integer(query["agent_id"],"Agent ID") if query.get("agent_id") else None):
                entry = dict(r, status="saved")
                entry.pop("request_id", None)
                items.append(entry)
            return 200,{"items":items}
        file_match = re.fullmatch(r"/rd/vault/agent-files/([1-9][0-9]{0,17})(/delete)?",path)
        if file_match and (method=="POST" if file_match[2] else method=="GET"):
            fid=int(file_match[1])
            with atomic(db):
                row=agent_files(db,actor,fid,content=not file_match[2]).fetchone()
                if not row:
                    raise Problem(404,"agent_backup_not_found")
                if file_match[2]:
                    db.execute("INSERT OR IGNORE INTO vault_deleted_uploads SELECT agent_id,request_id FROM vault_agent_files WHERE id=?",(fid,))
                    db.execute("DELETE FROM vault_agent_files WHERE id=?",(fid,))
                    folder = _blob_dir(db, "agent-files")
                    if folder is not None:
                        (folder / f"agent-{row['agent_id']}-{row['request_id']}.bin").unlink(missing_ok=True)
                    audit(db,actor,row["store_id"],"vault.agentfile.deleted")
                    return 200,{"id":fid,"deleted":True}
                data=bytes(row["content"]) if row["content"] is not None else None
                if data is None:
                    folder = _blob_dir(db, "agent-files")
                    target = folder / f"agent-{row['agent_id']}-{row['request_id']}.bin" if folder is not None else None
                    if target is not None and target.is_file() and not target.is_symlink():
                        data = target.read_bytes()
                if data is None or len(data)!=row["size_bytes"] or hashlib.sha256(data).hexdigest()!=row["sha256"]:
                    raise Problem(409,"file_digest_mismatch")
                return 200,{"id":fid,"filename":row["filename"],"content_type":"application/octet-stream",
                            "size_bytes":row["size_bytes"],"sha256":row["sha256"],
                            "base64":base64.b64encode(data).decode("ascii")}
        if method == "GET":
            if path == "/rd/vault":
                return 200, {"drills": drill_reports(db, actor), "backend": "local", "oss_supported": False,
                    "s3_compatible_adapter": True, "s3_configured": s3_configured(),
                    "replicas": rows(visible(db, actor, "vault_replicas v", "v.*", tail="ORDER BY v.verified DESC LIMIT 200")),
                    "policies": slo(db, actor),
                    "jobs": rows(visible(db, actor, "vault_jobs v", "v.*",
                                         tail="ORDER BY v.id DESC LIMIT 200")),
                    "snapshots": rows(visible(db, actor, "vault_snapshots v", "v.*",
                                              tail="ORDER BY v.id DESC LIMIT 200"))}
            match = re.fullmatch(r"/rd/vault/drills/([1-9][0-9]{0,17})/report", path)
            if match:
                report = visible(db, actor, "vault_drill_reports v", "v.*", "v.job_id=?",
                                 (int(match[1]),)).fetchone()
                if not report:
                    raise Problem(404, "drill_not_found")
                return 200, {"filename": "restore-drill-" + match[1] + ".md", "text":
                    ("# 恢复演练 " + match[1] + "\n\n" +
                     "\n".join([f"- 来源库 ID {report['store_id']}", f"- 快照 ID {report['snapshot_id']}",
                        f"- 状态 {report['state']}", f"- 核对日志数 {report['rows_count']}",
                        f"- 恢复数据 SHA-256 {report['rows_sha256'] or '无'}",
                        "- 数据核对在独立临时日志库执行，演练结束后回滚该临时库。"]) + "\n")}
            job_match = re.fullmatch(r"/rd/vault/jobs/([1-9][0-9]{0,17})",path)
            if job_match:
                row = visible(db, actor, "vault_jobs v", "v.*", "v.id=?", (int(job_match[1]),)).fetchone()
                if not row:
                    raise Problem(404,"job_not_found")
                job = dict(row)
                timeline = [{"at":job["started"], "state":"running"}]
                if job["ended"] is not None:
                    timeline.append({"at":job["ended"], "state":job["state"]})
                return 200, {"job":job, "timeline":timeline}
            if path == "/rd/vault/slo":
                return 200, {"items": slo(db, actor)}
            if path == "/rd/vault/drills":
                return 200, {"items": drill_reports(db, actor)}
            if path == "/rd/vault/audit":
                return 200, {"items": view_audit(db, actor)}
        if method == "POST" and isinstance(body, dict):
            if path == "/rd/vault/replicas":
                snap = require_snapshot(db, actor, body.get("snapshot_id"))
                return run_job(db, actor, snap["store_id"], "replicate",
                               lambda: replicate(db, snap), snap["id"])
            if path == "/rd/vault/evidence":
                return 200, evidence(db, actor, body)
            if path in ("/rd/vault/policies", "/rd/vault/snapshots"):
                store = require_store(db, actor, body.get("store_id"))
                sid = store["id"]
                if path.endswith("/snapshots"):
                    return run_job(db, actor, sid, "snapshot", lambda: make_snapshot(db, store))
                interval = positive(body.get("interval_minutes"), 525600)
                target = positive(body.get("slo_minutes"), 525600)
                enabled = body.get("enabled", True)
                if type(enabled) is not bool:
                    raise Problem(400, "enabled_must_be_boolean")
                keep = body.get("keep_last")
                if keep is not None and (type(keep) is not int or not 0 <= keep <= 10000):
                    raise Problem(400, "invalid_snapshot_retention")
                failure_window = body.get("failure_window_minutes")
                max_failure = body.get("max_failure_percent")
                if failure_window is not None or max_failure is not None:
                    positive(failure_window,525600)
                    if type(max_failure) not in (int,float) or not 0<=max_failure<=100:
                        raise Problem(400,"invalid_failure_threshold")
                with atomic(db):
                    if failure_window is not None:
                        db.execute("INSERT OR REPLACE INTO vault_failure_targets VALUES(?,?,?)",(sid,failure_window,max_failure))
                    if keep is not None:
                        db.execute("INSERT OR REPLACE INTO vault_retention VALUES(?,?)", (sid, keep))
                    db.execute("INSERT INTO vault_policies VALUES(?,?,?,?,?) ON CONFLICT(store_id) "
                               "DO UPDATE SET interval_minutes=excluded.interval_minutes,"
                               "slo_minutes=excluded.slo_minutes,enabled=excluded.enabled,"
                               "next_run=excluded.next_run",
                               (sid, interval, target, int(enabled), int(time.time()) + interval * 60))
                    audit(db, actor, sid, "vault.policy.updated")
                return 200, {"store_id": sid, "enabled": enabled}
            kinds = {"/rd/vault/restore": "restore", "/rd/vault/rehydrate": "rehydrate",
                     "/rd/vault/drills": "drill"}
            if path in kinds:
                snap = require_snapshot(db, actor, body.get("snapshot_id"))
                kind = kinds[path]
                return run_job(db, actor, snap["store_id"], kind,
                               lambda: recover(db, snap, actor, body, kind), snap["id"])
        return 404, {"error": "vault_endpoint_not_found"}
    except Problem as exc:
        return exc.status, {"error": exc.code}
    except (OSError, mysql_db.Error):
        return 503, {"error": "vault_storage_unavailable"}
