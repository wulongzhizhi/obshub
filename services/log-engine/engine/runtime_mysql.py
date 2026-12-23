"""MySQL store-write authority for a separately configured local console deployment."""
import contextlib
import hmac
import json
import os
import re
import secrets

MARKER = "mysql:v1:"
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS rdlog_registry_mode(
  id INTEGER PRIMARY KEY CHECK (id=1));
"""
MYSQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_store_registry (
 ns VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 store_id BIGINT NOT NULL,
 incarnation CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 name VARCHAR(96) NOT NULL,
 key_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 enabled BOOLEAN NOT NULL DEFAULT TRUE,
 revision BIGINT NOT NULL DEFAULT 1,
 PRIMARY KEY(ns,store_id,incarnation),
 KEY deployment_names(ns,name),
 KEY deployment_keys(ns,key_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
"""
WHERE = " WHERE ns=%s AND store_id=%s AND incarnation=%s AND name=%s"


def reject(reason, status):
    # Keep operational failures on the API's normal rollback path, including Agent and Syslog calls.
    from logdata import Problem
    raise Problem(status, reason)


def configured():
    return "RD_ROLES_CONFIG" in os.environ


def required(db):
    return configured() or bool(db.execute("SELECT id FROM rdlog_registry_mode WHERE id=1").fetchone())


def read_profile():
    path = os.environ.get("RD_ROLES_CONFIG")
    if not path:
        reject("本部署需要 MySQL 日志库控制配置", 503)
    try:
        from legacy_endpoints import private_profile
        cfg = private_profile()["mysql"]
        for key in ("host", "database", "username", "password"):
            if not isinstance(cfg[key], str) or not cfg[key]:
                raise ValueError()
        if type(cfg["port"]) is not int or not 1 <= cfg["port"] <= 65535:
            raise ValueError()
        return cfg
    except (OSError, KeyError, ValueError, TypeError):
        reject("MySQL 控制配置缺失、权限错误或格式无效", 503)


def _default_open_connection(*, autocommit):
    cfg = read_profile()
    try:
        import pymysql
    except ImportError:
        reject("缺少 MySQL 客户端驱动", 503)
    try:
        return pymysql.connect(
            host=cfg["host"], port=cfg["port"], database=cfg["database"], user=cfg["username"],
            password=cfg["password"], charset="utf8mb4", connect_timeout=3, read_timeout=5,
            write_timeout=5, autocommit=autocommit,
        )
    except pymysql.MySQLError:
        reject("MySQL 日志库控制服务不可用", 503)


open_connection = _default_open_connection


@contextlib.contextmanager
def cursor(*, transaction=False):
    import pymysql

    if open_connection is not _default_open_connection:
        with contextlib.closing(open_connection(autocommit=not transaction)) as conn:
            try:
                with conn.cursor() as c:
                    yield c
                if transaction:
                    conn.commit()
            except pymysql.MySQLError:
                reject("MySQL 日志库控制服务不可用", 503)
        return

    cfg = read_profile()
    try:
        import mysql_db
        conn = mysql_db.connect(cfg)
    except ImportError:
        reject("缺少 MySQL 客户端驱动", 503)
    except pymysql.MySQLError:
        reject("MySQL 日志库控制服务不可用", 503)
    try:
        if transaction:
            conn.begin()
        with conn.raw.cursor() as c:
            yield c
        if transaction:
            conn.commit()
    except pymysql.MySQLError:
        if conn.in_transaction:
            with contextlib.suppress(Exception):
                conn.rollback()
        reject("MySQL 日志库控制服务不可用", 503)
    except BaseException:
        if conn.in_transaction:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise
    finally:
        conn.close()


def store_cursor(db, *, write=False):
    if getattr(db, "dialect", None) == "mysql":
        return db.store_cursor(write=write)
    return cursor()


def namespace(db):
    from dataflow import namespace as flow_namespace
    return flow_namespace(db)


def fresh_binding():
    # A rolled-back SQLite create can leave a remote orphan. Its nonce is never assigned to a new store.
    return MARKER + secrets.token_hex(16)


def bind_new(db, store_id, name, binding, key_hash):
    ns = namespace(db)
    db.execute("INSERT OR IGNORE INTO rdlog_registry_mode(id) VALUES(1)")
    with store_cursor(db, write=True) as c:
        c.execute("INSERT INTO rd_store_registry(ns,store_id,incarnation,name,key_hash) VALUES (%s,%s,%s,%s,%s)",
                  (ns, store_id, binding[len(MARKER):], name, key_hash))


def identity(db, row):
    token = row["key_hash"]
    if not token.startswith(MARKER):
        reject("此库尚未显式迁移至 MySQL 日志库控制服务", 409)
    return namespace(db), row["id"], token[len(MARKER):], row["name"]


