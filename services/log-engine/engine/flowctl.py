#!/usr/bin/env python3
"""Enable immutable Kafka events for one store, or build fresh isolated ES indices from Kafka alone."""
import argparse
import contextlib
import json
import re
import time
import uuid

import dataflow
import flow_events
import flow_redaction
import legacy_endpoints
import server


def replay(namespace, store, target, *, timeout=90):
    from kafka import KafkaConsumer, TopicPartition

    if not re.fullmatch(r'rdflow-[0-9a-f]{20}', namespace) or not re.fullmatch(
        r'rdreplay-[0-9a-f]{20}', target
    ):
        raise ValueError('expected isolated source and destination namespaces')
    if type(store) is not int or store < 1:
        raise ValueError('invalid store')
    code, existing = dataflow.http_es(
        'GET',
        '/_cat/indices/' + dataflow.topic(target, store) + '-*',
        params={'format': 'json', 'h': 'index'},
    )
    if code != 200 or existing:
        raise ValueError('expected fresh empty replay destination')
    name = flow_events.name(namespace, store)
    known = set()
    consumer = KafkaConsumer(
        **legacy_endpoints.kafka_options(dataflow.BROKER),
        api_version=(2, 8),
        group_id=None,
        enable_auto_commit=False,
        allow_auto_create_topics=False
    )
    deadline = time.monotonic() + timeout
    try:
        if name not in consumer.topics():
            raise ValueError('no retained v2 topic for this store')
        parts = [TopicPartition(name, p) for p in sorted(consumer.partitions_for_topic(name) or [])]
        if not parts:
            raise ValueError('topic has no readable partitions')
        consumer.assign(parts)
        beginning = consumer.beginning_offsets(parts)
        end = consumer.end_offsets(parts)
        if any(beginning.values()):
            raise ValueError(
                'Kafka retention has removed the baseline; restore a compatible snapshot before replay'
            )
        done = beginning.copy()
        for tp in parts:
            consumer.seek(tp, 0)
        count = 0
        while any(done[p] < end[p] for p in parts):
            if time.monotonic() > deadline:
                raise TimeoutError('replay did not reach captured high-water marks')
            for tp, messages in consumer.poll(timeout_ms=350, max_records=120).items():
                actions = []
                for m in messages:
                    if m.offset >= end[tp]:
                        break
                    if m.offset != done[tp] + len(actions):
                        raise ValueError('noncontiguous Kafka history; restore a validated baseline')
                    obj = flow_events.validate(json.loads(m.value), namespace, store, m.key)
                    actions.append(
                        (target + obj['index_suffix'], obj['event_id'], obj['version'], obj['op'], obj['doc'])
                    )
                if actions:
                    if not all(dataflow.bulk_apply(target, store, actions, known)):
                        raise dataflow.FlowError(503, 'replay destination has unconfirmed items')
                    done[tp] = messages[len(actions) - 1].offset + 1
                    count += len(actions)
        if known:
            dataflow.es('POST', '/' + ','.join(sorted(known)) + '/_refresh')
        return {
            'store': store,
            'topic': name,
            'target_namespace': target,
            'indices': sorted(known),
            'operations': count,
            'end_offsets': {str(p.partition): off for p, off in end.items()},
        }
    finally:
        consumer.close(autocommit=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    en = sub.add_parser(
        'enable', help='capture baseline and all subsequent puts/deletes for one existing store'
    )
    en.add_argument('--store', type=int, required=True)
    mask = sub.add_parser(
        'redact', help='enable fixed credential redaction for ingress to a new, unused store'
    )
    mask.add_argument('--store', type=int, required=True)
    rr = sub.add_parser(
        'replay', help='rebuild into a fresh isolated index namespace from retained Kafka data'
    )
    rr.add_argument('--namespace', required=True)
    rr.add_argument('--store', type=int, required=True)
    rr.add_argument('--timeout', type=int, default=90)
    args = ap.parse_args()
    if args.command == 'redact':
        with contextlib.closing(server.connect()) as db:
            print(
                json.dumps(
                    {
                        'store': args.store,
                        'profile': 'credential-fields-v1',
                        'newly_enabled': flow_redaction.enable(db, args.store),
                    }
                )
            )
    elif args.command == 'enable':
        with contextlib.closing(server.connect()) as db:
            capture = flow_events.enable(db, args.store)
            print(
                json.dumps(
                    {
                        'store': args.store,
                        'baseline_records_added': capture,
                        'topic': flow_events.name(dataflow.namespace(db), args.store),
                    }
                )
            )
    else:
        target = 'rdreplay-' + uuid.uuid4().hex[:20]
        print(json.dumps(replay(args.namespace, args.store, target, timeout=args.timeout)))


if __name__ == '__main__':
    main()
