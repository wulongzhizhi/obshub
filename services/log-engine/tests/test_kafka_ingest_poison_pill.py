import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

try:
    import pymysql  # noqa: F401
    import sqlglot  # noqa: F401
except ImportError:
    mysql_stub = sys.modules.get("mysql_db") or types.ModuleType("mysql_db")
    if not hasattr(mysql_stub, "IntegrityError"):
        class _IntegrityError(Exception):
            pass

        mysql_stub.IntegrityError = _IntegrityError
    sys.modules["mysql_db"] = mysql_stub

if "kafka" not in sys.modules:
    kafka_pkg = types.ModuleType("kafka")
    kafka_structs = types.ModuleType("kafka.structs")
    kafka_errors = types.ModuleType("kafka.errors")

    class _OffsetAndMetadata:
        def __init__(self, offset, metadata, leader_epoch=-1):
            self.offset = offset
            self.metadata = metadata
            self.leader_epoch = leader_epoch

        def __eq__(self, other):
            return isinstance(other, _OffsetAndMetadata) and self.offset == other.offset

    class _TopicPartition:
        def __init__(self, topic, partition):
            self.topic = topic
            self.partition = partition

        def __hash__(self):
            return hash((self.topic, self.partition))

        def __eq__(self, other):
            return isinstance(other, _TopicPartition) and (self.topic, self.partition) == (other.topic, other.partition)

    class _OffsetOutOfRangeError(Exception):
        pass

    kafka_structs.OffsetAndMetadata = _OffsetAndMetadata
    kafka_structs.TopicPartition = _TopicPartition
    kafka_errors.OffsetOutOfRangeError = _OffsetOutOfRangeError
    kafka_pkg.structs = kafka_structs
    kafka_pkg.errors = kafka_errors
    sys.modules["kafka"] = kafka_pkg
    sys.modules["kafka.structs"] = kafka_structs
    sys.modules["kafka.errors"] = kafka_errors

import dataflow  # noqa: E402
import kafka_ingest  # noqa: E402
import logdata  # noqa: E402


NS = "rdflow-a61c1f421284bd83d5d8"
TOPIC = f"{NS}-intake-v1"


class _FakeMessage:
    def __init__(self, partition, offset, store_id, ts, receipt_id):
        self.topic = TOPIC
        self.partition = partition
        self.offset = offset
        self.key = str(store_id).encode("ascii")
        received_at = logdata.iso("2026-12-30T00:07:30Z")
        norm_ts, norm_level, norm_msg, norm_trace, fields_json, norm_bytes = logdata.clean_event(
            {"ts": ts, "level": "INFO", "message": "hello", "trace_id": "", "fields": {"service": "demo"}},
            None,
            set(),
            received_at,
        )
        payload = {
            "schema": kafka_ingest.WIRE_SCHEMA,
            "store_id": store_id,
            "receipt_id": receipt_id,
            "received_at": received_at,
            "sampled": 0,
            "filtered": 0,
            "events": [
                {
                    "ts": norm_ts,
                    "level": norm_level,
                    "message": norm_msg,
                    "trace_id": norm_trace,
                    "fields": json.loads(fields_json),
                    "bytes": norm_bytes,
                }
            ],
        }
        self.value = json.dumps(payload).encode()


class _FakeConsumer:
    def __init__(self):
        self.committed = []
        self.sought = []

    def commit(self, offsets):
        self.committed.append(dict(offsets))

    def seek(self, partition, offset):
        self.sought.append((partition, offset))


class _FakeStop:
    def __init__(self, max_waits=10):
        self.waits = []
        self._set = False
        self._max_waits = max_waits

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def wait(self, timeout):
        self.waits.append(timeout)
        if len(self.waits) >= self._max_waits:
            self._set = True


