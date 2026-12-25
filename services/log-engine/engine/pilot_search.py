"""Per-store read-side cutover from authoritative database rows to indexed documents."""
import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
from heapq import nsmallest
from itertools import groupby
import json
import os
import time

import dataflow
import logdata

TABLE = "rd_search_pilots"
DOC_KEYS = ("id", "store_id", "ts", "level", "message", "trace_id", "fields", "bytes")
SCHEMA = """CREATE TABLE IF NOT EXISTS rd_search_pilots(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id), mode TEXT NOT NULL
 CHECK(mode IN ('shadow','es')))"""


def literal_pattern(text):
    # Preserve ASCII case folding on the indexed migration path and escape Lucene operators.
    specials = set('.?+*|{}[]()"\\')
    parts = []
    for ch in text:
        if ch.isascii() and ch.isalpha():
            parts.append("[" + ch.lower() + ch.upper() + "]")
        else:
            parts.append(("\\" if ch in specials else "") + ch)
    return ".*" + "".join(parts) + ".*"


def verify_response(resp):
    if resp.get("timed_out") or resp.get("_shards", {}).get("failed", 0):
        raise dataflow.FlowError(503, "ES 查询未获得全部分片回执")


def pattern(db, sid):
    return dataflow.topic(dataflow.namespace(db), sid) + "-*"


@contextlib.contextmanager
def point_in_time(db, sid=None, *, allow_empty=False, keep_alive="1m"):
    index = pattern(db, sid) if sid is not None else dataflow.namespace(db) + "-s*"
    options = {"keep_alive": keep_alive}
    if allow_empty:
        options.update(ignore_unavailable="true", allow_no_indices="true")
    opened = dataflow.es("POST", "/" + index + "/_pit", params=options)
    handle = {"id": opened["id"], "keep_alive": keep_alive}
    try:
        verify_response(opened)
        yield handle
    finally:
        try:
            dataflow.es("DELETE", "/_pit", {"id": handle["id"]})
        except dataflow.FlowError:
            pass  # ES expires the resource after keep_alive.


def page_search(pit, body):
    res = dataflow.es("POST", "/_search", dict(body, pit=pit), params={"allow_partial_search_results": "false"})
    verify_response(res)
    if res.get("pit_id"):
        pit["id"] = res["pit_id"]
    return res["hits"]


def message_contains_clause(needle, *, case_insensitive=False):
    # 优化（yxl-0.018-ha-rc.1）：当 RD_ES_MESSAGE_WILDCARD=0 关闭 wildcard 子索引时，自动回退至 message text 的 match_phrase 检索
    if dataflow.message_wildcard_enabled():
        spec = {"value": literal_pattern(needle), "flags": "NONE"}
        if case_insensitive:
            spec["case_insensitive"] = True
        return {"regexp": {"message.substring": spec}}
    return {"match_phrase": {"message": {"query": needle}}}


def content_query(sid, data):
    cond = [{"term": {"store_id": sid}}] if sid is not None else []
    if data.get("q"):
        needle = logdata.text_field(data["q"], "检索文本", 2048)
        # 优化（yxl-0.014-ha-rc.1 / yxl-0.018-ha-rc.1）：关键词检索支持忽略大小写并适配非 wildcard 精简索引
        cond.append(message_contains_clause(needle, case_insensitive=True))
    for k in ("level", "trace_id"):
        if data.get(k):
            v = logdata.text_field(data[k], k, 256)
            cond.append({"term": {k: v.upper() if k == "level" else v}})
    bounds = {op: logdata.iso(data[k]) for k, op in (("start","gte"), ("end","lte")) if data.get(k)}
    if bounds:
        # 使用 date BKD 树字段 ts 做范围过滤（替代 keyword 字段 ts.order），大幅加速时间窗检索与直方图
        cond.append({"range": {"ts": bounds}})
    return {"bool": {"filter": cond}}


