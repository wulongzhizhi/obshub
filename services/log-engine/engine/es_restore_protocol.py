"""Elasticsearch transport for restoring one owned native snapshot into staging."""

import logging
import re
import sys

import dataflow
import logdata


NAMESPACE = r"rdflow-[0-9a-f]{20}"
STORE = r"[1-9][0-9]{0,18}"
DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
SOURCE_INDEX = rf"{NAMESPACE}-s{STORE}-{DAY}(?:-p[0-9]{{6,19}})?"
STAGING_PREFIX = r"rdrestore-[0-9a-f]{32}-"
PAGE_SIZE = 32
KEEP_ALIVE = "1m"
DOCUMENT_KEYS = {"id", "store_id", "ts", "level", "message", "trace_id", "fields", "bytes"}


def check(condition, message, status=503):
    if not condition:
        raise dataflow.FlowError(status, message)


def request(*args, **kwargs):
    result = dataflow.es(*args, **kwargs)
    check(isinstance(result, dict), "Elasticsearch 原生恢复响应格式无效")
    return result


def matching_names(names, pattern):
    check(
        isinstance(names, (list, tuple)) and names
        and all(isinstance(name, str) and re.fullmatch(pattern, name) for name in names)
        and len(set(names)) == len(names),
        "原生快照的索引标识无效或超出日志库范围", 409,
    )
    return tuple(names)


def valid_store_id(sid):
    return type(sid) is int and 0 < sid < 2**63


def snapshot_owner(ns, name):
    check(isinstance(ns, str) and re.fullmatch(NAMESPACE, ns), "快照命名空间无效", 409)
    check(isinstance(name, str), "原生快照名称无效", 409)
    matched = re.fullmatch(rf"{ns}-s({STORE})-[0-9a-f]{{14}}", name)
    check(matched is not None and valid_store_id(int(matched[1])), "原生快照名称超出日志库范围", 409)
    return int(matched[1])


def source_names(ns, sid, names):
    return matching_names(names, rf"{dataflow.topic(ns, sid)}-{DAY}(?:-p[0-9]{{6,19}})?")


def manifest(ns, sid, snapshot):
    check(valid_store_id(sid) and snapshot_owner(ns, snapshot) == sid, "原生快照不属于该日志库", 404)
    result = request("GET", f"/_snapshot/{ns}-snap/{snapshot}")
    snapshots = result.get("snapshots")
    check(isinstance(snapshots, list) and len(snapshots) == 1 and isinstance(snapshots[0], dict),
          "Elasticsearch 未返回唯一原生快照")
    saved = snapshots[0]
    check(saved.get("snapshot") == snapshot and saved.get("state") == "SUCCESS",
          "原生快照不可恢复或身份不匹配", 409)
    return tuple(sorted(source_names(ns, sid, saved.get("indices"))))


def staging_indices(token, sources):
    check(isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token), "原生恢复任务标识无效", 409)
    names = matching_names(sources, SOURCE_INDEX)
    owner = "-".join(names[0].split("-", 3)[:3]) + "-"
    check(all(name.startswith(owner) for name in names), "原生快照索引来自多个日志库", 409)
    return tuple(f"rdrestore-{token}-{name}" for name in names)


def staging_scope(staged):
    names = matching_names(staged, STAGING_PREFIX + SOURCE_INDEX)
    prefix = names[0][:len("rdrestore-") + 32 + 1]
    owner = "-".join(names[0][len(prefix):].split("-", 3)[:3]) + "-"
    check(all(name.startswith(prefix + owner) for name in names), "原生恢复暂存范围不一致", 409)
    return names, prefix


def restore_request_body(sources, prefix):
    body = {
        "indices": ",".join(sources),
        "ignore_unavailable": False,
        "include_global_state": False,
        "rename_pattern": "^(.+)$",
        "rename_replacement": prefix + "$1",
        "index_settings": {"index.number_of_replicas": 0},
        "ignore_index_settings": ["index.lifecycle.*", "index.routing.allocation.*", "index.blocks.*"],
    }
    if dataflow.es_version_at_least(dataflow.SNAPSHOT_FEATURE_VERSION):
        body["feature_states"] = ["none"]
        body["include_aliases"] = False
    return body


