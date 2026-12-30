"""Kafka-first intake transport and Elasticsearch writer for normalized batches."""

import argparse
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from concurrent.futures import Future

import dataflow
import legacy_endpoints
import logdata
import runtime_mysql


NAMESPACE = re.compile(r"rdflow-[0-9a-f]{20}\Z")
RECEIPT = re.compile(r"[0-9a-f]{32}\Z")
MAX_EVENTS = 500
MAX_PARTITIONS = 256
MAX_OFFSET = 2**35 - 1
KAFKA_RECORD_LIMIT = 8 * 1024 * 1024
MAX_BODY = KAFKA_RECORD_LIMIT - 65536
WIRE_SCHEMA = "yxl-kafka-intake/v1"
STABLE_SCHEMA = "yxl-kafka-intake/v2"
MAX_OPERATION = 2**42 - 1


def enabled():
    mode = os.environ.get("RD_INGEST_MODE", "mysql")
    if mode not in ("mysql", "sqlite", "kafka"):
        raise ValueError("RD_INGEST_MODE must be mysql or kafka")
    return mode == "kafka"


def topic(namespace, store_id=None):
    if not isinstance(namespace, str) or not NAMESPACE.fullmatch(namespace):
        raise dataflow.FlowError(409, "Kafka 摄取命名空间无效")
    if store_id is None:
        return namespace + "-intake-v1"
    if not valid_store(store_id):
        raise dataflow.FlowError(409, "Kafka 摄取日志库标识无效")
    return f"{namespace}-s{store_id}-intake-v1"


def topic_pattern(namespace):
    return rf"(?:{re.escape(topic(namespace))}|{re.escape(namespace)}-s[1-9][0-9]{{0,18}}-intake-v1)\Z"


def ensure_store_topic(namespace, sid):
    partitions = int(os.environ.get("RD_KAFKA_INTAKE_PARTITIONS", "6"))
    configured = os.environ.get("RD_KAFKA_BROKERS")
    default_rf = min(3, max(1, len(dataflow.configured_brokers()))) if configured else 3
    replicas = int(os.environ.get("RD_KAFKA_INTAKE_REPLICAS", str(default_rf)))
    min_isr = int(os.environ.get("RD_KAFKA_INTAKE_MIN_ISR", str(max(1, min(2, replicas)))))
    return provision(namespace, partitions, replicas, min_isr, store_id=sid)


def receipt_index(namespace):
    return topic(namespace) + "-receipts"


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def kafka_options():
    return dict(legacy_endpoints.kafka_options(dataflow.BROKER), api_version=(2, 8))


def reserve(db, kind, identity, sid, digest):
    db.execute("""INSERT INTO rdflow_intake_operations(kind,identity,store_id,digest,receipt,received_at)
        VALUES(?,?,?,?,?,?) ON CONFLICT(kind,identity) DO NOTHING""",
        (kind, identity, sid, digest, secrets.token_hex(16), logdata.now()))
    saved = db.execute(
        "SELECT seq,receipt,received_at,store_id,digest FROM rdflow_intake_operations WHERE kind=? AND identity=?",
        (kind, identity)).fetchone()
    if saved is None:
        raise dataflow.FlowError(409, "采集操作标识冲突")
    seq, receipt, stamp, old_sid, old_digest = saved
    if old_sid != sid or old_digest != digest or not 1 <= seq <= MAX_OPERATION:
        raise dataflow.FlowError(409, "采集操作身份或内容已变更")
    return seq, receipt, stamp


def input_batch(receipt, sid, records, sampled, filtered, operation=None):
    batch = {
        "schema": WIRE_SCHEMA, "receipt_id": receipt, "store_id": sid, "received_at": logdata.now(),
        "sampled": sampled, "filtered": filtered,
        "events": [dict(ts=ts, level=level, message=message, trace_id=trace,
                        fields=json.loads(fields), bytes=nbytes)
                   for ts, level, message, trace, fields, nbytes in records],
    }
    if operation is not None:
        seq, receipt, stamp = operation
        batch.update(schema=STABLE_SCHEMA, operation=seq, receipt_id=receipt, received_at=stamp)
    return batch


