"""Recover an owned Elasticsearch snapshot into a new canonical log store."""

from contextlib import closing
import hashlib
from itertools import zip_longest
import json
import mysql_db
from string import ascii_uppercase
import tempfile
import time
import uuid

import dataflow
import es_restore_protocol as protocol
import logdata
import orgadmin


SCHEMA = """
CREATE TABLE IF NOT EXISTS rdflow_restore_jobs(
 id INTEGER PRIMARY KEY, uid INTEGER NOT NULL REFERENCES users(id),
 source_store INTEGER NOT NULL REFERENCES rdlog_stores(id),
 snapshot TEXT NOT NULL REFERENCES rdflow_snapshots(name),
 name TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL, created INTEGER NOT NULL, updated INTEGER NOT NULL,
 started INTEGER, sources TEXT, target_store INTEGER REFERENCES rdlog_stores(id),
 rows_count INTEGER, rows_sha256 TEXT, error TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS rdflow_restore_pending_name
 ON rdflow_restore_jobs(name COLLATE NOCASE) WHERE state IN ('queued','restoring','cleanup');
CREATE INDEX IF NOT EXISTS rdflow_restore_scheduler ON rdflow_restore_jobs(state,updated,id);
"""
PATH = "/rd/es-restores"
RESTORE_DEADLINE = 2 * 60 * 60
REPLAY_PAGE = 64
ACTIVE_STATES = "('queued','restoring','cleanup')"
ASCII_FOLD = str.maketrans(ascii_uppercase, ascii_uppercase.lower())


def ascii_name_sql(column):
    for letter in ascii_uppercase:
        column = f"REPLACE({column},'{letter}','{letter.lower()}')"
    return column


def install_mysql(db):
    column = "pending_name"
    if not db.execute_native("""SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rdflow_restore_jobs' AND COLUMN_NAME=?""", (column,)).fetchone():
        name = ascii_name_sql("name")
        db.execute_native(f"""ALTER TABLE rdflow_restore_jobs
            ADD COLUMN {column} VARCHAR(96) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin
            GENERATED ALWAYS AS (CASE WHEN state IN {ACTIVE_STATES} THEN {name} ELSE NULL END) STORED,
            ADD UNIQUE KEY rdflow_restore_pending_name ({column})""")


def dispatch(db, method, path, query, body, actor):
    if path != PATH:
        return None
    try:
        logdata.require_admin(actor)
        if method == "GET":
            clause, params = logdata.scope_clause(actor)
            rows = db.execute(
                """SELECT j.id,j.snapshot,j.source_store,j.name,j.state,j.created,j.updated,j.target_store,
                          j.rows_count,j.rows_sha256,j.error
                   FROM rdflow_restore_jobs j JOIN rdlog_stores s ON s.id=j.source_store
                   WHERE """ + clause + " ORDER BY j.id DESC LIMIT 100", params,
            )
            return 200, {"items": [dict(row) for row in rows]}
        if method != "POST":
            return 405, {"error": "方法不支持"}
        return 202, enqueue(db, actor, body)
    except logdata.Problem as error:
        return error.status, {"error": str(error)}
    except mysql_db.IntegrityError as error:
        if error.args and error.args[0] == 1062:
            return 409, {"error": "该目标日志库已有恢复任务"}
        raise


