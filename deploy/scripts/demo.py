#!/usr/bin/env python3
"""ObsHub Demo Data Generator:
Sends a correlated Trace (OTLP HTTP :4318) + Error/Info Logs (/rd/ingest)
with the same trace_id so users can immediately test Trace <-> Log drilldown.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request


def _req(url: str, payload: dict, headers: dict | None = None) -> tuple[int, dict]:
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, {"error": raw}


def main() -> None:
    port = os.environ.get("OBSHUB_PORT", "18090")
    base = f"http://127.0.0.1:{port}"
    otlp = os.environ.get("OBSHUB_OTLP_HTTP", "http://127.0.0.1:4318/v1/traces")

    # 1. Login to Nightingale to get JWT (wait briefly if N9E is still booting)
    token = None
    st, login = 0, {}
    for _ in range(15):
        st, login = _req(f"{base}/api/n9e/auth/login", {"username": "root", "password": os.environ.get("N9E_ADMIN_PASS", "root.2020")})
        token = (login.get("dat") or {}).get("access_token")
        if st == 200 and token:
            break
        time.sleep(2)
    if st != 200 or not token:
        print(f"[demo] Failed to login Nightingale at {base}: {st} {login}")
        sys.exit(1)

    auth_headers = {"Authorization": f"Bearer {token}"}

    # 2. Ensure a demo log store exists (retry briefly if log-engine is still booting)
    stores = []
    for _ in range(10):
        try:
            req = urllib.request.Request(f"{base}/rd/stores", headers=auth_headers, method="GET")
            with urllib.request.urlopen(req, timeout=8) as resp:
                stores = json.loads(resp.read().decode("utf-8")).get("items") or []
                break
        except Exception:
            time.sleep(2)

    demo_store = next((s for s in stores if s.get("name") == "obshub-demo"), None)
    if demo_store is None:
        st, created = _req(
            f"{base}/rd/stores",
            {"name": "obshub-demo", "description": "ObsHub 快速体验示例日志库", "retention_days": 3},
            headers=auth_headers,
        )
        if st not in (200, 201):
            print(f"[demo] Failed to create demo log store: {st} {created}")
            sys.exit(1)
        demo_store = created
        print(f"[demo] Created log store 'obshub-demo' (id={demo_store['id']})")

    # 3. Generate a 32-hex trace_id & send OTLP HTTP Trace (slow + error so tail_sampling keeps 100%)
    trace_id = secrets.token_hex(16)
    root_span_id = secrets.token_hex(8)
    child_span_id = secrets.token_hex(8)
    now_ns = time.time_ns()
    start_ns = now_ns - 650_000_000  # 650ms slow request

    otlp_payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "obshub-demo-api"}}]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "obshub.demo"},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": root_span_id,
                                "name": "GET /api/orders/checkout",
                                "kind": 2,
                                "startTimeUnixNano": str(start_ns),
                                "endTimeUnixNano": str(now_ns),
                                "status": {"code": 2, "message": "Upstream timeout"},
                                "attributes": [
                                    {"key": "http.request.method", "value": {"stringValue": "GET"}},
                                    {"key": "http.response.status_code", "value": {"intValue": 504}},
                                ],
                            },
                            {
                                "traceId": trace_id,
                                "spanId": child_span_id,
                                "parentSpanId": root_span_id,
                                "name": "SELECT orders_inventory",
                                "kind": 3,
                                "startTimeUnixNano": str(start_ns + 50_000_000),
                                "endTimeUnixNano": str(now_ns - 10_000_000),
                                "status": {"code": 2, "message": "Lock wait timeout exceeded"},
                                "attributes": [{"key": "db.system", "value": {"stringValue": "mysql"}}],
                            },
                        ],
                    }
                ],
            }
        ]
    }
    st_otlp, res_otlp = _req(otlp, otlp_payload)
    print(f"[demo] Sent OTLP trace_id={trace_id} -> HTTP {st_otlp}")

    # 4. Send correlated logs via /rd/ingest using store api_key or JWT
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S.123+08:00", time.localtime())
    log_payload = {
        "store_id": demo_store["id"],
        "events": [
            {
                "ts": now_iso,
                "level": "INFO",
                "message": f"[obshub-demo-api] trace_id={trace_id} Checkout request started order_id=ORD-20261222",
                "trace_id": trace_id,
                "fields": {"service_name": "obshub-demo-api", "env": "test", "trace_id": trace_id},
            },
            {
                "ts": now_iso,
                "level": "ERROR",
                "message": f"[obshub-demo-api] trace_id={trace_id} DB lock wait timeout exceeded while updating inventory",
                "trace_id": trace_id,
                "fields": {"service_name": "obshub-demo-api", "env": "test", "trace_id": trace_id},
            },
        ],
    }
    api_key = demo_store.get("api_key")
    if not api_key:
        st_rot, rot_res = _req(f"{base}/rd/stores/{demo_store['id']}/rotate-key", {}, headers=auth_headers)
        if st_rot == 200:
            api_key = rot_res.get("api_key")
    if not api_key:
        print("[demo] Failed to obtain api_key for 'obshub-demo'")
        sys.exit(1)

    st_log, res_log = _req(f"{base}/rd/ingest", log_payload, headers={"X-YXL-Key": api_key})
    print(f"[demo] Sent correlated logs -> HTTP {st_log} {res_log}")

    # 5. Seed a public SSL probe target (www.baidu.com)
    st_ssl, res_ssl = _req(
        f"{base}/api/n9e/ssl/api/v1/ssl/probe",
        {"hostname": "www.baidu.com", "port": 443},
        headers=auth_headers,
    )
    print(f"[demo] Registered public SSL probe www.baidu.com:443 -> HTTP {st_ssl}")
    print(f"\nDemo ready! Open {base}/#/trace-console or search trace_id={trace_id} in 日志查询.")


if __name__ == "__main__":
    main()