def es_read(db, actor, data, max_limit, oldest):
    store = logdata.visible_store(db, actor, data["store_id"])
    sid = store["id"]
    limit = logdata.integer(data.get("limit", 100), "limit", 1, max_limit)
    offset = logdata.integer(data.get("offset", 0), "offset", 0, 10_000_000)
    direction = "asc" if oldest else "desc"
    query = {"query": content_query(sid, data), "track_total_hits": True,
             "sort": [{"ts.order": direction}, {"id": direction}]}
    if offset + limit <= 10000:
        response = dataflow.es("POST", "/" + pattern(db, sid) + "/_search",
                               dict(query, size=limit, **{"from": offset}),
                               params={"allow_partial_search_results": "false"})
        verify_response(response)
        hits = response["hits"]
    else:
        with point_in_time(db, sid) as pit:
            # Skip lightweight sort keys using PIT+search_after so high offsets still work.
            left = offset
            while left:
                step = min(left, 1000)
                part = page_search(pit, dict(query, size=step, _source=False))
                if len(part["hits"]) < step:
                    return {"total": part["total"]["value"], "items": [], "limit": limit, "offset": offset}
                query["search_after"] = part["hits"][-1]["sort"]
                left -= step
            hits = page_search(pit, dict(query, size=limit))
    defs = logdata.derived_defs(db, actor)
    items = []
    for hit in hits["hits"]:
        obj = {k: hit["_source"][k] for k in DOC_KEYS}
        if obj["store_id"] != sid:
            raise dataflow.FlowError(503, "ES 来源库不匹配")
        obj["fields_json"] = json.dumps(obj.pop("fields"), ensure_ascii=False)
        obj["store_name"] = store["name"]
        items.append(logdata.event_obj(obj, defs))
    return {"total": hits["total"]["value"], "items": items, "limit": limit, "offset": offset}