def enqueue(db, actor, body):
    snapshot = logdata.text_field(body.get("snapshot"), "索引快照名称", 200)
    name = logdata.text_field(body.get("name"), "目标日志库名称", 96).strip()
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    source = db.execute("SELECT sid FROM rdflow_snapshots WHERE name=? AND state='SUCCESS'", (snapshot,)).fetchone()
    if source is None:
        logdata.fail("可恢复的索引快照不存在", 404)
    logdata.visible_store(db, actor, source["sid"])
    ensure_new_store(db, name)
    if getattr(db, "dialect", None) == "mysql":
        existing = db.execute_native("SELECT 1 FROM rdflow_restore_jobs WHERE pending_name=?",
                                     (name.translate(ASCII_FOLD),)).fetchone()
    else:
        existing = db.execute("SELECT 1 FROM rdflow_restore_jobs WHERE name=? COLLATE NOCASE AND state IN "
                              + ACTIVE_STATES, (name,)).fetchone()
    if existing:
        logdata.fail("该目标日志库已有恢复任务", 409)
    stamp = int(time.time())
    identifier = db.execute(
        """INSERT INTO rdflow_restore_jobs(uid,source_store,snapshot,name,token,state,created,updated)
           VALUES(?,?,?,?,?,'queued',?,?)""",
        (actor["id"], source["sid"], snapshot, name, uuid.uuid4().hex, stamp, stamp),
    ).lastrowid
    return {"id": identifier, "state": "queued"}


def ensure_new_store(db, name):
    if getattr(db, "dialect", None) == "mysql":
        existing = db.execute_native("SELECT 1 FROM rdlog_stores WHERE " + ascii_name_sql("name")
                                     + "=? COLLATE utf8mb4_0900_bin LIMIT 1", (name.translate(ASCII_FOLD),)).fetchone()
    else:
        existing = db.execute("SELECT 1 FROM rdlog_stores WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if existing:
        logdata.fail("目标日志库名称已存在", 409)


def current_actor(db, job):
    account = db.execute(
        "SELECT id,username,role,scope,department FROM users WHERE id=? AND enabled=1", (job["uid"],),
    ).fetchone()
    identity = orgadmin.resolve_identity(db, account)
    actor = identity.actor if identity else None
    logdata.require_admin(actor)
    logdata.visible_store(db, actor, job["source_store"])
    return actor


def change_state(connect, job, state, error):
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE rdflow_restore_jobs SET state=?,updated=?,error=? WHERE id=? AND state=?",
            (state, int(time.time()), error, job["id"], job["state"]),
        )


def submit(connect, job, authorized, keep_running):
    with closing(connect()) as db:
        current_actor(db, job)
        ensure_new_store(db, job["name"])
        namespace = dataflow.namespace(db)
    sources = protocol.manifest(namespace, job["source_store"], job["snapshot"])
    if not keep_running() or not authorized():
        return
    # Record ownership before sending an operation whose response can be lost.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current_actor(db, job)
        ensure_new_store(db, job["name"])
        stamp = int(time.time())
        claimed = db.execute(
            """UPDATE rdflow_restore_jobs SET state='restoring',sources=?,started=?,updated=?
               WHERE id=? AND state='queued'""",
            (json.dumps(sources), stamp, stamp, job["id"]),
        ).rowcount
    if claimed:
        current = {**job, "state": "restoring"}
        if not keep_running():
            change_state(connect, current, "queued", "")
            return
        try:
            protocol.start(namespace, job["snapshot"], job["token"], sources)
        except dataflow.FlowError as error:
            if error.status in (400, 404, 409):
                change_state(connect, current, "cleanup", str(error))
            else:
                change_state(connect, current, "restoring", "恢复请求状态待核验")


def checked_rows(documents, keep_running):
    for document in documents:
        if not keep_running():
            raise InterruptedError()
        yield document


def read_contents(staged, job, staging, keep_running):
    previous_id = 0
    with closing(protocol.documents(staged, job["source_store"])) as documents:
        for identifier, *record in checked_rows(documents, keep_running):
            if identifier <= previous_id:
                raise dataflow.FlowError(409, "快照日志编号重复或顺序无效")
            staging.write(logdata.jdump(record) + "\n")
            previous_id = identifier


def staged_rows(staging):
    staging.seek(0)
    for line in staging:
        yield json.loads(line)


def stored_rows(db, target, layout):
    after = 0
    while True:
        rows = db.execute("SELECT id," + layout + " FROM rdlog_events WHERE store_id=? AND id>? ORDER BY id LIMIT ?",
                          (target, after, REPLAY_PAGE)).fetchall()
        for row in rows:
            yield tuple(row)[1:]
        if len(rows) < REPLAY_PAGE:
            return
        after = rows[-1][0]


