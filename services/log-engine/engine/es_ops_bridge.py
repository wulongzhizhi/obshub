"""Elasticsearch query bridge for alert evaluation, operational summaries, and AI log analysis in Kafka mode."""
import datetime
import json
import os

import ai_reports
import dataflow
import lca_nginx_alert
import logdata
import pilot_search


def use_es():
    return os.environ.get("RD_INGEST_MODE") == "kafka"


def _utc_micro(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _search(db, index_path, body):
    try:
        resp = dataflow.es(
            "POST",
            index_path,
            body,
            params={
                "ignore_unavailable": "true",
                "allow_no_indices": "true",
                "allow_partial_search_results": "false",
            },
        )
        pilot_search.verify_response(resp)
        return resp
    except dataflow.FlowError as exc:
        import ops
        raise ops.Problem(exc.status, str(exc)) from exc


def _store_names(db, ids):
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return dict(db.execute(f"SELECT id, name FROM rdlog_stores WHERE id IN ({marks})", list(ids)).fetchall())


def _watermark(total, aggs):
    if not total:
        return 0
    max_id = int(aggs.get("max_id", {}).get("value") or 0)
    max_ts = int(aggs.get("max_ts", {}).get("value") or 0)
    if 0 < max_id < 2**52:
        return max_id
    return (max_ts << 10) | (int(total) & 0x3FF)


def _saved_search_clauses(db, rule, policy):
    import ops

    if not policy.get("saved_search_id"):
        return []
    owner = ops.job_owner(db, rule["owner_id"])
    if not owner:
        return None
    rec = ops.rows(db, "SELECT query_json FROM rdlog_saved WHERE id=? AND owner_id=?",
                   [policy["saved_search_id"], owner["id"]])
    if not rec:
        return None
    try:
        spec = json.loads(rec[0]["query_json"])
        if spec.get("store_id") and int(spec["store_id"]) != int(rule["store_id"]):
            return None
        return pilot_search.kafka_filters(spec)
    except (ValueError, TypeError, logdata.Problem):
        return None


def _build_filter_clause(item, index, runtime):
    field = item["field"]
    op = item["op"]
    val = item.get("value")
    is_custom = field.startswith("fields.")
    prop = field[7:] if is_custom else field

    if op == "exists":
        if is_custom:
            rt = f"yxl_rule_exists_{index}"
            runtime[rt] = {
                "type": "boolean",
                "script": {
                    "source": (
                        "def f = params['_source'].get('fields'); "
                        "if (f != null && f.containsKey(params.k) && f.get(params.k) != null) emit(true);"
                    ),
                    "params": {"k": prop},
                },
            }
            return {"term": {rt: True}}
        return {"exists": {"field": field}}

    if op == "contains":
        needle = pilot_search.literal_pattern(str(val))
        if field == "message":
            return pilot_search.message_contains_clause(str(val))
        rt = f"yxl_rule_str_{index}"
        runtime[rt] = {
            "type": "keyword",
            "script": {
                "source": (
                    "def v = params.custom ? (params['_source'].get('fields') != null ? "
                    "params['_source'].get('fields').get(params.k) : null) : params['_source'].get(params.k); "
                    "if (v != null) emit(v.toString());"
                ),
                "params": {"custom": is_custom, "k": prop},
            },
        }
        return {"regexp": {rt: {"value": needle, "flags": "NONE"}}}

    if op in ("gt", "lt"):
        rt = f"yxl_rule_num_{index}"
        runtime[rt] = {
            "type": "double",
            "script": {
                "source": (
                    "def v = params.custom ? (params['_source'].get('fields') != null ? "
                    "params['_source'].get('fields').get(params.k) : null) : params['_source'].get(params.k); "
                    "if (v instanceof Number) emit(v.doubleValue());"
                ),
                "params": {"custom": is_custom, "k": prop},
            },
        }
        return {"range": {rt: {op: float(val)}}}

    # op == "eq"
    if is_custom:
        rt = f"yxl_rule_eq_{index}"
        if isinstance(val, bool):
            runtime[rt] = {
                "type": "boolean",
                "script": {
                    "source": (
                        "def f = params['_source'].get('fields'); if (f == null) return; "
                        "def v = f.get(params.k); if (v instanceof Boolean) emit(v.booleanValue());"
                    ),
                    "params": {"k": prop},
                },
            }
            return {"term": {rt: val}}
        if isinstance(val, (int, float)):
            runtime[rt] = {
                "type": "double",
                "script": {
                    "source": (
                        "def f = params['_source'].get('fields'); if (f == null) return; "
                        "def v = f.get(params.k); if (v instanceof Number) emit(v.doubleValue());"
                    ),
                    "params": {"k": prop},
                },
            }
            return {"term": {rt: float(val)}}
        runtime[rt] = {
            "type": "keyword",
            "script": {
                "source": (
                    "def f = params['_source'].get('fields'); if (f == null) return; "
                    "def v = f.get(params.k); if (v instanceof String) emit(v);"
                ),
                "params": {"k": prop},
            },
        }
        return {"term": {rt: str(val)}}
    return {"term": {"message.keyword" if field == "message" else field: val}}


def evaluate_rule(db, rule, opts, policy, now):
    """Return (hit_count, newest_watermark, scrubbed_samples, raw_samples) from Elasticsearch."""
    import ops

    sid = rule["store_id"]
    base_filters = [
        {"term": {"store_id": sid}},
        {"range": {"ts.order": {"gte": ops.iso(now - rule["window_min"] * 60), "lte": ops.iso(now + 1)}}},
    ]
    if rule["level"] != "ANY":
        base_filters.append({"term": {"level": rule["level"]}})

    saved = _saved_search_clauses(db, rule, policy)
    if saved is None:
        return 0, 0, [], []
    base_filters.extend(saved)

    index_path = "/" + pilot_search.pattern(db, sid) + "/_search"
    runtime = {}

    if opts.get("profile") == lca_nginx_alert.PROFILE:
        runtime["yxl_nginx_5xx"] = {
            "type": "boolean",
            "script": {
                "source": (
                    "def f = params['_source'].get('fields'); if (f == null) return; "
                    "def v = f.get('status'); if (v == null) return; "
                    "if (v instanceof Number) { if (v.doubleValue() >= 500) emit(true); } "
                    "else if (v instanceof String && v.length() == 3 && v >= '500' && v <= '999') { emit(true); }"
                )
            },
        }
        in_scope = [*base_filters, {"term": {"yxl_nginx_5xx": True}}]
        err_clause = {"terms": {"level": ["ERROR", "FATAL"]}}
        kw_clauses = [
            pilot_search.message_contains_clause(kw)
            for kw in opts.get("keywords", [])
        ]
        kw_bool = {"bool": {"should": kw_clauses, "minimum_should_match": 1}} if kw_clauses else {"match_none": {}}
        probe = _search(
            db,
            index_path,
            {
                "size": 0,
                "runtime_mappings": runtime,
                "query": {"bool": {"filter": in_scope}},
                "aggs": {
                    "errors": {"filter": err_clause},
                    "keywords": {"filter": kw_bool},
                },
            },
        )
        aggs = probe.get("aggregations", {})
        err_n = aggs.get("errors", {}).get("doc_count", 0)
        kw_n = aggs.get("keywords", {}).get("doc_count", 0)
        groups = []
        if err_n > rule["threshold"]:
            groups.append(err_clause)
        if kw_n > opts.get("keyword_count_above", 5):
            groups.append(kw_bool)
        if not groups:
            return 0, 0, [], []
        final_query = {"bool": {"filter": [*in_scope, {"bool": {"should": groups, "minimum_should_match": 1}}]}}
        minimum = 1
    else:
        conditions = [
            pilot_search.message_contains_clause(kw)
            for kw in opts.get("keywords", [])
        ]
        for idx, item in enumerate(opts.get("filters", [])):
            conditions.append(_build_filter_clause(item, idx, runtime))
        if conditions:
            if opts.get("match_mode", "all") == "all":
                base_filters.extend(conditions)
            else:
                base_filters.append({"bool": {"should": conditions, "minimum_should_match": 1}})
        final_query = {"bool": {"filter": base_filters}}
        minimum = rule["threshold"]

    payload = {
        "size": 8,
        "track_total_hits": True,
        "sort": [{"ts.order": "desc"}, {"id": "desc"}],
        "query": final_query,
        "aggs": {
            "max_id": {"max": {"field": "id"}},
            "max_ts": {"max": {"field": "ts"}},
        },
    }
    if runtime:
        payload["runtime_mappings"] = runtime
    resp = _search(db, index_path, payload)
    hits_meta = resp.get("hits", {})
    total = int(hits_meta.get("total", {}).get("value", 0))
    newest = _watermark(total, resp.get("aggregations", {}))
    if total < minimum:
        return total, newest, [], []

    samples = []
    raw_samples = []
    for hit in hits_meta.get("hits", ()):
        src = hit["_source"]
        clean_msg = ops.scrub(src.get("message", ""), 360)
        samples.append({
            "id": src["id"],
            "ts": src["ts"],
            "level": src.get("level", "INFO"),
            "trace_id": src.get("trace_id", ""),
            "message": clean_msg,
        })
        raw_samples.append({
            "id": src["id"],
            "store_id": src["store_id"],
            "ts": src["ts"],
            "level": src.get("level", "INFO"),
            "trace_id": src.get("trace_id", ""),
            "message": clean_msg,
            "fields": {
                k: (v if isinstance(v, (int, float, bool)) or v is None else ops.scrub(v, 160))
                for k, v in (src.get("fields") or {}).items()
            },
        })
    return total, newest, samples, raw_samples


def event_summary(db, actor, since, until=None):
    import ops

    ids = dataflow.allowed(db, actor, {})
    if not ids:
        return {"logs": 0, "reporting_stores": 0, "errors": 0}
    bounds = {"gte": ops.iso(since)}
    if until is not None:
        bounds["lt"] = ops.iso(until + 1)
    resp = _search(
        db,
        "/" + dataflow.namespace(db) + "-s*/_search",
        {
            "size": 0,
            "track_total_hits": True,
            "query": {
                "bool": {
                    "filter": [
                        {"terms": {"store_id": ids}},
                        {"range": {"ts.order": bounds}},
                    ]
                }
            },
            "aggs": {
                "stores": {"cardinality": {"field": "store_id"}},
                "errors": {"filter": {"terms": {"level": ["ERROR", "FATAL", "CRITICAL"]}}},
            },
        },
    )
    total = int(resp.get("hits", {}).get("total", {}).get("value", 0))
    aggs = resp.get("aggregations", {})
    return {
        "logs": total,
        "reporting_stores": int(aggs.get("stores", {}).get("value", 0)),
        "errors": int(aggs.get("errors", {}).get("doc_count", 0)),
    }


def _evidence_for_allowed(db, mode, allowed, clause, scope_args, store_id, now, options, scrub):
    today = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
    first = today - datetime.timedelta(days=6)
    start = (now - 3600 if mode == "hour-errors"
             else datetime.datetime.combine(first, datetime.time.min, datetime.timezone.utc).timestamp())
    window_filter = {"range": {"ts.order": {"gte": _utc_micro(start), "lt": _utc_micro(now + 1)}}}
    index_path = "/" + dataflow.namespace(db) + "-s*/_search"
    used = set()
    if allowed:
        base_clauses = [{"terms": {"store_id": allowed}}, window_filter]
        if mode == "hour-errors":
            resp = _search(
                db,
                index_path,
                {
                    "size": 0,
                    "query": {"bool": {"filter": base_clauses}},
                    "aggs": {
                        "stores": {"terms": {"field": "store_id", "size": 1000}},
                        "errs": {
                            "filter": {"terms": {"level": ["ERROR", "FATAL"]}},
                            "aggs": (
                                {
                                    "sample": {
                                        "top_hits": {
                                            "size": options["max_rows"],
                                            "sort": [{"ts.order": "desc"}, {"id": "desc"}],
                                            "_source": ["id", "store_id", "ts", "level", "message"],
                                        }
                                    }
                                }
                                if options["max_steps"] > 1
                                else {}
                            ),
                        },
                    },
                },
            )
            aggs = resp.get("aggregations", {})
            used.update(int(b["key"]) for b in aggs.get("stores", {}).get("buckets", ()))
            err_agg = aggs.get("errs", {})
            err_count = int(err_agg.get("doc_count", 0))
            facts = {"window_hours": 1, "errors": err_count, "steps": 1}
            if options["max_steps"] > 1:
                records = []
                for hit in err_agg.get("sample", {}).get("hits", {}).get("hits", ()):
                    s = hit["_source"]
                    records.append({
                        "id": s["id"],
                        "store_id": s["store_id"],
                        "ts": s["ts"],
                        "level": s.get("level", "ERROR"),
                        "message": scrub(s.get("message", ""), 180),
                    })
                facts.update(steps=2, records=records)
        else:
            resp = _search(
                db,
                index_path,
                {
                    "size": 0,
                    "query": {"bool": {"filter": base_clauses}},
                    "aggs": {
                        "stores": {"terms": {"field": "store_id", "size": 1000}},
                        "days": {
                            "date_histogram": {
                                "field": "ts",
                                "calendar_interval": "day",
                                "format": "yyyy-MM-dd",
                                "min_doc_count": 1,
                            }
                        },
                    },
                },
            )
            aggs = resp.get("aggregations", {})
            used.update(int(b["key"]) for b in aggs.get("stores", {}).get("buckets", ()))
            counts_by_day = {b["key_as_string"]: int(b["doc_count"]) for b in aggs.get("days", {}).get("buckets", ())}
            days = [(first + datetime.timedelta(days=i)).isoformat() for i in range(7)]
            facts = {
                "calendar_days": 7,
                "timezone": "UTC",
                "daily": [{"day": d, "logs": counts_by_day.get(d, 0)} for d in days],
                "steps": 1,
            }
    else:
        if mode == "hour-errors":
            facts = {"window_hours": 1, "errors": 0, "steps": 2 if options["max_steps"] > 1 else 1}
            if options["max_steps"] > 1:
                facts["records"] = []
        else:
            days = [(first + datetime.timedelta(days=i)).isoformat() for i in range(7)]
            facts = {"calendar_days": 7, "timezone": "UTC", "daily": [{"day": d, "logs": 0} for d in days], "steps": 1}

    if mode == "weekly" and options["max_steps"] > 1:
        within = clause
        args = list(scope_args)
        if store_id is not None:
            within += " AND s.id=?"
            args.append(int(store_id))
        counts = list(
            db.execute(
                "SELECT s.id,s.name,count(*) AS alarms FROM ops_incidents i JOIN rdlog_stores s ON s.id=i.store_id "
                "WHERE " + within + " AND i.opened_at BETWEEN ? AND ? GROUP BY s.id,s.name ORDER BY alarms DESC,s.id",
                [*args, start, now],
            )
        )
        used.update(r["id"] for r in counts)
        facts.update(
            steps=2,
            alarm_sources=[dict(r) for r in counts[: options["max_groups"]]],
            alarm_total=sum(r["alarms"] for r in counts),
        )
    facts.update(window_start=_utc_micro(start), as_of=_utc_micro(now))
    return facts, sorted(used)


def evidence_from_clause(db, mode, clause, scope_args, store_id, now, options, scrub):
    where = clause
    args = list(scope_args)
    if store_id is not None:
        where += " AND s.id=?"
        args.append(int(store_id))
    allowed = [int(r[0]) for r in db.execute("SELECT s.id FROM rdlog_stores s WHERE " + where + " ORDER BY s.id", args)]
    return _evidence_for_allowed(db, mode, allowed, clause, scope_args, store_id, now, options, scrub)


def ai_log_facts(db, actor, mode, body, now, options, scrub):
    """Collect read-only AI log facts and contributing store IDs from Elasticsearch."""
    import ops

    spec = {"store_id": body["store_id"]} if body.get("store_id") not in (None, "") else {}
    if spec:
        sid = ops.integer(body, "store_id")
        ops.visible_object(db, "rdlog_stores", sid, actor)
        allowed = [sid]
    else:
        allowed = dataflow.allowed(db, actor, {})

    index_path = "/" + dataflow.namespace(db) + "-s*/_search"

    if mode in ("event", "redacted-event"):
        eid = ops.integer(body, "event_id")
        if not allowed:
            raise ops.Problem(404, "not_found")
        resp = _search(
            db,
            index_path,
            {
                "size": 1,
                "query": {"bool": {"filter": [{"terms": {"store_id": allowed}}, {"term": {"id": eid}}]}},
            },
        )
        hits = resp.get("hits", {}).get("hits", [])
        if not hits:
            raise ops.Problem(404, "not_found")
        src = hits[0]["_source"]
        source_stores = [src["store_id"]]
        fields = src.get("fields") or {}
        if mode == "redacted-event":
            try:
                return ai_reports.redacted_http_event(fields), source_stores
            except ValueError as exc:
                raise ops.Problem(422, "http_status_required") from exc
        names = _store_names(db, source_stores)
        facts = {
            "id": src["id"],
            "store_id": src["store_id"],
            "store": names.get(src["store_id"], ""),
            "ts": src["ts"],
            "level": src.get("level", "INFO"),
            "message": scrub(src.get("message", ""), 512),
            "trace_id": src.get("trace_id", ""),
            "fields": {k: scrub(v, 80) for k, v in fields.items() if k in ("component", "hostname", "host", "service", "status", "source")},
        }
        return facts, source_stores

    if mode in ("hour-errors", "weekly"):
        clause, scope_args = ops.scope(actor, "s")
        return _evidence_for_allowed(
            db, mode, allowed, clause, scope_args, allowed[0] if spec else None, now, options, scrub
        )

    # daily or top-sources
    if not allowed:
        return {"window_hours": 24, "logs": 0, "stores": 0, "errors": 0, "buckets": []}, []

    payload = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "filter": [
                    {"terms": {"store_id": allowed}},
                    {"range": {"ts.order": {"gte": ops.iso(now - 86400), "lte": ops.iso(now + 1)}}},
                ]
            }
        },
        "aggs": {
            "stores": {"terms": {"field": "store_id", "size": 1000}},
            "errors": {"filter": {"terms": {"level": ["ERROR", "FATAL"]}}},
        },
    }
    if mode == "top-sources":
        payload["runtime_mappings"] = {
            "yxl_ai_source": {
                "type": "keyword",
                "script": {
                    "source": (
                        "def f = params['_source'].get('fields'); "
                        "if (f != null) { "
                        "  for (def k : ['service', 'source', 'host', 'source_path']) { "
                        "    def v = f.get(k); "
                        "    if (v != null && v.toString().length() > 0) { emit(v.toString()); return; } "
                        "  } "
                        "} "
                        "emit('(未标注)');"
                    )
                },
            }
        }
        payload["aggs"]["buckets"] = {"terms": {"field": "yxl_ai_source", "size": options["max_groups"]}}
    else:
        payload["aggs"]["buckets"] = {"terms": {"field": "level", "size": options["max_groups"]}}

    resp = _search(db, index_path, payload)
    total = int(resp.get("hits", {}).get("total", {}).get("value", 0))
    aggs = resp.get("aggregations", {})
    store_buckets = aggs.get("stores", {}).get("buckets", ())
    source_stores = sorted(int(b["key"]) for b in store_buckets)
    err_count = int(aggs.get("errors", {}).get("doc_count", 0))
    raw_buckets = aggs.get("buckets", {}).get("buckets", ())
    if mode == "top-sources":
        buckets = [{"source": scrub(b["key"], 100), "logs": int(b["doc_count"])} for b in raw_buckets]
        buckets.sort(key=lambda r: (-r["logs"], r["source"]))
    else:
        buckets = [{"level": str(b["key"]), "logs": int(b["doc_count"])} for b in raw_buckets]
        buckets.sort(key=lambda r: (-r["logs"], r["level"]))
    return {
        "window_hours": 24,
        "logs": total,
        "stores": len(source_stores),
        "errors": err_count,
        "buckets": buckets,
    }, source_stores
