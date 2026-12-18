"""Loopback Syslog receiver supporting RFC 3164 and basic 5424 over UDP and line-framed TCP."""
import contextlib
import hashlib
import ipaddress
import itertools
import json
import logging
import os
import queue
import re
import secrets
import socketserver
import stat
import threading
import time
from pathlib import Path

import logdata
from mysql_db import Error

SCHEMA="""CREATE TABLE IF NOT EXISTS syslog_routes(hostname TEXT PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES rdlog_stores(id), owner_id INTEGER NOT NULL REFERENCES users(id));"""
SCHEMA+="""CREATE TABLE IF NOT EXISTS rd_syslog_health(protocol TEXT PRIMARY KEY, last_at INTEGER NOT NULL, accepted INTEGER NOT NULL);"""
LISTENERS={}
HEADER=re.compile(r"^<(\d{1,3})>(?:(?:\d{1,3}) \S+ |[A-Za-z]{3}\s+\d{1,2} \d\d:\d\d:\d\d )([A-Za-z0-9_.:-]{1,253}) (.+)$",re.S)
LEVELS = ("FATAL", "FATAL", "ERROR", "ERROR", "WARN", "INFO", "INFO", "DEBUG")
MAX_FRAME_BYTES = 65536
BATCH_SIZE = 128
QUEUE_SIZE = 512
SPOOL_MAX_BYTES = 256 * 1024 * 1024
SPOOL_MAX_FILES = 16384

ROUTE = """SELECT r.store_id,u.id,u.role,u.scope,u.department FROM syslog_routes r
    JOIN users u ON u.id=r.owner_id WHERE r.hostname=? AND u.enabled=1 AND u.role='admin'"""

def dispatch(db,method,path,q,b,actor):
    if path!="/rd/syslog":return None
    if not actor or actor["role"]!="admin":return 403,{"error":"需要管理员角色"}
    clause,args=logdata.scope_clause(actor)
    if method=="GET":
        return 200,{"items":[dict(row) for row in db.execute("SELECT r.hostname,s.id AS store_id,s.name AS store_name FROM syslog_routes r JOIN rdlog_stores s ON s.id=r.store_id WHERE "+clause,args)]}
    if method=="POST":
        host=str(b.get("hostname","")).lower()
        if not re.fullmatch(r"[a-z0-9_.:-]{1,253}",host):return 400,{"error":"主机名无效"}
        old=db.execute("SELECT store_id FROM syslog_routes WHERE hostname=?",(host,)).fetchone()
        if old:logdata.visible_store(db,actor,old[0])
        store=logdata.visible_store(db,actor,b.get("store_id"))
        db.execute("INSERT INTO syslog_routes VALUES(?,?,?) ON CONFLICT(hostname) DO UPDATE SET store_id=excluded.store_id,owner_id=excluded.owner_id",(host,store["id"],actor["id"]))
        return 200,{"hostname":host,"store_id":store["id"]}
    return 405,{"error":"方法无效"}