def verified_rows(source, target):
    digest = hashlib.sha256()
    count = 0
    for expected, saved in zip_longest(source, target):
        if expected is None or saved is None:
            raise dataflow.FlowError(409, "恢复日志数量不一致")
        if tuple(expected) != tuple(saved):
            raise dataflow.FlowError(409, "恢复内容回读不一致")
        digest.update((logdata.jdump(list(saved)) + "\n").encode())
        count += 1
    return count, digest.hexdigest()


def publish(connect, job, staging, keep_running):
    if not keep_running():
        return
    layout = "ts,level,message,trace_id,fields_json,bytes"
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM rdflow_restore_jobs WHERE id=? AND state='restoring'", (job["id"],)).fetchone():
            return
        actor = current_actor(db, job)
        ensure_new_store(db, job["name"])
        target = logdata.create_store(db, {"name": job["name"]}, actor)["id"]
        # The normal log trigger publishes each new target ID through the outbox.
        db.executemany(
            "INSERT INTO rdlog_events(store_id," + layout + ") VALUES(?,?,?,?,?,?,?)",
            ((target, *record) for record in checked_rows(staged_rows(staging), keep_running)),
        )
        result = checked_rows(stored_rows(db, target, layout), keep_running)
        count, digest = verified_rows(staged_rows(staging), result)
        if not keep_running():
            raise InterruptedError()
        db.execute(
            """UPDATE rdflow_restore_jobs SET state='cleanup',target_store=?,rows_count=?,rows_sha256=?,
                      updated=?,error='' WHERE id=?""",
            (target, count, digest, int(time.time()), job["id"]),
        )


def recover(connect, job, staged, authorized, keep_running):
    if not protocol.ready(staged):
        expired = int(time.time()) >= job["started"] + RESTORE_DEADLINE
        state = "cleanup" if expired else "restoring"
        error = "未能在两小时内核验所有主分片" if expired else job["error"]
        change_state(connect, job, state, error)
        return
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as staging:
        read_contents(staged, job, staging, keep_running)
        if keep_running() and authorized():
            publish(connect, job, staging, keep_running)


def pending(connect):
    with closing(connect()) as db:
        return db.execute(
            "SELECT 1 FROM rdflow_restore_jobs WHERE state IN ('queued','restoring','cleanup') LIMIT 1",
        ).fetchone() is not None


def tick(connect, authorized, keep_running):
    with closing(connect()) as db:
        job = db.execute(
            "SELECT * FROM rdflow_restore_jobs WHERE state IN ('queued','restoring','cleanup') "
            "ORDER BY updated,id LIMIT 1",
        ).fetchone()
    if job is None or not keep_running():
        return
    if job["state"] != "cleanup" and not authorized():
        change_state(connect, job, job["state"], job["error"])
        return
    try:
        if job["state"] == "queued":
            submit(connect, job, authorized, keep_running)
            return
        staged = protocol.staging_indices(job["token"], json.loads(job["sources"]))
        if job["state"] == "cleanup":
            complete = protocol.cleanup(staged)
            error = job["error"]
            if complete and job["target_store"] is not None:
                state, error = "succeeded", ""
            elif complete:
                state = "failed"
            else:
                state = "cleanup"
                error = error or "等待 Elasticsearch 释放暂存索引"
            change_state(connect, job, state, error)
        else:
            recover(connect, job, staged, authorized, keep_running)
    except InterruptedError:
        return
    except (dataflow.FlowError, logdata.Problem) as error:
        if job["state"] == "cleanup":
            reason = job["error"] if job["target_store"] is None else str(error)
            change_state(connect, job, "cleanup", reason)
        elif job["state"] == "queued":
            change_state(connect, job, "failed", str(error))
        else:
            retry = error.status in (429, 503) and int(time.time()) < job["started"] + RESTORE_DEADLINE
            change_state(connect, job, "restoring" if retry else "cleanup", str(error))
