#!/usr/bin/env python3
"""Verify OTel Collector spanmetrics -> VictoriaMetrics RED metrics & Jaeger trace isolation.

Sends both a healthy HTTP 200 span and an error HTTP 500 span via OTLP HTTP,
then asserts:
  1. VictoriaMetrics has `traces_span_metrics_calls_total` for the service with status labels.
  2. VictoriaMetrics has `traces_span_metrics_duration_milliseconds_bucket` for the service.
  3. (Optional, when JAEGER_URL is set) Jaeger still stores and returns the error trace.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _post_json(url: str, payload: dict, timeout: int = 8) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _get_json(url: str, timeout: int = 8) -> tuple[int, dict]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, {"error": raw}


def build_otlp_payload(service_name: str, env: str, trace_ok: str, trace_err: str) -> dict:
    now_ns = time.time_ns()
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": service_name}},
                        {"key": "deployment.environment", "value": {"stringValue": env}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "obshub.verify.red"},
                        "spans": [
                            {
                                "traceId": trace_ok,
                                "spanId": secrets.token_hex(8),
                                "name": "GET /api/orders/list",
                                "kind": 2,
                                "startTimeUnixNano": str(now_ns - 80_000_000),
                                "endTimeUnixNano": str(now_ns),
                                "status": {"code": 1},
                                "attributes": [
                                    {"key": "http.request.method", "value": {"stringValue": "GET"}},
                                    {"key": "http.status_code", "value": {"intValue": 200}},
                                    {"key": "http.response.status_code", "value": {"intValue": 200}},
                                ],
                            },
                            {
                                "traceId": trace_err,
                                "spanId": secrets.token_hex(8),
                                "name": "POST /api/orders/checkout",
                                "kind": 2,
                                "startTimeUnixNano": str(now_ns - 620_000_000),
                                "endTimeUnixNano": str(now_ns),
                                "status": {"code": 2, "message": "Internal Server Error"},
                                "attributes": [
                                    {"key": "http.request.method", "value": {"stringValue": "POST"}},
                                    {"key": "http.status_code", "value": {"intValue": 500}},
                                    {"key": "http.response.status_code", "value": {"intValue": 500}},
                                ],
                            },
                        ],
                    }
                ],
            }
        ]
    }


def query_vm(vm_url: str, expr: str) -> list[dict]:
    qs = urllib.parse.urlencode({"query": expr})
    status, body = _get_json(f"{vm_url.rstrip('/')}/api/v1/query?{qs}")
    if status != 200 or body.get("status") != "success":
        return []
    return (body.get("data") or {}).get("result") or []


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify OTel spanmetrics -> VM RED metrics & Jaeger")
    parser.add_argument("--otlp-url", default=os.environ.get("OBSHUB_OTLP_HTTP", "http://127.0.0.1:4318/v1/traces"))
    parser.add_argument("--vm-url", default=os.environ.get("OBSHUB_VM_QUERY_URL", "http://127.0.0.1:8428"))
    parser.add_argument("--jaeger-url", default=os.environ.get("OBSHUB_JAEGER_URL", ""))
    parser.add_argument("--service", default="order-service")
    parser.add_argument("--env", default="test")
    parser.add_argument("--timeout", type=int, default=35)
    args = parser.parse_args()

    trace_ok = secrets.token_hex(16)
    trace_err = secrets.token_hex(16)
    payload = build_otlp_payload(args.service, args.env, trace_ok, trace_err)

    status, resp_text = _post_json(args.otlp_url, payload)
    if status not in (200, 202):
        print(f"[FAIL] OTLP ingest failed: HTTP {status} {resp_text}", file=sys.stderr)
        return 1
    print(f"[OK] Sent OTLP spans for service={args.service} (ok={trace_ok}, err={trace_err})")

    deadline = time.time() + args.timeout
    calls_res: list[dict] = []
    hist_res: list[dict] = []
    while time.time() < deadline:
        calls_res = query_vm(args.vm_url, f'traces_span_metrics_calls_total{{service_name="{args.service}"}}')
        hist_res = query_vm(
            args.vm_url, f'traces_span_metrics_duration_milliseconds_bucket{{service_name="{args.service}"}}'
        )
        if calls_res and hist_res:
            break
        time.sleep(2)

    if not calls_res:
        print(f"[FAIL] traces_span_metrics_calls_total missing in VM for {args.service}", file=sys.stderr)
        return 1
    if not hist_res:
        print(
            f"[FAIL] traces_span_metrics_duration_milliseconds_bucket missing in VM for {args.service}",
            file=sys.stderr,
        )
        return 1

    span_names = sorted({(r.get("metric") or {}).get("span_name", "") for r in calls_res})
    status_codes = sorted({(r.get("metric") or {}).get("status_code", "") for r in calls_res})
    print(
        f"[OK] VM RED metrics verified: calls_series={len(calls_res)}, hist_buckets={len(hist_res)}, "
        f"spans={span_names}, status_codes={status_codes}"
    )

    if "GET /api/orders/list" not in span_names or "POST /api/orders/checkout" not in span_names:
        print(f"[FAIL] Expected both OK and 500 span_names in VM, got {span_names}", file=sys.stderr)
        return 1

    if args.jaeger_url:
        jaeger_ok = False
        j_deadline = time.time() + 15
        while time.time() < j_deadline:
            st, body = _get_json(f"{args.jaeger_url.rstrip('/')}/api/traces/{trace_err}")
            if st == 200 and (body.get("data") or []):
                jaeger_ok = True
                break
            time.sleep(2)
        if not jaeger_ok:
            print(f"[FAIL] Jaeger did not return error trace {trace_err}", file=sys.stderr)
            return 1
        print(f"[OK] Jaeger trace waterfall verified for trace_id={trace_err}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
