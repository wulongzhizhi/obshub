"""Control-plane authorization for the Kafka-first HTTP intake profile."""
import contextlib
import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import dataflow
import lca_wire
import legacy_endpoints
import logdata
import runtime_mysql


PATH = "/internal/intake/authorize"
PUBLISH_PATH = "/internal/intake/publish"
TEMPLATE_KEYS = ("id", "format", "delimiter", "columns_json", "pattern", "continuation",
                 "include_text", "exclude_text", "start_pattern")
TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
NAMESPACE = re.compile(r"rdflow-[0-9a-f]{20}\Z")
MAX_PLAN_BYTES = 65536


def _cache_seconds():
    try:
        return max(0.0, float(os.environ.get("RD_INTAKE_CACHE_SECS", "1")))
    except ValueError:
        return 1.0


class PolicyCache:
    """Cache the static part of a plan; per-batch operations are never cached."""

    def __init__(self, ttl=None):
        self.ttl = _cache_seconds() if ttl is None else max(0.0, float(ttl))
        self.lock = threading.Lock()
        self.items = {}

    def get(self, key):
        if self.ttl <= 0:
            return None
        now = time.monotonic()
        with self.lock:
            item = self.items.get(key)
            if item is None:
                return None
            if item[0] > now:
                return item[1]
            del self.items[key]
            return None

    def put(self, key, value):
        if self.ttl <= 0:
            return
        now = time.monotonic()
        with self.lock:
            if len(self.items) >= 512:
                self.items = {k: v for k, v in self.items.items() if v[0] > now}
                if len(self.items) >= 512:
                    self.items.clear()
            self.items[key] = (now + self.ttl, value)


class LicenseCache:
    """Cache successful or explicitly denied license checks for a short period."""

    def __init__(self, ttl=None):
        self.ttl = _cache_seconds() if ttl is None else max(0.0, float(ttl))
        self.lock = threading.Lock()
        self.provider = None
        self.expires = 0.0
        self.value = None

    def get(self, provider):
        if self.ttl <= 0:
            return provider()
        with self.lock:
            if provider is self.provider and time.monotonic() < self.expires:
                return self.value
        value = provider()
        if value[0] in (200, 403):
            with self.lock:
                self.provider = provider
                self.expires = time.monotonic() + self.ttl
                self.value = value
        return value


def secret():
    path = os.environ.get("RD_INGEST_CONTROL_TOKEN_FILE")
    if not path:
        raise ValueError("Kafka 直写需要 RD_INGEST_CONTROL_TOKEN_FILE")
    with Path(path).open(encoding="ascii") as file:
        value = file.read(130).strip()
    if not TOKEN.fullmatch(value):
        raise ValueError("Kafka 直写控制令牌须为 32 至 128 位 URL 安全字符")
    return value


def authorized(provided, shared):
    expected = ("Bearer " + shared).encode("ascii")
    return isinstance(provided, str) and hmac.compare_digest(provided.encode("utf-8"), expected)


def _resolve_store(db, key, external):
    if not isinstance(key, str) or not 1 <= len(key) <= 256:
        logdata.fail("无效日志库凭证", 401)
    digest = logdata.digest(key)
    if external:
        return runtime_mysql.store_for_key(db, digest)
    matches = db.execute("SELECT id FROM rdlog_stores WHERE key_hash=? LIMIT 2", (digest,)).fetchall()
    if len(matches) != 1:
        logdata.fail("无效日志库凭证", 401)
    return matches[0][0]


def _plan(db, body):
    key = body.get("api_key")
    external = runtime_mysql.required(db)
    sid = _resolve_store(db, key, external) if body.get("key_only") is True else body.get("store_id")
    row, template = logdata.capture_plan(db, sid, None, key, body.get("template_id"), external)
    sid = row["id"]
    policy = logdata.read_ingest_policy(db, row)
    logdata.require_kafka_policy(policy["quota_daily"], policy)
    return {
        "namespace": dataflow.namespace(db),
        "store_id": sid,
        "sample_rate": policy["sample_rate"],
        "drop_fields": policy["drop_fields"],
        "keep_levels": policy["keep_levels"],
        "redact": db.execute("SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?", (sid,)).fetchone() is not None,
        "template": {k: template[k] for k in TEMPLATE_KEYS} if template else None,
    }


