"""LCA v2.3.0 HTTP log-push wire contract backed by YXL's intake."""
import secrets

import dataflow
import logdata


PUSH = "/api/v1/log/push"


def _event(row, trace):
    if not isinstance(row, dict):
        logdata.fail("日志须为 JSON 对象")
    fields = row.get("fields", {})
    if not isinstance(fields, dict):
        logdata.fail("fields 须为对象")
    reserved = {"message", "level", "trace_id", "_trace_id", "ts", "timestamp", "@timestamp", "fields"}
    custom = {key: value for key, value in row.items() if key not in reserved}
    event = {"message": row.get("message"), "level": row.get("level", "INFO"),
             "trace_id": trace, "fields": {**custom, **fields}}
    for key in ("ts", "@timestamp", "timestamp"):
        if key in row:
            event["ts"] = row[key]
            break
    return event


def push(intake, body, header):
    trace = logdata.text_field(header, "X-Trace-Id", 256) if header else secrets.token_hex(8)
    if not trace.isascii() or any(not (char.isalnum() or char in "._-") for char in trace):
        logdata.fail("无效的 X-Trace-Id")
    logs = body.get("logs", [body["log"]] if "log" in body else None)
    if not isinstance(logs, list) or not 1 <= len(logs) <= 500:
        logdata.fail("每批须包含 1 至 500 条日志")
    request = {"api_key": body.get("api_key"), "events": [_event(row, trace) for row in logs]}
    if "template_id" in body:
        request["template_id"] = body["template_id"]
    try:
        result = intake.receive(request, key_only=True)
    except dataflow.FlowError as error:
        # The released push client inspects the business code after a Kafka failure.
        if error.status >= 500:
            return 200, {"code": -1, "message": str(error)}, trace
        raise
    return 200, {"code": 0, "message": "success", "data": {
        "count": len(logs), "trace_id": trace, "receipt_id": result["receipt_id"],
    }}, trace