def store_for_key(db, candidate_hash):
    with store_cursor(db) as query:
        query.execute(
            "SELECT store_id FROM rd_store_registry WHERE ns=%s AND key_hash=%s LIMIT 2",
            (namespace(db), candidate_hash),
        )
        rows = query.fetchall()
    if len(rows) != 1:
        reject("无效日志库凭证", 401)
    return rows[0][0]


def authorize(db, row, candidate_hash=None):
    ident = identity(db, row)
    with store_cursor(db) as c:
        c.execute("SELECT enabled,key_hash FROM rd_store_registry" + WHERE, ident)
        metadata = c.fetchone()
    if metadata is None:
        reject("无效日志库凭证", 401)
    enabled, expected_hash = metadata
    if candidate_hash is not None and not hmac.compare_digest(expected_hash, candidate_hash):
        reject("无效日志库凭证", 401)
    if not enabled:
        reject("日志库已关闭写入", 403)


def change_key(db, row, new_hash):
    # The MySQL commit revokes the old key even if delivering the new key fails. Retry issues a fresh key.
    with store_cursor(db, write=True) as c:
        c.execute("UPDATE rd_store_registry SET key_hash=%s,revision=revision+1" + WHERE,
                  (new_hash, *identity(db, row)))
        if c.rowcount != 1:
            reject("日志库尚未绑定到当前 MySQL 控制服务", 409)


def rename_store(db, row, new_name):
    with store_cursor(db, write=True) as c:
        c.execute("UPDATE rd_store_registry SET name=%s,revision=revision+1" + WHERE,
                  (new_name, *identity(db, row)))
        if c.rowcount != 1:
            reject("日志库尚未绑定到当前 MySQL 控制服务", 409)


def set_enabled(db, row, enabled):
    if type(enabled) is not bool:
        reject("enabled 需要布尔值", 400)
    ident = identity(db, row)
    with store_cursor(db, write=True) as c:
        # Clearing an already-cleared flag is a successful, idempotent retry.
        c.execute("UPDATE rd_store_registry SET revision=revision+IF(enabled<>%s,1,0),enabled=%s" + WHERE,
                  (enabled, enabled, *ident))
        c.execute("SELECT enabled,revision FROM rd_store_registry" + WHERE, ident)
        result = c.fetchone()
    if result is None:
        reject("日志库尚未绑定到当前 MySQL 控制服务", 409)
    return {"id":row["id"], "write_enabled":bool(result[0]), "key_revision":result[1]}


def migrate(db, sid):
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT id,name,key_hash FROM rdlog_stores WHERE id=?", (sid,)).fetchone()
    if row is None:
        reject("目标日志库不存在", 404)
    if row["key_hash"].startswith(MARKER):
        with cursor() as c:
            c.execute("SELECT 1 FROM rd_store_registry" + WHERE, identity(db,row))
            if not c.fetchone():
                reject("现有绑定缺少对应的 MySQL 权威记录", 409)
        return "already_bound"
    if not re.fullmatch(r"[0-9a-f]{64}", row["key_hash"]):
        reject("既有日志库的凭证摘要格式无效", 409)
    binding = fresh_binding()
    bind_new(db, sid, row["name"], binding, row["key_hash"])
    db.execute("UPDATE rdlog_stores SET key_hash=? WHERE id=?", (binding, sid))
    return "migrated"