def _idem_identity(body):
    raw_key = body.get("idempotency_key")
    if not isinstance(raw_key, str) or not raw_key:
        return None
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:32]


def _provisioned_plan(db, body):
    # Normal intake uses one consistent read snapshot. Register a store once, serialized
    # with deletion and redaction setup, before any gateway receives permission to publish.
    parity = runtime_mysql.parity_enabled()
    if not parity:
        with db:
            db.execute("BEGIN")
            proposed = _plan(db, body)
            if logdata.kafka_store(db, proposed["store_id"]):
                return proposed
    with db:
        db.execute("BEGIN IMMEDIATE")
        proposed = _plan(db, body)
        if not logdata.kafka_store(db, proposed["store_id"]):
            if hasattr(db, "acquire_catalog_lock"):
                db.acquire_catalog_lock()
            proposed = _plan(db, body)
            db.execute("INSERT OR IGNORE INTO rdlog_kafka_intake_stores VALUES(?)", (proposed["store_id"],))
        if parity:
            from kafka_ingest import reserve

            identity = _idem_identity(body) or secrets.token_hex(16)
            digest = body.get("payload_digest") if isinstance(body.get("payload_digest"), str) else identity
            proposed["operation"] = reserve(db, "http", identity, proposed["store_id"], digest)
        return proposed


def _plan_cache_key(body):
    api_key = body.get("api_key")
    digest = hashlib.sha256(api_key.encode()).hexdigest() if isinstance(api_key, str) else ""
    return (
        runtime_mysql.configured(),
        body.get("key_only") is True,
        repr(body.get("store_id")),
        digest,
        repr(body.get("template_id")),
    )


def plan(db, body, *, cache=None):
    key = _plan_cache_key(body) if cache is not None else None
    cached = cache.get(key) if cache is not None else None
    if cached is None:
        result = _provisioned_plan(db, body)
        if cache is not None:
            cache.put(key, {k: v for k, v in result.items() if k != "operation"})
        return result

    result = dict(cached)
    if runtime_mysql.parity_enabled():
        from kafka_ingest import reserve

        with db:
            db.execute("BEGIN IMMEDIATE")
            identity = _idem_identity(body) or secrets.token_hex(16)
            digest = body.get("payload_digest") if isinstance(body.get("payload_digest"), str) else identity
            result["operation"] = reserve(db, "http", identity, result["store_id"], digest)
    return result


def _policy_request(body, *, key_only):
    request = {key: body[key] for key in ("store_id", "template_id", "api_key", "idempotency_key", "payload_digest")
               if key in body}
    if key_only:
        request["key_only"] = True
    return request


class MySQLPolicy:
    """Read the already-provisioned ingestion policy in this process."""

    def __init__(self, connect, license_status):
        self.connect = connect
        self.license_status = license_status

    def plan(self, body, *, key_only=False):
        code, license_data = self.license_status()
        if code == 403:
            logdata.fail(license_data.get("error", "日志库未授权"), code)
        if code != 200:
            logdata.fail("采集控制服务当前不可用", 503)
        with contextlib.closing(self.connect()) as db:
            return plan(db, _policy_request(body, key_only=key_only))


class _ConnectionPool:
    def __init__(self, factory, endpoint, size):
        self.factory = factory
        self.endpoint = endpoint
        self.idle = queue.LifoQueue(maxsize=size)

    def acquire(self, timeout):
        while True:
            try:
                connection, used = self.idle.get_nowait()
            except queue.Empty:
                return self.factory(*self.endpoint, timeout=timeout)
            if connection.sock is not None and time.monotonic() - used < 10:
                return connection
            connection.close()

    def release(self, connection):
        if connection.sock is None:
            return
        try:
            self.idle.put_nowait((connection, time.monotonic()))
        except queue.Full:
            connection.close()

    def close(self):
        while True:
            try:
                connection, _ = self.idle.get_nowait()
            except queue.Empty:
                return
            connection.close()


