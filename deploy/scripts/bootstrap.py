#!/usr/bin/env python3
"""ObsHub bootstrap helper:
1. --init-config: Render Nightingale config.toml from template using .env values.
2. --seed-n9e: Wait for Nightingale API and auto-register VictoriaMetrics/ES datasources + default SSL alert rule.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def render_n9e_config(src_dir: Path, dst_dir: Path) -> None:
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
        "${N9E_DB_HOST}": os.environ.get("N9E_DB_HOST") or "obshub-mysql",
        "${N9E_DB_PORT}": os.environ.get("N9E_DB_PORT") or "3306",
        "${N9E_DB_NAME}": os.environ.get("N9E_DB_NAME") or "n9e_v6",
        "${N9E_REDIS_ADDR}": os.environ.get("N9E_REDIS_ADDR") or "obshub-redis:6379",
        "${N9E_REDIS_PASSWORD}": os.environ.get("N9E_REDIS_PASSWORD") or "",
        "${N9E_REDIS_DB}": os.environ.get("N9E_REDIS_DB") or "0",
        "${N9E_VM_WRITE_URL}": os.environ.get("YXL_VM_WRITE_URL") or "http://victoriametrics:8428/api/v1/write",
    }
    for key, val in replacements.items():
        tpl_text = tpl_text.replace(key, val)
    (dst_dir / "config.toml").write_text(tpl_text, encoding="utf-8")
    print(f"[obshub-bootstrap] Rendered Nightingale config -> {dst_dir / 'config.toml'}")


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
    for _ in range(45):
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
    user = os.environ.get("N9E_SERVICE_USER", "user001")
    pwd = os.environ.get("N9E_SERVICE_PASS", "ccc26da7b9aba533cbb263a36c07dcc5")
    token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def seed_n9e() -> None:
    base_url = os.environ.get("N9E_BASE_URL", "http://obshub-n9e:17000").rstrip("/")
    username = os.environ.get("N9E_ADMIN_USER", "root")
    password = os.environ.get("N9E_ADMIN_PASS", "root.2020")
    vm_url = os.environ.get("OBSHUB_VM_QUERY_URL", "http://victoriametrics:8428").rstrip("/") + "/"
    ingest_mode = os.environ.get("RD_INGEST_MODE", "local").strip().lower()
    es_url = f"http://{os.environ.get('RD_ES_HOST', 'obshub-elasticsearch')}:{os.environ.get('RD_ES_PORT', '9200')}"

    jwt = _wait_n9e_and_login(base_url, username, password)
    jwt_headers = {"Authorization": f"Bearer {jwt}"}
    svc_headers = _service_auth_headers()

    code, ds_res = _http_json(f"{base_url}/v1/n9e/datasources", headers=svc_headers)
    existing = {item.get("name"): item for item in (ds_res.get("dat") or []) if isinstance(item, dict)}
    if code != 200:
        code, ds_res = _http_json(f"{base_url}/api/n9e/datasource/list", method="POST", payload={}, headers=jwt_headers)
        existing = {item.get("name"): item for item in (ds_res.get("dat") or {}).get("items", []) if isinstance(item, dict)}

    vm_ds_id = None
    if "victoriametrics" in existing:
        vm_ds_id = existing["victoriametrics"].get("id")
        print(f"[obshub-bootstrap] Datasource 'victoriametrics' already exists (id={vm_ds_id})")
    else:
        payload = {
            "name": "victoriametrics",
            "plugin_type": "prometheus",
            "cluster_name": "default",
            "status": "enabled",
            "is_default": True,
            "http": {"url": vm_url, "timeout": 10000, "dial_timeout": 10000, "max_idle_conns_per_host": 100},
            "auth": {"basic_auth": False},
            "settings": {},
        }
        st, res = _http_json(f"{base_url}/api/n9e/datasource/upsert", method="POST", payload=payload, headers=jwt_headers)
        print(f"[obshub-bootstrap] Created datasource 'victoriametrics': status={st} err={res.get('err', '')}")
        _, ds_res2 = _http_json(f"{base_url}/v1/n9e/datasources", headers=svc_headers)
        for item in (ds_res2.get("dat") or []):
            if item.get("name") == "victoriametrics":
                vm_ds_id = item.get("id")

    if ingest_mode == "kafka" and "elasticsearch" not in existing:
        es_payload = {
            "name": "elasticsearch",
            "plugin_type": "elasticsearch",
            "cluster_name": "default",
            "status": "enabled",
            "is_default": False,
            "http": {"urls": [es_url], "timeout": 10000, "dial_timeout": 10000, "max_idle_conns_per_host": 100},
            "auth": {"basic_auth": False},
            "settings": {"max_shard": 5, "min_interval": 10, "version": "8.5.3"},
        }
        st, res = _http_json(f"{base_url}/api/n9e/datasource/upsert", method="POST", payload=es_payload, headers=jwt_headers)
        print(f"[obshub-bootstrap] Created datasource 'elasticsearch': status={st} err={res.get('err', '')}")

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
    parser.add_argument("--init-config", action="store_true", help="Render Nightingale config.toml from template")
    parser.add_argument("--seed-n9e", action="store_true", help="Register default datasources & alert rules in Nightingale")
    args = parser.parse_args()

    if args.init_config:
        render_n9e_config(Path("/n9e-etc-src"), Path("/n9e-etc-dst"))
    if args.seed_n9e:
        seed_n9e()
    if not args.init_config and not args.seed_n9e:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
