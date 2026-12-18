"""Repair a bounded pilot mirror using its authoritative, read-only source. Dry run by default."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3

SOURCE_ID = "wuyz_pilot_source_id"
SOURCE_STORE = "wuyz_pilot_source_store"
RUN = "wuyz_pilot_run"


def repair(source, dest, source_store, store, run, apply=False):
    """Only clear traces proven empty by the original event and tied to this event's receipt."""
    if not run or source_store < 1 or store < 1:
        raise ValueError("Provide the explicit source store, destination store and mirror run")
    stats = Counter()
    last_id = 0
    ceiling = dest.execute("SELECT coalesce(max(id),0) FROM rdlog_events WHERE store_id=?", (store,)).fetchone()[0]
    while last_id < ceiling:
        with dest:
            # Serialize verification with the correction; commit each page to bound write lock time.
            dest.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            events = dest.execute(
                "SELECT id, ts, level, message, trace_id, fields_json FROM rdlog_events "
                "WHERE store_id=? AND id>? AND id<=? ORDER BY id LIMIT 100", (store,last_id,ceiling)
            ).fetchall()
            if not events:
                break
            for eid, ts, level, msg, trace, encoded in events:
                fields = json.loads(encoded)
                if fields.pop(RUN,None) != run or fields.pop(SOURCE_STORE,None) != source_store:
                    continue
                src_id = fields.pop(SOURCE_ID,None)
                stats["in_scope"] += 1
                if not trace:
                    stats["already_empty"] += 1
                    continue
                if type(src_id) is not int or src_id <= 0:
                    stats["unproven"] += 1
                    continue
                row = source.execute("SELECT ts,level,message,trace_id,fields_json FROM rdlog_events "
                                     "WHERE store_id=? AND id=?", (source_store,src_id)).fetchone()
                if row is None or tuple(row[:3]) != (ts,level,msg) or json.loads(row[4]) != fields:
                    stats["unproven"] += 1
                    continue
                if row[3]:
                    stats["source_nonempty" if row[3] == trace else "unproven"] += 1
                    continue
                linked = dest.execute("SELECT 1 FROM rdlog_receipt_events WHERE trace=? AND event_id=? "
                                      "AND store_id=? AND day=?", (trace,eid,store,ts[:10])).fetchone()
                if not linked:
                    stats["unproven"] += 1
                    continue
                stats["proven_empty"] += 1
                if apply:
                    # Use the normal event trigger so the correction also reaches Kafka and ES.
                    dest.execute("UPDATE rdlog_events SET trace_id='' WHERE store_id=? AND id=?", (store,eid))
                    stats["updated"] += 1
            last_id = events[-1][0]
    return dict(stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, required=True)
    parser.add_argument("--candidate-db", type=Path, required=True)
    parser.add_argument("--source-store", type=int, required=True)
    parser.add_argument("--store", type=int, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.source_db.samefile(args.candidate_db):
        parser.error("Source and candidate must be different database files")
    src = sqlite3.connect(args.source_db.resolve().as_uri()+"?mode=ro", uri=True)
    dest = sqlite3.connect(args.candidate_db.resolve().as_uri()+("?mode=rw" if args.apply else "?mode=ro"), uri=True)
    try:
        # Keep the authoritative source comparison consistent for the full pass.
        src.execute("BEGIN")
        if args.apply:
            names = {r[0] for r in dest.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            if not {"rdflow_enqueue_update", "rdflow_freeze_event"} <= names:
                parser.error("Candidate must have full-message transfer triggers before updating")
            if not dest.execute("SELECT 1 FROM rdflow_full_stores WHERE sid=?", (args.store,)).fetchone():
                parser.error("Candidate store must have full-message transfer enabled")
        print(json.dumps(repair(src, dest, args.source_store, args.store, args.run, args.apply), sort_keys=True))
    finally:
        src.close()
        dest.close()


if __name__ == "__main__":
    main()