class Client:
    def __init__(self, shared, *, setting="RD_INGEST_CONTROL_URL"):
        endpoint = urlsplit(os.environ.get(setting, ""))
        if (endpoint.scheme not in ("http", "https") or not legacy_endpoints.valid_host(endpoint.hostname)
                or endpoint.username is not None or endpoint.password is not None or endpoint.port == 0
                or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment):
            raise ValueError(setting + " 需要服务的 HTTP 或 HTTPS 地址")
        self.connection = http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
        self.endpoint = (endpoint.hostname, endpoint.port)
        self.authorization = "Bearer " + shared
        try:
            self.pool_size = max(1, int(os.environ.get("RD_INGEST_CONTROL_POOL", "16")))
        except ValueError:
            self.pool_size = 16
        self.pools = {}
        self.pools_lock = threading.Lock()

    def plan(self, body, *, key_only=False):
        code, reply = self.request(_policy_request(body, key_only=key_only))
        if code in (400, 401, 403, 404, 409):
            logdata.fail(reply.get("error", "日志库未授权"), code)
        if (code != 200 or not NAMESPACE.fullmatch(str(reply.get("namespace", "")))
                or type(reply.get("store_id")) is not int):
            logdata.fail("采集控制服务当前不可用", 503)
        return reply

    def request(self, request, *, path=PATH, timeout=5):
        timeout = float(timeout)
        with self.pools_lock:
            pool = self.pools.get(timeout)
            if pool is None:
                pool = self.pools[timeout] = _ConnectionPool(self.connection, self.endpoint, self.pool_size)
        connection = pool.acquire(timeout)
        reuse = False
        try:
            connection.request("POST", path, json.dumps(request, ensure_ascii=False).encode(), {
                "Host": "127.0.0.1", "Content-Type": "application/json",
                "Authorization": self.authorization, "Connection": "keep-alive",
            })
            response = connection.getresponse()
            raw = response.read(MAX_PLAN_BYTES + 1)
            reuse = not response.will_close and len(raw) <= MAX_PLAN_BYTES
            if response.getheader("Content-Type", "").partition(";")[0].strip() != "application/json":
                reuse = False
                raise ValueError()
            if len(raw) > MAX_PLAN_BYTES:
                raise ValueError()
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                reuse = False
                raise ValueError()
            return response.status, payload
        except (OSError, http.client.HTTPException, ValueError):
            reuse = False
            logdata.fail("采集控制服务当前不可用", 503)
        finally:
            if reuse:
                pool.release(connection)
            else:
                connection.close()

    def close(self):
        with self.pools_lock:
            pools = list(self.pools.values())
            self.pools.clear()
        for pool in pools:
            pool.close()


def indexable_records(records):
    # Flattened fields become single Lucene terms containing both the key path and value.
    depth_limit = dataflow.mappings()["properties"]["fields"]["depth_limit"]
    for record in records:
        pending = [(json.loads(record[4]), 0, 0)]
        while pending:
            node, depth, path_bytes = pending.pop()
            if depth >= depth_limit or path_bytes > 24_572:
                logdata.fail("日志自定义字段的层级或键路径超过 Elasticsearch 限制")
            if isinstance(node, dict):
                pending.extend((value, depth + 1, path_bytes + 1 + len(key.encode()))
                               for key, value in node.items())
            elif isinstance(node, list):
                pending.extend((value, depth + 1, path_bytes) for value in node)


class PublisherPool:
    def __init__(self):
        self.lock = threading.Lock()
        self.namespace = None
        self.publisher = None

    def get(self, namespace):
        # An intake process may acknowledge writes only for the same control deployment.
        from kafka_ingest import Publisher

        with self.lock:
            if self.publisher is None:
                self.publisher = Publisher(namespace)
                self.namespace = namespace
            elif namespace != self.namespace:
                logdata.fail("采集控制实例已变更，请重启接入服务", 503)
            return self.publisher

    def close(self):
        if self.publisher:
            self.publisher.close()


def extract_header_credentials(headers):
    if not headers:
        return None, None, None
    api_key = headers.get("X-YXL-Key") or headers.get("X-Api-Key")
    if not api_key:
        auth = headers.get("Authorization", "")
        if isinstance(auth, str) and auth.startswith("Bearer "):
            candidate = auth[7:].strip()
            if candidate:
                api_key = candidate
    raw_sid = headers.get("X-YXL-Store-Id") or headers.get("X-Store-Id")
    sid = None
    if raw_sid not in (None, ""):
        sid = logdata.integer(raw_sid, "日志库 ID")
    idem = headers.get("Idempotency-Key") or headers.get("X-Idempotency-Key") or headers.get("X-Trace-Id")
    if isinstance(idem, str):
        idem = idem.strip()[:256] or None
    else:
        idem = None
    return sid, api_key, idem


