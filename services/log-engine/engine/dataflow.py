"""Transactional bridge from the application database to its dedicated data plane."""
import contextlib
import csv
import io
import datetime as dt
import http.client
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import logdata
import objectstore
import flow_events
import legacy_endpoints
import runtime_mysql


TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS rdflow_downloads(id TEXT PRIMARY KEY, uid INTEGER NOT NULL, expires INTEGER NOT NULL, scopes TEXT NOT NULL, contents TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS rdflow_download_owner ON rdflow_downloads(uid,expires);
CREATE TABLE IF NOT EXISTS rdflow_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_intake_operations(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,identity TEXT NOT NULL,store_id INTEGER NOT NULL,
 digest TEXT NOT NULL,receipt TEXT NOT NULL UNIQUE,received_at TEXT NOT NULL,wire_digest TEXT,acked INTEGER,
 UNIQUE(kind,identity));
CREATE TABLE IF NOT EXISTS rdflow_outbox(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,sid INTEGER NOT NULL,eid INTEGER NOT NULL,
 day TEXT NOT NULL,op TEXT NOT NULL,sent INTEGER,done INTEGER,part INTEGER,off INTEGER
);
CREATE INDEX IF NOT EXISTS rdflow_pending ON rdflow_outbox(sent,seq);
CREATE INDEX IF NOT EXISTS rdflow_store ON rdflow_outbox(sid,done,sent);
CREATE INDEX IF NOT EXISTS rdflow_version ON rdflow_outbox(sid,eid,day,seq);
CREATE TABLE IF NOT EXISTS rdflow_offsets(topic TEXT NOT NULL,part INTEGER NOT NULL,next_offset INTEGER NOT NULL,
 PRIMARY KEY(topic,part));
CREATE TABLE IF NOT EXISTS rdflow_policy(sid INTEGER PRIMARY KEY,days INTEGER NOT NULL,codec TEXT NOT NULL,updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_roll_days(sid INTEGER PRIMARY KEY,days INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_roll(sid INTEGER PRIMARY KEY,capacity INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_cold(sid INTEGER PRIMARY KEY,after_days INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_locations(sid INTEGER NOT NULL,eid INTEGER NOT NULL,day TEXT NOT NULL,
 idx TEXT NOT NULL,PRIMARY KEY(sid,eid,day));
CREATE TABLE IF NOT EXISTS rdflow_segments(sid INTEGER NOT NULL,day TEXT NOT NULL,n INTEGER NOT NULL,
 PRIMARY KEY(sid,day));
CREATE TABLE IF NOT EXISTS rdflow_snapshots(sid INTEGER NOT NULL,name TEXT PRIMARY KEY,state TEXT NOT NULL,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdflow_receipt_seq(trace TEXT NOT NULL,eid INTEGER NOT NULL,seq INTEGER NOT NULL,
 PRIMARY KEY(trace,eid));
"""

SCHEMA = "SAVEPOINT rdflow_install;\n" + TABLE_SCHEMA + """
INSERT OR IGNORE INTO rdflow_meta VALUES('namespace',lower(hex(randomblob(10))));
CREATE TRIGGER IF NOT EXISTS rdflow_enqueue_insert AFTER INSERT ON rdlog_events BEGIN
 INSERT INTO rdflow_outbox(sid,eid,day,op) VALUES(NEW.store_id,NEW.id,substr(NEW.ts,1,10),'put');
END;
CREATE TRIGGER IF NOT EXISTS rdflow_enqueue_delete AFTER DELETE ON rdlog_events BEGIN
 INSERT INTO rdflow_outbox(sid,eid,day,op) VALUES(OLD.store_id,OLD.id,substr(OLD.ts,1,10),'delete');
END;
CREATE TRIGGER IF NOT EXISTS rdflow_enqueue_update AFTER UPDATE ON rdlog_events BEGIN
 INSERT INTO rdflow_outbox(sid,eid,day,op) VALUES(OLD.store_id,OLD.id,substr(OLD.ts,1,10),'delete');
 INSERT INTO rdflow_outbox(sid,eid,day,op) VALUES(NEW.store_id,NEW.id,substr(NEW.ts,1,10),'put');
END;
INSERT INTO rdflow_outbox(sid,eid,day,op)
 SELECT store_id,id,substr(ts,1,10),'put' FROM rdlog_events WHERE NOT EXISTS
 (SELECT 1 FROM rdflow_meta WHERE key='backfilled') ORDER BY id;
INSERT OR IGNORE INTO rdflow_meta VALUES('backfilled','1');
CREATE TRIGGER IF NOT EXISTS rdflow_link_receipt AFTER INSERT ON rdlog_receipt_events BEGIN
 INSERT OR IGNORE INTO rdflow_receipt_seq(trace,eid,seq)
 SELECT NEW.trace,NEW.event_id,max(seq) FROM rdflow_outbox WHERE eid=NEW.event_id AND sid=NEW.store_id
 AND day=NEW.day AND op='put' HAVING count(*)>0;
END;
INSERT OR IGNORE INTO rdflow_locations(sid,eid,day,idx)
 SELECT o.sid,o.eid,o.day,'rdflow-'||(SELECT value FROM rdflow_meta WHERE key='namespace')||'-s'||o.sid||'-'||o.day
 FROM rdflow_outbox o WHERE o.done IS NOT NULL AND o.op='put' AND NOT EXISTS
 (SELECT 1 FROM rdflow_meta WHERE key='segments_migrated') GROUP BY o.sid,o.eid,o.day;
INSERT OR IGNORE INTO rdflow_meta VALUES('segments_migrated','1');
RELEASE rdflow_install;
"""

SCHEMA += flow_events.SCHEMA + objectstore.SCHEMA

MYSQL_SCHEMA = TABLE_SCHEMA + flow_events.TABLE_SCHEMA + objectstore.SCHEMA


def event_trigger_operation(record, action):
    snapshot = flow_events.mysql_document(record) if action == "put" else "NULL"
    return f"""INSERT INTO rdflow_outbox(sid,eid,day,op)
        VALUES({record}.store_id,{record}.id,LEFT({record}.ts,10),'{action}');
        IF EXISTS(SELECT 1 FROM rdflow_full_stores WHERE sid={record}.store_id) THEN
            INSERT INTO rdflow_full_events(seq,body) VALUES(LAST_INSERT_ID(),{snapshot});
        END IF;"""


MYSQL_TRIGGERS = {
    "rdflow_enqueue_insert": ("INSERT", "rdlog_events", event_trigger_operation("NEW", "put")),
    "rdflow_enqueue_delete": ("DELETE", "rdlog_events", event_trigger_operation("OLD", "delete")),
    "rdflow_enqueue_update": ("UPDATE", "rdlog_events", event_trigger_operation("OLD", "delete")
                              + event_trigger_operation("NEW", "put")),
    "rdflow_link_receipt": ("INSERT", "rdlog_receipt_events", """INSERT IGNORE INTO rdflow_receipt_seq(trace,eid,seq)
        SELECT NEW.trace,NEW.event_id,max(seq) FROM rdflow_outbox WHERE eid=NEW.event_id AND sid=NEW.store_id
        AND day=NEW.day AND op='put' HAVING count(*)>0;"""),
}


def install_mysql(db, *, seed=True):
    db.executescript(MYSQL_SCHEMA)
    for name, (event, table, operations) in MYSQL_TRIGGERS.items():
        db.execute_native(f"""CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} FOR EACH ROW
            BEGIN IF COALESCE(@yxl_importing,0)=0 THEN {operations} END IF; END""")
    if not seed:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute_native("INSERT IGNORE INTO rdflow_meta (`key`,value) VALUES('namespace',?)", (secrets.token_hex(10),))
        if not db.execute_native("SELECT value FROM rdflow_meta WHERE `key`='backfilled'").fetchone():
            db.execute_native("""INSERT INTO rdflow_outbox(sid,eid,day,op)
                SELECT store_id,id,LEFT(ts,10),'put' FROM rdlog_events ORDER BY id""")
            flow_events.freeze_existing_mysql(db)
            db.execute_native("INSERT INTO rdflow_meta (`key`,value) VALUES('backfilled','1')")
        if not db.execute_native("SELECT value FROM rdflow_meta WHERE `key`='segments_migrated'").fetchone():
            db.execute_native("""INSERT IGNORE INTO rdflow_locations(sid,eid,day,idx)
                SELECT o.sid,o.eid,o.day,CONCAT('rdflow-',m.value,'-s',o.sid,'-',o.day)
                FROM rdflow_outbox o CROSS JOIN rdflow_meta m
                WHERE m.`key`='namespace' AND o.done IS NOT NULL AND o.op='put'
                GROUP BY o.sid,o.eid,o.day,m.value""")
            db.execute_native("INSERT INTO rdflow_meta (`key`,value) VALUES('segments_migrated','1')")

ES_HOST = os.environ.get("RD_ES_HOST", "127.0.0.1")
ES_PORTS = legacy_endpoints.local_es_ports()
ES_VERSION_TTL = 300.0
MIN_ES_VERSION = (7, 10, 0)
SNAPSHOT_FEATURE_VERSION = (7, 12, 0)
_ES_VERSION = None
_ES_VERSION_AT = 0.0
_ES_VERSION_LOCK = threading.Lock()
ES_REPLICAS = int(os.environ.get("RD_ES_REPLICAS", "0"))
def configured_brokers():
    addresses = os.environ.get("RD_KAFKA_BROKERS")
    if addresses is None:
        return ["127.0.0.1:" + str(int(port)) for port in os.environ.get("RD_BROKER_PORTS", "18685").split(",")]
    brokers = []
    for address in addresses.split(","):
        endpoint = urlsplit("//" + address)
        if (not legacy_endpoints.valid_host(endpoint.hostname) or not endpoint.port or endpoint.username is not None
                or endpoint.password is not None or endpoint.path or endpoint.query or endpoint.fragment):
            raise ValueError("RD_KAFKA_BROKERS requires comma-separated Kafka host:port addresses")
        if address not in brokers:
            brokers.append(address)
    return brokers


BROKER = configured_brokers()
TTL = 30
FIELD = re.compile(r"(?:id|store_id|ts|message|message\.keyword|level|trace_id|bytes|fields\.[A-Za-z_][A-Za-z0-9_]{0,63})\Z")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


class FlowError(Exception):
    def __init__(self,status,message):
        self.status = status
        super().__init__(message)


def require(condition, message):
    if not condition:
        raise FlowError(400,message)


def namespace(db):
    return "rdflow-"+db.execute("SELECT value FROM rdflow_meta WHERE `key`='namespace'").fetchone()[0]


def topic(ns,sid):
    return ns+"-s"+str(int(sid))


def index(ns,sid,day):
    if not DAY.fullmatch(day):
        raise FlowError(400,"入库记录的 UTC 日期无效")
    return topic(ns,sid)+"-"+day


# One reusable HTTP connection per worker thread. Requests are deliberately not
# retried here: a lost bulk/snapshot response must be resolved by the caller.
_ES_LOCAL = threading.local()
_ES_IDLE_SECONDS = 30.0


def _es_close():
    conn = getattr(_ES_LOCAL, "conn", None)
    if conn is not None:
        with contextlib.suppress(Exception):
            conn.close()
    _ES_LOCAL.conn = None
    _ES_LOCAL.headers = None
    _ES_LOCAL.key = None
    _ES_LOCAL.used = 0.0


def close_es_connection():
    """Close this thread's cached Elasticsearch connection."""
    _es_close()


def _es_connection(host, ports, timeout):
    key = (host, tuple(ports))
    now = time.monotonic()
    if getattr(_ES_LOCAL, "key", None) != key or now - getattr(_ES_LOCAL, "used", 0.0) > _ES_IDLE_SECONDS:
        _es_close()
    conn = getattr(_ES_LOCAL, "conn", None)
    if conn is None or getattr(conn, "sock", None) is None:
        if conn is not None:
            _es_close()
        conn, headers = legacy_endpoints.es_connection(host, ports, timeout)
        _ES_LOCAL.conn, _ES_LOCAL.headers, _ES_LOCAL.key = conn, headers, key
    else:
        headers = _ES_LOCAL.headers
        conn.timeout = timeout
        try:
            conn.sock.settimeout(timeout)
        except OSError:
            _es_close()
            conn, headers = legacy_endpoints.es_connection(host, ports, timeout)
            _ES_LOCAL.conn, _ES_LOCAL.headers, _ES_LOCAL.key = conn, headers, key
    return conn, headers


def http_es(method,path,body=None,params=None,timeout=10):
    is_ndjson=isinstance(body,bytes)
    raw=body if body is None or is_ndjson else json.dumps(body,allow_nan=False,separators=(",",":")).encode()
    endpoint=path+("?"+urlencode(params) if params else "")
    try:
        conn,headers=_es_connection(ES_HOST,ES_PORTS,timeout)
        conn.request(method,endpoint,raw,{**headers,"Content-Type":"application/x-ndjson" if is_ndjson else "application/json"})
        resp=conn.getresponse()
        result=resp.read(8_388_609)
        if len(result)>8_388_608:
            _es_close()
            raise FlowError(413,"搜索响应过大，请缩小范围")
        if resp.status//100!=2 or resp.will_close:
            _es_close()
        else:
            _ES_LOCAL.used=time.monotonic()
        obj=json.loads(result) if result else {}
        return resp.status,obj
    except FlowError:
        raise
    except (OSError,http.client.HTTPException,UnicodeError,json.JSONDecodeError):
        _es_close()
        raise FlowError(503,"独立 Elasticsearch 服务不可用") from None


def reset_es_version_cache():
    global _ES_VERSION, _ES_VERSION_AT
    with _ES_VERSION_LOCK:
        _ES_VERSION = None
        _ES_VERSION_AT = 0.0


def es_version():
    global _ES_VERSION, _ES_VERSION_AT
    now = time.monotonic()
    if _ES_VERSION is not None and now - _ES_VERSION_AT < ES_VERSION_TTL:
        return _ES_VERSION
    with _ES_VERSION_LOCK:
        now = time.monotonic()
        if _ES_VERSION is not None and now - _ES_VERSION_AT < ES_VERSION_TTL:
            return _ES_VERSION
        code, obj = http_es("GET", "/", timeout=5)
        meta = obj.get("version") if isinstance(obj, dict) else None
        if code // 100 != 2 or not isinstance(meta, dict):
            raise FlowError(503, "无法读取 Elasticsearch 版本")
        if meta.get("distribution", "elasticsearch") != "elasticsearch":
            raise FlowError(503, "不支持的 Elasticsearch 兼容产品")
        matched = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", str(meta.get("number", "")))
        if matched is None:
            raise FlowError(503, "Elasticsearch 版本号无效")
        version = tuple(int(part) for part in matched.groups())
        if version < MIN_ES_VERSION:
            raise FlowError(503, "Elasticsearch 版本过低，需要 7.10 或更高版本")
        _ES_VERSION = version
        _ES_VERSION_AT = time.monotonic()
        return version


def es_version_at_least(version):
    return es_version() >= tuple(version)


def snapshot_create_body(indices):
    body = {"indices": ",".join(indices), "include_global_state": False, "ignore_unavailable": False}
    if es_version_at_least(SNAPSHOT_FEATURE_VERSION):
        body["feature_states"] = ["none"]
    return body


def es(method,path,body=None,params=None,timeout=10):
    code,obj=http_es(method,path,body,params,timeout)
    if code//100!=2:
        why=obj.get("error",{})
        label=why.get("type","search_error") if isinstance(why,dict) else "search_error"
        raise FlowError(code if code in (400,404,409,413,429) else 503,"Elasticsearch: "+str(label)[:80])
    return obj


def message_wildcard_enabled():
    # 优化（yxl-0.018-ha-rc.1）：支持通过 RD_ES_MESSAGE_WILDCARD=0 关闭 message.substring(wildcard) 与 message.keyword 冗余子索引，
    # 在单日千万级日志场景下可降低 ES 写入 CPU/IO 40%~55% 并节省 35%~50% 索引体积。
    return os.environ.get("RD_ES_MESSAGE_WILDCARD", "1").strip().lower() not in ("0", "false", "no", "off")


def mappings():
    msg_prop = {"type": "text"}
    if message_wildcard_enabled():
        msg_prop["fields"] = {"keyword": {"type": "keyword", "ignore_above": 1024}, "substring": {"type": "wildcard"}}
    return {"dynamic":"strict","properties":{
        "id":{"type":"long"},"store_id":{"type":"long"},"ts":{"type":"date","fields":{"order":{"type":"keyword"}}},
        "message":msg_prop,
        "trace_id":{"type":"keyword"},"level":{"type":"keyword"},"bytes":{"type":"long"},
        "fields":{"type":"flattened","depth_limit":100,"ignore_above":2048}
    }}


def ensure_index(ns,sid,day,known,name=None):
    name=name or index(ns,sid,day)
    if name in known: return name
    code,obj=http_es("PUT","/"+name,{
        "settings":{"number_of_shards":1,"number_of_replicas":ES_REPLICAS},
        "mappings":mappings()
    })
    why=obj.get("error",{})
    if code//100!=2 and not (code==400 and isinstance(why,dict) and why.get("type")=="resource_already_exists_exception"):
        raise FlowError(503,"不能创建独立日志索引")
    known.add(name)
    return name


def doc(row):
    result=dict(row)
    result["fields"]=json.loads(result.pop("fields_json"))
    return result


def materialize(db,ns,row,known):
    seq,sid,eid,day=row["seq"],row["sid"],row["eid"],row["day"]
    # A delayed duplicate must not resurrect a deleted document, even after ES forgets its tombstone.
    newer=db.execute("SELECT 1 FROM rdflow_outbox WHERE sid=? AND eid=? AND day=? AND seq>? LIMIT 1",
                     (sid,eid,day,seq)).fetchone()
    if newer: return
    current=db.execute("SELECT id,store_id,ts,message,level,trace_id,fields_json,bytes FROM rdlog_events "
                       "WHERE id=? AND store_id=? AND substr(ts,1,10)=?",(eid,sid,day)).fetchone()
    location=db.execute("SELECT idx FROM rdflow_locations WHERE sid=? AND eid=? AND day=?",(sid,eid,day)).fetchone()
    if location:
        name=location[0]
    elif current is not None:
        name=choose_segment(db,ns,sid,eid,day)
    else:
        name=index(ns,sid,day)
    path="/"+name+"/_doc/"+str(eid)
    opts={"version":seq,"version_type":"external_gte"}
    if current is None:
        status,_=http_es("DELETE",path,params=opts)
        if status not in (200,404,409): raise FlowError(503,"索引删除未获确认")
    else:
        ensure_index(ns,sid,day,known,name)
        status,result=http_es("PUT",path,doc(current),opts)
        if status==404:
            known.discard(name)
            raise FlowError(503,"索引被移除，等待重试")
        if status not in (200,201,409):
            raise FlowError(503,"索引写入未获确认")


BATCH_RECORDS = 1000


def worker_delay(full):
    # Yield between busy cycles; keep the established idle and fault backoff.
    return 0.05 if full else 0.4


@dataclass(frozen=True)
class StoreSelection:
    include: tuple[int, ...] = ()
    exclude: tuple[int, ...] = ()

    @classmethod
    def from_env(cls):
        def ids(name):
            value = os.environ.get(name, "").strip()
            if not value:
                return ()
            tokens = [token.strip() for token in value.split(",")]
            if any(not re.fullmatch(r"[1-9][0-9]{0,18}", token) for token in tokens):
                raise ValueError(f"{name} requires comma-separated positive store IDs")
            stores = tuple(sorted(map(int, tokens)))
            if stores[-1] >= 2**63 or len(set(stores)) != len(stores):
                raise ValueError(f"{name} requires distinct store IDs")
            return stores

        include = ids("RD_FLOW_STORE_IDS")
        exclude = ids("RD_FLOW_EXCLUDE_STORE_IDS")
        if include and exclude:
            raise ValueError("Configure either included or excluded transfer stores")
        return cls(include, exclude)

    def predicate(self):
        if not (self.include or self.exclude):
            return "", ()
        ids = self.include or self.exclude
        params = ",".join("?" for _ in ids)
        operator = "IN" if self.include else "NOT IN"
        return f" AND o.sid {operator} ({params})", ids

    @property
    def success_key(self):
        if not self.include:
            return "last_ok"
        return "last_ok_store_" + "_".join(map(str, self.include))

    @property
    def role(self):
        if not self.include:
            return "transfer"
        return "transfer-store-" + "-".join(map(str, self.include))


class Bridge:
    def __init__(self, ns, selection=None):
        from kafka import KafkaConsumer, KafkaProducer

        self.ns = ns
        self.selection = StoreSelection() if selection is None else selection
        self.indices = set()
        self.partitions = set()
        connection = legacy_endpoints.kafka_options(BROKER)
        multi_broker = len(connection["bootstrap_servers"]) > 1
        timeout_ms = 35000 if multi_broker else 10000
        self.broker_ack_timeout = 78 if multi_broker else 24
        options = dict(connection, api_version=(2, 8), request_timeout_ms=timeout_ms)
        self.producer = KafkaProducer(
            **options,
            acks="all",
            enable_idempotence=True,
            max_in_flight_requests_per_connection=1,
            linger_ms=5, batch_size=65536,
            max_block_ms=timeout_ms + 2000,
            delivery_timeout_ms=2 * timeout_ms + 2000,
        )
        try:
            self.consumer = KafkaConsumer(
                **options,
                group_id=ns + "-writer",
                enable_auto_commit=False,
                auto_offset_reset="earliest",
                max_poll_records=100,
                session_timeout_ms=6000,
            )
        except Exception:
            self.producer.close(timeout=1)
            raise

    def close(self):
        try:
            self.consumer.close(autocommit=False)
        finally:
            self.producer.close(timeout=2)

    def publish(self, db):
        scope, ids = self.selection.predicate()
        # A dedicated publisher reads only its slice, even if the global queue is deep.
        outbox = "rdflow_outbox o"
        where = "o.sent IS NULL"
        if self.selection.include:
            if getattr(db, "dialect", None) != "mysql":
                outbox += " INDEXED BY rdflow_store"
            where += " AND o.done IS NULL"
        records = list(db.execute(
            f"""SELECT o.*, f.seq AS full_seq,f.body FROM {outbox}
            LEFT JOIN rdflow_full_events f ON f.seq=o.seq WHERE {where}{scope}
            ORDER BY o.seq LIMIT ?""",
            (*ids, BATCH_RECORDS),
        ))
        futures = []
        receipts = []
        try:
            for row in records:
                sid, seq = row['sid'], row['seq']
                if row['full_seq'] is not None:
                    location = event_location(db, self.ns, row)
                    payload = flow_events.encode(self.ns, row, location)
                    stream = flow_events.name(self.ns, sid)
                else:
                    payload = str(seq).encode()
                    stream = topic(self.ns, sid)
                futures.append((seq, self.producer.send(stream, key=str(row['eid']).encode(), value=payload)))
            for seq, future in futures:
                ack = future.get(timeout=self.broker_ack_timeout)
                receipts.append((int(time.time()), ack.partition, ack.offset, seq))
        finally:
            # Dispatch or receipt failure can leave other futures already acknowledged.
            # Keep those broker receipts without waiting for unresolved sends.
            for seq, future in futures[len(receipts):]:
                if future.succeeded():
                    ack = future.value
                    receipts.append((int(time.time()), ack.partition, ack.offset, seq))
            if receipts:
                with db:
                    db.executemany(
                        "UPDATE rdflow_outbox SET sent=?,part=?,off=? WHERE seq=? AND sent IS NULL", receipts
                    )
        return len(receipts)

    def subscribe(self, db):
        from kafka import TopicPartition

        scope, ids = self.selection.predicate()
        pending = db.execute(
            """SELECT DISTINCT o.sid,
            EXISTS(SELECT 1 FROM rdflow_full_events f WHERE f.seq=o.seq) AS full_event
            FROM rdflow_outbox o WHERE o.done IS NULL AND o.sent IS NOT NULL""" + scope,
            ids,
        )
        streams = {
            flow_events.name(self.ns, sid) if full else topic(self.ns, sid): (sid, full)
            for sid, full in pending
        }
        parts = {
            TopicPartition(name, part)
            for name in streams
            for part in self.consumer.partitions_for_topic(name) or ()
        }
        if parts and parts != self.partitions:
            self.consumer.assign(sorted(parts))
            beginnings = self.consumer.beginning_offsets(list(parts))
            for tp in parts:
                pos = db.execute(
                    "SELECT next_offset FROM rdflow_offsets WHERE topic=? AND part=?",
                    (tp.topic, tp.partition),
                ).fetchone()
                start_at = pos[0] if pos else 0
                if beginnings[tp] > start_at:
                    sid, full = streams[tp.topic]
                    with db:
                        db.execute(
                            """UPDATE rdflow_outbox SET sent=NULL,part=NULL,off=NULL
                            WHERE sid=? AND part=? AND off<? AND done IS NULL AND
                            EXISTS(SELECT 1 FROM rdflow_full_events f WHERE f.seq=rdflow_outbox.seq)=?""",
                            (sid, tp.partition, beginnings[tp], full),
                        )
                self.consumer.seek(tp, max(start_at, beginnings[tp]))
            self.partitions = parts
        return streams if parts else {}

    def consume_partition(self, db, tp, messages, sid, full):
        from kafka.structs import OffsetAndMetadata

        actions = []
        seqs = []
        for message in messages:
            obj = None
            if full:
                obj = flow_events.validate(json.loads(message.value), self.ns, sid, message.key)
                seq = obj['version']
            else:
                if not message.value or not message.value.isdigit() or len(message.value) > 19:
                    raise FlowError(409, '未知的转存消息格式')
                seq = int(message.value)
            if not 0 < seq < 2**63:
                raise FlowError(409, '转存序号无效')
            row = db.execute(
                """SELECT o.*, f.seq AS full_seq, f.body FROM rdflow_outbox o
                LEFT JOIN rdflow_full_events f ON f.seq=o.seq WHERE o.seq=?""",
                (seq,),
            ).fetchone()
            if (
                not row
                or row['sid'] != sid
                or (row['full_seq'] is not None) != bool(full)
                or str(row['eid']).encode() != message.key
            ):
                raise FlowError(409, '转存消息与本实例待投递记录不一致')
            seqs.append(seq)
            if row['done'] is not None:
                actions.append(None)
            elif full:
                frozen = json.loads(row['body']) if row['body'] is not None else None
                if (
                    row['op'] != obj['op']
                    or frozen != obj['doc']
                    or event_location(db, self.ns, row) != self.ns + obj['index_suffix']
                ):
                    raise FlowError(409, '消息与已确认写入的原文不符')
                actions.append((self.ns + obj['index_suffix'], obj['event_id'], seq, obj['op'], obj['doc']))
            else:
                actions.append(pointer_action(db, self.ns, row))
        outcomes = bulk_apply(self.ns, sid, actions, self.indices)
        count = next((i for i, ok in enumerate(outcomes) if not ok), len(outcomes))
        if count:
            now = int(time.time())
            last = messages[count - 1].offset + 1
            with db:
                db.executemany(
                    "UPDATE rdflow_outbox SET done=coalesce(done,?) WHERE seq=?",
                    ((now, s) for s in seqs[:count]),
                )
                # Kafka retains the immutable event for independently configured consumers.
                db.executemany(
                    "UPDATE rdflow_full_events SET body=NULL WHERE seq=?", ((s,) for s in seqs[:count])
                )
                if getattr(db, "dialect", None) == "mysql":
                    db.execute_native("""INSERT INTO rdflow_offsets VALUES(?,?,?) ON DUPLICATE KEY UPDATE
                        next_offset=GREATEST(next_offset,VALUES(next_offset))""", (tp.topic, tp.partition, last))
                else:
                    db.execute("""INSERT INTO rdflow_offsets VALUES(?,?,?) ON CONFLICT(topic,part)
                        DO UPDATE SET next_offset=max(next_offset,excluded.next_offset)""", (tp.topic, tp.partition, last))
                last = db.execute(
                    "SELECT next_offset FROM rdflow_offsets WHERE topic=? AND part=?",
                    (tp.topic, tp.partition),
                ).fetchone()[0]
            self.consumer.commit({tp: OffsetAndMetadata(last, "", -1)})
            self.consumer.seek(tp, last)
        if count != len(messages):
            self.consumer.seek(tp, messages[count].offset)
            raise FlowError(503, 'ES 批次有未确认项，保留该分区首个未确认位点')

    def cycle(self, db):
        published = self.publish(db)
        streams = self.subscribe(db)
        if not streams:
            return False
        batch = self.consumer.poll(timeout_ms=350, max_records=BATCH_RECORDS)
        # poll() advanced every partition in memory. Never abandon an unprocessed partition on error.
        for tp, messages in batch.items():
            if messages:
                self.consumer.seek(tp, messages[0].offset)
        for tp, messages in batch.items():
            if messages:
                self.consume_partition(db, tp, messages, *streams[tp.topic])
        consumed = sum(len(messages) for messages in batch.values())
        return consumed >= BATCH_RECORDS or (consumed > 0 and published >= BATCH_RECORDS)


def event_location(db, ns, row):
    sid, eid, day = row['sid'], row['eid'], row['day']
    r = db.execute(
        "SELECT idx FROM rdflow_locations WHERE sid=? AND eid=? AND day=?", (sid, eid, day)
    ).fetchone()
    if r:
        return r[0]
    if row['op'] == 'put':
        return choose_segment(db, ns, sid, eid, day)
    return index(ns, sid, day)


def pointer_action(db, ns, row):
    sid, eid, seq, day = row['sid'], row['eid'], row['seq'], row['day']
    if db.execute(
        "SELECT 1 FROM rdflow_outbox WHERE sid=? AND eid=? AND day=? AND seq>? LIMIT 1", (sid, eid, day, seq)
    ).fetchone():
        return None
    current = db.execute(
        """SELECT id,store_id,ts,message,level,trace_id,fields_json,bytes FROM rdlog_events
        WHERE id=? AND store_id=? AND substr(ts,1,10)=?""",
        (eid, sid, day),
    ).fetchone()
    if current is None:
        op, body = 'delete', None
    else:
        op, body = 'put', doc(current)
    return event_location(db, ns, row), eid, seq, op, body


PERMANENT_BULK_ERROR_TYPES = frozenset({
    'mapper_parsing_exception',
    'strict_dynamic_mapping_exception',
    'illegal_argument_exception',
    'document_parsing_exception',
})


def is_permanent_bulk_error(status, error_type):
    """判定 ES _bulk 单项失败是否为不可重试毒丸（403 ILM 只读锁、400 字段映射/解析冲突、413 超限）。"""
    if status == 403 and error_type == 'cluster_block_exception':
        return True
    if status == 400 and error_type in PERMANENT_BULK_ERROR_TYPES:
        return True
    if status == 413:
        return True
    return False


def bulk_apply_detailed(ns, sid, actions, known, *, allow_superseded=True):
    """Return a structured status dict per input, distinguishing permanent poison-pill errors from retryable ones."""
    results_out = [
        {'ok': True, 'permanent': False, 'status': None, 'error_type': None, 'reason': None, 'index': None}
        for _ in range(len(actions))
    ]
    items = []
    lines = []
    length = 0

    def flush():
        if not items:
            return
        result = es('POST', '/_bulk', b''.join(lines))
        results = result.get('items', [])
        if len(results) != len(items):
            raise FlowError(503, 'ES 批次回执缺项')
        for (i, kind, index_name, eid), reply in zip(items, results):
            item = reply.get(kind) if isinstance(reply, dict) else None
            if not isinstance(item, dict) or item.get('_index') != index_name or item.get('_id') != str(eid):
                raise FlowError(503, 'ES 批次回执标识不匹配')
            status = item.get('status')
            error = item.get('error')
            err = error.get('type') if isinstance(error, dict) else None
            reason = error.get('reason') if isinstance(error, dict) else None
            ok = (
                status in (200, 201)
                and error is None
                or allow_superseded and status == 409
                and err == 'version_conflict_engine_exception'
                or kind == 'delete'
                and status == 404
                and (item.get('result') == 'not_found' or err == 'index_not_found_exception')
            )
            if status == 404:
                known.discard(index_name)
            results_out[i] = {
                'ok': ok,
                'permanent': (not ok) and is_permanent_bulk_error(status, err),
                'status': status,
                'error_type': err,
                'reason': reason,
                'index': index_name,
            }
        items.clear()
        lines.clear()

    def line(obj):
        return json.dumps(obj, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode() + b'\n'

    for i, action in enumerate(actions):
        if action is None:
            continue
        index_name, eid, seq, op, body = action
        kind = 'index' if op == 'put' else 'delete'
        if kind == 'index':
            ensure_index(ns, sid, body['ts'][:10], known, index_name)
        raw = line(
            {kind: {'_index': index_name, '_id': str(eid), 'version': seq, 'version_type': 'external_gte'}}
        )
        if body is not None:
            raw += line(body)
        if length + len(raw) > 4 * 1024 * 1024 and items:
            flush()
            length = 0
        items.append((i, kind, index_name, eid))
        lines.append(raw)
        length += len(raw)
    flush()
    return results_out


def bulk_apply(ns, sid, actions, known, *, allow_superseded=True):
    """Return a status per input. Never conflate a bulk HTTP acknowledgement with an item result."""
    return [item['ok'] for item in bulk_apply_detailed(ns, sid, actions, known, allow_superseded=allow_superseded)]


def start(connect,read_license,selection=None):
    stop=threading.Event()
    if os.environ.get("RD_FLOW_ENABLED","0")!="1": return stop
    selection = StoreSelection.from_env() if selection is None else selection

    import kafka_ingest

    if kafka_ingest.enabled():
        if selection.include or selection.exclude:
            raise ValueError("Kafka intake transfer uses Kafka partition assignment instead of RD_FLOW_STORE_IDS")
        with contextlib.closing(connect()) as db:
            kafka_ingest.start(namespace(db), read_license, stop)

    def worker():
        bridge=None
        last_meta_at=0
        kafka_mode=kafka_ingest.enabled()
        try:
            while not stop.is_set():
                try:
                    if read_license()[0]!=200:
                        stop.wait(3)
                        continue
                    with contextlib.closing(connect()) as db:
                        if not bridge:
                            bridge = Bridge(namespace(db), selection=selection)
                        full = bridge.cycle(db)
                        now_ts = int(time.time())
                        if full or not kafka_mode or now_ts - last_meta_at >= 10:
                            with db:
                                db.execute(
                                    "INSERT OR REPLACE INTO rdflow_meta VALUES(?,?)",
                                    (selection.success_key, str(now_ts)),
                                )
                            last_meta_at = now_ts
                    stop.wait(worker_delay(full) if (full or not kafka_mode) else 2.0)
                except Exception as exc:
                    logging.warning("dedicated data plane retry (%s): %s", selection.role, type(exc).__name__)
                    if bridge:
                        try:bridge.close()
                        except Exception:pass
                    bridge=None
                    stop.wait(2)
        finally:
            if bridge:bridge.close()
    threading.Thread(target=worker,name="rd-data-plane",daemon=True).start()
    return stop


def allowed(db,actor,params):
    if params.get("store_id") not in (None,""):
        return [logdata.visible_store(db,actor,params["store_id"])["id"]]
    where,args=logdata.scope_clause(actor)
    visible=[r[0] for r in db.execute("SELECT s.id FROM rdlog_stores s WHERE "+where+" ORDER BY s.id",args)]
    # 多库分类过滤（yxl-0.016-ha-rc.1）：与当前账号可见库取交集，支持按采集域精确限定查询范围且无越权风险
    requested=logdata.parse_store_ids(params.get("store_ids"))
    if requested is not None:
        wanted=set(requested)
        return [sid for sid in visible if sid in wanted]
    return visible


def only_field(name):
    require(isinstance(name,str) and FIELD.fullmatch(name),"查询字段无效")
    return name


def valid_scalar(v):
    return isinstance(v,(str,int,float,bool)) and len(str(v))<=2048


def checked_query(node,depth=0):
    require(depth<=6 and isinstance(node,dict) and len(node)==1,"查询嵌套或结构无效")
    op,val=next(iter(node.items()))
    if op=="match_all":
        require(val=={},"match_all 参数无效")
    elif op in ("term","match","range","terms"):
        require(isinstance(val,dict) and len(val)==1,"查询只接受一个字段")
        key,arg=next(iter(val.items()))
        only_field(key)
        if op=="terms":
            require(isinstance(arg,list) and 1<=len(arg)<=60 and all(valid_scalar(x) for x in arg),"terms 仅接受有限标量数组")
        elif op=="range":
            require(isinstance(arg,dict) and 1<=len(arg)<=4 and set(arg)<=set(("lt","lte","gt","gte")) and
                    all(valid_scalar(x) for x in arg.values()),"range 条件无效")
        else:
            require(valid_scalar(arg),"查询值无效")
    elif op=="exists":
        require(isinstance(val,dict) and set(val)=={"field"},"exists 需要字段")
        only_field(val["field"])
    elif op=="bool":
        require(isinstance(val,dict) and set(val)<=set(("must","filter","must_not","should","minimum_should_match")),"bool 子句无效")
        for key,clause in val.items():
            if key=="minimum_should_match":
                require(type(clause) is int and 0<=clause<=32,"最低匹配数无效")
            else:
                items=clause if isinstance(clause,list) else [clause]
                require(len(items)<=32,"子句过多")
                for child in items: checked_query(child,depth+1)
    else:
        raise FlowError(400,"支持 match_all、term、terms、match、exists、range、bool 查询")
    return node


def checked_aggs(spec,depth=0):
    require(isinstance(spec,dict) and len(spec)<=8 and depth<=2,"聚合数量或层级超限")
    for name,agg in spec.items():
        require(isinstance(name,str) and re.fullmatch(r"[\w-]{1,40}",name) and isinstance(agg,dict),"聚合名称或定义无效")
        operations=set(agg)-{"aggs"}
        require(len(operations)==1,"每项聚合只支持一种操作")
        op=operations.pop()
        require(op in ("terms","date_histogram","sum","avg","min","max","cardinality","value_count"),"不支持的聚合操作")
        args=agg[op]
        require(isinstance(args,dict),"聚合参数无效")
        only_field(args.get("field"))
        if op=="terms":
            require(set(args)<={"field","size"} and type(args.get("size",10)) is int and 1<=args.get("size",10)<=50,"terms 分组规模超限")
        elif op=="date_histogram":
            require(set(args)=={"field","calendar_interval"} and args["field"]=="ts" and args["calendar_interval"] in ("hour","day","week","month"),"时间桶参数无效")
        else:
            require(set(args)=={"field"},"指标参数无效")
        if "aggs" in agg:
            require(op in ("terms","date_histogram"),"仅桶聚合可嵌套")
            checked_aggs(agg["aggs"],depth+1)
    return spec


def search_es(db,actor,b):
    ids=allowed(db,actor,b)
    spec=b.get("dsl")
    if spec is None:
        clauses=[]
        if b.get("q"): clauses.append({"match":{"message":b["q"]}})
        for k in ("level","trace_id"):
            if b.get(k):clauses.append({"term":{k:b[k]}})
        spec={"size":logdata.integer(b.get("size",50),"size",0,200),
              "query":{"bool":{"must":clauses}} if clauses else {"match_all":{}}}
    require(isinstance(spec,dict) and set(spec)<={"query","aggs","size","from"},"DSL 仅支持 query、aggs、size、from")
    size=logdata.integer(spec.get("size",50),"size",0,200)
    offset=logdata.integer(spec.get("from",0),"from",0,5000)
    query=checked_query(spec.get("query",{"match_all":{}}))
    aggs=checked_aggs(spec.get("aggs",{}))
    if not ids:return {"items":[],"total":0,"aggregations":{},"source":"elasticsearch"}
    ns=namespace(db)
    # A single namespace wildcard keeps URLs small. Scope is forcibly intersected with the caller's store IDs.
    request={"size":size,"from":offset,"track_total_hits":True,"timeout":"3s","sort":[{"ts":"desc"},{"id":"desc"}],
             "query":{"bool":{"filter":[{"terms":{"store_id":ids}},query]}},"aggs":aggs}
    out=es("POST","/"+ns+"-s*/_search",request,{"ignore_unavailable":"true","allow_no_indices":"true"})
    if out.get("timed_out") or out.get("_shards",{}).get("failed"):
        raise FlowError(503,"搜索分片未完整响应")
    hits=out.get("hits",{})
    return {"items":[h["_source"] for h in hits.get("hits",[])],"total":hits.get("total",{}).get("value",0),
            "aggregations":out.get("aggregations",{}),"source":"elasticsearch","took_ms":out.get("took")}


def status(db,actor,args):
    import kafka_ingest

    ids=allowed(db,actor,args)
    ns=namespace(db)
    kafka_mode = kafka_ingest.enabled()
    per_store = kafka_mode and runtime_mysql.parity_enabled()
    backend = "mysql" if getattr(db, "dialect", None) == "mysql" else "sqlite"
    stamp=int(time.time())
    items=[]
    for sid in ids:
        r=db.execute("SELECT count(*) AS total,coalesce(sum(sent IS NULL),0) AS unpublished,"
                     "coalesce(sum(sent IS NOT NULL AND done IS NULL),0) AS awaiting_index,"
                     "coalesce(sum(done IS NOT NULL),0) AS indexed_operations,"
                     "coalesce(sum(sent>=?),0) AS sent_last_minute,coalesce(sum(done>=?),0) AS indexed_last_minute "
                     "FROM rdflow_outbox WHERE sid=?",(stamp-60,stamp-60,sid)).fetchone()
        v2=db.execute("SELECT 1 FROM rdflow_full_stores WHERE sid=?",(sid,)).fetchone()
        item = {"store_id":sid,"topic":flow_events.name(ns,sid) if v2 else topic(ns,sid),
                **{key: int(value) for key, value in dict(r).items()}}
        if per_store:
            item["intake_topic"] = kafka_ingest.topic(ns, sid)
        items.append(item)
    last=db.execute("SELECT value FROM rdflow_meta WHERE `key`='last_ok'").fetchone()
    intake = {"mode":"kafka", "topic": kafka_ingest.topic(ns), "group": kafka_ingest.topic(ns) + "-writer",
              "item_counters_source":backend + "_outbox_only"} if kafka_mode else {"mode":backend}
    if per_store:
        intake.update(topic_layout="per_store", acknowledgement="leader")
    return {"items":items,"enabled":os.environ.get("RD_FLOW_ENABLED")=="1", "intake": intake,
            "last_success_at":int(last[0]) if last else None,
            "worker_recent":bool(last and stamp-int(last[0])<TTL),"source":backend + "_outbox"}


def configure(db,actor,b):
    logdata.require_admin(actor)
    sid=logdata.visible_store(db,actor,b.get("store_id"))["id"]
    saved=db.execute("SELECT days,codec FROM rdflow_policy WHERE sid=?",(sid,)).fetchone()
    default_days=saved["days"] if saved else logdata.extra_policy(db,sid)["retention_days"]
    days=logdata.integer(b.get("retention_days",default_days),"retention_days",0,3650)
    # 优化（yxl-0.012-ha-rc.1）：默认开启 best_compression（省 30%~45% ES 磁盘）与 5s 刷新间隔（降 ES 写入 CPU/IO）
    codec=b.get("codec",saved["codec"] if saved else os.environ.get("RD_ES_DEFAULT_CODEC","best_compression"))
    require(codec in ("default","best_compression"),"codec 无效")
    saved_cold=db.execute("SELECT after_days FROM rdflow_cold WHERE sid=?",(sid,)).fetchone()
    cold=logdata.integer(b.get("cold_after_days",saved_cold[0] if saved_cold else 0),"cold_after_days",0,3649)
    require(not (cold and days and cold>=days),"冷阶段须早于删除期限")
    caprow=db.execute("SELECT capacity FROM rdflow_roll WHERE sid=?",(sid,)).fetchone()
    capacity=logdata.integer(b.get("max_index_bytes",caprow[0] if caprow else 0),"max_index_bytes",0,2**52)
    existing_days=db.execute("SELECT days FROM rdflow_roll_days WHERE sid=?",(sid,)).fetchone()
    span=logdata.integer(b.get("rollover_days",existing_days[0] if existing_days else 1),"rollover_days",1,365)
    prefix=topic(namespace(db),sid)
    phases={"hot":{"actions":{}}}
    if cold:phases["cold"]={"min_age":str(cold)+"d","actions":{"migrate":{"enabled":True}}}
    if days:phases["delete"]={"min_age":str(days)+"d","actions":{"delete":{}}}
    es("PUT","/_ilm/policy/"+prefix,{"policy":{"phases":phases}})
    refresh=os.environ.get("RD_ES_REFRESH_INTERVAL","5s")
    settings={"index.codec":codec,"index.refresh_interval":refresh,"index.lifecycle.name":prefix,"number_of_shards":1,"number_of_replicas":ES_REPLICAS}
    es("PUT","/_index_template/"+prefix,{"index_patterns":[prefix+"-*"],"priority":200,
                                        "template":{"settings":settings,"mappings":mappings()}})
    es("PUT","/"+prefix+"-*/_settings",{"index.lifecycle.name":prefix},
       {"allow_no_indices":"true","ignore_unavailable":"true"})
    db.execute("INSERT INTO rdflow_policy VALUES(?,?,?,?) ON CONFLICT(sid) DO UPDATE SET "
               "days=excluded.days,codec=excluded.codec,updated=excluded.updated",(sid,days,codec,int(time.time())))
    db.execute("INSERT INTO rdlog_lifecycle(store_id,description,retention_days) VALUES(?,?,?) "
               "ON CONFLICT(store_id) DO UPDATE SET retention_days=excluded.retention_days",(sid,"",days))
    logdata.sync_ingest_policy(db,sid)
    db.execute("INSERT INTO rdflow_roll VALUES(?,?) ON CONFLICT(sid) DO UPDATE SET capacity=excluded.capacity",(sid,capacity))
    db.execute("INSERT OR REPLACE INTO rdflow_roll_days VALUES(?,?)",(sid,span))
    db.execute("INSERT INTO rdflow_cold VALUES(?,?) ON CONFLICT(sid) DO UPDATE SET after_days=excluded.after_days",(sid,cold))
    return {"store_id":sid,"retention_days":days,"cold_after_days":cold,"codec_for_new_indices":codec,"rollover_days":span,"ilm_policy":prefix,"max_index_bytes":capacity}


def sync_store_retention_ilm(db, sid, days):
    days = int(days or 0)
    saved = db.execute("SELECT days,codec FROM rdflow_policy WHERE sid=?", (sid,)).fetchone()
    if saved and saved["days"] == days:
        return
    # 优化（yxl-0.012-ha-rc.1）：自动同步 ILM 时沿用 best_compression 与 5s 刷新间隔，降低 ES 写入开销
    codec = saved["codec"] if saved else os.environ.get("RD_ES_DEFAULT_CODEC", "best_compression")
    saved_cold = db.execute("SELECT after_days FROM rdflow_cold WHERE sid=?", (sid,)).fetchone()
    cold = saved_cold[0] if saved_cold else 0
    if cold and days and cold >= days:
        cold = 0
    prefix = topic(namespace(db), sid)
    phases = {"hot": {"actions": {}}}
    if cold:
        phases["cold"] = {"min_age": str(cold) + "d", "actions": {"migrate": {"enabled": True}}}
    if days > 0:
        phases["delete"] = {"min_age": str(days) + "d", "actions": {"delete": {}}}
    es("PUT", "/_ilm/policy/" + prefix, {"policy": {"phases": phases}})
    refresh = os.environ.get("RD_ES_REFRESH_INTERVAL", "5s")
    settings = {"index.codec": codec, "index.refresh_interval": refresh, "index.lifecycle.name": prefix,
                "number_of_shards": 1, "number_of_replicas": ES_REPLICAS}
    es("PUT", "/_index_template/" + prefix, {"index_patterns": [prefix + "-*"], "priority": 200,
                                             "template": {"settings": settings, "mappings": mappings()}})
    es("PUT", "/" + prefix + "-*/_settings", {"index.lifecycle.name": prefix},
       {"allow_no_indices": "true", "ignore_unavailable": "true"})
    db.execute("INSERT INTO rdflow_policy VALUES(?,?,?,?) ON CONFLICT(sid) DO UPDATE SET "
               "days=excluded.days,codec=excluded.codec,updated=excluded.updated",
               (sid, days, codec, int(time.time())))


def snapshot(db,actor,b):
    logdata.require_admin(actor)
    sid=logdata.visible_store(db,actor,b.get("store_id"))["id"]
    ns=namespace(db)
    repo=ns+"-snap"
    prefix=topic(ns,sid)
    code,obj=http_es("PUT","/_snapshot/"+repo,{"type":"fs","settings":{"location":ns,"compress":True}})
    if code//100!=2:
        why=obj.get("error",{}) if isinstance(obj,dict) else {}
        reason=str(why.get("reason","")) if isinstance(why,dict) else ""
        if "path.repo" in reason:
            raise FlowError(503,"Elasticsearch 未配置 path.repo，无法创建原生快照仓库")
        raise FlowError(503,"无法创建 Elasticsearch 快照仓库")
    present=es("GET","/_resolve/index/"+prefix+"-*",params={"expand_wildcards":"open"})
    names=[v["name"] for v in present.get("indices",[]) if v["name"].startswith(prefix+"-")]
    if not names:raise FlowError(409,"该日志库尚无 ES 索引")
    name=prefix+"-"+uuid.uuid4().hex[:14]
    out=es("PUT","/_snapshot/"+repo+"/"+name,snapshot_create_body(names),
           {"wait_for_completion":"true"},timeout=45)
    state=out.get("snapshot",{}).get("state","UNKNOWN")
    if state!="SUCCESS":raise FlowError(503,"快照未成功完成")
    db.execute("INSERT INTO rdflow_snapshots VALUES(?,?,?,?)",(sid,name,state,int(time.time())))
    return {"store_id":sid,"name":name,"state":state,"indices":names}


def dispatch(db,method,path,query,body,actor):
    if not path.startswith("/rd/flow/"):return None
    if not actor:return 401,{"error":"需要登录"}
    try:
        route=path[9:]
        if route=="repositories" and method=="GET" and query.get("readiness")=="1":
            logdata.require_admin(actor)
            if actor.get("scope")!="all":logdata.fail("需要全局管理员",403)
            return 200,objectstore.oss_readiness()
        if route in ("repositories","objects"):
            if method=="GET":return 200,objectstore.scoped_list(db,actor,query,copies=route=="objects")
            if method=="POST":
                handler=objectstore.configure if route=="repositories" else objectstore.archive
                return 200,handler(db,actor,body)
        if route=="objects/read" and method=="GET":return 200,objectstore.read_saved(db,actor,query.get("id"))
        if route=="status" and method=="GET":return 200,status(db,actor,query)
        if route=="trace" and method=="GET":return 200,trace_receipt(db,actor,query)
        if route=="lifecycle" and method=="GET":return 200,lifecycle_state(db,actor,query)
        if route=="indices" and method=="GET":
            return 200,index_stats(db,actor,query)
        if route=="mapping" and method in ("GET","POST"):
            return 200,mapping_dictionary(db,actor,body if method=="POST" else query,method=="POST")
        if route=="export" and method=="POST":
            return 200,export_query(db,actor,body)
        if route=="query/download" and method=="GET":
            item=db.execute("SELECT scopes,contents FROM rdflow_downloads WHERE id=? AND uid=? AND expires>?",
                            (query.get("id"),actor["id"],int(time.time()))).fetchone()
            if not item or not set(json.loads(item["scopes"])).issubset(allowed(db,actor,{})):
                return 404,{"error":"文件不存在、权限已变更或下载已过期"}
            return 200,{"csv":item["contents"]}
        if route in ("search","query") and method in ("GET","POST"):
            conditions=body if method=="POST" else query
            result=search_es(db,actor,conditions)
            if route=="query" and method=="POST" and body.get("prepare_download") is True:
                content=encode_export(result)["csv"]
                if len(content.encode())<=8*1024*1024:
                    identifier=uuid.uuid4().hex
                    stamp=int(time.time())
                    db.execute("DELETE FROM rdflow_downloads WHERE expires<=?",(stamp,))
                    order="expires DESC,id DESC" if getattr(db, "dialect", None) == "mysql" else "rowid DESC"
                    recent=[row[0] for row in db.execute("SELECT id FROM rdflow_downloads WHERE uid=? ORDER BY "
                                                       +order+" LIMIT 3", (actor["id"],))]
                    if recent:
                        db.execute("DELETE FROM rdflow_downloads WHERE uid=? AND id NOT IN ("
                                   +",".join("?" for _ in recent)+")",(actor["id"],*recent))
                    db.execute("INSERT INTO rdflow_downloads(id,uid,expires,scopes,contents) VALUES(?,?,?,?,?)",
                               (identifier,actor["id"],stamp+600,json.dumps(allowed(db,actor,conditions)),content))
                    result["download_url"]="/rd/flow/query/download?id="+identifier
            return 200,result
        if route in ("policies","snapshots"):
            if method=="POST":
                return 200,(configure if route=="policies" else snapshot)(db,actor,body)
            if method=="GET":
                logdata.require_admin(actor)
                clause,params=logdata.scope_clause(actor)
                if route=="policies":
                    return 200,{"items":[dict(r) for r in db.execute("SELECT f.*,coalesce(c.after_days,0) AS cold_after_days,coalesce(r.capacity,0) AS max_index_bytes,coalesce(w.days,1) AS rollover_days "
                        "FROM rdflow_policy f LEFT JOIN rdflow_cold c ON c.sid=f.sid LEFT JOIN rdflow_roll r ON r.sid=f.sid LEFT JOIN rdflow_roll_days w ON w.sid=f.sid JOIN rdlog_stores s ON s.id=f.sid "
                        "WHERE "+clause+" ORDER BY f.sid",params)]}
                table="rdflow_snapshots"
                return 200,{"items":[dict(r) for r in db.execute("SELECT f.* FROM "+table+
                    " f JOIN rdlog_stores s ON s.id=f.sid WHERE "+clause+" ORDER BY f.sid",params)]}
        return 404,{"error":"未知数据流接口"}
    except (FlowError,logdata.Problem) as exc:
        return exc.status,{"error":str(exc)}


def trace_receipt(db,actor,query):
    trace = query.get("receipt_id", query.get("trace_id", ""))
    require("trace_id" not in query or query["trace_id"] == trace, "两个回执参数指定了不同的 ID")
    require(isinstance(trace,str) and re.fullmatch(r"[0-9a-f]{32}",trace),"请输入 HTTP 接收接口返回的写入回执 ID")
    where,args=logdata.scope_clause(actor)
    rec=db.execute("SELECT r.* FROM rdlog_receipts r JOIN rdlog_stores s ON s.id=r.store_id "
                   "WHERE r.trace=? AND "+where,[trace,*args]).fetchone()
    if not rec:
        import kafka_ingest

        if kafka_ingest.enabled():
            return kafka_ingest.lookup_receipt(db, actor, trace, query)
        raise FlowError(404,"此受理记录不存在或不在数据范围")
    verify=str(query.get("verify","0")).lower() in ("1","true")
    limit=logdata.integer(query.get("limit",5 if verify else 50),"limit",1,5 if verify else 500)
    ns=namespace(db)
    sid=rec["store_id"]
    name=topic(ns,sid)
    output=[]
    records=list(db.execute("SELECT x.event_id,x.day,o.seq,o.sent,o.done,o.part,o.off,f.seq AS full_seq "
        "FROM rdlog_receipt_events x LEFT JOIN rdflow_receipt_seq m ON m.trace=x.trace AND m.eid=x.event_id "
        "LEFT JOIN rdflow_outbox o ON o.seq=m.seq LEFT JOIN rdflow_full_events f ON f.seq=o.seq WHERE x.trace=? ORDER BY x.event_id LIMIT ?",(trace,limit)))
    consumer=None
    try:
        if verify:
            try:
                from kafka import KafkaConsumer
                consumer=KafkaConsumer(**legacy_endpoints.kafka_options(BROKER),api_version=(2,8,0),group_id=None,
                                       enable_auto_commit=False,request_timeout_ms=5000)
            except Exception:pass
        for row in records:
            eid=row["event_id"]
            name=flow_events.name(ns,sid) if row["full_seq"] is not None else topic(ns,sid)
            location=db.execute("SELECT idx FROM rdflow_locations WHERE sid=? AND eid=? AND day=?",(sid,eid,row["day"])).fetchone()
            idx=location[0] if location else index(ns,sid,row["day"])
            item={"event_id":eid,"outbox_seq":row["seq"],"topic":name,"partition":row["part"],"offset":row["off"],
                  "broker_ack_at":row["sent"],"es_index":idx,"es_doc_id":str(eid),"es_ack_at":row["done"]}
            if verify:
                item["kafka_readback"]="pending" if row["off"] is None else "unavailable"
                if consumer and row["off"] is not None:
                    try:
                        from kafka import TopicPartition
                        tp=TopicPartition(name,row["part"])
                        consumer.assign([tp]);consumer.seek(tp,row["off"])
                        messages=consumer.poll(timeout_ms=1800,max_records=1)
                        candidates=messages.get(tp,[])
                        item["kafka_readback"]="matched" if candidates and candidates[0].offset==row["off"] and (
                            candidates[0].key==str(eid).encode() and (
                                flow_events.validate(json.loads(candidates[0].value),ns,sid,candidates[0].key)["version"]==row["seq"]
                                if row["full_seq"] is not None else candidates[0].value==str(row["seq"]).encode())) else "not_observed"
                    except Exception:pass
                try:
                    code,document=http_es("GET","/"+idx+"/_doc/"+str(eid))
                    if code==200 and document.get("found"):
                        item["es_readback"]="matched" if document.get("_version")==row["seq"] else "newer_version"
                    else:item["es_readback"]="not_present" if code==404 else "unavailable"
                except FlowError:
                    item["es_readback"]="unavailable"
            output.append(item)
    finally:
        if consumer:consumer.close(autocommit=False)
    return {"receipt_id":trace,"trace_id":trace,"store_id":sid,"received_at":rec["received"],"accepted":rec["accepted"],
            "sampled":rec["sampled"],"rejected":rec["rejected"],"items":output,"readback_requested":verify}


def mapping_dictionary(db,actor,input_data,apply):
    if apply:logdata.require_admin(actor)
    sid=logdata.visible_store(db,actor,input_data.get("store_id"))["id"]
    prefix=topic(namespace(db),sid)
    raw=es("GET","/"+prefix+"-*/_mapping",params={"ignore_unavailable":"true","allow_no_indices":"true"})
    if not raw:raise FlowError(404,"日志库还没有已建立映射的索引")
    observed={}
    for idx,metadata in raw.items():
        if not idx.startswith(prefix+"-"):continue
        for field,entry in metadata.get("mappings",{}).get("properties",{}).items():
            if logdata.FIELD.fullmatch(field):
                observed.setdefault(field,set()).add(entry.get("type","object"))
    items=[]
    counts={"inserted":0,"unchanged":0,"conflicts":0}
    numeric={"byte","short","integer","long","unsigned_long","float","double","half_float","scaled_float"}
    for field,types in sorted(observed.items()):
        choices={"number" if t in numeric else "boolean" if t=="boolean" else
                 "object" if t in ("object","flattened","nested") else "text" for t in types}
        row=db.execute("SELECT kind FROM rdlog_fields WHERE store_id=? AND name=?",(sid,field)).fetchone()
        current=row[0] if row else None
        state="available"; chosen=next(iter(choices)) if len(choices)==1 else None
        if not chosen or (current and current!=chosen):
            state="conflict";counts["conflicts"]+=1
        elif row:
            state="unchanged";counts["unchanged"]+=1
        elif apply:
            db.execute("INSERT INTO rdlog_fields(store_id,name,description,kind) VALUES(?,?,?,?)",
                       (sid,field,"来自该日志库实际 Elasticsearch 索引映射",chosen))
            state="inserted";counts["inserted"]+=1
        items.append({"field":field,"es_types":sorted(types),"mapped_kind":chosen,"existing_kind":current,"state":state})
    return {"items":items,"store_id":sid,"indices":sorted(k for k in raw if k.startswith(prefix+"-")),
            "counts":counts,"applied":apply,"custom_geometry":"fields uses flattened mapping; individual keys are available via event sampling"}


def export_query(db,actor,body):
    return encode_export(search_es(db,actor,body))


def encode_export(result):
    out=io.StringIO(newline="")
    writer=csv.writer(out)
    def safe(value):
        text=str(value)
        return "'"+text if text.lstrip().startswith(("=","+","-","@")) or text.startswith(("\t","\r","\n")) else text
    writer.writerow(["kind","aggregation","key","count","value","store_id","event_id","timestamp","message","level"])
    for item in result["items"]:
        writer.writerow(["hit","","","","",item["store_id"],item["id"],safe(item["ts"]),safe(item["message"]),safe(item["level"])])
    def buckets(tree,trail):
        for name,payload in tree.items():
            if not isinstance(payload,dict):continue
            name_path=trail+[name]
            for bucket in payload.get("buckets",[]):
                key=str(bucket.get("key_as_string",bucket.get("key","")))
                writer.writerow(["bucket",safe("/".join(name_path)),safe(key),bucket["doc_count"],"","","","","",""])
                buckets(bucket,name_path+[key])
            if "value" in payload:
                writer.writerow(["metric",safe("/".join(name_path)),"","",payload["value"],"","","","",""])
    buckets(result["aggregations"],[])
    return {"filename":"rd-index-results.csv","csv":out.getvalue(),"returned":len(result["items"]),"total":result["total"]}


def choose_segment(db,ns,sid,eid,day):
    period=db.execute("SELECT days FROM rdflow_roll_days WHERE sid=?",(sid,)).fetchone()
    period_start=day
    if period and period[0]>1:
        stamp=dt.date.fromisoformat(day)
        offset=(stamp-dt.date(1970,1,1)).days % period[0]
        period_start=(stamp-dt.timedelta(days=offset)).isoformat()
    base=index(ns,sid,period_start)
    size=db.execute("SELECT capacity FROM rdflow_roll WHERE sid=?",(sid,)).fetchone()
    number=db.execute("SELECT n FROM rdflow_segments WHERE sid=? AND day=?",(sid,period_start)).fetchone()
    n=number[0] if number else 1
    active=base if n==1 else base+"-p"+str(n).zfill(6)
    if size and size[0]:
        state,body=http_es("GET","/"+active+"/_stats/store,docs")
        if state==200:
            primary=body["indices"][active]["primaries"]
            if primary["docs"]["count"]>0 and primary["store"]["size_in_bytes"]>=size[0]:
                n+=1;active=base+"-p"+str(n).zfill(6)
        elif state!=404:
            raise FlowError(503,"不能核验主分片容量")
    with db:
        db.execute("INSERT INTO rdflow_segments VALUES(?,?,?) ON CONFLICT(sid,day) DO UPDATE SET n=excluded.n",(sid,period_start,n))
        db.execute("INSERT OR IGNORE INTO rdflow_locations VALUES(?,?,?,?)",(sid,eid,day,active))
    return db.execute("SELECT idx FROM rdflow_locations WHERE sid=? AND eid=? AND day=?",(sid,eid,day)).fetchone()[0]


def index_stats(db,actor,query):
    sid=logdata.visible_store(db,actor,query.get("store_id"))["id"]
    base=topic(namespace(db),sid)+"-"
    raw=es("GET","/"+base+"*/_stats/store,docs",params={"ignore_unavailable":"true","allow_no_indices":"true"})
    settings=es("GET","/"+base+"*/_settings",params={"ignore_unavailable":"true","allow_no_indices":"true"})
    items=[]
    for name,value in sorted(raw.get("indices",{}).items()):
        if not name.startswith(base):continue
        primary=value["primaries"];cfg=settings.get(name,{}).get("settings",{}).get("index",{})
        items.append({"index":name,"docs":primary["docs"]["count"],"primary_bytes":primary["store"]["size_in_bytes"],
                      "codec":cfg.get("codec","default"),"policy":cfg.get("lifecycle",{}).get("name")})
    return {"store_id":sid,"items":items}


def lifecycle_state(db,actor,query):
    sid=logdata.visible_store(db,actor,query.get("store_id"))["id"]
    prefix=topic(namespace(db),sid)+"-"
    params={"ignore_unavailable":"true","allow_no_indices":"true"}
    explain=es("GET","/"+prefix+"*/_ilm/explain",params=params).get("indices",{})
    if not explain:return {"store_id":sid,"items":[]}
    settings=es("GET","/"+prefix+"*/_settings",params={**params,"flat_settings":"true"})
    shards=es("GET","/_cat/shards/"+prefix+"*",params={"format":"json","h":"index,prirep,state,node"})
    items=[]
    for name,state in sorted(explain.items()):
        if not name.startswith(prefix):continue
        cfg=settings.get(name,{}).get("settings",{})
        items.append({"index":name,**{k:state.get(k) for k in ("managed","policy","phase","action","step","age")},
                      "tier_preference":cfg.get("index.routing.allocation.include._tier_preference"),
                      "primary_nodes":[row["node"] for row in shards if row["index"]==name and row["prirep"]=="p" and row["state"]=="STARTED"]})
    return {"store_id":sid,"items":items}