def elastic_expression(node):
    kind, *items = node
    if kind in ("and", "or"):
        clauses = [elastic_expression(child) for child in items[0]]
        if kind == "and":
            return {"bool": {"filter": clauses}}
        return {"bool": {"should": clauses, "minimum_should_match": 1}}
    if kind == "not":
        return {"bool": {"must_not": [elastic_expression(items[0])]}}
    field = items[0]
    numeric = field in ("id", "store_id", "bytes")
    key = {"message": "message.substring", "ts": "ts.order"}.get(field, field)
    if kind == "exists":
        return {"exists": {"field": key}}
    if kind == "contains":
        if field == "message":
            return message_contains_clause(items[1])
        return {"regexp": {key: {"value": literal_pattern(items[1]), "flags": "NONE"}}}
    if kind == "compare":
        op, value = items[1:]
        if field.startswith("fields.") and op != "=":
            logdata.fail("自定义字段仅支持等值、存在与前缀筛选", 409)
        if numeric and isinstance(value, str):
            logdata.fail("数值字段需要数值")
        if field == "ts":
            value = logdata.iso(value)
        if op != "=":
            return {"range": {key: {{">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}[op]: value}}}
        return {"term": {key: value}}
    value = items[1]
    if numeric:
        if kind == "prefix":
            logdata.fail("数值字段只支持等值与数值范围")
        return {"term": {key: logdata.integer(value, field, 0)}}
    if field in ("ts", "level"):
        value = logdata.iso(value) if field == "ts" and kind == "term" else value.upper() if field == "level" else value
    if kind == "prefix":
        return {"prefix": {key: {"value": value}}}
    return {"term": {key: value}}


def kafka_filters(data):
    clauses = content_query(None, data)["bool"]["filter"]
    if data.get("query_string"):
        clauses.append(elastic_expression(logdata.text_expression(data["query_string"])))
    filters = data.get("filters", [])
    if not isinstance(filters, list) or len(filters) > 24:
        logdata.fail("filters 须为最多 24 个条件的数组")
    for item in filters:
        if not isinstance(item, dict):
            logdata.fail("过滤条件须为对象")
        field, op, value = item.get("field"), item.get("op"), item.get("value")
        if op == "eq" and field in ("id", "store_id", "bytes"):
            clauses.append({"term": {field: logdata.integer(value, field, 0)}})
        elif op in ("eq", "ne", "exists", "gt", "gte", "lt", "lte", "contains"):
            logdata.expr(field)
            if op == "exists":
                node = ("exists", field)
            elif op == "contains" and field == "message":
                node = ("contains", field, logdata.text_field(value, field, 2048))
            elif op == "contains":
                logdata.fail("自定义字段请使用等值或存在筛选", 409)
            else:
                if not isinstance(value, (str, int, float)):
                    logdata.fail("过滤值须为字符串或有效数值")
                operators = {"eq": "=", "ne": "=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
                node = ("compare", field, operators[op], value)
                if op == "ne":
                    node = ("and", [("exists", field), ("not", node)])
            clauses.append(elastic_expression(node))
        else:
            logdata.fail("此过滤条件请使用 Elasticsearch DSL", 409)
    return clauses


def _scoped_index_path(ns, ids, data):
    store_pat = f"-s{ids[0]}" if ids and len(ids) == 1 else "-s*"
    start, end = data.get("start"), data.get("end")
    if start and end:
        try:
            d0 = datetime.fromisoformat(logdata.iso(start).replace("Z", "+00:00")).date()
            d1 = datetime.fromisoformat(logdata.iso(end).replace("Z", "+00:00")).date()
            if 0 <= (d1 - d0).days <= 14:
                days = [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]
                return "/" + ",".join(f"{ns}{store_pat}-{d}" for d in days) + "/_search"
        except Exception:
            pass
    return f"/{ns}{store_pat}-*/_search"


def scoped_documents(db, actor, data, body, selection=None, *, pit=None, allow_partial=False):
    ids = dataflow.allowed(db, actor, data) if selection is None else selection
    clauses = [{"terms": {"store_id": ids}}, *kafka_filters(data)] if ids else None
    query = {"bool": {"filter": clauses}} if clauses else {"match_none": {}}
    options = {"allow_partial_search_results": "true" if allow_partial else "false"}
    if pit is None:
        # 按日志库与查询时间范围精准裁剪 ES 索引，避免无关库与历史日期分片扇出
        path = _scoped_index_path(dataflow.namespace(db), ids, data)
        options.update(ignore_unavailable="true", allow_no_indices="true")
    else:
        path = "/_search"
        body = dict(body, pit=pit)
    try:
        response = dataflow.es("POST", path, dict(body, query=query), params=options)
        if pit is not None and response.get("pit_id"):
            pit["id"] = response["pit_id"]
        if not allow_partial:
            verify_response(response)
        return response
    except dataflow.FlowError as exc:
        logdata.fail(str(exc), exc.status)


def kafka_read(db, actor, data, max_limit, oldest):
    limit = logdata.integer(data.get("limit", 100), "limit", 1, max_limit)
    offset = logdata.integer(data.get("offset", 0), "offset", 0, 10_000_000)
    if offset + limit > 10000:
        logdata.fail("Kafka 直写检索最多分页至 10000 条，请缩小时间范围", 400)
    direction = "asc" if oldest else "desc"
    selection = dataflow.allowed(db, actor, data)
    if not selection:
        return {"total": 0, "items": [], "limit": limit, "offset": offset, "query_backend": "elasticsearch"}
    # 使用 ts + id 双字段排序，避免同一毫秒内大量并发日志在分页时出现顺序抖动或跨页重复
    result = scoped_documents(db, actor, data, {
        "track_total_hits": 10000, "sort": [{"ts": direction}, {"id": direction}],
        "size": limit, "from": offset,
    }, selection)["hits"]
    definitions = logdata.derived_defs(db, actor)
    scope, params = logdata.scope_clause(actor)
    names = dict(db.execute("SELECT s.id,s.name FROM rdlog_stores s WHERE " + scope, params))
    items = []
    for hit in result["hits"]:
        doc = {key: hit["_source"][key] for key in DOC_KEYS}
        if doc["store_id"] not in names:
            logdata.fail("ES 来源库不匹配", 503)
        doc["store_name"] = names[doc["store_id"]]
        doc["fields_json"] = json.dumps(doc.pop("fields"), ensure_ascii=False)
        items.append(logdata.event_obj(doc, definitions))
    return {"total": result["total"]["value"], "total_relation": result["total"].get("relation", "eq"),
            "items": items, "limit": limit, "offset": offset, "query_backend": "elasticsearch"}


def kafka_export_iter(db, actor, data, limit, *, oldest=False, include_fields=True, batch_size=1000):
    """优化（yxl-0.021-ha-rc.1）：基于 ES PIT + search_after 分批流式拉取导出数据，裁剪 _source 并关闭精确总数统计。"""
    selection = dataflow.allowed(db, actor, data)
    if not selection:
        return
    direction = "asc" if oldest else "desc"
    definitions = logdata.derived_defs(db, actor) if include_fields else []
    scope, params = logdata.scope_clause(actor)
    names = dict(db.execute("SELECT s.id,s.name FROM rdlog_stores s WHERE " + scope, params))
    source_fields = ["id", "store_id", "ts", "level", "message", "trace_id"]
    if include_fields:
        source_fields.append("fields")
    sid = selection[0] if len(selection) == 1 else None
    remaining = int(limit)
    search_after = None
    with point_in_time(db, sid, allow_empty=True, keep_alive="2m") as pit:
        while remaining > 0:
            step = min(batch_size, remaining)
            body = {
                "size": step,
                "track_total_hits": False,
                "_source": source_fields,
                "sort": [{"ts": direction}, {"id": direction}],
            }
            if search_after is not None:
                body["search_after"] = search_after
            hits = scoped_documents(db, actor, data, body, selection, pit=pit)["hits"]["hits"]
            if not hits:
                break
            for hit in hits:
                src = hit.get("_source") or {}
                store_id = src.get("store_id")
                if store_id not in names:
                    logdata.fail("ES 来源库不匹配", 503)
                doc = {
                    "id": src.get("id", ""),
                    "store_id": store_id,
                    "ts": src.get("ts", ""),
                    "level": src.get("level", ""),
                    "message": src.get("message", ""),
                    "trace_id": src.get("trace_id", ""),
                    "bytes": src.get("bytes", 0),
                    "store_name": names[store_id],
                    "fields_json": json.dumps(src.get("fields") or {}, ensure_ascii=False) if include_fields else "{}",
                }
                yield logdata.event_obj(doc, definitions) if include_fields else {
                    "id": doc["id"],
                    "store_id": store_id,
                    "store_name": doc["store_name"],
                    "ts": doc["ts"],
                    "level": doc["level"],
                    "message": doc["message"],
                    "trace_id": doc["trace_id"],
                    "fields": {},
                }
            remaining -= len(hits)
            search_after = hits[-1]["sort"]
            if len(hits) < step:
                break
            time.sleep(0.01)


def indexed_histogram(db, actor, data, bucket):
    # 优化（yxl-0.019-ha-rc.1）：直方图支持 IANA time_zone 分桶（默认 Asia/Shanghai），返回毫秒 ts 并在有起止时间且桶数可控时补齐空桶
    tz_name, zone = logdata.resolve_timezone(data.get("tz"))
    hist_agg = {
        "field": "ts",
        "calendar_interval": bucket,
        "time_zone": tz_name,
        "min_doc_count": 1,
        "order": {"_key": "desc"},
    }
    bounds = logdata.histogram_bounds(data, bucket)
    if bounds is not None:
        hist_agg["min_doc_count"] = 0
        hist_agg["extended_bounds"] = {
            "min": int(bounds[0].timestamp() * 1000),
            "max": int(bounds[1].timestamp() * 1000),
        }
    result = scoped_documents(db, actor, data, {
        "size": 0,
        "track_total_hits": False,
        "aggs": {"recent": {"date_histogram": hist_agg}},
    })
    buckets = result.get("aggregations", {}).get("recent", {}).get("buckets", [])[:750]
    fmt = {"minute": "%Y-%m-%dT%H:%M", "hour": "%Y-%m-%dT%H"}.get(bucket, "%Y-%m-%d")
    return {
        "bucket": bucket,
        "timezone": tz_name,
        "items": [
            {
                "label": datetime.fromtimestamp(entry["key"] / 1000, zone).strftime(fmt),
                "ts": int(entry["key"]),
                "count": entry["doc_count"],
            }
            for entry in reversed(buckets)
        ],
    }


_DOCVALUE_COUNT_FIELDS = frozenset({"level", "trace_id", "store_id", "id", "bytes", "ts"})


def _docvalue_field(field):
    return "ts.order" if field == "ts" else field


def _supports_docvalues_count(groups, metric, derived_names):
    if metric != "count" or not groups:
        return False
    for group in groups:
        if group in ("hour", "day") or group in _DOCVALUE_COUNT_FIELDS:
            continue
        if isinstance(group, str) and group.startswith("fields.") and group[7:] not in derived_names:
            continue
        return False
    return True


def _validate_aggregate_field(field, derived_names, *, numeric=False):
    logdata.expr(field)
    if field.startswith("fields."):
        if field[7:] in derived_names:
            logdata.fail("Elasticsearch 聚合请选用原始日志字段，派生字段支持在查询结果中查看", 409)
        return
    if numeric and field not in ("id", "store_id", "bytes"):
        logdata.fail("此聚合指标需要数值字段")
    if field == "message":
        logdata.fail("Elasticsearch 聚合请选用日志正文之外的字段", 409)


def aggregation_field(field, names, alias, derived_names, *, numeric=False):
    _validate_aggregate_field(field, derived_names, numeric=numeric)
    if field.startswith("fields."):
        script = (
            "def fields = params['_source'].get('fields'); if (fields == null) return; "
            "def value = fields.get(params.name); "
        )
        if numeric:
            script += "if (value instanceof Number) emit(value.doubleValue());"
        else:
            script += (
                "if (value instanceof String) emit('s' + value); "
                "else if (value instanceof Number || value instanceof Boolean) emit('j' + value);"
            )
        names[alias] = {"type": "double" if numeric else "keyword",
                        "script": {"source": script, "params": {"name": field[7:]}}}
        return alias
    return _docvalue_field(field)


def aggregation_buckets(db, actor, data, selection, sources, payload, *, use_pit=True, allow_partial=False, deadline_sec=6.0):
    composite = {"size": 500, "sources": sources}
    aggs = {"composite": composite}
    if "aggs" in payload:
        aggs["aggs"] = payload["aggs"]
    body = dict(payload, aggs={"groups": aggs})
    deadline = time.monotonic() + deadline_sec
    single_store = selection[0] if len(selection) == 1 else None
    pit_cm = point_in_time(db, single_store, allow_empty=True) if use_pit else contextlib.nullcontext(None)
    with pit_cm as pit:
        while True:
            result = scoped_documents(db, actor, data, body, selection, pit=pit, allow_partial=allow_partial)
            page = result.get("aggregations", {}).get("groups", {})
            buckets = page.get("buckets", [])
            yield from buckets
            after = page.get("after_key")
            if not after or not buckets or len(buckets) < composite["size"]:
                return
            if after == composite.get("after") or time.monotonic() >= deadline:
                logdata.fail("聚合查询未在时限内完成，请缩小日志库或时间范围", 503)
            composite["after"] = after


def indexed_aggregate(db, actor, data):
    groups = data.get("group_by", [])
    if isinstance(groups, str):
        groups = [groups] if groups else []
    if not isinstance(groups, list) or len(groups) > 3 or any(not isinstance(x, str) for x in groups) or len(set(groups)) != len(groups):
        logdata.fail("group_by 支持最多三个不同的字段")
    metric = data.get("metric", "count")
    if metric not in ("count", "avg", "sum", "min", "max", "distinct"):
        logdata.fail("不支持的指标")
    limit = logdata.integer(data.get("limit", 100), "limit", 1, 500)
    metric_field = data.get("metric_field") if metric != "count" else None
    selection = dataflow.allowed(db, actor, data)
    derived_names = set()
    if selection and any(isinstance(field, str) and field.startswith("fields.") for field in [*groups, metric_field]):
        definitions = logdata.derived_defs(db, actor)
        derived_names = {entry["name"] for sid in selection for entry in definitions.get(sid, ())}
    for group in groups:
        if group not in ("hour", "day"):
            _validate_aggregate_field(group, derived_names)
    if metric != "count":
        _validate_aggregate_field(metric_field, derived_names, numeric=metric != "distinct")

    def value(count, statistics):
        if metric == "count":
            return count
        return statistics.get(metric) if statistics.get("count") else None

    if not selection:
        kafka_filters(data)
        items = [] if groups else [{"dimensions": {}, "value": 0 if metric in ("count", "distinct") else None, "count": 0}]
        return {"items": items, "metric": metric}

    agg_timeout = os.environ.get("RD_ES_LABEL_AGG_TIMEOUT", "10s")

    # 性能快路径 1：单字段 fields.* 的 count 分组，单次 terms 聚合按 _count desc 截断（~20ms）
    if metric == "count" and len(groups) == 1 and isinstance(groups[0], str) and groups[0].startswith("fields."):
        group_field = groups[0]
        fast_payload = {
            "size": 0,
            "track_total_hits": False,
            "timeout": agg_timeout,
            "aggs": {"groups": {"terms": {"field": group_field, "size": limit}}},
        }
        try:
            result = scoped_documents(db, actor, data, fast_payload, selection, allow_partial=True)
        except dataflow.FlowError as exc:
            logdata.fail(str(exc), exc.status)
        buckets = result.get("aggregations", {}).get("groups", {}).get("buckets", [])
        return {
            "items": [
                {"dimensions": {group_field: b["key"]}, "value": b["doc_count"], "count": b["doc_count"]}
                for b in buckets
            ],
            "metric": metric,
        }

    # 性能快路径 2：原生 doc_values count 聚合（支持单字段内置维度及最多 3 维交叉分组），跳过 Painless _source 脚本与 PIT
    use_docvalues = _supports_docvalues_count(groups, metric, derived_names)
    runtime = {}
    sources = []
    for idx, group in enumerate(groups):
        key = f"d{idx}"
        if group in ("hour", "day"):
            sources.append({key: {"date_histogram": {"field": "ts", "calendar_interval": group}}})
        elif use_docvalues:
            sources.append({key: {"terms": {"field": _docvalue_field(group), "missing_bucket": True}}})
        else:
            field = aggregation_field(group, runtime, f"yxl_aggregate_{key}", derived_names)
            sources.append({key: {"terms": {"field": field, "missing_bucket": True}}})

    if use_docvalues:
        payload = {"size": 0, "track_total_hits": False, "timeout": agg_timeout}
    else:
        payload = {"size": 0, "timeout": "3s"}
        if metric != "count":
            field = aggregation_field(metric_field, runtime, "yxl_aggregate_metric", derived_names, numeric=metric != "distinct")
            if metric == "distinct":
                sources.append({"metric": {"terms": {"field": field, "missing_bucket": True}}})
            else:
                payload["aggs"] = {"statistics": {"stats": {"field": field}}}
        if runtime:
            payload["runtime_mappings"] = runtime

    if not sources:
        result = scoped_documents(db, actor, data, dict(payload, track_total_hits=True), selection)
        count = result.get("hits", {}).get("total", {}).get("value", 0)
        statistics = result.get("aggregations", {}).get("statistics", {})
        return {"items": [{"dimensions": {}, "value": value(count, statistics), "count": count}], "metric": metric}

    def dimension(group, raw):
        if raw is None:
            return None
        if group in ("hour", "day"):
            fmt = "%Y-%m-%dT%H" if group == "hour" else "%Y-%m-%d"
            return datetime.fromtimestamp(raw / 1000, timezone.utc).strftime(fmt)
        if not use_docvalues and group.startswith("fields."):
            return raw[1:] if raw.startswith("s") else json.loads(raw[1:])
        return raw

    def matching_groups():
        buckets = aggregation_buckets(
            db, actor, data, selection, sources, payload,
            use_pit=not use_docvalues,
            allow_partial=use_docvalues,
            deadline_sec=12.0 if use_docvalues else 6.0,
        )
        for keys, group in groupby(buckets, key=lambda bucket: tuple(bucket["key"].get(f"d{i}") for i in range(len(groups)))):
            dimensions = {name: dimension(name, key) for name, key in zip(groups, keys)}
            if metric == "distinct":
                count = distinct = 0
                for bucket in group:
                    count += bucket["doc_count"]
                    distinct += bucket["key"].get("metric") is not None
                yield {"dimensions": dimensions, "value": distinct, "count": count}
            else:
                bucket = next(group)
                count = bucket["doc_count"]
                yield {"dimensions": dimensions, "value": value(count, bucket.get("statistics", {})), "count": count}

    def order(item):
        metric_value = item["value"]
        dims = tuple((0, "") if v is None else (1, v) if isinstance(v, (int, float)) else (2, v)
                     for v in item["dimensions"].values())
        return (metric_value is None, -(metric_value or 0), dims)

    try:
        items = nsmallest(limit, matching_groups(), key=order)
    except dataflow.FlowError as exc:
        logdata.fail(str(exc), exc.status)
    if not items and not groups:
        items = [{"dimensions": {}, "value": 0, "count": 0}]
    return {"items": items, "metric": metric}


def indexed_stats(db, actor, stores, start_day, end_day, *, today_bounds=None, time_zone=None):
    # 优化说明（yxl-0.011-ha-rc.1 / yxl-0.019-ha-rc.1）：
    # 1. track_total_hits=False 避免 ES 在仅需聚合结果时额外扫描计算总命中数；
    # 2. 将日期范围过滤由 keyword 字段 ts.order 改为 date BKD 树字段 ts；
    # 3. 支持通过 today_bounds 在同一次 ES 请求中顺带计算本地时区今日日志数，并支持 time_zone 按业务时区切分自然日趋势。
    if not stores:
        return ({}, {}, 0) if today_bounds is not None else ({}, {})
    ids = [store["store_id"] for store in stores]
    by_store = {str(sid): {"term": {"store_id": sid}} for sid in ids}
    day_hist = {"field": "ts", "calendar_interval": "day", "format": "yyyy-MM-dd", "min_doc_count": 1}
    if time_zone:
        day_hist["time_zone"] = time_zone
    aggs = {
        "stores": {"filters": {"filters": by_store}, "aggs": {
            "bytes": {"sum": {"field": "bytes"}}, "last": {"max": {"field": "ts"}},
        }},
        "recent": {"filter": {"range": {"ts": {"gte": start_day, "lt": end_day}}},
                   "aggs": {"days": {"date_histogram": day_hist}}},
    }
    if today_bounds is not None:
        aggs["today_local"] = {"filter": {"range": {"ts": {"gte": today_bounds[0], "lt": today_bounds[1]}}}}
    response = scoped_documents(db, actor, {}, {"size": 0, "track_total_hits": False, "aggs": aggs}, ids)
    if "aggregations" not in response and response.get("_shards", {}).get("total") == 0:
        return ({}, {}, 0) if today_bounds is not None else ({}, {})
    aggregations = response["aggregations"]
    metrics = aggregations["stores"]["buckets"]
    dates = {bucket["key_as_string"]: bucket["doc_count"]
             for bucket in aggregations["recent"]["days"]["buckets"]}
    if today_bounds is not None:
        return metrics, dates, aggregations["today_local"]["doc_count"]
    return metrics, dates


def routed_read(db, actor, data, max_limit, oldest, sql_read):
    if not data.get("store_id"):
        return sql_read(db, actor, data, max_limit, oldest)
    store = logdata.visible_store(db, actor, data["store_id"])
    backend = "mysql" if getattr(db, "dialect", None) == "mysql" else "sqlite"
    table_exists = (backend == "mysql" or
                    db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone())
    mode = db.execute("SELECT mode FROM rd_search_pilots WHERE store_id=?", (store["id"],)).fetchone() if table_exists else None
    if not mode:
        return sql_read(db, actor, data, max_limit, oldest)
    if data.get("q"):
        needle = logdata.text_field(data["q"], "检索文本", 2048)
        if len(literal_pattern(needle)) > 1000:
            return dict(sql_read(db, actor, data, max_limit, oldest), query_backend=backend + "-long-text")
    if data.get("query_string") or data.get("filters", []) != []:
        return dict(sql_read(db, actor, data, max_limit, oldest), query_backend=backend + "-advanced")
    try:
        result = es_read(db, actor, data, max_limit, oldest)
    except dataflow.FlowError as ex:
        if ex.status == 413:
            return dict(sql_read(db, actor, data, max_limit, oldest), query_backend=backend + "-large-page")
        if mode[0] == "shadow":
            return dict(sql_read(db, actor, data, max_limit, oldest), query_backend=backend + "-shadow", shadow_status="unavailable")
        raise logdata.Problem(ex.status, str(ex)) from ex
    if mode[0] == "es":
        return dict(result, query_backend="elasticsearch")
    authoritative = sql_read(db, actor, data, max_limit, oldest)
    return dict(authoritative, query_backend=backend + "-shadow", shadow_status="matched" if authoritative == result else "different")


def fingerprint(digest, doc):
    record = [doc[k] for k in DOC_KEYS]
    digest.update(json.dumps(record, sort_keys=True, allow_nan=False, ensure_ascii=True, separators=(",",":")).encode())
    digest.update(b"\n")


def compare_contents(db, sid):
    mappings = dataflow.es("GET", "/" + pattern(db, sid) + "/_mapping")
    if not mappings:
        raise ValueError("该库还没有候选 ES 索引")
    for m in mappings.values():
        props = m["mappings"]["properties"]
        wildcard_bad = dataflow.message_wildcard_enabled() and props["message"].get("fields", {}).get("substring", {}).get("type") != "wildcard"
        if wildcard_bad or props["ts"].get("fields", {}).get("order", {}).get("type") != "keyword":
            raise ValueError("历史索引需按新映射在独立命名空间重建")
    local = hashlib.sha256()
    external = hashlib.sha256()
    sql_count = 0
    for row in db.execute("SELECT * FROM rdlog_events WHERE store_id=? ORDER BY id", (sid,)):
        fingerprint(local, dataflow.doc(row)); sql_count += 1
    es_count = 0
    with point_in_time(db, sid) as pit:
        body = {"size": 200, "sort": [{"id": "asc"}], "query": {"term": {"store_id": sid}}}
        while True:
            try:
                hits = page_search(pit, body)["hits"]
            except dataflow.FlowError as exc:
                if exc.status != 413 or body["size"] == 1:
                    raise
                body["size"] = max(1, body["size"] // 2)
                continue
            for hit in hits:
                fingerprint(external, hit["_source"]); es_count += 1
            if len(hits) < body["size"]:
                break
            body["search_after"] = hits[-1]["sort"]
    backend = "mysql" if getattr(db, "dialect", None) == "mysql" else "sqlite"
    return {backend + "_count": sql_count, "es_count": es_count, backend + "_sha256": local.hexdigest(),
            "es_sha256": external.hexdigest(), "matched": (sql_count, local.digest()) == (es_count, external.digest())}


def configure(db, sid, mode):
    if db.in_transaction:
        raise ValueError("请使用独立空闲连接")
    if mode not in ("mysql","sqlite","shadow","es","check"):
        raise ValueError("未知查询模式")
    if getattr(db, "dialect", None) != "mysql":
        db.execute(SCHEMA)
    if not db.execute("SELECT 1 FROM rdlog_stores WHERE id=?", (sid,)).fetchone():
        raise ValueError("目标库不存在")
    if mode in ("mysql", "sqlite"):
        with db:
            db.execute("DELETE FROM rd_search_pilots WHERE store_id=?", (sid,))
        return {"store_id":sid, "mode":mode}
    if mode in ("check","es"):
        def generation():
            return db.execute("SELECT coalesce(max(seq), 0) FROM rdflow_outbox WHERE sid=?", (sid,)).fetchone()[0]

        db.execute("BEGIN")
        try:
            watermark = generation()
            result = compare_contents(db, sid)
        finally:
            db.rollback()
        if mode == "es":
            if not result["matched"] or not result["es_count"]:
                raise ValueError("全量内容未对齐，保持原查询模式")
            with db:
                # Only serialize the short promotion. An unrelated heartbeat or store write is harmless.
                db.execute("BEGIN IMMEDIATE")
                if generation() != watermark:
                    raise ValueError("对账期间目标库已更新，请在追平后重新校验")
                db.execute("INSERT OR REPLACE INTO rd_search_pilots VALUES(?,?)", (sid, mode))
        return dict(result, store_id=sid, mode=mode)
    with db:
        db.execute("INSERT OR REPLACE INTO rd_search_pilots VALUES(?,?)", (sid, mode))
    return {"store_id":sid, "mode":mode}


if __name__ == "__main__":
    import server

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=int, required=True)
    parser.add_argument("mode", choices=["mysql","shadow","es","check"])
    args = parser.parse_args()
    with contextlib.closing(server.connect()) as db:
        print(json.dumps(configure(db, args.store, args.mode)))