def _split_envelope_chunks(store_id, api_key, template_id, events, idem_base, payload_digest):
    if not isinstance(events, list) or not events:
        logdata.fail("每批须包含至少 1 条日志")
    if len(events) > 10000:
        logdata.fail("单次请求最多包含 10000 条日志", 413)
    key_only = store_id is None and bool(api_key)
    chunks = []
    for index in range(0, len(events), 500):
        part = events[index:index + 500]
        envelope = {"events": part}
        if store_id is not None:
            envelope["store_id"] = store_id
        if api_key is not None:
            envelope["api_key"] = api_key
        if template_id is not None:
            envelope["template_id"] = template_id
        if idem_base:
            envelope["idempotency_key"] = f"{idem_base}:{index // 500}"
            envelope["payload_digest"] = f"{payload_digest}:{index // 500}"
        chunks.append((envelope, key_only))
    return chunks


def normalize_ingest_envelopes(raw, headers=None):
    header_sid, header_key, header_idem = extract_header_credentials(headers)
    payload_digest = hashlib.sha256(raw).hexdigest()
    try:
        parsed = json.loads(raw or b"{}")
    except ValueError:
        parsed = None

    if isinstance(parsed, dict):
        sid = parsed.get("store_id", header_sid)
        key = parsed.get("api_key", header_key)
        tid = parsed.get("template_id")
        events = parsed.get("events", [parsed["event"]] if "event" in parsed else None)
        return _split_envelope_chunks(sid, key, tid, events, header_idem, payload_digest)

    rows = None
    if isinstance(parsed, list):
        rows = parsed
    elif raw and raw.lstrip().startswith(b"{"):
        rows = []
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                item = json.loads(stripped)
            except ValueError:
                logdata.fail("NDJSON 行须为有效 JSON 对象")
            if not isinstance(item, dict):
                logdata.fail("NDJSON 行须为 JSON 对象")
            rows.append(item)
    if rows is None:
        logdata.fail("请求需为 JSON 对象、JSON 数组或 NDJSON")
    if not rows:
        logdata.fail("每批须包含至少 1 条日志")

    # Distinguish array/NDJSON of envelopes vs array/NDJSON of direct log events.
    if all(isinstance(r, dict) and ("events" in r or "event" in r or "api_key" in r or "store_id" in r)
           and not ("message" in r and "api_key" not in r and "store_id" not in r and "events" not in r and "event" not in r)
           for r in rows):
        grouped = []
        current_meta = None
        current_events = []
        for r in rows:
            sid = r.get("store_id", header_sid)
            key = r.get("api_key", header_key)
            tid = r.get("template_id")
            ev = r.get("events", [r["event"]] if "event" in r else None)
            if not isinstance(ev, list) or not ev:
                logdata.fail("每批须包含至少 1 条日志")
            meta = (sid, key, tid)
            if meta != current_meta:
                if current_events:
                    grouped.append((current_meta, current_events))
                current_meta = meta
                current_events = list(ev)
            else:
                current_events.extend(ev)
        if current_events:
            grouped.append((current_meta, current_events))
        chunks = []
        for group_idx, ((sid, key, tid), evs) in enumerate(grouped):
            idem = f"{header_idem}:g{group_idx}" if header_idem else None
            chunks.extend(_split_envelope_chunks(sid, key, tid, evs, idem, f"{payload_digest}:g{group_idx}"))
        return chunks

    return _split_envelope_chunks(header_sid, header_key, None, rows, header_idem, payload_digest)


