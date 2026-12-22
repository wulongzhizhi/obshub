#!/usr/bin/env python3
"""YXL 轻量节点心跳与配置热同步守护进程（零第三方依赖，兼容 Python 3.6+）。

职责：
  1. 定时（默认 15s）探测本机 Vector 容器与 Categraf 服务运行状态，并向 YXL 上报心跳；
  2. 拉取 YXL 渲染好的本机 Vector / Categraf 最新配置：
     - Vector：仅当内容变化时执行 `vector validate` 语法校验，通过后原子替换 vector.toml
       并触发热重载；校验失败自动保留旧配置并将报错回传给 YXL 页面展示；
     - Categraf：仅当托管插件文件实际发生变化时原子写入并触发 reload/restart。
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _run(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, universal_newlines=True)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def _detect_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _container_cli():
    return shutil.which("docker") or shutil.which("nerdctl") or "docker"


def _probe_vector(container):
    if not container:
        return "disabled", ""
    cli = _container_cli()
    rc, out, _ = _run([cli, "inspect", "-f", "{{.State.Status}}", container], timeout=5)
    if rc != 0:
        return "offline", ""
    status = "online" if out == "running" else "offline"
    rc_v, ver, _ = _run([cli, "exec", container, "vector", "--version"], timeout=5)
    return status, (ver.splitlines()[0] if rc_v == 0 and ver else "")


def _probe_categraf(service):
    if not service:
        return "disabled", ""
    rc, out, _ = _run(["systemctl", "is-active", service], timeout=5)
    status = "online" if rc == 0 and out == "active" else "offline"
    for cand in (shutil.which("categraf"), "/data/software/categraf/categraf", "/usr/local/bin/categraf"):
        if cand and os.path.isfile(cand):
            rc_v, ver, err_v = _run([cand, "--version"], timeout=5)
            txt = ver or err_v
            if rc_v == 0 and txt:
                return status, txt.splitlines()[0][:60]
    return status, ""


def _http_json(method, url, token, body=None, timeout=15):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-YXL-Collector-Token": token, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except Exception:
        return None


def _apply_vector(toml_text, config_path, container):
    """内容未变则跳过；变化时先通过 vector validate 校验配置语法，再原子替换并触发热重载。"""
    if _read_text(config_path) == toml_text:
        return True, ""

    parent = os.path.dirname(os.path.abspath(config_path))
    os.makedirs(parent, exist_ok=True)
    cand = config_path + ".candidate"
    with open(cand, "w", encoding="utf-8") as fh:
        fh.write(toml_text)
    os.chmod(cand, 0o600)

    cli = _container_cli()
    if container:
        rc_img, img, _ = _run([cli, "inspect", "-f", "{{.Config.Image}}", container], timeout=5)
        if rc_img == 0 and img and img != "<no value>":
            rc_val, out_v, err_v = _run(
                [cli, "run", "--rm", "-v", f"{cand}:/tmp/candidate.toml:ro", img,
                 "validate", "--no-environment", "/tmp/candidate.toml"],
                timeout=20,
            )
            if rc_val != 0:
                os.remove(cand)
                return False, (err_v or out_v or "vector validate failed")[:400]

    os.replace(cand, config_path)
    os.chmod(config_path, 0o600)
    if container:
        # 发送 SIGHUP 通知 Vector 热重载配置（无需重启容器，不丢缓冲与游标）
        _run([cli, "kill", "-s", "HUP", container], timeout=10)
    return True, ""


def _apply_categraf(bundle, conf_dir, service, only_plugins=None):
    if not conf_dir or not os.path.isdir(conf_dir):
        return True, ""
    files = bundle.get("files") or {}
    allowed_prefixes = None
    if only_plugins:
        allowed_prefixes = tuple(f"input.{p.strip()}/" for p in only_plugins if p.strip())
    changed = False
    for rel, content in files.items():
        if ".." in rel or rel.startswith("/"):
            continue
        if allowed_prefixes is not None and not rel.startswith(allowed_prefixes):
            continue
        target = os.path.join(conf_dir, rel)
        if _read_text(target) == content:
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, target)
        changed = True
    if changed and service:
        _run(["systemctl", "reload-or-restart", service], timeout=15)
    return True, ""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--server", required=True, help="ObsHub / YXL 管理端地址，如 http://<OBSHUB_HOST>:18090")
    p.add_argument("--token", required=True, help="YXL 节点接入 Token")
    p.add_argument("--host", default=socket.gethostname(), help="上报给 YXL 的节点名称")
    p.add_argument("--group", default="default", help="节点分组名称")
    p.add_argument("--ingest-uri", default="", help="覆盖下发到 vector.toml 的 YXL 摄取地址")
    p.add_argument("--vector-api-addr", default="127.0.0.1:8686", help="下发到 vector.toml 的 [api] 监听地址")
    p.add_argument("--vector-prom-addr", default="127.0.0.1:9598", help="下发到 vector.toml 的 Prometheus 端口地址")
    p.add_argument("--vector-container", default="yxl-vector", help="本机 Vector 容器名（留空禁用）")
    p.add_argument("--vector-config", default="/data/software/yxl/vector.toml", help="本机 vector.toml 路径")
    p.add_argument("--categraf-service", default="categraf", help="本机 Categraf systemd 服务名")
    p.add_argument("--categraf-conf-dir", default="", help="可选：本机 Categraf conf 目录（为空时仅上报心跳）")
    p.add_argument("--categraf-plugins", default="", help="可选：仅同步指定 Categraf 插件（逗号分隔，如 http_response）")
    p.add_argument("--interval", type=int, default=15, help="心跳与配置轮询间隔秒数")
    p.add_argument("--once", action="store_true", help="仅执行一轮同步与心跳后退出")
    args = p.parse_args()
    only_plugins = [x.strip() for x in args.categraf_plugins.split(",") if x.strip()] or None

    base = args.server.rstrip("/")
    ip = _detect_ip()
    applied_v_rev = 0
    applied_c_rev = 0
    v_err = ""
    c_err = ""

    while True:
        v_status, v_ver = _probe_vector(args.vector_container)
        c_status, c_ver = _probe_categraf(args.categraf_service)

        try:
            q = {"host": args.host, "api_addr": args.vector_api_addr, "prom_addr": args.vector_prom_addr}
            if args.ingest_uri:
                q["ingest_uri"] = args.ingest_uri
            sync_url = f"{base}/rd/collectors/sync?{urllib.parse.urlencode(q)}"
            bundle = _http_json("GET", sync_url, args.token)

            v_cfg = bundle.get("vector") or {}
            v_rev = int(v_cfg.get("revision") or 0)
            if args.vector_config and v_rev and v_rev != applied_v_rev and v_cfg.get("toml"):
                ok, err = _apply_vector(v_cfg["toml"], args.vector_config, args.vector_container)
                if ok:
                    applied_v_rev = v_rev
                    v_err = ""
                else:
                    v_err = err

            c_cfg = bundle.get("categraf") or {}
            c_rev = int(c_cfg.get("revision") or 0)
            if c_rev and c_rev != applied_c_rev:
                ok, err = _apply_categraf(c_cfg, args.categraf_conf_dir, args.categraf_service, only_plugins=only_plugins)
                if ok:
                    applied_c_rev = c_rev
                    c_err = ""
                else:
                    c_err = err
        except Exception as exc:
            v_err = f"sync error: {exc}"[:300]

        try:
            _http_json("POST", f"{base}/rd/collectors/heartbeat", args.token, {
                "host": args.host,
                "ip": ip,
                "host_group": args.group,
                "vector_status": v_status,
                "vector_version": v_ver,
                "vector_rev": applied_v_rev,
                "vector_error": v_err,
                "categraf_status": c_status,
                "categraf_version": c_ver,
                "categraf_rev": applied_c_rev,
                "categraf_error": c_err,
            })
        except Exception as exc:
            print(f"[yxl-collector-sync] heartbeat failed: {exc}", file=sys.stderr, flush=True)

        if args.once:
            break
        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    main()