def resolved_staging(staged, prefix):
    # This read-only selector is generated from the owned token. It keeps URL length
    # independent of the number of daily indexes in a snapshot.
    result = request("GET", "/_resolve/index/" + prefix + "*", params={
        "expand_wildcards": "all", "allow_no_indices": "true", "ignore_unavailable": "true",
    })
    entries = result.get("indices")
    check(isinstance(entries, list) and all(isinstance(item, dict) and isinstance(item.get("name"), str)
                                            for item in entries), "无法核对原生恢复暂存索引")
    present = {item["name"] for item in entries}
    check(len(present) == len(entries) and present <= set(staged)
          and not result.get("aliases") and not result.get("data_streams"),
          "原生恢复暂存范围存在未登记的索引或别名", 409)
    return present


def start(ns, snapshot, token, sources):
    sid = snapshot_owner(ns, snapshot)
    sources = source_names(ns, sid, sources)
    staged, prefix = staging_scope(staging_indices(token, sources))
    check(not resolved_staging(staged, prefix), "原生恢复暂存索引已经存在", 409)
    result = request("POST", f"/_snapshot/{ns}-snap/{snapshot}/_restore",
                     restore_request_body(sources, prefix), params={"wait_for_completion": "false"})
    check(result.get("accepted") is True, "Elasticsearch 未确认接受原生恢复请求")


def ready(staged):
    names, prefix = staging_scope(staged)
    if resolved_staging(names, prefix) != set(names):
        return False
    result = request("GET", "/_cluster/health/" + prefix + "*", params={
        "level": "indices", "expand_wildcards": "all",
    })
    observed = result.get("indices")
    check(isinstance(observed, dict) and set(observed) == set(names), "原生恢复分片结果不完整")
    check(type(result.get("timed_out")) is bool, "原生恢复分片状态无效")
    if result["timed_out"]:
        return False
    for details in observed.values():
        check(isinstance(details, dict) and type(details.get("number_of_shards")) is int
              and type(details.get("active_primary_shards")) is int
              and 0 <= details["active_primary_shards"] <= details["number_of_shards"]
              and details["number_of_shards"] > 0, "原生恢复主分片状态无效")
        if details["active_primary_shards"] != details["number_of_shards"]:
            return False
    return True


def complete_search(result, *, require_status=False):
    if require_status:
        check("timed_out" in result and "_shards" in result, "原生恢复查询缺少分片或超时状态")
    if "timed_out" in result:
        check(result["timed_out"] is False, "原生恢复查询超时，无法确认结果完整")
    if "_shards" in result:
        shards = result["_shards"]
        check(isinstance(shards, dict) and type(shards.get("failed")) is int and shards["failed"] == 0,
              "原生恢复查询未覆盖全部分片")


def snapshot_document(hit, names, sid, previous_id):
    check(isinstance(hit, dict) and isinstance(hit.get("_index"), str) and hit["_index"] in names,
          "原生恢复查询返回了暂存范围之外的索引")
    doc, order = hit.get("_source"), hit.get("sort")
    check(isinstance(doc, dict) and set(doc) == DOCUMENT_KEYS
          and type(doc["store_id"]) is int and doc["store_id"] == sid
          and valid_store_id(doc["id"]) and doc["id"] > previous_id and hit.get("_id") == str(doc["id"]),
          "原生快照的日志身份、日志库或顺序无效", 409)
    check(isinstance(order, list) and len(order) == 2 and all(type(value) is int for value in order)
          and order[0] == doc["id"], "原生恢复查询返回了无效续页位置")
    try:
        timestamp = logdata.iso(doc["ts"])
        message = logdata.text_field(doc["message"], "message", 131072, empty=True)
        trace = logdata.text_field(doc["trace_id"], "trace_id", 256, empty=True)
        fields = doc["fields"]
        check(isinstance(fields, dict), "原生快照的日志字段格式无效", 409)
        attrs = logdata.jdump({logdata.key_name(key): value for key, value in fields.items()})
        size = len(message.encode("utf-8")) + len(attrs.encode("utf-8"))
    except (logdata.Problem, UnicodeError, OverflowError):
        raise dataflow.FlowError(409, "原生快照的日志内容不符合存储格式") from None
    check(timestamp == doc["ts"] and isinstance(doc["level"], str) and doc["level"] in logdata.LEVELS
          and type(doc["bytes"]) is int and doc["bytes"] == size and size <= 131072,
          "原生快照的标准时间、级别或日志长度无效", 409)
    record = (doc["id"], timestamp, doc["level"], message, trace, attrs, size)
    return record, order