class Intake:
    def __init__(self, client):
        self.client = client
        self.publishers = PublisherPool()

    def receive(self, body, *, key_only=False):
        events = body.get("events", [body["event"]] if "event" in body else None)
        if not isinstance(events, list) or not 1 <= len(events) <= 500:
            logdata.fail("每批须包含 1 至 500 条日志")
        policy = self.client.plan(body, key_only=key_only)
        records, filtered = logdata.normalize_batch(events, policy["template"], set(policy["drop_fields"]), logdata.now())
        if policy["redact"]:
            records = logdata.redact_batch(records)
        retained = [event for event in records
                    if not logdata.is_sampled(event, policy["sample_rate"], policy["keep_levels"])]
        indexable_records(retained)
        return self.publishers.get(policy["namespace"]).publish(
            policy["store_id"], retained, sampled=len(records) - len(retained), filtered=filtered,
            operation=tuple(policy["operation"]) if "operation" in policy else None,
        )

    def receive_many(self, raw, headers=None):
        chunks = normalize_ingest_envelopes(raw, headers)
        if len(chunks) == 1:
            envelope, key_only = chunks[0]
            return self.receive(envelope, key_only=key_only)
        accepted = sampled = rejected = filtered = 0
        receipts = []
        for envelope, key_only in chunks:
            res = self.receive(envelope, key_only=key_only)
            accepted += res.get("accepted", 0)
            sampled += res.get("sampled", 0)
            rejected += res.get("rejected", 0)
            filtered += res.get("filtered", 0)
            if "receipt_id" in res:
                receipts.append(res["receipt_id"])
        summary = {"accepted": accepted, "sampled": sampled, "rejected": rejected}
        if filtered:
            summary["filtered"] = filtered
        if receipts:
            summary["receipt_id"] = receipts[-1]
            summary["trace_id"] = receipts[-1]
            summary["receipt_ids"] = receipts
        return summary

    def forward(self, body):
        import kafka_ingest

        namespace = body.get("namespace")
        payload = body.get("batch")
        if not isinstance(namespace, str) or not NAMESPACE.fullmatch(namespace) or not isinstance(payload, dict):
            logdata.fail("无效转发批次")
        sid = payload.get("store_id")
        if not kafka_ingest.valid_store(sid):
            logdata.fail("无效日志库")
        batch = kafka_ingest.parse_batch(str(sid).encode(), kafka_ingest.json_bytes(payload))
        if "operation" not in batch:
            logdata.fail("转发批次缺少操作身份")
        operation = (batch["operation"], batch["receipt_id"], batch["received_at"])
        records = [(event["ts"], event["level"], event["message"], event["trace_id"],
                    logdata.jdump(event["fields"]), event["bytes"]) for event in batch["events"]]
        result = self.publishers.get(namespace).publish(
            sid, records, sampled=batch["sampled"], filtered=batch["filtered"], operation=operation,
        )
        return {**result, "wire_digest": kafka_ingest.wire_digest(
            sid, records, batch["sampled"], batch["filtered"], operation,
        )}

    def close(self):
        if hasattr(self.client, "close"):
            self.client.close()
        self.publishers.close()


class Forwarder:
    def __init__(self, client, namespace, *, path=PUBLISH_PATH):
        self.client = client
        self.namespace = namespace
        self.path = path

    def publish(self, sid, records, *, sampled=0, filtered=0, operation=None):
        import kafka_ingest

        if operation is None:
            raise dataflow.FlowError(400, "转发批次需要操作身份")
        records = tuple(records)
        payload = kafka_ingest.input_batch(operation[1], sid, records, sampled, filtered, operation)
        code, reply = self.client.request({"namespace": self.namespace, "batch": payload},
                                          path=self.path, timeout=92)
        if code != 200:
            raise dataflow.FlowError(code if code in (400, 401, 403, 404, 409, 413) else 503,
                                     "采集 API 未确认转发批次")
        expected = {"receipt_id": operation[1], "accepted": len(records), "sampled": sampled, "rejected": 0,
                    "filtered": filtered, "wire_digest": kafka_ingest.wire_digest(sid, records, sampled, filtered, operation)}
        if any(type(reply.get(key, 0)) is not type(value) or reply.get(key, 0) != value
               for key, value in expected.items()):
            raise dataflow.FlowError(503, "采集 API 返回的批次回执不匹配")
        return reply


class ForwarderPool:
    def __init__(self, shared):
        self.path = os.environ.get("RD_INGEST_FORWARD_PATH", PUBLISH_PATH)
        if self.path not in (PUBLISH_PATH, lca_wire.PUSH):
            raise ValueError("RD_INGEST_FORWARD_PATH 需要采集转发入口")
        self.client = Client(shared, setting="RD_INGEST_FORWARD_URL")

    def get(self, namespace):
        return Forwarder(self.client, namespace, path=self.path)

    def close(self):
        self.client.close()