def parse_frame(frame):
    raw, protocol = frame
    match = HEADER.match(raw.decode("utf-8", "replace").strip())
    if not match:
        return None
    priority = int(match[1])
    if priority > 191:
        return None
    host = match[2].lower()
    return (host, protocol), {
        "message": match[3], "level": LEVELS[priority % 8],
        "fields": {"syslog_host": host, "facility": priority // 8},
    }


def write_batch(db, route, protocol, events):
    try:
        with db:
            result = logdata.ingest_batch(db, route["store_id"], events, actor=dict(route))
            db.execute(
                "INSERT INTO rd_syslog_health VALUES(?,?,?) ON CONFLICT(protocol) DO UPDATE "
                "SET last_at=excluded.last_at,accepted=accepted+excluded.accepted",
                (protocol, int(time.time()), result["accepted"]),
            )
    except logdata.Problem as error:
        if error.status == 413 and len(events) > 1:
            # A frame whose decoded payload is too large must not discard its neighbors.
            middle = len(events) // 2
            write_batch(db, route, protocol, events[:middle])
            write_batch(db, route, protocol, events[middle:])


class Spool:
    """One Syslog receiver owns this private persistent directory."""

    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        info = self.path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("RD_SYSLOG_SPOOL_DIR requires a service-owned 0700 directory")
        self.bytes = 0
        self.count = 0
        for entry in self.path.iterdir():
            if entry.suffix in (".json", ".blocked", ".pending"):
                self.bytes += entry.lstat().st_size
                self.count += 1

    def sync(self):
        fd = os.open(self.path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def has_room(self, size):
        return self.bytes + size <= SPOOL_MAX_BYTES and self.count < SPOOL_MAX_FILES

    def append(self, operation, body):
        filename = self.path / f"{operation[0]:013d}-{operation[1]}.json"
        temporary = filename.with_suffix(".pending")
        try:
            with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, filename)
            self.bytes += len(body)
            self.count += 1
            self.sync()
        finally:
            temporary.unlink(missing_ok=True)

    def entries(self):
        return sorted(self.path.glob("*.json"))

    def remove(self, path):
        size = path.lstat().st_size
        path.unlink()
        self.bytes -= size
        self.count -= 1
        self.sync()

    def block(self, path):
        path.rename(path.with_suffix(".blocked"))
        self.sync()


class Receiver:
    def __init__(self, connect, license_status, *, kafka_publisher=None, spool=None):
        self.connect = connect
        self.license_status = license_status
        self.kafka_publisher = kafka_publisher
        self.spool = spool
        self.retry_at = 0
        self.frames = queue.Queue(QUEUE_SIZE)
        self.admission = threading.Lock()
        self.closed = False
        self.listeners = {}
        self.worker = threading.Thread(target=self.run, name="syslog-writer")

    def submit(self, raw, protocol):
        while True:
            with self.admission:
                if self.closed:
                    return False
                try:
                    self.frames.put_nowait((raw, protocol))
                except queue.Full:
                    pass
                else:
                    return True
            time.sleep(0.01)

    def run(self):
        while True:
            try:
                if self.spool:
                    first = self.frames.get(timeout=0.25)
                else:
                    first = self.frames.get()
            except queue.Empty:
                try:
                    self.retry_spool()
                except (Error, OSError) as error:
                    logging.warning("Syslog spool retry failed (%s)", type(error).__name__)
                continue
            if first is None:
                return
            batch = [first]
            draining = False
            while len(batch) < BATCH_SIZE:
                try:
                    next_frame = self.frames.get_nowait()
                except queue.Empty:
                    break
                if next_frame is None:
                    draining = True
                    break
                batch.append(next_frame)
            try:
                self.flush(batch)
                if self.spool and not draining:
                    self.retry_spool()
            except Exception as error:
                logging.warning("Syslog batch could not be persisted (%s)", type(error).__name__)
            if draining:
                return

    def flush(self, batch):
        frames = filter(None, map(parse_frame, batch))
        verified = False
        with contextlib.closing(self.connect()) as db:
            for (hostname, protocol), group in itertools.groupby(frames, key=lambda item: item[0]):
                events = [event for _, event in group]
                route = db.execute(ROUTE, (hostname,)).fetchone()
                if route is None:
                    continue
                if not verified:
                    if self.license_status()[0] != 200:
                        return
                    verified = True
                if self.spool:
                    self.stage_with_split(db, hostname, dict(route), protocol, events)
                else:
                    write_batch(db, route, protocol, events)

    def stage_with_split(self, db, hostname, route, protocol, events):
        try:
            self.stage(db, hostname, route, protocol, events)
        except logdata.Problem as error:
            if error.status != 413:
                raise
            if len(events) > 1:
                middle = len(events) // 2
                self.stage_with_split(db, hostname, route, protocol, events[:middle])
                self.stage_with_split(db, hostname, route, protocol, events[middle:])

    def stage(self, db, hostname, route, protocol, events):
        import dataflow
        import kafka_ingest

        sid = route["store_id"]
        raw = kafka_ingest.json_bytes(events)
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(ROUTE, (hostname,)).fetchone()
            if current is None or dict(current) != route:
                return
            operation = kafka_ingest.reserve(db, "syslog", secrets.token_hex(16), sid, hashlib.sha256(raw).hexdigest())
            retained, sampled, filtered = kafka_ingest.stable_records(db, sid, events, route, None, operation)
            namespace = dataflow.namespace(db)
            body = kafka_ingest.json_bytes(dict(hostname=hostname, owner=route["id"], protocol=protocol, sid=sid,
                                               namespace=namespace, operation=operation, records=retained,
                                               sampled=sampled, filtered=filtered))
            if len(body) > kafka_ingest.MAX_BODY:
                raise logdata.Problem(413, "Syslog 批次超过 Kafka 消息上限")
        while not self.spool.has_room(len(body)):
            if self.closed:
                raise OSError("Syslog spool full during shutdown")
            self.retry_spool()
            if not self.spool.has_room(len(body)):
                time.sleep(0.25)
        self.spool.append(operation, body)

    def retry_spool(self):
        import dataflow
        import kafka_ingest

        if self.closed or time.monotonic() < self.retry_at:
            return
        self.retry_at = time.monotonic() + 2
        entries = self.spool.entries()
        if not entries or self.license_status()[0] != 200:
            return
        for path in entries[:BATCH_SIZE]:
            if self.closed:
                return
            try:
                with path.open("rb") as stream:
                    raw = stream.read(kafka_ingest.MAX_BODY + 1)
                if len(raw) > kafka_ingest.MAX_BODY:
                    raise ValueError("oversized spool record")
                entry = json.loads(raw)
                self.forward(entry)
            except (dataflow.FlowError, logdata.Problem) as error:
                if error.status >= 500:
                    logging.warning("Syslog delivery delayed (status %d)", error.status)
                    return
                self.spool.block(path)
                logging.warning("Syslog delivery blocked (status %d)", error.status)
            except (KeyError, ValueError, TypeError, RecursionError):
                self.spool.block(path)
                logging.warning("Syslog spool record could not be verified")
            except OSError:
                logging.warning("Syslog spool read could not complete")
                return
            else:
                self.spool.remove(path)

    def forward(self, entry):
        """Forward the sealed operation and mark it only after its intake acknowledgement."""
        import dataflow
        import kafka_ingest
        import runtime_mysql

        sid, operation = entry["sid"], entry["operation"]
        with contextlib.closing(self.connect()) as db:
            if dataflow.namespace(db) != entry["namespace"]:
                raise logdata.Problem(409, "Syslog 采集实例变更")
            row = db.execute("""SELECT acked,wire_digest FROM rdflow_intake_operations WHERE seq=? AND receipt=?
                AND received_at=? AND store_id=? AND kind='syslog'""", (*operation, sid)).fetchone()
            if row is None:
                raise logdata.Problem(409, "Syslog 采集操作缺失")
            if row[0] is not None:
                return
            if row[1] != kafka_ingest.wire_digest(sid, entry["records"], entry["sampled"], entry["filtered"], operation):
                raise logdata.Problem(409, "Syslog 暂存内容与已登记批次不符")
            route = db.execute(ROUTE, (entry["hostname"],)).fetchone()
            if route is None or (route["id"], route["store_id"]) != (entry["owner"], sid):
                raise logdata.Problem(409, "Syslog 采集路由已变化")
            logdata.capture_plan(db, sid, dict(route), None, None, runtime_mysql.required(db))
        ack = self.kafka_publisher(entry["namespace"]).publish(sid, entry["records"], operation=operation,
                                          sampled=entry["sampled"], filtered=entry["filtered"])
        with contextlib.closing(self.connect()) as db, db:
            now = int(time.time())
            marked = db.execute("UPDATE rdflow_intake_operations SET acked=? WHERE seq=? AND acked IS NULL",
                                (now, operation[0])).rowcount
            if marked:
                db.execute("""INSERT INTO rd_syslog_health VALUES(?,?,?) ON CONFLICT(protocol) DO UPDATE
                    SET last_at=excluded.last_at,accepted=accepted+excluded.accepted""",
                    (entry["protocol"], now, ack["accepted"]))

    def close(self):
        with self.admission:
            if self.closed:
                return
            self.closed = True
        self.frames.put(None)
        for protocol, listener in self.listeners.items():
            thread, server = listener
            server.shutdown()
            thread.join()
            server.server_close()
            if LISTENERS.get(protocol) is listener:
                LISTENERS.pop(protocol)
        self.worker.join()


def start(connect, license_status, port, *, host=None, kafka_publisher=None, spool_path=None):
    host = host or os.environ.get("RD_SYSLOG_HOST", "127.0.0.1")
    if not isinstance(ipaddress.ip_address(host), ipaddress.IPv4Address):
        raise ValueError("RD_SYSLOG_HOST requires an IPv4 address")
    if kafka_publisher is not None:
        spool_path = spool_path or os.environ.get("RD_SYSLOG_SPOOL_DIR")
        if not spool_path:
            raise ValueError("Kafka Syslog requires RD_SYSLOG_SPOOL_DIR")
    receiver = Receiver(connect, license_status, kafka_publisher=kafka_publisher,
                        spool=Spool(spool_path) if kafka_publisher is not None else None)

    class UDP(socketserver.BaseRequestHandler):
        def handle(self):
            receiver.submit(self.request[0][:MAX_FRAME_BYTES], "udp")

    class UDPServer(socketserver.UDPServer):
        max_packet_size = MAX_FRAME_BYTES

    class TCP(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(4)
            for _ in range(1000):
                raw = self.rfile.readline(MAX_FRAME_BYTES + 1)
                if not raw or len(raw) > MAX_FRAME_BYTES or not receiver.submit(raw, "tcp"):
                    return

    class TCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with contextlib.ExitStack() as sockets:
        udp = sockets.enter_context(UDPServer((host, port), UDP))
        tcp = sockets.enter_context(TCPServer((host, udp.server_address[1]), TCP))
        receiver.worker.start()
        try:
            for protocol, server in (("udp", udp), ("tcp", tcp)):
                thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
                thread.start()
                receiver.listeners[protocol] = (thread, server)
        except BaseException:
            receiver.close()
            raise
        LISTENERS.update(receiver.listeners)
        sockets.pop_all()
    return receiver