def wire_digest(sid, records, sampled, filtered, operation):
    wire = input_batch(operation[1], sid, records, sampled, filtered, operation)
    canonical = json.dumps(wire, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(canonical).hexdigest()


def stable_records(db, sid, events, actor, template_id, operation, source_fields=None):
    from intake_control import indexable_records

    row, template = logdata.capture_plan(db, sid, actor, None, template_id, runtime_mysql.required(db))
    policy = logdata.read_ingest_policy(db, row)
    logdata.require_kafka_policy(policy["quota_daily"], policy)
    records, filtered = logdata.normalize_batch(events, template, set(policy["drop_fields"]),
                                               operation[2], source_fields=source_fields)
    if db.execute("SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?", (sid,)).fetchone():
        records = logdata.redact_batch(records)
    retained = []
    for ordinal, event in enumerate(records):
        sample = int.from_bytes(hashlib.sha256(f"{operation[1]}:{ordinal}".encode()).digest()[:8], "big")
        if event[1] in policy["keep_levels"] or sample / 2**64 < policy["sample_rate"]:
            retained.append(event)
    indexable_records(retained)
    sampled = len(records) - len(retained)
    digest = wire_digest(sid, retained, sampled, filtered, operation)
    changed = db.execute("""UPDATE rdflow_intake_operations SET wire_digest=?
        WHERE seq=? AND (wire_digest IS NULL OR wire_digest=?)""", (digest, operation[0], digest)).rowcount
    if not changed:
        saved = db.execute("SELECT wire_digest FROM rdflow_intake_operations WHERE seq=?", (operation[0],)).fetchone()
        if saved is None or saved[0] != digest:
            raise dataflow.FlowError(409, "重试采集策略已变化，已保留原操作")
    db.execute("INSERT OR IGNORE INTO rdlog_kafka_intake_stores VALUES(?)", (sid,))
    return retained, sampled, filtered


def valid_store(sid):
    return type(sid) is int and 0 < sid < 2**63


def valid_position(partition, offset):
    return (type(partition) is int and 0 <= partition < MAX_PARTITIONS
            and type(offset) is int and 0 <= offset <= MAX_OFFSET)


def valid_counts(count, sampled, filtered):
    counters = (sampled, filtered)
    return (all(type(n) is int and 0 <= n <= MAX_EVENTS for n in counters)
            and 1 <= count + sum(counters) <= MAX_EVENTS)


def event_id(partition, offset, ordinal, operation=None):
    # Shared raw topic positions are unique. Reserve the upper half of the positive
    # JSON-safe integer range and leave normal relational IDs below it.
    if operation is not None:
        return 2**51 + operation * 512 + ordinal
    return 2**52 + ((offset * MAX_PARTITIONS + partition) * 512) + ordinal


def parse_batch(key, value):
    try:
        if not isinstance(value, bytes) or len(value) > MAX_BODY:
            raise ValueError("size")
        batch = json.loads(value)
        if not isinstance(batch, dict):
            raise ValueError("schema")
        keys = {
            "schema", "receipt_id", "store_id", "received_at", "sampled", "filtered", "events"
        }
        if batch.get("schema") == STABLE_SCHEMA:
            keys.add("operation")
            seq = batch.get("operation")
            if type(seq) is not int or not 1 <= seq <= MAX_OPERATION:
                raise ValueError("operation")
        elif batch.get("schema") != WIRE_SCHEMA:
            raise ValueError("schema")
        if set(batch) != keys:
            raise ValueError("schema")
        sid, receipt, received = batch["store_id"], batch["receipt_id"], batch["received_at"]
        expected_key = str(sid).encode("ascii")
        if (not valid_store(sid)
                or not (key == expected_key or (isinstance(key, bytes) and key.startswith(expected_key + b":") and len(key) <= len(expected_key) + 33))
                or not isinstance(receipt, str) or not RECEIPT.fullmatch(receipt)
                or logdata.iso(received) != received):
            raise ValueError("identity")
        events = batch["events"]
        if not isinstance(events, list) or not valid_counts(len(events), batch["sampled"], batch["filtered"]):
            raise ValueError("count")
        for event in events:
            if not isinstance(event, dict) or set(event) != {"ts", "level", "message", "trace_id", "fields", "bytes"}:
                raise ValueError("fields")
            ts, level, message, trace, _, size = logdata.clean_event(event, None, set(), received)
            if (ts, level, message, trace, size) != (event["ts"], event["level"], event["message"], event["trace_id"], event["bytes"]) or type(event["bytes"]) is not int:
                raise ValueError("event")
        return batch
    except (logdata.Problem, ValueError, TypeError, RecursionError) as error:
        raise dataflow.FlowError(409, "Kafka 摄取记录格式无效") from error


class Publisher:
    """A process-owned producer with profile-specific acknowledgement semantics."""

    def __init__(self, namespace):
        from kafka import KafkaProducer

        self.namespace = namespace
        self.topic = topic(namespace)
        self.per_store = runtime_mysql.parity_enabled()
        self.store_topics = {}
        self.topic_lock = threading.Lock()
        self.provision_slots = threading.BoundedSemaphore(4)
        connection = kafka_options()
        multiple = len(connection["bootstrap_servers"]) > 1
        timeout = 35000 if multiple else 10000
        self.ack_seconds = 78 if multiple else 24
        # 优化（yxl-0.018-ha-rc.1）：默认启用 lz4 消息压缩（RD_KAFKA_COMPRESSION 可配置/设为 none 关闭），
        # JSON 日志压缩比通常 5:1~8:1，显著降低 Kafka 磁盘 I/O 与空间占用并延长缓冲保留时长。
        compression = os.environ.get("RD_KAFKA_COMPRESSION", "lz4").strip().lower()
        if compression in ("", "none", "off", "0"):
            compression = None
        try:
            self.producer = KafkaProducer(
                **connection, acks=1 if self.per_store else "all", enable_idempotence=not self.per_store,
                max_in_flight_requests_per_connection=1,
                request_timeout_ms=timeout, delivery_timeout_ms=2 * timeout + 2000, max_block_ms=timeout + 2000,
                allow_auto_create_topics=False, max_request_size=KAFKA_RECORD_LIMIT, linger_ms=2, batch_size=65536,
                **({"compression_type": compression} if compression else {}),
            )
        except Exception as error:
            raise dataflow.FlowError(503, "Kafka 摄取客户端不可用") from error

    def close(self):
        self.producer.close(timeout=2)

    def destination(self, sid):
        if not self.per_store:
            if os.environ.get("RD_KAFKA_AUTO_PROVISION") == "1" and "__base__" not in self.store_topics:
                with self.topic_lock:
                    if "__base__" not in self.store_topics:
                        partitions = int(os.environ.get("RD_KAFKA_INTAKE_PARTITIONS", "6"))
                        rf = min(3, max(1, len(dataflow.configured_brokers())))
                        isr = max(1, min(2, rf))
                        try:
                            provision(self.namespace, partitions, rf, isr)
                        except Exception as error:
                            raise dataflow.FlowError(503, "Kafka 摄取主题不可用或副本配置不匹配") from error
                        self.store_topics["__base__"] = self.topic
            return self.topic
        name = topic(self.namespace, sid)
        with self.topic_lock:
            future = self.store_topics.get(sid)
            owner = future is None
            if owner:
                future = self.store_topics[sid] = Future()
        if owner:
            try:
                with self.provision_slots:
                    ensure_store_topic(self.namespace, sid)
            except Exception as error:
                future.set_exception(error)
                with self.topic_lock:
                    del self.store_topics[sid]
            else:
                future.set_result(name)
        try:
            return future.result()
        except Exception as error:
            raise dataflow.FlowError(503, "Kafka 日志库主题不可用或副本配置不匹配") from error

    def publish(self, sid, records, *, sampled=0, filtered=0, operation=None):
        from kafka.errors import KafkaError

        records = tuple(records)
        if not valid_store(sid) or not valid_counts(len(records), sampled, filtered):
            raise dataflow.FlowError(400, "Kafka 摄取日志库或批次计数无效")
        if self.per_store and operation is None:
            raise dataflow.FlowError(503, "独立日志库主题需要控制面分配采集操作标识")
        if operation is not None and (
            not isinstance(operation, (list, tuple)) or len(operation) != 3
            or type(operation[0]) is not int or not 1 <= operation[0] <= MAX_OPERATION
            or not isinstance(operation[1], str) or not RECEIPT.fullmatch(operation[1])
        ):
            raise dataflow.FlowError(503, "控制面分配的采集操作标识无效")
        receipt = secrets.token_hex(16) if operation is None else operation[1]
        try:
            body = json_bytes(input_batch(receipt, sid, records, sampled, filtered, operation))
        except (ValueError, TypeError, RecursionError) as error:
            raise dataflow.FlowError(400, "Kafka 摄取记录编码失败") from error
        if len(body) > MAX_BODY:
            raise dataflow.FlowError(413, "标准化批次超过 Kafka 摄取消息上限")
        destination = self.destination(sid)
        # 优化（yxl-0.018-ha-rc.1）：RD_KAFKA_SPREAD_PARTITIONS=1 时按批次打散分区键，消除单分区热点与过早淘汰
        if os.environ.get("RD_KAFKA_SPREAD_PARTITIONS") == "1":
            key = f"{sid}:{receipt[:8]}".encode("ascii")
        else:
            key = str(sid).encode()
        try:
            ack = self.producer.send(destination, key=key, value=body).get(timeout=self.ack_seconds)
        except (KafkaError, OSError) as error:
            raise dataflow.FlowError(503, "未收到 Kafka 摄取确认，写入结果未知") from error
        if ack.topic != destination or not valid_position(ack.partition, ack.offset):
            raise dataflow.FlowError(503, "Kafka 摄取确认无法用于索引，写入结果未知")
        result = {"accepted": len(records), "sampled": sampled, "rejected": 0,
                  "receipt_id": receipt, "trace_id": receipt}
        if filtered:
            result["filtered"] = filtered
        return result


def quota_receipt_properties():
    return {"rejected": {"type": "integer"}, "quota_warning": {"type": "boolean"}}


def deadletter_index(namespace):
    return topic(namespace) + "-deadletters"


def receipt_mapping():
    return {"dynamic": "strict", "properties": {
        "store_id": {"type": "long"}, "received_at": {"type": "date"}, "indexed_at": {"type": "long"},
        "accepted": {"type": "integer"}, "sampled": {"type": "integer"}, "filtered": {"type": "integer"},
        "partition": {"type": "integer"}, "offset": {"type": "long"}, "event_days": {"type": "keyword"},
        "topic": {"type": "keyword"},
        "operation": {"type": "long"}, **quota_receipt_properties(),
    }}


class Writer:
    def __init__(self, namespace):
        from kafka import ConsumerRebalanceListener, KafkaConsumer

        self.namespace = namespace
        name = topic(namespace)
        per_store = runtime_mysql.parity_enabled()
        self.group = name + "-writer"
        self.offset_admin = None
        self.poll_ms = 2000 if per_store else 350
        self.index = receipt_index(namespace)
        self.known = set()
        self.receipts_ready = False
        self.poll_records = int(os.environ.get("RD_KAFKA_POLL_RECORDS", "64"))
        # 优化（yxl-0.018-ha-rc.1）：非严格 parity 模式默认开启位点越界自愈，并调优心跳/会话超时避免频繁 rebalance
        self.recover_oor = os.environ.get("RD_KAFKA_RECOVER_OUT_OF_RANGE", "0" if per_store else "1") == "1"
        self.consumer = KafkaConsumer(
            **kafka_options(), group_id=self.group, enable_auto_commit=False, allow_auto_create_topics=False,
            auto_offset_reset="none", isolation_level="read_committed", max_partition_fetch_bytes=KAFKA_RECORD_LIMIT,
            fetch_max_bytes=16 * 1024 * 1024, max_poll_records=self.poll_records, request_timeout_ms=12000,
            session_timeout_ms=10000, heartbeat_interval_ms=2500,
            **({"metadata_max_age_ms": 3000} if per_store else {}),
        )

        class InitialOffsets(ConsumerRebalanceListener):
            def on_partitions_revoked(listener, partitions):
                # Only completed ES writes are committed in consume.
                pass

            def on_partitions_assigned(listener, partitions):
                if per_store:
                    self.seek_assignment(partitions)
                    return
                # Bootstrap new partitions explicitly. A previously committed offset
                # outside Kafka retention must raise rather than jump past lost data.
                for partition in partitions:
                    if self.consumer.committed(partition, timeout_ms=6000) is None:
                        self.consumer.seek_to_beginning(partition)

        try:
            if per_store:
                self.consumer.subscribe(pattern=topic_pattern(namespace), listener=InitialOffsets())
            else:
                self.consumer.subscribe([name], listener=InitialOffsets())
        except Exception:
            self.close()
            raise

    def close(self):
        try:
            self.consumer.close(autocommit=False)
        finally:
            if self.offset_admin is not None:
                self.offset_admin.close()

    def seek_assignment(self, partitions):
        from kafka.admin import KafkaAdminClient

        if not partitions:
            return
        assigned = sorted(partitions)
        if self.offset_admin is None:
            self.offset_admin = KafkaAdminClient(**kafka_options(), request_timeout_ms=8000)
        committed = self.offset_admin.list_consumer_group_offsets(self.group, partitions=assigned)
        if set(committed) != set(assigned):
            raise dataflow.FlowError(503, "Kafka 分区已提交位点返回不全")
        beginnings = self.consumer.beginning_offsets(assigned)
        if set(beginnings) != set(assigned):
            raise dataflow.FlowError(503, "Kafka 分区保留起点返回不全")
        positions = {}
        recovered = {}
        for partition in assigned:
            saved = committed[partition].offset
            first = beginnings[partition]
            if 0 <= saved < first:
                if not getattr(self, "recover_oor", False):
                    raise dataflow.FlowError(503, "Kafka 已提交位点早于分区保留起点")
                logging.error(
                    "Kafka intake offset out of range on rebalance; resetting %s:%s from %s to earliest %s (skipped=%s)",
                    partition.topic, partition.partition, saved, first, first - saved,
                )
                positions[partition] = first
                recovered[partition] = first
            else:
                positions[partition] = first if saved < 0 else saved
        for partition, position in positions.items():
            self.consumer.seek(partition, position)
        if recovered:
            from kafka.structs import OffsetAndMetadata
            self.consumer.commit({tp: OffsetAndMetadata(pos, "", -1) for tp, pos in recovered.items()})

    def write_receipts(self, receipts):
        if not self.receipts_ready:
            # 为摄取回执索引自动绑定 ILM 生命周期（默认跟随 14 天）与 5s 刷新、高压缩，防止长期无限膨胀
            receipt_days = logdata.default_retention_days()
            ilm_name = self.index
            phases = {"hot": {"actions": {}}}
            if receipt_days > 0:
                phases["delete"] = {"min_age": f"{receipt_days}d", "actions": {"delete": {}}}
            with contextlib.suppress(Exception):
                dataflow.http_es("PUT", "/_ilm/policy/" + ilm_name, {"policy": {"phases": phases}})
            settings = {
                "number_of_shards": 1,
                "number_of_replicas": dataflow.ES_REPLICAS,
                "index.refresh_interval": os.environ.get("RD_ES_REFRESH_INTERVAL", "5s"),
                "index.codec": os.environ.get("RD_ES_DEFAULT_CODEC", "best_compression"),
                "index.lifecycle.name": ilm_name,
            }
            code, response = dataflow.http_es("PUT", "/" + self.index, {
                "settings": settings,
                "mappings": receipt_mapping(),
            })
            error = response.get("error", {})
            if code != 200 and not (code == 400 and isinstance(error, dict)
                                    and error.get("type") == "resource_already_exists_exception"):
                raise dataflow.FlowError(503, "不能初始化 Kafka 摄取回执索引")
            if code != 200:
                # 修复（yxl-0.020-ha-rc.1）：若旧回执索引曾因 ILM 删除后被动态映射自动重建导致字段类型冲突（400），
                # 仅记录告警并继续写入，避免 transfer 重启时永久卡死导致 Kafka 消费积压
                try:
                    dataflow.es("PUT", f"/{self.index}/_mapping", {"properties": {
                        "operation": {"type": "long"}, "topic": {"type": "keyword"}, **quota_receipt_properties(),
                    }})
                except dataflow.FlowError as map_err:
                    if map_err.status == 400:
                        logging.warning("Kafka receipts mapping update skipped (%s): %s", self.index, map_err)
                    else:
                        raise
            self.receipts_ready = True
        lines = []
        for receipt, document in receipts:
            lines.append(json_bytes({"index": {"_index": self.index, "_id": receipt}}))
            lines.append(json_bytes(document))
        response = dataflow.es("POST", "/_bulk", b"\n".join(lines) + b"\n")
        items = response.get("items")
        if not isinstance(items, list) or len(items) != len(receipts):
            raise dataflow.FlowError(503, "Kafka 摄取回执批次缺项")
        for item, (receipt, _) in zip(items, receipts, strict=True):
            result = item.get("index") if isinstance(item, dict) else None
            if not isinstance(result, dict) or result.get("_index") != self.index or result.get("_id") != receipt:
                raise dataflow.FlowError(503, "Kafka 摄取回执身份不符")
            if result.get("status") not in (200, 201) or result.get("error") is not None:
                return False
        return True

    def partition_work(self, partition, messages):
        actions = []
        receipts = []
        previous_offset = -1
        for message in messages:
            if (message.topic != partition.topic
                    or message.partition != partition.partition or not valid_position(partition.partition, message.offset)
                    or message.offset <= previous_offset):
                raise dataflow.FlowError(409, "Kafka 摄取位点无效")
            previous_offset = message.offset
            batch = parse_batch(message.key, message.value)
            sid, events = batch["store_id"], batch["events"]
            operation = batch.get("operation")
            if partition.topic != topic(self.namespace) and (
                not runtime_mysql.parity_enabled() or partition.topic != topic(self.namespace, sid) or operation is None
            ):
                raise dataflow.FlowError(409, "Kafka 日志库主题和采集操作不匹配")
            accepted, warning = len(events), False
            if runtime_mysql.parity_enabled():
                try:
                    accepted, warning = runtime_mysql.reserve_quota(
                        self.namespace, sid, batch["received_at"], batch["receipt_id"], len(events),
                    )
                except logdata.Problem as error:
                    raise dataflow.FlowError(error.status, str(error)) from error
            days = [event["ts"][:10] for event in events]
            for ordinal, (day, event) in enumerate(zip(days, events)):
                eid = event_id(partition.partition, message.offset, ordinal, operation)
                target = (dataflow.index(self.namespace, sid, day) if ordinal < accepted
                          else deadletter_index(self.namespace))
                actions.append((target, eid, 1, "put", {**event, "id": eid, "store_id": sid}))
            receipts.append((batch["receipt_id"], {"store_id": sid, "received_at": batch["received_at"],
                "accepted": accepted, "sampled": batch["sampled"], "filtered": batch["filtered"],
                "topic": partition.topic, "partition": partition.partition, "offset": message.offset,
                "event_days": days[:accepted],
                "operation": operation, "rejected": len(events) - accepted, "quota_warning": warning}))
        return actions, receipts

    def consume(self, fetched):
        from kafka.structs import OffsetAndMetadata

        actions, action_partitions, partition_receipts, offsets = [], [], {}, {}
        failure = None
        for partition, messages in fetched.items():
            if not messages:
                continue
            try:
                writes, metadata = self.partition_work(partition, messages)
            except dataflow.FlowError as error:
                self.consumer.seek(partition, messages[0].offset)
                if failure is None:
                    failure = error
            else:
                actions.extend(writes)
                action_partitions.extend([partition] * len(writes))
                partition_receipts[partition] = metadata
                offsets[partition] = OffsetAndMetadata(messages[-1].offset + 1, "", -1)
        if offsets:
            try:
                # 逐项检查 ES 批量写入结果：区分不可重试毒丸（403/400/413）与可重试错误（5xx/429），
                # 毒丸自动分流至死信索引，且仅回滚受可重试错误影响的分区，避免单分区故障连坐全组。
                results = dataflow.bulk_apply_detailed(
                    self.namespace, None, actions, self.known, allow_superseded=False
                )
            except dataflow.FlowError:
                for partition in offsets:
                    self.consumer.seek(partition, fetched[partition][0].offset)
                raise

            permanent_items = []
            retryable_failures = []
            for partition, action, res in zip(action_partitions, actions, results):
                if res.get("ok"):
                    continue
                if res.get("permanent"):
                    permanent_items.append((partition, action, res))
                else:
                    retryable_failures.append((partition, action, res))

            if permanent_items:
                dl_idx = deadletter_index(self.namespace)
                now_ts = int(time.time())
                dl_actions = []
                for _, action, res in permanent_items:
                    orig_index, eid, seq, op, body = action
                    reason = (res.get("reason") or "")[:240]
                    dl_reason = f"es_{res.get('status')}:{res.get('error_type') or 'unknown'}:{reason}"
                    dl_body = {
                        **(body or {}),
                        "original_index": orig_index,
                        "deadletter_reason": dl_reason,
                        "deadletter_at": now_ts,
                    }
                    dl_actions.append((dl_idx, eid, seq, op, dl_body))
                try:
                    dl_results = dataflow.bulk_apply_detailed(
                        self.namespace, None, dl_actions, self.known, allow_superseded=True
                    )
                except dataflow.FlowError as dl_err:
                    logging.warning(
                        "Kafka intake deadletter fallback failed (count=%d, target=%s): status=%s %s",
                        len(permanent_items), dl_idx, getattr(dl_err, "status", None), dl_err,
                    )
                    retryable_failures.extend(permanent_items)
                else:
                    routed = 0
                    for (partition, action, res), dl_res in zip(permanent_items, dl_results):
                        if dl_res.get("ok"):
                            routed += 1
                        else:
                            retryable_failures.append((partition, action, dl_res))
                    if routed:
                        sample = permanent_items[0][2]
                        logging.warning(
                            "Kafka intake routed %d permanent failed events to %s (sample index=%s status=%s error=%s)",
                            routed, dl_idx, sample.get("index"), sample.get("status"), sample.get("error_type"),
                        )

            failed_partitions = {partition for partition, _, _ in retryable_failures}
            succeeded_partitions = [p for p in offsets if p not in failed_partitions]

            if succeeded_partitions:
                succeeded_receipts = []
                indexed_at = int(time.time())
                for partition in succeeded_partitions:
                    for rid, receipt in partition_receipts[partition]:
                        receipt["indexed_at"] = indexed_at
                        succeeded_receipts.append((rid, receipt))
                try:
                    if succeeded_receipts and not self.write_receipts(succeeded_receipts):
                        raise dataflow.FlowError(503, "部分 Kafka 摄取回执未获 ES 确认")
                except dataflow.FlowError:
                    for partition in offsets:
                        self.consumer.seek(partition, fetched[partition][0].offset)
                    raise
                self.consumer.commit({p: offsets[p] for p in succeeded_partitions})

            if failed_partitions:
                for partition in failed_partitions:
                    self.consumer.seek(partition, fetched[partition][0].offset)
                sample = retryable_failures[0][2]
                raise dataflow.FlowError(
                    503,
                    f"部分 Kafka 摄取事件未获 ES 确认 (failed_partitions={len(failed_partitions)}, "
                    f"index={sample.get('index')}, status={sample.get('status')}, error={sample.get('error_type')})",
                )
        if failure is not None:
            raise failure

    def recover_out_of_range(self, error):
        from kafka.structs import OffsetAndMetadata

        if not getattr(self, "recover_oor", False):
            return False
        raw = error.args[0] if error.args else None
        if isinstance(raw, dict) and raw:
            partitions = sorted(raw.keys())
        else:
            partitions = sorted(self.consumer.assignment() or ())
        if not partitions:
            return False
        beginnings = self.consumer.beginning_offsets(partitions)
        commits = {}
        for tp in partitions:
            earliest = beginnings.get(tp)
            if earliest is None:
                continue
            old_pos = raw.get(tp) if isinstance(raw, dict) else None
            skipped = (earliest - old_pos) if isinstance(old_pos, int) and earliest >= old_pos else "unknown"
            logging.error(
                "Kafka intake OffsetOutOfRangeError; resetting %s:%s from %s to earliest %s (skipped=%s)",
                tp.topic, tp.partition, old_pos, earliest, skipped,
            )
            self.consumer.seek(tp, earliest)
            commits[tp] = OffsetAndMetadata(earliest, "", -1)
        if not commits:
            return False
        self.consumer.commit(commits)
        return True

    def cycle(self):
        from kafka.errors import OffsetOutOfRangeError

        limit = getattr(self, "poll_records", int(os.environ.get("RD_KAFKA_POLL_RECORDS", "64")))
        try:
            fetched = self.consumer.poll(timeout_ms=self.poll_ms, max_records=limit)
        except OffsetOutOfRangeError as error:
            if not self.recover_out_of_range(error):
                raise
            return
        self.consume(fetched)


def _run_worker_loop(namespace, read_license, stop, *, writer_factory=Writer, base_delay=2.0, max_delay=30.0):
    writer = None
    retry_delay = float(base_delay)
    consecutive_failures = 0
    try:
        while not stop.is_set():
            try:
                if read_license()[0] != 200:
                    stop.wait(3)
                    continue
                if writer is None:
                    writer = writer_factory(namespace)
                writer.cycle()
                retry_delay = float(base_delay)
                consecutive_failures = 0
            except dataflow.FlowError as error:
                # ES/下游写入异常复用现有 Kafka Consumer，避免每次失败都 LeaveGroup 引发 Rebalance 风暴
                consecutive_failures += 1
                wait_sec = min(retry_delay, float(max_delay))
                logging.warning(
                    "Kafka intake writer retry (reuse consumer): status=%s error=%s consecutive=%d next_wait=%.1fs",
                    getattr(error, "status", None), str(error), consecutive_failures, wait_sec,
                )
                stop.wait(wait_sec + (secrets.randbelow(500) / 1000.0))
                retry_delay = min(retry_delay * 2.0, float(max_delay))
            except Exception as error:
                # 仅 Kafka 底层连接/协议或未知异常时销毁重建 Consumer
                consecutive_failures += 1
                wait_sec = min(retry_delay, float(max_delay))
                logging.warning(
                    "Kafka intake writer retry (recreate consumer): %s: %s consecutive=%d next_wait=%.1fs",
                    type(error).__name__, str(error), consecutive_failures, wait_sec,
                )
                if writer is not None:
                    with contextlib.suppress(Exception):
                        writer.close()
                    writer = None
                stop.wait(wait_sec + (secrets.randbelow(500) / 1000.0))
                retry_delay = min(retry_delay * 2.0, float(max_delay))
    finally:
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()


def start(namespace, read_license, stop):
    threading.Thread(
        target=_run_worker_loop,
        args=(namespace, read_license, stop),
        name="rd-kafka-intake",
        daemon=True,
    ).start()


def lookup_receipt(db, actor, trace, query):
    namespace = dataflow.namespace(db)
    code, obj = dataflow.http_es("GET", f"/{receipt_index(namespace)}/_doc/{trace}")
    unavailable = dataflow.FlowError(404, "此受理记录尚未索引、不存在或不在数据范围")
    if code == 404:
        raise unavailable
    record = obj.get("_source")
    if code != 200 or not obj.get("found") or not isinstance(record, dict):
        raise dataflow.FlowError(503, "Kafka 摄取回执不可用")
    sid = record.get("store_id")
    where, values = logdata.scope_clause(actor)
    if not valid_store(sid) or not db.execute("SELECT 1 FROM rdlog_stores s WHERE s.id=? AND " + where,
                                            (sid, *values)).fetchone():
        raise unavailable
    partition, offset = record.get("partition"), record.get("offset")
    days = record.get("event_days")
    operation = record.get("operation")
    actual_topic = record.get("topic", topic(namespace))
    if (not valid_position(partition, offset) or not isinstance(days, list) or len(days) > MAX_EVENTS
            or actual_topic not in (topic(namespace), topic(namespace, sid))
            or actual_topic != topic(namespace) and operation is None
            or operation is not None and (type(operation) is not int or not 1 <= operation <= MAX_OPERATION)
            or record.get("accepted") != len(days) or not all(isinstance(day, str) and dataflow.DAY.fullmatch(day) for day in days)):
        raise dataflow.FlowError(503, "Kafka 摄取回执内容无效")
    verify = str(query.get("verify", "0")).lower() in ("1", "true")
    limit = logdata.integer(query.get("limit", 5 if verify else 50), "limit", 1, 5 if verify else 500)
    items = []
    for ordinal, day in enumerate(days[:limit]):
        eid = event_id(partition, offset, ordinal, operation)
        name = dataflow.index(namespace, sid, day)
        item = {"event_id": eid, "outbox_seq": None, "topic": actual_topic, "partition": partition,
                "offset": offset, "broker_ack_at": None, "es_index": name, "es_doc_id": str(eid),
                "es_ack_at": record.get("indexed_at")}
        if verify:
            item["kafka_readback"] = "not_queried"
            try:
                status, response = dataflow.http_es("GET", f"/{name}/_doc/{eid}")
                doc = response.get("_source")
                if status == 200 and isinstance(doc, dict) and doc.get("store_id") == sid and doc.get("id") == eid:
                    item["es_readback"] = "matched"
                else:
                    item["es_readback"] = "not_present" if status == 404 else "unavailable"
            except dataflow.FlowError:
                item["es_readback"] = "unavailable"
        items.append(item)
    return {"receipt_id": trace, "trace_id": trace, "store_id": sid, "received_at": record.get("received_at"),
            "accepted": len(days), "sampled": record.get("sampled"), "filtered": record.get("filtered"),
            "rejected": record.get("rejected", 0), "quota_warning": record.get("quota_warning", False),
            "items": items, "readback_requested": verify, "source": "kafka_first",
            "topic": actual_topic, "partition": partition, "offset": offset}


def list_deadletters(db, actor, query):
    ids = dataflow.allowed(db, actor, query)
    limit = logdata.integer(query.get("limit", 100), "limit", 1, 500)
    if not ids:
        return {"items": [], "source": "elasticsearch"}
    try:
        result = dataflow.es("POST", f"/{deadletter_index(dataflow.namespace(db))}/_search",
                             {"query": {"terms": {"store_id": ids}}, "size": limit,
                              "sort": [{"ts": "desc"}, {"id": "desc"}]},
                             {"allow_partial_search_results": "false"})
    except dataflow.FlowError as error:
        if error.status == 404:
            return {"items": [], "source": "elasticsearch"}
        raise logdata.Problem(error.status, str(error)) from error
    if result.get("timed_out") or result.get("_shards", {}).get("failed"):
        logdata.fail("无法获得完整的死信查询结果", 503)
    return {"items": [{**hit["_source"], "reason": "daily_quota"} for hit in result["hits"]["hits"]],
            "source": "elasticsearch"}


def provision(namespace, partitions, replicas, min_isr=None, *, store_id=None):
    from kafka.admin import ConfigResource, ConfigResourceType, KafkaAdminClient, NewTopic
    from kafka.errors import TopicAlreadyExistsError

    name = topic(namespace, store_id)
    minimum = max(1, replicas - 1) if min_isr is None else min_isr
    if not 1 <= partitions <= MAX_PARTITIONS or not 1 <= minimum <= replicas <= 9:
        raise ValueError("invalid topic partition count, replication factor or minimum ISR")
    expected = {"cleanup.policy": "delete", "min.insync.replicas": str(minimum),
                "max.message.bytes": str(KAFKA_RECORD_LIMIT)}
    client = KafkaAdminClient(**kafka_options(), request_timeout_ms=12000)
    try:
        try:
            response = client.create_topics([NewTopic(name, partitions, replicas, topic_configs=expected)])
        except TopicAlreadyExistsError:
            pass  # Inspect the existing topic below before accepting it.
        else:
            created = response.to_object().get("topic_errors", [])
            if (len(created) != 1 or created[0].get("topic") != name
                    or created[0].get("error_code") not in (0, TopicAlreadyExistsError.errno)):
                raise ValueError("broker rejected raw topic provisioning")
        deadline = time.monotonic() + 12
        while True:
            topics = client.describe_topics([name])
            metadata = topics[0] if len(topics) == 1 else {}
            if metadata.get("topic") == name and metadata.get("error_code") == 0:
                break
            if time.monotonic() >= deadline:
                raise ValueError("broker did not publish raw topic metadata")
            time.sleep(0.2)
        parts = metadata.get("partitions", [])
        if len(parts) != partitions or any(len(part.get("replicas", [])) != replicas for part in parts):
            raise ValueError("existing raw topic partition count or replication factor differs")
        resources = client.describe_configs([ConfigResource(ConfigResourceType.TOPIC, name, expected)])[0].to_object()["resources"]
        resource = resources[0] if len(resources) == 1 else {}
        config = {entry["config_names"]: entry["config_value"] for entry in resource.get("config_entries", [])}
        if resource.get("error_code") != 0 or config != expected:
            raise ValueError("existing raw topic configuration differs")
    finally:
        client.close()
    return {"topic": name, "partitions": partitions, "replicas": replicas, "min_insync_replicas": minimum}


def main():
    from kafka.errors import KafkaError

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("provision", help="create or verify only the named Kafka intake topic")
    command.add_argument("--namespace", required=True)
    command.add_argument("--partitions", type=int, default=12)
    command.add_argument("--replicas", type=int, required=True)
    command.add_argument("--min-isr", type=int)
    command.add_argument("--store-id", type=int, help="Provision a per-store topic instead of the shared compatibility topic")
    args = parser.parse_args()
    try:
        result = provision(args.namespace, args.partitions, args.replicas, args.min_isr, store_id=args.store_id)
    except (dataflow.FlowError, ValueError) as error:
        parser.exit(1, f"Kafka intake provisioning failed: {error}\n")
    except (KafkaError, OSError) as error:
        parser.exit(1, f"Kafka intake provisioning failed: {type(error).__name__}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
