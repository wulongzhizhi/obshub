#!/usr/bin/env python3
"""ObsHub bootstrap helper:
1. --init-config: Wait for DB/Redis readiness (internal or external), then render Nightingale & Categraf configs.
2. --seed-n9e: Wait for Nightingale API and auto-register/update VictoriaMetrics/ES datasources + default SSL alert rule.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def _wait_tcp(host: str, port: int, label: str, timeout_sec: int = 90) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=3):
                print(f"[obshub-bootstrap] {label} ({host}:{port}) TCP ready")
                return
        except OSError as exc:
            last_err = str(exc)
            time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {label} at {host}:{port}: {last_err}")


def _wait_mysql(host: str, port: int, timeout_sec: int = 90) -> None:
    """Wait until MySQL responds with a valid initial handshake packet (not temporary init socket)."""
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=3) as sock:
                sock.settimeout(3)
                banner = sock.recv(64)
                # MySQL greeting packet has payload length (3 bytes) + seq (1 byte = 0) + protocol version (0x0a)
                if len(banner) >= 5 and banner[3] == 0 and banner[4] == 10:
                    print(f"[obshub-bootstrap] MySQL ({host}:{port}) handshake ready")
                    return
                last_err = f"unexpected banner len={len(banner)}"
        except OSError as exc:
            last_err = str(exc)
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for MySQL at {host}:{port}: {last_err}")


def _parse_first_addr(addr: str, default_port: int) -> tuple[str, int]:
    first = addr.split(",")[0].strip()
    if ":" in first:
        h, p = first.rsplit(":", 1)
        return h.strip(), int(p.strip())
    return first, default_port


def render_n9e_config(src_dir: Path, dst_dir: Path) -> None:
    db_host = os.environ.get("N9E_DB_HOST") or "obshub-mysql"
    db_port = int(os.environ.get("N9E_DB_PORT") or "3306")
    redis_addr = os.environ.get("N9E_REDIS_ADDR") or "obshub-redis:6379"
    redis_host, redis_port = _parse_first_addr(redis_addr, 6379)

    if os.environ.get("OBSHUB_SKIP_WAIT", "0") != "1":
        _wait_mysql(db_host, db_port)
        _wait_tcp(redis_host, redis_port, "Redis")

    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        target = dst_dir / item.name
        if item.name in ("config.toml.tpl", "config.toml"):
            continue
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)

    tpl_path = src_dir / "config.toml.tpl"
    tpl_text = tpl_path.read_text(encoding="utf-8")
    replacements = {
        "${N9E_DB_USER}": os.environ.get("N9E_DB_USER") or "root",
        "${N9E_DB_PASSWORD}": os.environ.get("N9E_DB_PASSWORD") or os.environ.get("MYSQL_ROOT_PASSWORD") or "1234",
        "${N9E_DB_HOST}": db_host,
        "${N9E_DB_PORT}": str(db_port),
        "${N9E_DB_NAME}": os.environ.get("N9E_DB_NAME") or "n9e_v6",
        "${N9E_REDIS_ADDR}": redis_addr,
        "${N9E_REDIS_USERNAME}": os.environ.get("N9E_REDIS_USERNAME") or "",
        "${N9E_REDIS_PASSWORD}": os.environ.get("N9E_REDIS_PASSWORD") or "",
        "${N9E_REDIS_DB}": os.environ.get("N9E_REDIS_DB") or "0",
        "${N9E_REDIS_TYPE}": os.environ.get("N9E_REDIS_TYPE") or "standalone",
        "${N9E_VM_WRITE_URL}": os.environ.get("YXL_VM_WRITE_URL") or "http://victoriametrics:8428/api/v1/write",
        "${N9E_VM_USER}": os.environ.get("OBSHUB_VM_USER") or "",
        "${N9E_VM_PASS}": os.environ.get("OBSHUB_VM_PASS") or "",
    }
    for key, val in replacements.items():
        tpl_text = tpl_text.replace(key, val)
    (dst_dir / "config.toml").write_text(tpl_text, encoding="utf-8")
    print(f"[obshub-bootstrap] Rendered Nightingale config -> {dst_dir / 'config.toml'}")


def render_categraf_config(src_dir: Path, dst_dir: Path) -> None:
    if not src_dir.exists():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        target = dst_dir / item.name
        if item.name in ("config.toml.tpl", "config.toml"):
            continue
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)

    tpl_path = src_dir / "config.toml.tpl"
    if tpl_path.is_file():
        vm_write = os.environ.get("YXL_VM_WRITE_URL") or "http://victoriametrics:8428/api/v1/write"
        n9e_base = (os.environ.get("N9E_BASE_URL") or "http://obshub-n9e:17000").rstrip("/")
        text = tpl_path.read_text(encoding="utf-8")
        for k, v in {
            "${CATEGRAF_HOSTNAME}": os.environ.get("OBSHUB_SELF_HOSTNAME") or "obshub-center",
            "${YXL_VM_WRITE_URL}": vm_write,
            "${OBSHUB_VM_USER}": os.environ.get("OBSHUB_VM_USER") or "",
            "${OBSHUB_VM_PASS}": os.environ.get("OBSHUB_VM_PASS") or "",
            "${N9E_HEARTBEAT_URL}": f"{n9e_base}/v1/n9e/heartbeat",
        }.items():
            text = text.replace(k, v)
        (dst_dir / "config.toml").write_text(text, encoding="utf-8")

    prom_tpl = src_dir / "input.prometheus" / "prometheus.toml.tpl"
    prom_dst = dst_dir / "input.prometheus"
    if prom_tpl.is_file():
        prom_dst.mkdir(parents=True, exist_ok=True)
        for stale in ("prometheus.toml.tpl",):
            p = prom_dst / stale
            if p.exists():
                p.unlink()
        vm_query = (os.environ.get("OBSHUB_VM_QUERY_URL") or "http://victoriametrics:8428").rstrip("/")
        n9e_base = (os.environ.get("N9E_BASE_URL") or "http://obshub-n9e:17000").rstrip("/")
        ssl_base = (os.environ.get("OBSHUB_SSL_URL") or "http://obshub-ssl-monitor:19690").rstrip("/")
        ptext = prom_tpl.read_text(encoding="utf-8")
        for k, v in {
            "${OBSHUB_SSL_METRICS_URL}": f"{ssl_base}/metrics",
            "${OBSHUB_VM_METRICS_URL}": f"{vm_query}/metrics",
            "${OBSHUB_N9E_METRICS_URL}": f"{n9e_base}/metrics",
        }.items():
            ptext = ptext.replace(k, v)
        (prom_dst / "prometheus.toml").write_text(ptext, encoding="utf-8")
    print(f"[obshub-bootstrap] Rendered Categraf config -> {dst_dir / 'config.toml'}")


def _http_json(url: str, method: str = "GET", payload: dict | list | None = None, headers: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw else {}
        except Exception:
            return exc.code, {"err": raw}


def _wait_n9e_and_login(base_url: str, username: str, password: str) -> str:
    for _ in range(60):
        try:
            code, body = _http_json(
                f"{base_url}/api/n9e/auth/login",
                method="POST",
                payload={"username": username, "password": password},
            )
            token = (body.get("dat") or {}).get("access_token")
            if code == 200 and token:
                return token
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError("Timed out waiting for Nightingale login API")


def _service_auth_headers() -> dict[str, str]:
    user = os.environ.get("N9E_SERVICE_USER") or "user001"
    pwd = os.environ.get("N9E_SERVICE_PASS") or "ccc26da7b9aba533cbb263a36c07dcc5"
    token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _list_datasources(base_url: str, svc_headers: dict[str, str], jwt_headers: dict[str, str]) -> dict[str, dict]:
    code, ds_res = _http_json(f"{base_url}/v1/n9e/datasources", headers=svc_headers)
    items = ds_res.get("dat") if isinstance(ds_res.get("dat"), list) else []
    if code != 200:
        _, ds_res = _http_json(f"{base_url}/api/n9e/datasource/list", method="POST", payload={}, headers=jwt_headers)
        raw = ds_res.get("data") or ds_res.get("dat") or []
        items = raw.get("items", []) if isinstance(raw, dict) else raw
    return {item.get("name"): item for item in items if isinstance(item, dict) and item.get("name")}


def seed_n9e() -> None:
    base_url = (os.environ.get("N9E_BASE_URL") or "http://obshub-n9e:17000").rstrip("/")
    username = os.environ.get("N9E_ADMIN_USER") or "root"
    password = os.environ.get("N9E_ADMIN_PASS") or "root.2020"
    vm_url = (os.environ.get("OBSHUB_VM_QUERY_URL") or "http://victoriametrics:8428").rstrip("/") + "/"
    vm_user = (os.environ.get("OBSHUB_VM_USER") or "").strip()
    vm_pass = os.environ.get("OBSHUB_VM_PASS") or ""

    ingest_mode = (os.environ.get("RD_INGEST_MODE") or "local").strip().lower()
    raw_es_urls = (os.environ.get("RD_ES_URL") or "").strip()
    if raw_es_urls:
        es_urls = [u.strip() for u in raw_es_urls.split(",") if u.strip()]
    else:
        es_scheme = (os.environ.get("RD_ES_SCHEME") or "http").strip().lower()
        es_host = (os.environ.get("RD_ES_HOST") or "obshub-elasticsearch").strip()
        es_port = (os.environ.get("RD_ES_PORT") or "9200").strip()
        es_urls = [f"{es_scheme}://{es_host}:{es_port}"]
    es_user = (os.environ.get("RD_ES_USER") or "").strip()
    es_pass = os.environ.get("RD_ES_PASSWORD") or ""
    es_skip_tls = (os.environ.get("RD_ES_SKIP_TLS") or "").strip().lower() in ("1", "true", "yes")

    jwt = _wait_n9e_and_login(base_url, username, password)
    jwt_headers = {"Authorization": f"Bearer {jwt}"}
    svc_headers = _service_auth_headers()

    existing = _list_datasources(base_url, svc_headers, jwt_headers)

    # 1. Upsert VictoriaMetrics / Prometheus datasource (auto-updates URL/auth if switched to external)
    vm_auth = {"basic_auth": bool(vm_user), "basic_auth_user": vm_user, "basic_auth_password": vm_pass}
    vm_cur = existing.get("victoriametrics")
    vm_needs_update = (
        vm_cur is None
        or (vm_cur.get("http") or {}).get("url") != vm_url
        or bool((vm_cur.get("auth") or {}).get("basic_auth")) != bool(vm_user)
    )
    vm_ds_id = vm_cur.get("id") if vm_cur else None
    if not vm_needs_update:
        print(f"[obshub-bootstrap] Datasource 'victoriametrics' up-to-date (id={vm_ds_id}, url={vm_url})")
    else:
        payload = {
            "name": "victoriametrics",
            "plugin_type": "prometheus",
            "cluster_name": "default",
            "status": "enabled",
            "is_default": True,
            "http": {"url": vm_url, "timeout": 10000, "dial_timeout": 10000, "max_idle_conns_per_host": 100},
            "auth": vm_auth,
            "settings": {},
        }
        if vm_ds_id:
            payload["id"] = vm_ds_id
        st, res = _http_json(f"{base_url}/api/n9e/datasource/upsert", method="POST", payload=payload, headers=jwt_headers)
        print(f"[obshub-bootstrap] Upserted datasource 'victoriametrics' ({vm_url}): status={st} err={res.get('err', '')}")
        existing = _list_datasources(base_url, svc_headers, jwt_headers)
        vm_ds_id = (existing.get("victoriametrics") or {}).get("id")

    # 2. Upsert Elasticsearch datasource when Kafka+ES mode is enabled
    if ingest_mode == "kafka":
        es_cur = existing.get("elasticsearch")
        es_needs_update = (
            es_cur is None
            or ((es_cur.get("http") or {}).get("urls") or []) != es_urls
            or bool((es_cur.get("auth") or {}).get("basic_auth")) != bool(es_user)
        )
        if not es_needs_update:
            print(f"[obshub-bootstrap] Datasource 'elasticsearch' up-to-date (urls={es_urls})")
        else:
            es_payload = {
                "name": "elasticsearch",
                "plugin_type": "elasticsearch",
                "cluster_name": "default",
                "status": "enabled",
                "is_default": False,
                "http": {
                    "urls": es_urls,
                    "timeout": 10000,
                    "dial_timeout": 10000,
                    "max_idle_conns_per_host": 100,
                    "tls": {"skip_tls_verify": es_skip_tls},
                },
                "auth": {"basic_auth": bool(es_user), "basic_auth_user": es_user, "basic_auth_password": es_pass},
                "settings": {"max_shard": 5, "min_interval": 10, "version": "8.5.3"},
            }
            if es_cur and es_cur.get("id"):
                es_payload["id"] = es_cur["id"]
            st, res = _http_json(f"{base_url}/api/n9e/datasource/upsert", method="POST", payload=es_payload, headers=jwt_headers)
            print(f"[obshub-bootstrap] Upserted datasource 'elasticsearch' ({es_urls}): status={st} err={res.get('err', '')}")

    # 3. Seed default SSL expiry alert rule
    if vm_ds_id:
        _, rules_res = _http_json(f"{base_url}/api/n9e/busi-group/1/alert-rules", headers=jwt_headers)
        rule_names = {r.get("name") for r in (rules_res.get("dat") or []) if isinstance(r, dict)}
        ssl_rule_name = "ObsHub SSL 证书临期告警 (低于15天)"
        if ssl_rule_name not in rule_names:
            rule_payload = [
                {
                    "group_id": 1,
                    "name": ssl_rule_name,
                    "note": "ObsHub 自动初始化规则：受管域名或证书剩余有效期低于 15 天触发告警",
                    "prod": "metric",
                    "cate": "prometheus",
                    "datasource_ids": [vm_ds_id],
                    "cluster": "default",
                    "disabled": 0,
                    "prom_eval_interval": 60,
                    "prom_for_duration": 60,
                    "rule_config": {
                        "queries": [
                            {
                                "prom_ql": "obshub_ssl_cert_days_left < 15",
                                "severity": 2,
                            }
                        ]
                    },
                    "notify_recovered": 1,
                    "notify_repeat_step": 60,
                    "recover_duration": 0,
                    "enable_stime": "00:00",
                    "enable_etime": "23:59",
                    "enable_days_of_week": ["0", "1", "2", "3", "4", "5", "6"],
                    "callbacks": [],
                    "annotations": {"summary": "SSL 证书即将过期，剩余 {{ $value }} 天"},
                }
            ]
            st, res = _http_json(
                f"{base_url}/api/n9e/busi-group/1/alert-rules",
                method="POST",
                payload=rule_payload,
                headers=jwt_headers,
            )
            rule_errs = res.get("dat") if isinstance(res.get("dat"), dict) else {}
            print(f"[obshub-bootstrap] Seeded default SSL alert rule: status={st} err={res.get('err', '')} rule_errs={rule_errs}")


def main() -> None:
    parser = argparse.ArgumentParser(description="ObsHub Bootstrap Helper")
    parser.add_argument("--init-config", action="store_true", help="Render Nightingale & Categraf configs from templates")
    parser.add_argument("--seed-n9e", action="store_true", help="Register/update datasources & alert rules in Nightingale")
    args = parser.parse_args()

    if args.init_config:
        render_n9e_config(Path("/n9e-etc-src"), Path("/n9e-etc-dst"))
        render_categraf_config(Path("/categraf-conf-src"), Path("/categraf-conf-dst"))
    if args.seed_n9e:
        seed_n9e()
    if not args.init_config and not args.seed_n9e:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