def documents(staged, sid):
    """Yield canonical stored rows while verifying the entire staging read."""
    names, prefix = staging_scope(staged)
    source_store = names[0][len(prefix):].split("-", 3)[2]
    check(valid_store_id(sid) and source_store == "s" + str(sid), "原生恢复来源日志库无效", 409)
    names = set(names)
    check(resolved_staging(names, prefix) == names, "原生恢复暂存索引尚未齐全")
    opened = request("POST", "/" + prefix + "*/_pit", params={"keep_alive": KEEP_ALIVE})
    pit = opened.get("id")
    check(isinstance(pit, str) and pit, "Elasticsearch 未返回原生恢复查询位置")
    page_size, count, total = PAGE_SIZE, 0, None
    previous_id, cursor = 0, None
    try:
        complete_search(opened)
        while True:
            query = {
                "pit": {"id": pit, "keep_alive": KEEP_ALIVE},
                "size": page_size,
                "sort": [{"id": "asc"}, {"_shard_doc": "asc"}],
                "track_total_hits": total is None,
                "query": {"match_all": {}},
            }
            if cursor is not None:
                query["search_after"] = cursor
            try:
                result = request("POST", "/_search", query, params={"allow_partial_search_results": "false"})
            except dataflow.FlowError as error:
                if error.status != 413 or page_size == 1:
                    raise
                page_size //= 2
                continue
            next_pit = result.get("pit_id", pit)
            check(isinstance(next_pit, str) and next_pit, "原生恢复查询返回了无效查询位置")
            pit = next_pit
            complete_search(result, require_status=True)
            hits = result.get("hits")
            check(isinstance(hits, dict) and isinstance(hits.get("hits"), list), "原生恢复查询结果格式无效")
            if total is None:
                coverage = hits.get("total")
                check(isinstance(coverage, dict) and coverage.get("relation") == "eq"
                      and type(coverage.get("value")) is int and coverage["value"] >= 0,
                      "原生恢复查询未返回确切日志总量")
                total = coverage["value"]
            page = hits["hits"]
            check(len(page) <= page_size and count + len(page) <= total and (page or count == total),
                  "原生恢复查询返回截断或超量的日志")
            for hit in page:
                record, cursor = snapshot_document(hit, names, sid, previous_id)
                previous_id = record[0]
                count += 1
                yield record
            if count == total:
                return
    finally:
        unwinding = sys.exc_info()[0] is not None
        try:
            request("DELETE", "/_pit", {"id": pit})
        except dataflow.FlowError:
            if not unwinding:
                raise
            logging.warning("Unable to release the native restore PIT; it expires within %s", KEEP_ALIVE)


def cleanup(staged):
    names, prefix = staging_scope(staged)
    state = request("GET", "/_cluster/state/customs", params={
        "filter_path": "restore.snapshots.indices,restore.snapshots.state",
    })
    restores = state.get("restore", {})
    check(isinstance(restores, dict) and isinstance(restores.get("snapshots", []), list),
          "无法确认原生恢复是否仍在执行")
    for entry in restores.get("snapshots", []):
        check(isinstance(entry, dict) and isinstance(entry.get("indices"), list)
              and all(isinstance(name, str) for name in entry["indices"]),
              "无法确认原生恢复范围")
        if set(entry["indices"]).intersection(names):
            current = entry.get("state")
            check(isinstance(current, str) and current in {"INIT", "STARTED", "SUCCESS", "FAILURE"},
                  "无法确认原生恢复状态")
            if current in {"INIT", "STARTED"}:
                return False
    present = resolved_staging(names, prefix)
    done = True
    for name in sorted(present):
        status, result = dataflow.http_es("DELETE", "/" + name)
        if not isinstance(result, dict):
            done = False
            continue
        error = result.get("error")
        missing = status == 404 and isinstance(error, dict) and error.get("type") == "index_not_found_exception"
        if not (missing or 200 <= status < 300 and result.get("acknowledged") is True):
            done = False
    return done and not resolved_staging(names, prefix)