class TestKafkaIngestPoisonPill(unittest.TestCase):
    def _make_writer(self):
        writer = object.__new__(kafka_ingest.Writer)
        writer.namespace = NS
        writer.consumer = _FakeConsumer()
        writer.known = set()
        writer.receipts_ready = True
        writer.written_receipts = []
        writer.write_receipts = lambda receipts: (writer.written_receipts.extend(receipts), True)[1]
        return writer

    def test_bulk_apply_detailed_classifies_permanent_and_retryable(self):
        actions = [
            (f"{NS}-s8-2026-12-30", 1, 1, "put", {"ts": "2026-12-30T00:01:00Z"}),
            (f"{NS}-s8-2026-12-29", 2, 1, "put", {"ts": "2026-12-29T23:59:59Z"}),
            (f"{NS}-s8-2026-12-30", 3, 1, "put", {"ts": "2026-12-30T00:01:01Z"}),
            (f"{NS}-s8-2026-12-30", 4, 1, "put", {"ts": "2026-12-30T00:01:02Z"}),
        ]
        es_reply = {
            "items": [
                {"index": {"_index": actions[0][0], "_id": "1", "status": 201}},
                {
                    "index": {
                        "_index": actions[1][0],
                        "_id": "2",
                        "status": 403,
                        "error": {
                            "type": "cluster_block_exception",
                            "reason": "index blocked by: [FORBIDDEN/8/index write (api)];",
                        },
                    }
                },
                {
                    "index": {
                        "_index": actions[2][0],
                        "_id": "3",
                        "status": 400,
                        "error": {"type": "mapper_parsing_exception", "reason": "bad field type"},
                    }
                },
                {
                    "index": {
                        "_index": actions[3][0],
                        "_id": "4",
                        "status": 429,
                        "error": {"type": "es_rejected_execution_exception", "reason": "queue full"},
                    }
                },
            ]
        }
        with mock.patch.object(dataflow, "ensure_index"), mock.patch.object(dataflow, "es", return_value=es_reply):
            detailed = dataflow.bulk_apply_detailed(NS, None, actions, set(), allow_superseded=False)
            legacy = dataflow.bulk_apply(NS, None, actions, set(), allow_superseded=False)

        self.assertTrue(detailed[0]["ok"])
        self.assertFalse(detailed[0]["permanent"])

        self.assertFalse(detailed[1]["ok"])
        self.assertTrue(detailed[1]["permanent"])
        self.assertEqual(detailed[1]["status"], 403)
        self.assertEqual(detailed[1]["error_type"], "cluster_block_exception")

        self.assertFalse(detailed[2]["ok"])
        self.assertTrue(detailed[2]["permanent"])
        self.assertEqual(detailed[2]["status"], 400)

        self.assertFalse(detailed[3]["ok"])
        self.assertFalse(detailed[3]["permanent"])
        self.assertEqual(detailed[3]["status"], 429)

        self.assertEqual(legacy, [True, False, False, False])

    def test_consume_routes_403_readonly_poison_pill_to_deadletter_and_commits_all(self):
        from kafka.structs import TopicPartition

        writer = self._make_writer()
        tp0 = TopicPartition(TOPIC, 0)
        tp1 = TopicPartition(TOPIC, 1)
        fetched = {
            tp0: [_FakeMessage(0, 100, 8, "2026-12-29T23:59:59Z", "a" * 32)],
            tp1: [_FakeMessage(1, 200, 8, "2026-12-30T00:08:00Z", "b" * 32)],
        }
        calls = []

        def fake_bulk_detailed(ns, sid, actions, known, *, allow_superseded=True):
            calls.append((actions, allow_superseded))
            if len(calls) == 1:
                return [
                    {
                        "ok": False,
                        "permanent": True,
                        "status": 403,
                        "error_type": "cluster_block_exception",
                        "reason": "FORBIDDEN/8/index write (api)",
                        "index": actions[0][0],
                    },
                    {"ok": True, "permanent": False, "status": 201, "error_type": None, "reason": None, "index": actions[1][0]},
                ]
            return [{"ok": True, "permanent": False, "status": 201, "error_type": None, "reason": None, "index": actions[0][0]}]

        with mock.patch.object(kafka_ingest.runtime_mysql, "parity_enabled", return_value=False), \
             mock.patch.object(dataflow, "bulk_apply_detailed", side_effect=fake_bulk_detailed):
            writer.consume(fetched)

        self.assertEqual(len(calls), 2)
        dl_actions, dl_superseded = calls[1]
        self.assertTrue(dl_superseded)
        self.assertEqual(len(dl_actions), 1)
        self.assertEqual(dl_actions[0][0], kafka_ingest.deadletter_index(NS))
        self.assertIn("es_403:cluster_block_exception", dl_actions[0][4]["deadletter_reason"])
        self.assertEqual(dl_actions[0][4]["original_index"], f"{NS}-s8-2026-12-29")
        self.assertEqual(writer.consumer.sought, [])
        self.assertEqual(len(writer.consumer.committed), 1)
        self.assertIn(tp0, writer.consumer.committed[0])
        self.assertIn(tp1, writer.consumer.committed[0])

    def test_consume_isolates_retryable_503_to_failed_partition_only(self):
        from kafka.structs import TopicPartition

        writer = self._make_writer()
        tp0 = TopicPartition(TOPIC, 0)
        tp1 = TopicPartition(TOPIC, 1)
        fetched = {
            tp0: [_FakeMessage(0, 100, 8, "2026-12-30T00:08:00Z", "c" * 32)],
            tp1: [_FakeMessage(1, 200, 9, "2026-12-30T00:08:01Z", "d" * 32)],
        }

        def fake_bulk_detailed(ns, sid, actions, known, *, allow_superseded=True):
            return [
                {"ok": False, "permanent": False, "status": 503, "error_type": "unavailable", "reason": "es busy", "index": actions[0][0]},
                {"ok": True, "permanent": False, "status": 201, "error_type": None, "reason": None, "index": actions[1][0]},
            ]

        with mock.patch.object(kafka_ingest.runtime_mysql, "parity_enabled", return_value=False), \
             mock.patch.object(dataflow, "bulk_apply_detailed", side_effect=fake_bulk_detailed):
            with self.assertRaises(dataflow.FlowError) as ctx:
                writer.consume(fetched)

        self.assertIn("failed_partitions=1", str(ctx.exception))
        self.assertIn("status=503", str(ctx.exception))
        self.assertEqual(writer.consumer.sought, [(tp0, 100)])
        self.assertEqual(len(writer.consumer.committed), 1)
        self.assertEqual(list(writer.consumer.committed[0].keys()), [tp1])

    def test_consume_falls_back_to_retry_when_deadletter_write_fails(self):
        from kafka.structs import TopicPartition

        writer = self._make_writer()
        tp0 = TopicPartition(TOPIC, 0)
        fetched = {tp0: [_FakeMessage(0, 100, 8, "2026-12-29T23:59:59Z", "e" * 32)]}
        call_count = {"n": 0}

        def fake_bulk_detailed(ns, sid, actions, known, *, allow_superseded=True):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return [
                    {
                        "ok": False,
                        "permanent": True,
                        "status": 403,
                        "error_type": "cluster_block_exception",
                        "reason": "readonly",
                        "index": actions[0][0],
                    }
                ]
            raise dataflow.FlowError(503, "ES down during deadletter")

        with mock.patch.object(kafka_ingest.runtime_mysql, "parity_enabled", return_value=False), \
             mock.patch.object(dataflow, "bulk_apply_detailed", side_effect=fake_bulk_detailed):
            with self.assertRaises(dataflow.FlowError):
                writer.consume(fetched)

        self.assertEqual(writer.consumer.committed, [])
        self.assertEqual(writer.consumer.sought, [(tp0, 100)])

    def test_worker_loop_reuses_consumer_on_flow_error_with_backoff_and_reset(self):
        stop = _FakeStop(max_waits=10)
        created = []
        closed = []
        outcomes = [
            dataflow.FlowError(503, "es busy 1"),
            dataflow.FlowError(503, "es busy 2"),
            dataflow.FlowError(503, "es busy 3"),
            None,
            dataflow.FlowError(503, "es busy after recovery"),
        ]

        class _FakeWriter:
            def __init__(self, ns):
                created.append(ns)

            def cycle(self):
                if not outcomes:
                    stop.set()
                    return
                nxt = outcomes.pop(0)
                if nxt is not None:
                    raise nxt

            def close(self):
                closed.append(True)

        kafka_ingest._run_worker_loop(
            NS, lambda: (200, {}), stop, writer_factory=_FakeWriter, base_delay=2.0, max_delay=10.0
        )

        # FlowError 不应销毁重建 Consumer，只在 finally 中关闭 1 次
        self.assertEqual(len(created), 1)
        self.assertEqual(len(closed), 1)
        # 指数退避: 2s, 4s, 8s -> 成功后重置 -> 2s（含 <0.5s 抖动）
        self.assertEqual(len(stop.waits), 4)
        self.assertTrue(2.0 <= stop.waits[0] < 2.5)
        self.assertTrue(4.0 <= stop.waits[1] < 4.5)
        self.assertTrue(8.0 <= stop.waits[2] < 8.5)
        self.assertTrue(2.0 <= stop.waits[3] < 2.5)

    def test_worker_loop_recreates_consumer_on_non_flow_error(self):
        stop = _FakeStop(max_waits=5)
        created = []
        closed = []
        step = {"n": 0}

        class _FakeWriter:
            def __init__(self, ns):
                created.append(ns)

            def cycle(self):
                step["n"] += 1
                if step["n"] == 1:
                    raise RuntimeError("kafka connection reset")
                stop.set()

            def close(self):
                closed.append(True)

        kafka_ingest._run_worker_loop(
            NS, lambda: (200, {}), stop, writer_factory=_FakeWriter, base_delay=2.0, max_delay=10.0
        )

        # 非 FlowError 应关闭并重建 Consumer，最后 finally 再关闭第 2 个实例
        self.assertEqual(len(created), 2)
        self.assertEqual(len(closed), 2)


if __name__ == "__main__":
    unittest.main()