PARITY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rd_ingest_store_policy (
     ns VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
     sid BIGINT NOT NULL,
     incarnation CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
     config JSON NOT NULL,
     PRIMARY KEY(ns,sid)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS rd_ingest_daily (
     ns VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
     sid BIGINT NOT NULL,
     day DATE NOT NULL,
     accepted BIGINT NOT NULL DEFAULT 0,
     rejected BIGINT NOT NULL DEFAULT 0,
     PRIMARY KEY(ns,sid,day)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS rd_ingest_reservations (
     ns VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
     receipt CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
     sid BIGINT NOT NULL,
     day DATE NOT NULL,
     input_count INT NOT NULL,
     accepted INT NOT NULL,
     warning BOOL NOT NULL,
     PRIMARY KEY(ns,receipt),
     KEY by_day(ns,day)
    ) ENGINE=InnoDB""",
)


def parity_enabled():
    return os.environ.get("YXL_HA_INTAKE", os.environ.get("RD_LCA_PARITY")) == "1"


def ensure_schema():
    with cursor() as query:
        query.execute(MYSQL_SCHEMA)
        if parity_enabled():
            for statement in PARITY_SCHEMA:
                query.execute(statement)


def save_ingest_policy(db, row, policy):
    if not parity_enabled():
        return
    ns, sid, incarnation, _ = identity(db, row)
    payload = json.dumps(policy, ensure_ascii=False, allow_nan=False)
    with store_cursor(db, write=True) as query:
        query.execute(
            """INSERT INTO rd_ingest_store_policy(ns,sid,incarnation,config) VALUES (%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE incarnation=VALUES(incarnation),config=VALUES(config)""",
            (ns, sid, incarnation, payload),
        )


def hydrate_ingest_policy(db, row):
    from logdata import require_kafka_policy, stored_ingest_policy

    ns, sid, incarnation, _ = identity(db, row)
    with cursor(transaction=True) as query:
        query.execute("SELECT incarnation FROM rd_ingest_store_policy WHERE ns=%s AND sid=%s FOR UPDATE", (ns, sid))
        existing = query.fetchone()
        if existing:
            if existing[0] != incarnation:
                reject("现有 MySQL 采集策略不属于此日志库绑定", 409)
            return
        policy = stored_ingest_policy(db, row)
        require_kafka_policy(policy["quota_daily"], policy)
        query.execute("INSERT INTO rd_ingest_store_policy(ns,sid,incarnation,config) VALUES (%s,%s,%s,%s)",
                      (ns, sid, incarnation, json.dumps(policy, ensure_ascii=False, allow_nan=False)))


def _decode_policy(record):
    if not record:
        reject("日志库缺少 MySQL 采集策略", 503)
    policy = json.loads(record[0])
    if not isinstance(policy, dict) or type(policy.get("retention_days")) is not int:
        reject("MySQL 采集策略格式无效", 503)
    for key in ("quota_daily", "soft_daily"):
        if type(policy.get(key)) is not int or not 0 <= policy[key] <= 1_000_000_000:
            reject("MySQL 采集配额配置无效", 503)
    if policy.get("quota_mode") not in ("soft", "hard"):
        reject("MySQL 采集配额模式无效", 503)
    if type(policy.get("sample_rate")) not in (int, float) or not 0 <= policy["sample_rate"] <= 1:
        reject("MySQL 采集采样配置无效", 503)
    for key in ("keep_levels", "drop_fields"):
        if not isinstance(policy.get(key), list) or any(not isinstance(value, str) for value in policy[key]):
            reject("MySQL 采集字段配置无效", 503)
    return policy


def ingest_policy(db, row):
    ns, sid, incarnation, _ = identity(db, row)
    with store_cursor(db) as query:
        query.execute("SELECT config FROM rd_ingest_store_policy WHERE ns=%s AND sid=%s AND incarnation=%s",
                      (ns, sid, incarnation))
        return _decode_policy(query.fetchone())


def reserve_quota(ns, sid, received_at, receipt, count):
    from datetime import date

    day = date.fromisoformat(received_at[:10])
    with cursor(transaction=True) as query:
        query.execute(
            "INSERT INTO rd_ingest_daily(ns,sid,day) VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE day=VALUES(day)",
            (ns, sid, day),
        )
        query.execute("SELECT accepted FROM rd_ingest_daily WHERE ns=%s AND sid=%s AND day=%s FOR UPDATE",
                      (ns, sid, day))
        current = query.fetchone()[0]
        query.execute(
            "SELECT sid,day,input_count,accepted,warning FROM rd_ingest_reservations WHERE ns=%s AND receipt=%s",
            (ns, receipt),
        )
        previous = query.fetchone()
        if previous:
            if previous[:3] != (sid, day, count):
                reject("Kafka 回执对应的采集配额内容冲突", 409)
            return previous[3], bool(previous[4])
        query.execute("SELECT config FROM rd_ingest_store_policy WHERE ns=%s AND sid=%s", (ns, sid))
        policy = _decode_policy(query.fetchone())
        hard_limit = policy["quota_daily"] if policy["quota_mode"] == "hard" else 0
        accepted = min(count, max(0, hard_limit - current)) if hard_limit else count
        threshold = policy["soft_daily"] or (policy["quota_daily"] if policy["quota_mode"] == "soft" else 0)
        warning = bool(threshold and current + accepted >= threshold)
        query.execute(
            "INSERT INTO rd_ingest_reservations(ns,receipt,sid,day,input_count,accepted,warning) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)", (ns, receipt, sid, day, count, accepted, warning),
        )
        query.execute(
            "UPDATE rd_ingest_daily SET accepted=accepted+%s,rejected=rejected+%s WHERE ns=%s AND sid=%s AND day=%s",
            (accepted, count - accepted, ns, sid, day),
        )
        return accepted, warning


def daily_counts(db, ids, day):
    if not ids:
        return {}
    placeholders = ",".join(["%s"] * len(ids))
    with cursor() as query:
        query.execute("SELECT sid,accepted,rejected FROM rd_ingest_daily WHERE ns=%s AND day=%s "
                      "AND sid IN (" + placeholders + ")", (namespace(db), day, *ids))
        return {sid: (accepted, rejected) for sid, accepted, rejected in query.fetchall()}


def prune_old_reservations(days=7, limit=5000):
    if not configured() or not parity_enabled():
        return 0
    from datetime import date, timedelta

    cutoff = date.today() - timedelta(days=days)
    with cursor(transaction=True) as query:
        query.execute("DELETE FROM rd_ingest_reservations WHERE day < %s LIMIT %s", (cutoff, limit))
        return query.rowcount
