"""Versioned, store-scoped Kafka events. Capture the post-policy row inside the ingress transaction."""

import json
import re


TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS rdflow_full_stores(
 sid INTEGER PRIMARY KEY REFERENCES rdlog_stores(id)
);
CREATE TABLE IF NOT EXISTS rdflow_full_events(
 seq INTEGER PRIMARY KEY REFERENCES rdflow_outbox(seq), body TEXT
);
"""

SCHEMA = TABLE_SCHEMA + """
CREATE TRIGGER IF NOT EXISTS rdflow_freeze_event AFTER INSERT ON rdflow_outbox
 WHEN EXISTS(SELECT 1 FROM rdflow_full_stores WHERE sid=NEW.sid) BEGIN
 INSERT INTO rdflow_full_events(seq,body) VALUES(NEW.seq,
 CASE WHEN NEW.op='put' THEN (SELECT json_object(
   'id',id,'store_id',store_id,'ts',ts,'message',message,'level',level,
   'trace_id',trace_id,'fields',json(fields_json),'bytes',bytes)
   FROM rdlog_events WHERE id=NEW.eid AND store_id=NEW.sid)
 ELSE NULL END);
END;
"""


def enable(db, sid):
    """Make a replayable baseline and capture subsequent mutations under the same write lock."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM rdlog_stores WHERE id=?', (sid,)).fetchone():
            raise ValueError('unknown store')
        if not db.execute('INSERT OR IGNORE INTO rdflow_full_stores VALUES(?)', (sid,)).rowcount:
            return 0
        mysql = getattr(db, "dialect", None) == "mysql"
        if mysql:
            watermark = db.execute("SELECT coalesce(max(seq),0) FROM rdflow_outbox WHERE sid=?", (sid,)).fetchone()[0]
        count = db.execute(
            """INSERT INTO rdflow_outbox(sid,eid,day,op)
            SELECT store_id,id,substr(ts,1,10),'put' FROM rdlog_events WHERE store_id=? ORDER BY id""",
            (sid,),
        ).rowcount
        if mysql:
            freeze_existing_mysql(db, sid, watermark)
        return count


def mysql_document(row):
    return f"""JSON_OBJECT('id',{row}.id,'store_id',{row}.store_id,'ts',{row}.ts,
        'message',{row}.message,'level',{row}.level,'trace_id',{row}.trace_id,
        'fields',CAST({row}.fields_json AS JSON),'bytes',{row}.bytes)"""


def freeze_existing_mysql(db, sid=None, watermark=0):
    scope = " AND o.sid=? AND o.seq>?" if sid is not None else ""
    db.execute_native(f"""INSERT IGNORE INTO rdflow_full_events (seq,body)
        SELECT o.seq,CASE WHEN o.op='put' THEN {mysql_document('e')} ELSE NULL END
          FROM rdflow_outbox o JOIN rdflow_full_stores f ON f.sid=o.sid
          LEFT JOIN rdlog_events e ON e.id=o.eid AND e.store_id=o.sid
         WHERE (o.op='delete' OR e.id IS NOT NULL){scope}""", (sid, watermark) if sid is not None else ())


def name(namespace, sid):
    return namespace + '-s' + str(sid) + '-v2'


def encode(namespace, row, location):
    sid, eid, seq = row['sid'], row['eid'], row['seq']
    suffix = location[len(namespace) :]
    obj = {
        'schema': 2,
        'namespace': namespace,
        'store_id': sid,
        'event_id': eid,
        'version': seq,
        'op': row['op'],
        'index_suffix': suffix,
        'doc': json.loads(row['body']) if row['body'] is not None else None,
    }
    validate(obj, namespace, sid, str(eid).encode())
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def validate(obj, ns, sid, key):
    if not isinstance(obj, dict) or set(obj) != {
        'schema',
        'namespace',
        'store_id',
        'event_id',
        'version',
        'op',
        'index_suffix',
        'doc',
    }:
        raise ValueError('invalid event envelope')
    eid, version = obj['event_id'], obj['version']
    if (
        obj['schema'] != 2
        or obj['namespace'] != ns
        or type(obj['store_id']) is not int
        or obj['store_id'] != sid
        or type(eid) is not int
        or not 0 < eid < 2**63
        or type(version) is not int
        or not 0 < version < 2**63
        or str(eid).encode() != key
        or not isinstance(obj['index_suffix'], str)
        or not re.fullmatch(r'-s' + str(sid) + r'-\d{4}-\d{2}-\d{2}(?:-p\d{6,})?', obj['index_suffix'])
    ):
        raise ValueError('event identity or index does not match topic')
    doc = obj['doc']
    if obj['op'] == 'delete' and doc is None:
        return obj
    if (
        obj['op'] != 'put'
        or not isinstance(doc, dict)
        or set(doc) != {'id', 'store_id', 'ts', 'message', 'level', 'trace_id', 'fields', 'bytes'}
        or type(doc['id']) is not int
        or doc['id'] != eid
        or type(doc['store_id']) is not int
        or doc['store_id'] != sid
        or not isinstance(doc['fields'], dict)
        or type(doc['bytes']) is not int
        or doc['bytes'] < 0
        or any(not isinstance(doc[k], str) for k in ('ts', 'level', 'trace_id', 'message'))
    ):
        raise ValueError('event document does not match envelope')
    return obj
