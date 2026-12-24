"""ObsHub Guided Service Onboarding Orchestrator.

Version History:
  - v0.4.2 (2026-12-24): 快速接入体验与 P0 运维闭环升级（OpenSpec: guided-onboarding-layout-and-capabilities）。
    解决问题：
      1) 新增 `POST /rd/wizard/onboarding/preflight`：提交前校验路径合法性（防穿越/敏感目录拦截）、
         检测节点与路径重叠冲突，并在硬超时 ≤3s / 读取 ≤4KB 限制内提供样本解析 Dry-run 字段预览；
      2) 新增 `POST /rd/wizard/onboarding/:id/disable`：受控业务下线/停用（仅停用关联 Vector 采集任务，
         生产护栏严禁删除 ES 历史日志库与夜莺告警规则）；
      3) 扩展 `create_onboarding` 支持可选 HTTP 可用性拨测（Categraf `collector_http_probes`）与
         HTTPS 域名 SSL 证书到期监控（`obshub-ssl-monitor`）一键联动，子项失败优雅降级不回滚主流程。
  - v0.4.0 (2026-12-23): 初版三步业务接入向导、5 类解析预设、6 语言 OTel 片段、3 层防重与真实探活。
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import secrets
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import collector_hub
import logdata

try:
    import cockpit_bff
except ImportError:
    cockpit_bff = None  # type: ignore

try:
    from n9e_bridge.datasource_sync import NightingaleSyncClient
except ImportError:
    NightingaleSyncClient = None  # type: ignore


SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_onboarding_records(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 service_name TEXT NOT NULL,
 env TEXT NOT NULL DEFAULT 'test',
 busi_group_id INTEGER NOT NULL DEFAULT 0,
 store_id INTEGER NOT NULL DEFAULT 0,
 store_name TEXT NOT NULL DEFAULT '',
 node_mode TEXT NOT NULL DEFAULT 'online',
 hosts_json TEXT NOT NULL DEFAULT '[]',
 log_paths_json TEXT NOT NULL DEFAULT '[]',
 log_preset TEXT NOT NULL DEFAULT 'springboot',
 trace_enabled INTEGER NOT NULL DEFAULT 0,
 trace_lang TEXT NOT NULL DEFAULT '',
 default_alerts_enabled INTEGER NOT NULL DEFAULT 0,
 vector_task_ids_json TEXT NOT NULL DEFAULT '[]',
 created_by TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'waiting',
 first_log_seen_at INTEGER NOT NULL DEFAULT 0,
 first_trace_seen_at INTEGER NOT NULL DEFAULT 0,
 created_at INTEGER NOT NULL DEFAULT 0,
 updated_at INTEGER NOT NULL DEFAULT 0,
 UNIQUE(service_name, env)
);
"""

MYSQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_onboarding_records (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  service_name VARCHAR(64) NOT NULL,
  env VARCHAR(32) NOT NULL DEFAULT 'test',
  busi_group_id BIGINT NOT NULL DEFAULT 0,
  store_id BIGINT NOT NULL DEFAULT 0,
  store_name VARCHAR(96) NOT NULL DEFAULT '',
  node_mode VARCHAR(16) NOT NULL DEFAULT 'online',
  hosts_json TEXT NOT NULL,
  log_paths_json TEXT NOT NULL,
  log_preset VARCHAR(32) NOT NULL DEFAULT 'springboot',
  trace_enabled TINYINT NOT NULL DEFAULT 0,
  trace_lang VARCHAR(24) NOT NULL DEFAULT '',
  default_alerts_enabled TINYINT NOT NULL DEFAULT 0,
  vector_task_ids_json TEXT NOT NULL,
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  status VARCHAR(24) NOT NULL DEFAULT 'waiting',
  first_log_seen_at BIGINT NOT NULL DEFAULT 0,
  first_trace_seen_at BIGINT NOT NULL DEFAULT 0,
  created_at BIGINT NOT NULL DEFAULT 0,
  updated_at BIGINT NOT NULL DEFAULT 0,
  UNIQUE KEY uk_onb_svc_env (service_name, env)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SERVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
ENV_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
FORBIDDEN_CHARS_RE = re.compile(r"[\x00-\x1f\x7f;|`$<>]")

SENSITIVE_PREFIXES = (
    "/etc/shadow",
    "/etc/passwd",
    "/etc/gshadow",
    "/etc/sudoers",
    "/etc/ssh",
    "/etc/ssl/private",
    "/etc/kubernetes",
    "/root/.ssh",
    "/root/.aws",
    "/root/.kube",
    "/root/.gnupg",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/var/run/docker.sock",
    "/run/docker.sock",
    "/var/run/secrets",
)

SENSITIVE_MARKERS = (
    "/.ssh",
    "/.aws",
    "/.kube",
    "/.gnupg",
    "/id_rsa",
    "/id_ed25519",
    "/docker.sock",
)

LOG_PRESETS: dict[str, dict] = {
    "springboot": {
        "id": "springboot",
        "name": "SpringBoot / Java",
        "description": "自动合并 Java Exception 多行堆栈，识别 ISO/斜杠/冒号毫秒时间戳与 OTel TraceID",
        "default_glob": "/data/app/{service}/logs/*.log",
        "extra_excludes": ["**/gc*.log", "**/*.hprof"],
        "multiline": "Java 堆栈自动合并",
    },
    "nginx-access": {
        "id": "nginx-access",
        "name": "Nginx 访问与错误日志",
        "description": "采集 Nginx access.log / error.log，支持状态码、上游超时与慢请求检索",
        "default_glob": "/var/log/nginx/*.log",
        "extra_excludes": ["**/*.gz"],
        "multiline": "单行访问日志 + 错误多行",
    },
    "python-traceback": {
        "id": "python-traceback",
        "name": "Python / FastAPI / Uvicorn",
        "description": "自动合并 Python Traceback 多行异常堆栈，支持 Uvicorn / Gunicorn 级别识别",
        "default_glob": "/data/app/{service}/logs/*.log",
        "extra_excludes": ["**/__pycache__/**"],
        "multiline": "Python Traceback 自动合并",
    },
    "go-zap-json": {
        "id": "go-zap-json",
        "name": "Go Zap / Logrus JSON",
        "description": "解析结构化 JSON 日志时间戳、级别与 trace_id 字段",
        "default_glob": "/data/app/{service}/logs/*.log",
        "extra_excludes": [],
        "multiline": "JSON 结构化单行",
    },
    "plain-multiline": {
        "id": "plain-multiline",
        "name": "通用纯文本 / 多行日志",
        "description": "兼容大多数以日期/时间开头的业务文本日志，默认过滤空行与压缩归档",
        "default_glob": "/var/log/{service}/*.log",
        "extra_excludes": [],
        "multiline": "日期开头自动合并",
    },
}

TRACE_LANGUAGES: dict[str, dict] = {
    "java": {"id": "java", "name": "Java (SpringBoot / JVM 零侵入 Agent)"},
    "python": {"id": "python", "name": "Python (FastAPI / Flask / Django)"},
    "go": {"id": "go", "name": "Go (OTel SDK)"},
    "nodejs": {"id": "nodejs", "name": "Node.js (Express / NestJS)"},
    "nginx": {"id": "nginx", "name": "Nginx (ngx_otel_module 动态模块)"},
    "docker-compose": {"id": "docker-compose", "name": "Docker Compose 环境变量模板"},
}

PRESET_DOMAIN_MAP: dict[str, list[str]] = {
    "nginx-access": ["edge-gateway", "app-general", "app-core"],
    "springboot": ["app-core", "app-general"],
    "python-traceback": ["app-core", "app-general"],
    "go-zap-json": ["app-core", "app-general"],
    "plain-multiline": ["app-general", "app-core"],
}

SHARED_DOMAIN_MARKERS = ("app-core", "app-general", "edge-gateway", "data-middleware", "infra-syslog", "sec-audit")


def normalize_new_store_name(service_name: str, env: str, custom_name: str = "") -> str:
    """Normalize a new dedicated store name to `{env}-{clean_service}` without duplicated env tokens."""
    custom = str(custom_name or "").strip().lower()
    if custom:
        if not SERVICE_NAME_RE.fullmatch(custom) or "--" in custom:
            raise ValidationProblem(
                "日志库名称须为 2~63 位小写字母、数字、连字符(-)或下划线(_)，且不能包含连续 --",
                field="store_name",
                code="INVALID_STORE_NAME",
            )
        return custom
    svc = service_name
    for sep in ("-", "_"):
        if svc.startswith(env + sep) and len(svc) > len(env) + 1:
            svc = svc[len(env) + 1 :]
        if svc.endswith(sep + env) and len(svc) > len(env) + 1:
            svc = svc[: -(len(env) + 1)]
    svc = svc.strip("-_")
    if not svc or svc == env:
        return f"{env}-{service_name}"[:63]
    return f"{env}-{svc}"[:63]


def recommend_store_id(stores: list[dict], env: str, log_preset: str) -> int | None:
    """Pick the best existing standard domain store matching `(env, log_preset)`."""
    by_name = {str(s.get("name") or "").lower(): int(s["id"]) for s in stores}
    domains = PRESET_DOMAIN_MAP.get(log_preset, ["app-general", "app-core"])
    for dom in domains:
        exact = f"{env}-{dom}"
        if exact in by_name:
            return by_name[exact]
    if env != "prod":
        for dom in domains:
            if dom in by_name:
                return by_name[dom]
    return None


def _build_log_link(store_id: int, env: str, service_name: str) -> str:
    kql = f'fields.service_name:"{service_name}"'
    return f"/view/search?store_id={store_id}&env={urllib.parse.quote(env)}&query_string={urllib.parse.quote(kql)}"


class ValidationProblem(logdata.Problem):
    """Structured 400 validation error carrying field & error details."""

    def __init__(self, message: str, *, field: str = "", code: str = "VALIDATION_ERROR", errors: list[dict] | None = None):
        super().__init__(400, message)
        self.message = message
        self.field = field
        self.code = code
        self.errors = errors or ([{"field": field, "code": code, "message": message}] if field else [])


class ConflictProblem(logdata.Problem):
    """Structured 409 conflict error for duplicate service onboarding or overlapping host log paths."""

    def __init__(
        self,
        message: str,
        *,
        field: str = "",
        code: str = "CONFLICT",
        existing: dict | None = None,
        conflicts: list[dict] | None = None,
    ):
        super().__init__(409, message)
        self.message = message
        self.field = field
        self.code = code
        self.existing = existing
        self.conflicts = conflicts or []


def _paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if two normalized log paths/globs can match the same physical file."""
    a = posixpath.normpath(str(path_a or "").strip())
    b = posixpath.normpath(str(path_b or "").strip())
    if not a or not b:
        return False
    if a == b:
        return True
    if fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a):
        return True
    # Handle recursive /** glob containment
    for glob_p, other_p in ((a, b), (b, a)):
        if "/**" in glob_p:
            prefix = glob_p.split("/**", 1)[0].rstrip("/") + "/"
            if other_p.startswith(prefix):
                return True
    return False


def _detect_host_path_conflicts(
    db,
    *,
    hosts: list[str],
    log_paths: list[str],
    exclude_task_ids: set[int],
    exclude_task_names: set[str],
) -> list[dict]:
    """Scan enabled Vector tasks on target hosts for identical or overlapping log paths."""
    if not hosts or not log_paths:
        return []
    target_hosts = set(hosts)
    rows = db.execute(
        "SELECT id, name, host, store_id, include_json FROM collector_vector_tasks WHERE enabled=1"
    ).fetchall()
    store_names = {
        int(r["id"]): str(r["name"])
        for r in db.execute("SELECT id, name FROM rdlog_stores").fetchall()
    }
    conflicts: list[dict] = []
    for r in rows:
        tid = int(r["id"])
        tname = str(r["name"] or "")
        thost = str(r["host"] or "")
        if tid in exclude_task_ids or tname in exclude_task_names:
            continue
        if thost != "*" and thost not in target_hosts and "*" not in target_hosts:
            continue
        try:
            inc = json.loads(r["include_json"] or "[]")
        except Exception:
            inc = []
        for new_p in log_paths:
            for ex_p in inc:
                if _paths_overlap(new_p, str(ex_p)):
                    conflicts.append({
                        "host": thost,
                        "new_path": new_p,
                        "existing_path": str(ex_p),
                        "existing_task": tname,
                        "existing_task_id": tid,
                        "existing_store_id": int(r["store_id"] or 0),
                        "existing_store": store_names.get(int(r["store_id"] or 0), f"#{r['store_id']}"),
                    })
                    break
    return conflicts


def _now() -> int:
    return int(time.time())


def _normalize_service_name(raw) -> str:
    s = str(raw or "").strip().lower()
    if not s or not SERVICE_NAME_RE.fullmatch(s):
        raise ValidationProblem(
            "业务名称须为 2~63 位小写字母、数字、连字符(-)或下划线(_)，且以字母或数字开头",
            field="service_name",
            code="INVALID_SERVICE_NAME",
        )
    return s


def _normalize_env(raw, default_env: str = "test") -> str:
    s = str(raw or default_env).strip().lower()
    if not s or s == "all" or not ENV_CODE_RE.fullmatch(s):
        raise ValidationProblem(
            "运行环境编码须为 1~32 位小写字母、数字、下划线或连字符，且不能为 all",
            field="env",
            code="INVALID_ENV",
        )
    return s


def validate_log_paths(raw_paths) -> list[str]:
    """Validate and normalize log collection paths, blocking traversal and sensitive system paths."""
    if raw_paths is None:
        items: list[str] = []
    elif isinstance(raw_paths, str):
        items = [line.strip() for line in re.split(r"[\r\n,]+", raw_paths) if line.strip()]
    elif isinstance(raw_paths, list):
        items = [str(x).strip() for x in raw_paths if str(x).strip()]
    else:
        raise ValidationProblem("日志目录必须为字符串数组或换行分隔路径", field="log_paths", code="INVALID_LOG_PATH")

    if not items:
        raise ValidationProblem("请至少填写一条日志采集路径（例如 /data/app/order/logs/*.log）", field="log_paths", code="EMPTY_LOG_PATHS")
    if len(items) > 32:
        raise ValidationProblem("单次向导最多配置 32 条日志路径", field="log_paths", code="TOO_MANY_LOG_PATHS")

    cleaned: list[str] = []
    errors: list[dict] = []
    for raw in items:
        if len(raw) > 512:
            errors.append({"field": "log_paths", "value": raw[:64], "code": "PATH_TOO_LONG", "message": "日志路径长度不能超过 512 字符"})
            continue
        if FORBIDDEN_CHARS_RE.search(raw):
            errors.append({"field": "log_paths", "value": raw, "code": "INVALID_CHARS", "message": f"路径包含非法控制字符或 Shell 特殊符号: {raw}"})
            continue
        if not raw.startswith("/"):
            errors.append({"field": "log_paths", "value": raw, "code": "RELATIVE_PATH_FORBIDDEN", "message": f"仅允许绝对路径（须以 / 开头），拒绝相对路径: {raw}"})
            continue
        raw_parts = raw.split("/")
        if ".." in raw_parts:
            errors.append({"field": "log_paths", "value": raw, "code": "PATH_TRAVERSAL_FORBIDDEN", "message": f"禁止包含父级目录跳转 '..'（路径穿越防护）: {raw}"})
            continue

        norm = posixpath.normpath(raw)
        if raw.endswith("/") and not norm.endswith("/"):
            # Directory path -> auto-append *.log glob
            norm = norm + "/*.log"

        if norm in ("/", "/*", "/**", "/*.log"):
            errors.append({"field": "log_paths", "value": raw, "code": "ROOT_PATH_FORBIDDEN", "message": f"禁止直接采集根目录: {raw}"})
            continue

        low = norm.lower()
        blocked_reason = ""
        for prefix in SENSITIVE_PREFIXES:
            if low == prefix or low.startswith(prefix + "/"):
                blocked_reason = f"路径命中系统敏感目录黑名单 ({prefix}): {raw}"
                break
        if not blocked_reason:
            for marker in SENSITIVE_MARKERS:
                if marker in low:
                    blocked_reason = f"路径命中敏感凭据/套接字黑名单 ({marker}): {raw}"
                    break
        if blocked_reason:
            errors.append({"field": "log_paths", "value": raw, "code": "SENSITIVE_PATH_FORBIDDEN", "message": blocked_reason})
            continue

        if norm not in cleaned:
            cleaned.append(norm)

    if errors:
        raise ValidationProblem(errors[0]["message"], field="log_paths", code=errors[0]["code"], errors=errors)
    return cleaned


def _public_base_url(request_host: str = "") -> str:
    explicit = os.environ.get("OBSHUB_PUBLIC_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    host = (request_host or "").strip()
    if host:
        if host.startswith(("http://", "https://")):
            return host.rstrip("/")
        return f"http://{host}"
    return "http://<OBSHUB_HOST>:18090"


def _public_otlp_endpoints(request_host: str = "") -> tuple[str, str]:
    base = _public_base_url(request_host)
    parsed = urllib.parse.urlsplit(base)
    host_only = parsed.hostname or "<OBSHUB_HOST>"
    grpc_ep = os.environ.get("OBSHUB_OTLP_GRPC_PUBLIC", "").strip() or f"http://{host_only}:4317"
    http_ep = os.environ.get("OBSHUB_OTLP_HTTP_PUBLIC", "").strip() or f"http://{host_only}:4318"
    return grpc_ep, http_ep


def render_otel_snippet(service_name: str, env: str, lang: str, request_host: str = "") -> dict:
    """Generate copy-paste OTel instrumentation snippet for the chosen language."""
    grpc_ep, http_ep = _public_otlp_endpoints(request_host)
    lang_key = (lang or "java").strip().lower()
    if lang_key not in TRACE_LANGUAGES:
        lang_key = "java"

    if lang_key == "java":
        cmd = (
            f"java -javaagent:/opt/obshub/opentelemetry-javaagent.jar \\\n"
            f"  -Dotel.service.name={service_name} \\\n"
            f"  -Dotel.resource.attributes=deployment.environment={env} \\\n"
            f"  -Dotel.exporter.otlp.endpoint={grpc_ep} \\\n"
            f"  -Dotel.exporter.otlp.protocol=grpc \\\n"
            f"  -Dotel.metrics.exporter=none \\\n"
            f"  -Dotel.logs.exporter=none \\\n"
            f"  -jar your-app.jar"
        )
        note = "下载官方 opentelemetry-javaagent.jar 后直接追加到 JVM 启动参数，零代码改造即可上报链路并自动生成 RED 指标。"
    elif lang_key == "python":
        cmd = (
            f"pip install opentelemetry-distro opentelemetry-exporter-otlp\n"
            f"opentelemetry-bootstrap -a install\n\n"
            f"OTEL_SERVICE_NAME={service_name} \\\n"
            f"OTEL_RESOURCE_ATTRIBUTES=deployment.environment={env} \\\n"
            f"OTEL_EXPORTER_OTLP_ENDPOINT={http_ep} \\\n"
            f"OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf \\\n"
            f"OTEL_METRICS_EXPORTER=none \\\n"
            f"opentelemetry-instrument python app.py"
        )
        note = "使用 opentelemetry-instrument 自动注入 FastAPI / Flask / Django / Requests / PyMySQL 链路。"
    elif lang_key == "go":
        cmd = (
            f"export OTEL_SERVICE_NAME={service_name}\n"
            f"export OTEL_RESOURCE_ATTRIBUTES=deployment.environment={env}\n"
            f"export OTEL_EXPORTER_OTLP_ENDPOINT={grpc_ep}\n"
            f"export OTEL_EXPORTER_OTLP_PROTOCOL=grpc\n"
            f"# 在 Go 启动入口使用 otlptracegrpc.New(ctx) 初始化 TracerProvider"
        )
        note = "Go 应用通过标准 OTel 环境变量自动对接 ObsHub OTLP gRPC 入口，自动生成调用链与 RED 黄金指标。"
    elif lang_key == "nodejs":
        cmd = (
            f"npm install @opentelemetry/auto-instrumentations-node @opentelemetry/exporter-trace-otlp-http\n\n"
            f"OTEL_SERVICE_NAME={service_name} \\\n"
            f"OTEL_RESOURCE_ATTRIBUTES=deployment.environment={env} \\\n"
            f"OTEL_EXPORTER_OTLP_ENDPOINT={http_ep} \\\n"
            f"NODE_OPTIONS=\"--require @opentelemetry/auto-instrumentations-node/register\" \\\n"
            f"node server.js"
        )
        note = "通过 NODE_OPTIONS 零侵入挂载 Node.js 自动埋点。"
    elif lang_key == "nginx":
        grpc_host = urllib.parse.urlsplit(grpc_ep).netloc or grpc_ep.replace("http://", "").replace("https://", "")
        cmd = (
            f"# 需 Nginx 已安装官方动态模块 ngx_otel_module.so\n"
            f"load_module modules/ngx_otel_module.so;\n\n"
            f"http {{\n"
            f"    otel_exporter {{\n"
            f"        endpoint {grpc_host};\n"
            f"    }}\n"
            f"    otel_service_name {service_name};\n"
            f"    otel_resource_attr deployment.environment {env};\n"
            f"    otel_trace on;\n"
            f"    otel_trace_context propagate;\n"
            f"}}"
        )
        note = "仅适用于已编译/安装 ngx_otel_module 的 Nginx；常规 Nginx 只需日志采集，建议取消勾选上方 OTel 开关。"
    else:
        cmd = (
            f"environment:\n"
            f"  OTEL_SERVICE_NAME: \"{service_name}\"\n"
            f"  OTEL_RESOURCE_ATTRIBUTES: \"deployment.environment={env}\"\n"
            f"  OTEL_EXPORTER_OTLP_ENDPOINT: \"{grpc_ep}\"\n"
            f"  OTEL_EXPORTER_OTLP_PROTOCOL: \"grpc\"\n"
            f"  OTEL_METRICS_EXPORTER: \"none\""
        )
        note = "将以上环境变量粘贴到 docker-compose.yaml 对应业务服务的 environment 字段即可。"

    return {
        "lang": lang_key,
        "title": TRACE_LANGUAGES[lang_key]["name"],
        "otlp_grpc": grpc_ep,
        "otlp_http": http_ep,
        "command": cmd,
        "note": note,
    }


def render_new_node_command(
    *,
    service_name: str,
    env: str,
    log_paths: list[str],
    collector_token: str,
    request_host: str = "",
) -> dict:
    """Render a one-line copy-paste bootstrap command for a brand new server."""
    base = _public_base_url(request_host)
    first_path = log_paths[0] if log_paths else f"/data/app/{service_name}/logs/*.log"
    cmd = (
        f"curl -fsSL '{base}/rd/collectors/agent-sync.py' -o /usr/local/bin/obshub-collector-sync.py && \\\n"
        f"OBSHUB_SERVER='{base}' \\\n"
        f"OBSHUB_COLLECTOR_TOKEN='{collector_token}' \\\n"
        f"OBSHUB_HOST=\"$(hostname)\" \\\n"
        f"OBSHUB_HOST_GROUP='{env}' \\\n"
        f"python3 /usr/local/bin/obshub-collector-sync.py --once"
    )
    note = (
        f"在新服务器执行后，节点将自动注册至 ObsHub 并每 15 秒同步 Vector 采集配置"
        f"（目标路径：{first_path}）；如需常驻运行可去掉 --once 或配置 systemd。"
    )
    return {
        "command": cmd,
        "token": collector_token,
        "server_url": base,
        "note": note,
    }


def _reuse_existing_store(db, actor, store_id: int) -> dict:
    row = logdata.visible_store(db, actor, store_id)
    sid = int(row["id"])
    sname = str(row["name"])
    key_row = db.execute("SELECT api_key FROM collector_store_keys WHERE store_id=?", (sid,)).fetchone()
    api_key = key_row["api_key"] if key_row else ""
    key_auto_bound = False
    if not api_key:
        # Only auto-rotate & bind when this existing store has zero active Vector tasks,
        # so we never disrupt existing external shippers while making unused standard stores plug-and-play.
        task_cnt = 0
        try:
            task_cnt = int(
                db.execute("SELECT COUNT(*) FROM collector_vector_tasks WHERE store_id=?", (sid,)).fetchone()[0] or 0
            )
        except Exception:
            task_cnt = 0
        if task_cnt == 0:
            try:
                st, rot = logdata.dispatch(db, "POST", f"/rd/stores/{sid}/rotate-key", {}, {}, actor)
                if st == 200 and isinstance(rot, dict) and rot.get("api_key"):
                    api_key = str(rot["api_key"])
                    collector_hub.bind_store_key(db, actor, sid, api_key)
                    key_auto_bound = True
            except Exception:
                pass
    return {
        "store_id": sid,
        "store_name": sname,
        "created": False,
        "reused": True,
        "key_bound": bool(api_key),
        "key_auto_bound": key_auto_bound,
        "n9e_sync": {"ok": True, "detail": "existing-store"},
    }


def _find_or_create_store(db, actor, *, store_name: str, busi_group_id: int, service_name: str, env: str, log_preset: str) -> dict:
    row = db.execute("SELECT id, name, busi_group_id FROM rdlog_stores WHERE name=?", (store_name,)).fetchone()
    n9e_sync = {"ok": True, "detail": "skipped"}
    if row is not None:
        sid = int(row["id"])
        created = False
        key_row = db.execute("SELECT api_key FROM collector_store_keys WHERE store_id=?", (sid,)).fetchone()
        api_key = key_row["api_key"] if key_row else ""
        if not api_key:
            # Rotate key only when no managed collector key exists yet
            rotated = logdata.rotate_key(db, sid, actor) if hasattr(logdata, "rotate_key") else {}
            api_key = rotated.get("api_key", "")
            if api_key:
                collector_hub.bind_store_key(db, actor, sid, api_key)
    else:
        created = True
        res = logdata.create_store(
            db,
            {
                "name": store_name,
                "busi_group_id": busi_group_id,
                "description": f"快速接入向导自动创建 · service={service_name}, env={env}, preset={log_preset}",
            },
            actor,
        )
        sid = int(res["id"])
        api_key = res.get("api_key") or ""
        if api_key:
            collector_hub.bind_store_key(db, actor, sid, api_key)
        if NightingaleSyncClient is not None:
            sync_res = NightingaleSyncClient().sync_index_pattern(
                store_name=store_name,
                index_pattern=f"yxl-{store_name}-*",
                busi_group_id=busi_group_id,
            )
            n9e_sync = {"ok": sync_res.ok, "detail": sync_res.detail}
    return {
        "store_id": sid,
        "store_name": store_name,
        "created": created,
        "key_bound": bool(api_key),
        "n9e_sync": n9e_sync,
    }


def _upsert_vector_task_for_host(
    db,
    actor,
    *,
    service_name: str,
    env: str,
    host: str,
    store_id: int,
    log_paths: list[str],
    log_preset: str,
) -> dict:
    task_name = f"onb-{service_name}-{env}-{host}"[:96]
    preset = LOG_PRESETS.get(log_preset, LOG_PRESETS["plain-multiline"])
    excludes = list(dict.fromkeys(list(collector_hub.DEFAULT_VECTOR_EXCLUDES) + list(preset.get("extra_excludes") or [])))
    prev = db.execute("SELECT id FROM collector_vector_tasks WHERE name=?", (task_name,)).fetchone()
    payload = {
        "name": task_name,
        "host": host,
        "store_id": store_id,
        "source_kind": "file",
        "include": log_paths,
        "exclude": excludes,
        "enabled": True,
    }
    if prev is not None:
        payload["id"] = int(prev["id"])
    return collector_hub.save_vector_task(db, actor, payload)


def _format_record(row) -> dict:
    d = dict(row)
    for src, dst in (("hosts_json", "hosts"), ("log_paths_json", "log_paths"), ("vector_task_ids_json", "vector_task_ids")):
        try:
            d[dst] = json.loads(d.pop(src) or "[]")
        except Exception:
            d[dst] = []
    d["trace_enabled"] = bool(d.get("trace_enabled"))
    d["default_alerts_enabled"] = bool(d.get("default_alerts_enabled"))
    return d


def list_records(db, actor) -> list[dict]:
    rows = db.execute("SELECT * FROM rd_onboarding_records ORDER BY updated_at DESC, id DESC LIMIT 100").fetchall()
    return [_format_record(r) for r in rows]


def _list_visible_stores(db, actor) -> list[dict]:
    clause, args = logdata.scope_clause(actor)
    rows = db.execute("SELECT s.id, s.name FROM rdlog_stores s WHERE " + clause + " ORDER BY s.id", args).fetchall()
    out: list[dict] = []
    for r in rows:
        sid = int(r["id"])
        desc = ""
        try:
            desc = str(logdata.extra_policy(db, sid).get("description") or "")
        except Exception:
            pass
        out.append({"id": sid, "name": str(r["name"]), "description": desc})
    return out


def get_meta(db, actor, request_host: str = "") -> dict:
    envs_info = logdata.list_envs(db, actor, include_discovered=False)
    nodes = collector_hub.list_nodes(db)
    records = list_records(db, actor)
    stores = _list_visible_stores(db, actor)
    grpc_ep, http_ep = _public_otlp_endpoints(request_host)
    return {
        "envs": envs_info.get("items") or [],
        "default_env": envs_info.get("default_env") or "test",
        "nodes": nodes,
        "stores": stores,
        "presets": list(LOG_PRESETS.values()),
        "preset_domains": PRESET_DOMAIN_MAP,
        "trace_languages": list(TRACE_LANGUAGES.values()),
        "otlp_endpoints": {"grpc": grpc_ep, "http": http_ep},
        "records": records,
        "can_write": bool(actor and actor.get("role") == "admin"),
    }


def _validate_probe_url(raw_url: str) -> tuple[str, str, int]:
    """Validate optional HTTP/HTTPS health-check URL; returns (clean_url, hostname, port)."""
    url = str(raw_url or "").strip()
    if not url:
        return "", "", 0
    if len(url) > 512 or FORBIDDEN_CHARS_RE.search(url):
        raise ValidationProblem("拨测地址包含非法字符或超长", field="probe_url", code="INVALID_PROBE_URL")
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValidationProblem("拨测地址必须以 http:// 或 https:// 开头并包含有效域名/IP", field="probe_url", code="INVALID_PROBE_URL")
    port = parsed.port or (443 if scheme == "https" else 80)
    return url, parsed.hostname.lower(), int(port)


def _register_ssl_domain(
    hostname: str,
    port: int,
    *,
    service_name: str,
    env: str,
    auth_header: str = "",
) -> dict:
    """Idempotently register HTTPS domain in obshub-ssl-monitor with strict 3s timeout."""
    ssl_base = os.environ.get("OBSHUB_SSL_MONITOR_URL", "http://obshub-ssl-monitor:19690").strip().rstrip("/")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if auth_header:
        headers["Authorization"] = auth_header
    payload = json.dumps(
        {
            "hostname": hostname,
            "port": port,
            "sni_name": hostname,
            "name": f"{service_name} ({env})",
            "note": f"ObsHub 快速接入自动注册 ({env}/{service_name})",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(f"{ssl_base}/api/v1/ssl/probe", data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            return {"ok": True, "domain": hostname, "port": port, "id": body.get("id"), "days_left": body.get("days_left")}
    except Exception as exc:
        return {"ok": False, "domain": hostname, "port": port, "error": str(exc)}


PRESET_SAMPLE_LINES: dict[str, list[str]] = {
    "springboot": [
        "2026-12-24 10:20:01.412 INFO  [http-nio-8080-exec-3] [trace_id=4bf92f3577b34da6a3ce929d0e0e4736] c.e.OrderController - create order ok cost_ms=42",
        "2026-12-24 10:20:03.908 ERROR [http-nio-8080-exec-7] [trace_id=8a21c041e7f24d1098bc1102a74d9211] c.e.PayService - upstream timeout status=504",
    ],
    "nginx-access": [
        '10.10.2.15 - - [24/Dec/2026:10:20:01 +0800] "GET /api/v1/orders HTTP/1.1" 200 1842 "-" "curl/8.4.0" rt=0.031',
        '10.10.2.18 - - [24/Dec/2026:10:20:04 +0800] "POST /api/v1/pay HTTP/1.1" 502 559 "-" "Mozilla/5.0" rt=5.002',
    ],
    "python-traceback": [
        "2026-12-24 10:20:01,210 INFO uvicorn.access 10.10.2.9 - POST /api/infer 200 185ms",
        "2026-12-24 10:20:05,882 ERROR app.worker ValueError: invalid payload field=user_id",
    ],
    "go-zap-json": [
        '{"ts":"2026-12-24T10:20:01.102+08:00","level":"info","caller":"api/handler.go:88","msg":"request ok","trace_id":"7f21ab90c3e4","latency_ms":19}',
        '{"ts":"2026-12-24T10:20:04.511+08:00","level":"error","caller":"repo/db.go:142","msg":"connection reset","status":500}',
    ],
    "plain-multiline": [
        "2026-12-24 10:20:01 [INFO] worker started pid=12401 queue=default",
        "2026-12-24 10:20:04 [WARN] retry attempt=2 target=redis-primary",
    ],
}

_SENSITIVE_MASK_RE = re.compile(
    r"(?i)(Bearer\s+[A-Za-z0-9._\-]{8,}|(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*[^\s,;\"']{4,})"
)


def _redact_sample_line(line: str) -> str:
    return _SENSITIVE_MASK_RE.sub("[REDACTED]", line)[:400]


def _extract_preview_fields(log_preset: str, line: str) -> dict:
    clean = line.strip()
    if log_preset == "go-zap-json" or (clean.startswith("{") and clean.endswith("}")):
        try:
            obj = json.loads(clean)
            if isinstance(obj, dict):
                return {str(k): str(v)[:120] for k, v in list(obj.items())[:8]}
        except Exception:
            pass
    out: dict[str, str] = {}
    m_ts = re.search(r"(\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)", clean)
    if m_ts:
        out["timestamp"] = m_ts.group(1)
    m_lvl = re.search(r"\b(ERROR|WARN|WARNING|INFO|DEBUG|FATAL)\b", clean, re.I)
    if m_lvl:
        out["level"] = m_lvl.group(1).upper()
    m_tid = re.search(r"(?:trace_?id|traceId)[=:\s\"]+([a-fA-F0-9]{8,32})", clean)
    if m_tid:
        out["trace_id"] = m_tid.group(1)
    m_http = re.search(r'"(GET|POST|PUT|DELETE|PATCH|HEAD)\s+([^"\s]+)\s+HTTP/[\d.]+"\s+(\d{3})', clean)
    if m_http:
        out["http_method"] = m_http.group(1)
        out["http_path"] = m_http.group(2)
        out["http_status"] = m_http.group(3)
    if not out:
        out["message"] = clean[:160]
    else:
        out["message"] = clean[:120]
    return out


def preflight_onboarding(db, actor, body: dict) -> dict:
    """v0.4.2: Pre-submission log path security guard, overlap check & <=4KB sample parse dry-run."""
    started = time.monotonic()
    log_preset = str(body.get("log_preset") or "springboot").strip().lower()
    if log_preset not in LOG_PRESETS:
        raise ValidationProblem(f"不支持的日志解析模板: {log_preset}", field="log_preset", code="INVALID_LOG_PRESET")

    normalized_paths = validate_log_paths(body.get("log_paths"))
    node_mode = str(body.get("node_mode") or "online").strip().lower()
    raw_hosts = body.get("hosts")
    if isinstance(raw_hosts, str):
        hosts = [h.strip() for h in re.split(r"[\r\n,]+", raw_hosts) if h.strip()]
    elif isinstance(raw_hosts, list):
        hosts = [str(h).strip() for h in raw_hosts if str(h).strip()]
    else:
        hosts = []

    edit_record_id = int(body.get("edit_record_id") or 0) if str(body.get("edit_record_id") or "").isdigit() else 0
    own_task_ids: set[int] = set()
    if edit_record_id > 0:
        ex = db.execute("SELECT vector_task_ids_json FROM rd_onboarding_records WHERE id=?", (edit_record_id,)).fetchone()
        if ex is not None:
            try:
                own_task_ids = {int(x) for x in json.loads(ex["vector_task_ids_json"] or "[]")}
            except Exception:
                own_task_ids = set()

    conflicts = (
        _detect_host_path_conflicts(
            db,
            hosts=hosts,
            log_paths=normalized_paths,
            exclude_task_ids=own_task_ids,
            exclude_task_names=set(),
        )
        if node_mode == "online" and hosts
        else []
    )

    node_map = {n["host"]: n for n in collector_hub.list_nodes(db)}
    node_checks: list[dict] = []
    for h in hosts:
        n = node_map.get(h)
        node_checks.append(
            {
                "host": h,
                "online": bool(n and n.get("online")),
                "vector_status": (n or {}).get("vector_status", "unknown"),
                "ip": (n or {}).get("ip", ""),
            }
        )

    # Local readable file tail probe (strictly <= 4KB, <= 5 lines, <= 3s budget)
    sampled_lines: list[str] = []
    probe_mode = "static_preset_preview"
    sample_source = "preset_example"
    user_sample = str(body.get("sample_line") or "").strip()
    if user_sample:
        sampled_lines = [_redact_sample_line(ln) for ln in user_sample.splitlines()[:5] if ln.strip()]
        probe_mode = "custom_sample_dryrun"
        sample_source = "user_input"
    else:
        import glob as _glob

        for p in normalized_paths:
            if time.monotonic() - started > 2.5:
                break
            try:
                matched_files = [f for f in _glob.glob(p) if os.path.isfile(f)]
                if matched_files:
                    target_file = matched_files[0]
                    with open(target_file, "rb") as fp:
                        fp.seek(0, os.SEEK_END)
                        size = fp.tell()
                        fp.seek(max(0, size - 4096), os.SEEK_SET)
                        chunk = fp.read(4096).decode("utf-8", errors="replace")
                    lines = [_redact_sample_line(ln) for ln in chunk.splitlines() if ln.strip()][-5:]
                    if lines:
                        sampled_lines = lines
                        probe_mode = "live_file_sample"
                        sample_source = target_file
                        break
            except Exception:
                continue

    if not sampled_lines:
        sampled_lines = PRESET_SAMPLE_LINES.get(log_preset, PRESET_SAMPLE_LINES["plain-multiline"])

    parsed_preview = [
        {"raw": ln, "fields": _extract_preview_fields(log_preset, ln)}
        for ln in sampled_lines[:3]
    ]

    note = (
        f"已在本地读取目标文件尾部样本（≤4KB）并完成 {LOG_PRESETS[log_preset]['name']} 试跑解析"
        if probe_mode == "live_file_sample"
        else (
            "已基于自定义日志样本完成字段试跑解析"
            if probe_mode == "custom_sample_dryrun"
            else "路径安全守卫与语法校验已通过；远程/新节点文件将在 Vector 15 秒热加载后开始采集，下方为所选模板的标准字段解析预览"
        )
    )

    return {
        "ok": True,
        "mode": probe_mode,
        "sample_source": sample_source,
        "log_preset": log_preset,
        "normalized_paths": normalized_paths,
        "node_checks": node_checks,
        "conflicts": conflicts,
        "parsed_preview": parsed_preview,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "note": note,
    }


def disable_onboarding(db, actor, record_id) -> dict:
    """v0.4.2: Controlled service offboarding — disables Vector tasks only, NEVER deletes ES store or alert rules."""
    logdata.require_admin(actor)
    rid = logdata.integer(record_id, "接入记录 ID", 1)
    row = db.execute("SELECT * FROM rd_onboarding_records WHERE id=?", (rid,)).fetchone()
    if row is None:
        logdata.fail("接入记录不存在", 404)

    rec = _format_record(row)
    now_ts = _now()
    disabled_task_ids: list[int] = []
    for tid in rec.get("vector_task_ids") or []:
        try:
            itid = int(tid)
        except Exception:
            continue
        db.execute(
            "UPDATE collector_vector_tasks SET enabled=0, revision=revision+1, updated_at=? WHERE id=?",
            (now_ts, itid),
        )
        disabled_task_ids.append(itid)

    db.execute(
        "UPDATE rd_onboarding_records SET status='disabled', updated_at=? WHERE id=?",
        (now_ts, rid),
    )
    updated_row = db.execute("SELECT * FROM rd_onboarding_records WHERE id=?", (rid,)).fetchone()
    return {
        "ok": True,
        "id": rid,
        "record": _format_record(updated_row),
        "disabled_task_ids": disabled_task_ids,
        "preserved": {
            "store_id": int(rec.get("store_id") or 0),
            "store_name": rec.get("store_name") or "",
            "historical_logs_kept": True,
            "alert_rules_kept": True,
        },
        "message": f"已停用 {rec['service_name']} ({rec['env']}) 关联的 {len(disabled_task_ids)} 条 Vector 采集任务；历史日志库与告警规则已安全保留。",
    }


def create_onboarding(db, actor, body: dict, *, request_host: str = "", auth_header: str = "") -> dict:
    logdata.require_admin(actor)
    envs_info = logdata.list_envs(db, actor, include_discovered=False)
    default_env = envs_info.get("default_env") or "test"

    service_name = _normalize_service_name(body.get("service_name"))
    env = _normalize_env(body.get("env"), default_env=default_env)
    log_preset = str(body.get("log_preset") or "springboot").strip().lower()
    if log_preset not in LOG_PRESETS:
        raise ValidationProblem(
            f"不支持的日志解析模板: {log_preset}",
            field="log_preset",
            code="INVALID_LOG_PRESET",
        )

    log_paths = validate_log_paths(body.get("log_paths"))

    node_mode = str(body.get("node_mode") or "online").strip().lower()
    if node_mode not in ("online", "new"):
        raise ValidationProblem("node_mode 仅支持 online 或 new", field="node_mode", code="INVALID_NODE_MODE")

    raw_hosts = body.get("hosts")
    if isinstance(raw_hosts, str):
        hosts = [h.strip() for h in re.split(r"[\r\n,]+", raw_hosts) if h.strip()]
    elif isinstance(raw_hosts, list):
        hosts = [str(h).strip() for h in raw_hosts if str(h).strip()]
    else:
        hosts = []

    if node_mode == "online":
        if not hosts:
            raise ValidationProblem("在线节点模式下请至少选择一个采集节点", field="hosts", code="EMPTY_HOSTS")
        for h in hosts:
            collector_hub._clean_host(h, allow_wildcard=True)

    # Layer 1 duplicate guard: reject silent overwrite of existing (service_name, env) unless explicitly editing/confirmed
    existing = db.execute(
        "SELECT * FROM rd_onboarding_records WHERE service_name=? AND env=?",
        (service_name, env),
    ).fetchone()
    allow_overwrite = bool(body.get("allow_overwrite"))
    edit_record_id = int(body.get("edit_record_id") or 0) if str(body.get("edit_record_id") or "").isdigit() else 0
    if existing is not None and not allow_overwrite and edit_record_id != int(existing["id"]):
        ex_fmt = _format_record(existing)
        raise ConflictProblem(
            f"业务 {service_name} ({env}) 已接入日志库 {ex_fmt.get('store_name') or '-'}，请使用「编辑」更新配置或确认覆盖，避免误冲掉已有采集策略",
            field="service_name",
            code="DUPLICATE_SERVICE_ONBOARDING",
            existing=ex_fmt,
        )

    # Layer 2 host + log_path overlap guard: prevent duplicate collection of the same file by two Vector tasks
    own_task_ids: set[int] = set()
    if existing is not None:
        try:
            own_task_ids = {int(x) for x in json.loads(existing["vector_task_ids_json"] or "[]")}
        except Exception:
            own_task_ids = set()
    check_hosts = hosts if node_mode == "online" else ["*"]
    own_task_names = {f"onb-{service_name}-{env}-{h}"[:96] for h in check_hosts}
    if not bool(body.get("ignore_path_conflicts")):
        path_conflicts = _detect_host_path_conflicts(
            db,
            hosts=check_hosts,
            log_paths=log_paths,
            exclude_task_ids=own_task_ids,
            exclude_task_names=own_task_names,
        )
        if path_conflicts:
            c0 = path_conflicts[0]
            raise ConflictProblem(
                f"节点 {c0['host']} 上的路径 {c0['new_path']} 与已有任务 {c0['existing_task']}（日志库 {c0['existing_store']}，路径 {c0['existing_path']}）重叠，继续下发会导致同一文件重复采集与双倍存储",
                field="log_paths",
                code="LOG_PATH_CONFLICT",
                conflicts=path_conflicts,
            )

    trace_enabled = bool(body.get("trace_enabled"))
    trace_lang = str(body.get("trace_lang") or ("java" if trace_enabled else "")).strip().lower()
    if trace_enabled and trace_lang not in TRACE_LANGUAGES:
        raise ValidationProblem(f"不支持的链路语言: {trace_lang}", field="trace_lang", code="INVALID_TRACE_LANG")

    default_alerts_enabled = bool(body.get("default_alerts_enabled"))

    bg_raw = body.get("busi_group_id")
    if bg_raw in (None, ""):
        bg_ids = actor.get("busi_group_ids") or []
        busi_group_id = int(bg_ids[0]) if bg_ids else 1
    else:
        busi_group_id = logdata.integer(bg_raw, "业务组 ID", 0, 1_000_000_000)

    store_mode = str(body.get("store_mode") or "").strip().lower()
    raw_store_id = body.get("store_id")
    if not store_mode:
        store_mode = "existing" if raw_store_id not in (None, "", 0, "0") else "create"
    if store_mode not in ("existing", "create"):
        raise ValidationProblem("store_mode 仅支持 existing 或 create", field="store_mode", code="INVALID_STORE_MODE")

    if store_mode == "existing":
        if raw_store_id in (None, "", 0, "0"):
            raise ValidationProblem("复用已有日志库模式下请选择目标日志库", field="store_id", code="EMPTY_STORE_ID")
        target_sid = logdata.integer(raw_store_id, "目标日志库 ID", 1)
        store_info = _reuse_existing_store(db, actor, target_sid)
        store_name = store_info["store_name"]
    else:
        store_name = normalize_new_store_name(service_name, env, str(body.get("store_name") or ""))
        store_info = _find_or_create_store(
            db,
            actor,
            store_name=store_name,
            busi_group_id=busi_group_id,
            service_name=service_name,
            env=env,
            log_preset=log_preset,
        )
    sid = store_info["store_id"]

    vector_tasks: list[dict] = []
    new_node_setup: dict | None = None
    if node_mode == "online":
        for h in hosts:
            t_res = _upsert_vector_task_for_host(
                db,
                actor,
                service_name=service_name,
                env=env,
                host=h,
                store_id=sid,
                log_paths=log_paths,
                log_preset=log_preset,
            )
            vector_tasks.append({**t_res, "host": h})
    else:
        # New server mode: create wildcard/placeholder task + scoped collector token & one-line command
        tok_name = f"onb-{service_name}-{secrets.token_hex(3)}"[:64]
        tok_res = collector_hub.create_token(db, actor, {"name": tok_name})
        t_res = _upsert_vector_task_for_host(
            db,
            actor,
            service_name=service_name,
            env=env,
            host="*",
            store_id=sid,
            log_paths=log_paths,
            log_preset=log_preset,
        )
        vector_tasks.append({**t_res, "host": "*"})
        new_node_setup = render_new_node_command(
            service_name=service_name,
            env=env,
            log_paths=log_paths,
            collector_token=tok_res["token"],
            request_host=request_host,
        )

    otel_snippet = render_otel_snippet(service_name, env, trace_lang, request_host=request_host) if trace_enabled else None

    now_ts = _now()
    task_ids = [t["id"] for t in vector_tasks]
    disabled_orphan_tasks: list[int] = []
    if existing is not None:
        rec_id = int(existing["id"])
        # Layer 3: disable orphan Vector tasks removed from this onboarding record (e.g. shrunk hosts)
        for old_tid in own_task_ids:
            if old_tid not in task_ids:
                db.execute(
                    "UPDATE collector_vector_tasks SET enabled=0, revision=revision+1, updated_at=? WHERE id=?",
                    (now_ts, old_tid),
                )
                disabled_orphan_tasks.append(old_tid)
        new_hosts_json = json.dumps(hosts, ensure_ascii=False)
        new_paths_json = json.dumps(log_paths, ensure_ascii=False)
        log_target_changed = (
            int(existing["store_id"] or 0) != sid
            or new_hosts_json != str(existing["hosts_json"] or "[]")
            or new_paths_json != str(existing["log_paths_json"] or "[]")
        )
        keep_log_seen = 0 if log_target_changed else int(existing["first_log_seen_at"] or 0)
        keep_trace_seen = int(existing["first_trace_seen_at"] or 0) if trace_enabled else 0
        next_status = (
            "ready"
            if (keep_log_seen > 0 and (not trace_enabled or keep_trace_seen > 0))
            else ("partial" if (keep_log_seen > 0 or (trace_enabled and keep_trace_seen > 0)) else "waiting")
        )
        db.execute(
            """UPDATE rd_onboarding_records
               SET busi_group_id=?, store_id=?, store_name=?, node_mode=?, hosts_json=?,
                   log_paths_json=?, log_preset=?, trace_enabled=?, trace_lang=?,
                   default_alerts_enabled=?, vector_task_ids_json=?, created_by=?,
                   status=?, first_log_seen_at=?, first_trace_seen_at=?, updated_at=?
               WHERE id=?""",
            (
                busi_group_id,
                sid,
                store_name,
                node_mode,
                new_hosts_json,
                new_paths_json,
                log_preset,
                1 if trace_enabled else 0,
                trace_lang if trace_enabled else "",
                1 if default_alerts_enabled else 0,
                json.dumps(task_ids),
                str(actor.get("username") or ""),
                next_status,
                keep_log_seen,
                keep_trace_seen,
                now_ts,
                rec_id,
            ),
        )
    else:
        cur = db.execute(
            """INSERT INTO rd_onboarding_records(
                service_name, env, busi_group_id, store_id, store_name, node_mode,
                hosts_json, log_paths_json, log_preset, trace_enabled, trace_lang,
                default_alerts_enabled, vector_task_ids_json, created_by, status,
                first_log_seen_at, first_trace_seen_at, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'waiting',0,0,?,?)""",
            (
                service_name,
                env,
                busi_group_id,
                sid,
                store_name,
                node_mode,
                json.dumps(hosts, ensure_ascii=False),
                json.dumps(log_paths, ensure_ascii=False),
                log_preset,
                1 if trace_enabled else 0,
                trace_lang if trace_enabled else "",
                1 if default_alerts_enabled else 0,
                json.dumps(task_ids),
                str(actor.get("username") or ""),
                now_ts,
                now_ts,
            ),
        )
        rec_id = int(cur.lastrowid)

    # v0.4.2: Optional HTTP Probe (Categraf) & HTTPS SSL Certificate linkage (partial-success degradation)
    probe_url_raw = str(body.get("probe_url") or "").strip()
    enable_http_probe = bool(body.get("enable_http_probe")) and bool(probe_url_raw)
    enable_ssl_monitor = bool(body.get("enable_ssl_monitor")) and bool(probe_url_raw)
    http_probe_result = None
    ssl_monitor_result = None
    if probe_url_raw:
        clean_probe_url, probe_host, probe_port = _validate_probe_url(probe_url_raw)
        if enable_http_probe:
            try:
                probe_name = f"onb-{env}-{service_name}"[:96]
                existing_probe = db.execute(
                    "SELECT id FROM collector_http_probes WHERE name=? LIMIT 1",
                    (probe_name,),
                ).fetchone()
                probe_payload = {
                    "name": probe_name,
                    "host": hosts[0] if (node_mode == "online" and hosts) else "*",
                    "category": "frontend",
                    "targets": [clean_probe_url],
                    "method": "GET",
                    "interval_sec": 30,
                    "timeout_sec": 5,
                    "expect_code": 200,
                    "follow_redirects": True,
                    "insecure_skip_verify": False,
                    "headers": {"User-Agent": "ObsHub-Probe/1.0"},
                    "labels": {"env": env, "service": service_name, "source": "onboarding"},
                    "enabled": True,
                }
                if existing_probe is not None:
                    probe_payload["id"] = int(existing_probe["id"])
                p_res = collector_hub.save_http_probe(db, actor, probe_payload)
                http_probe_result = {"ok": True, "name": probe_name, "url": clean_probe_url, "id": p_res.get("id")}
            except Exception as exc:
                http_probe_result = {"ok": False, "url": clean_probe_url, "error": str(exc)}
        if enable_ssl_monitor and clean_probe_url.lower().startswith("https://"):
            ssl_monitor_result = _register_ssl_domain(
                probe_host,
                probe_port,
                service_name=service_name,
                env=env,
                auth_header=auth_header,
            )

    rec_row = db.execute("SELECT * FROM rd_onboarding_records WHERE id=?", (rec_id,)).fetchone()
    return {
        "id": rec_id,
        "record": _format_record(rec_row),
        "store": store_info,
        "vector_tasks": vector_tasks,
        "disabled_orphan_tasks": disabled_orphan_tasks,
        "sync_hint": "已写入采集控制面，在线节点将在 15 秒内自动拉取并热加载 Vector 配置" if node_mode == "online" else "请复制下方单行命令到新服务器执行",
        "new_node_setup": new_node_setup,
        "otel_snippet": otel_snippet,
        "http_probe": http_probe_result,
        "ssl_monitor": ssl_monitor_result,
        "verify_url": f"/rd/wizard/onboarding/{rec_id}/verify",
        "log_link": _build_log_link(sid, env, service_name),
        "trace_link": f"/trace-console?service={urllib.parse.quote(service_name)}" if trace_enabled else "",
    }


def _default_vm_query(promql: str) -> list[dict]:
    if cockpit_bff is not None:
        return cockpit_bff._vm_query(promql)
    return []


def _default_jaeger_has_trace(service_name: str, lookback_minutes: int = 5) -> tuple[bool, int]:
    jaeger_base = os.environ.get("OBSHUB_JAEGER_URL", "http://obshub-jaeger:16686/jaeger").strip().rstrip("/")
    qs = urllib.parse.urlencode({"service": service_name, "lookback": f"{lookback_minutes}m", "limit": "1"})
    url = f"{jaeger_base}/api/traces?{qs}"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            if resp.status != 200:
                return False, 0
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            items = data.get("data") or []
            return len(items) > 0, len(items)
    except Exception:
        return False, 0


def _is_shared_store(db, store_id: int, store_name: str = "") -> bool:
    sname = (store_name or "").lower()
    if any(m in sname for m in SHARED_DOMAIN_MARKERS):
        return True
    try:
        cnt = db.execute("SELECT COUNT(*) FROM collector_vector_tasks WHERE store_id=?", (store_id,)).fetchone()[0]
        if int(cnt or 0) > 1:
            return True
    except Exception:
        pass
    try:
        cnt = db.execute("SELECT COUNT(*) FROM rd_onboarding_records WHERE store_id=?", (store_id,)).fetchone()[0]
        if int(cnt or 0) > 1:
            return True
    except Exception:
        pass
    return False


def _probe_recent_logs(db, actor, store_id: int, service_name: str, env: str, minutes: int = 5, *, store_name: str = "") -> tuple[bool, int, str]:
    """Check whether real log events for THIS service arrived in the last N minutes."""
    cutoff_dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%S")
    shared = _is_shared_store(db, store_id, store_name)

    # 1. Check local SQLite / MySQL rdlog_events table first
    try:
        rows = db.execute(
            "SELECT ts, fields_json FROM rdlog_events WHERE store_id=? AND ts >= ? ORDER BY ts DESC LIMIT 200",
            (store_id, cutoff_iso),
        ).fetchall()
        matched_cnt = 0
        latest_ts = ""
        for r in rows:
            ts_val = str((r["ts"] if isinstance(r, dict) or hasattr(r, "keys") else r[0]) or "")
            raw_f = (r["fields_json"] if isinstance(r, dict) or hasattr(r, "keys") else r[1]) or "{}"
            try:
                fobj = json.loads(raw_f) if isinstance(raw_f, str) else dict(raw_f)
            except Exception:
                fobj = {}
            ev_svc = str(fobj.get("service_name") or fobj.get("service") or "").strip().lower()
            if ev_svc == service_name.lower() or (not shared and not ev_svc):
                matched_cnt += 1
                if not latest_ts:
                    latest_ts = ts_val
        if matched_cnt > 0:
            return True, matched_cnt, latest_ts
    except Exception:
        pass

    # 2. Fallback to logdata.search when running in Kafka/ES mode (scoped by fields.service_name + ISO start)
    if os.environ.get("RD_INGEST_MODE", "local").strip().lower() == "kafka":
        try:
            res = logdata.search(
                db,
                actor,
                {
                    "store_id": str(store_id),
                    "start": cutoff_iso + "Z",
                    "filters": [{"field": "fields.service_name", "op": "eq", "value": service_name}],
                    "limit": 1,
                },
                max_limit=1,
            )
            items = res.get("items") or []
            if items:
                return True, int(res.get("total") or len(items)), str(items[0].get("ts") or "")
        except Exception:
            pass
    return False, 0, ""


def _probe_recent_traces(service_name: str, *, vm_query_fn=None, jaeger_probe_fn=None) -> tuple[bool, dict]:
    """Check whether real traces arrived recently via VictoriaMetrics spanmetrics or Jaeger."""
    query_vm = vm_query_fn or _default_vm_query
    probe_jaeger = jaeger_probe_fn or _default_jaeger_has_trace
    safe_svc = service_name.replace("\\", "").replace('"', "")

    vm_series = []
    try:
        vm_series = query_vm(f'traces_span_metrics_calls_total{{service_name="{safe_svc}"}}') or []
    except Exception:
        vm_series = []

    if vm_series:
        return True, {"source": "victoriametrics", "series": len(vm_series)}

    try:
        has_j, j_cnt = probe_jaeger(service_name, 5)
        if has_j:
            return True, {"source": "jaeger", "traces": j_cnt}
    except Exception:
        pass

    return False, {"source": "none", "series": 0}


def verify_onboarding(db, actor, record_id, *, vm_query_fn=None, jaeger_probe_fn=None) -> dict:
    rid = logdata.integer(record_id, "接入记录 ID", 1)
    row = db.execute("SELECT * FROM rd_onboarding_records WHERE id=?", (rid,)).fetchone()
    if row is None:
        logdata.fail("接入记录不存在", 404)

    rec = _format_record(row)
    now_ts = _now()
    elapsed_sec = max(0, now_ts - int(rec.get("updated_at") or now_ts))

    log_active_5m, log_count, latest_log_ts = _probe_recent_logs(
        db, actor, int(rec["store_id"]), rec["service_name"], rec["env"], minutes=5, store_name=rec.get("store_name", "")
    )
    first_log_ts = int(rec.get("first_log_seen_at") or 0)
    if log_active_5m and first_log_ts == 0:
        first_log_ts = now_ts
    # Sticky-ready: once a service has verified real log arrival, do not regress to 'waiting' during quiet windows
    log_ready = log_active_5m or (first_log_ts > 0)
    log_idle = (not log_active_5m) and (first_log_ts > 0)

    trace_enabled = bool(rec["trace_enabled"])
    trace_active_5m = False
    trace_detail: dict = {"source": "disabled"}
    first_trace_ts = int(rec.get("first_trace_seen_at") or 0)
    if trace_enabled:
        trace_active_5m, trace_detail = _probe_recent_traces(
            rec["service_name"], vm_query_fn=vm_query_fn, jaeger_probe_fn=jaeger_probe_fn
        )
        if trace_active_5m and first_trace_ts == 0:
            first_trace_ts = now_ts
    trace_ready = trace_enabled and (trace_active_5m or (first_trace_ts > 0))
    trace_idle = trace_enabled and (not trace_active_5m) and (first_trace_ts > 0)

    if log_ready and (not trace_enabled or trace_ready):
        status = "ready"
    elif log_ready or trace_ready:
        status = "partial"
    else:
        status = "waiting"

    if status != rec["status"] or first_log_ts != rec["first_log_seen_at"] or first_trace_ts != rec["first_trace_seen_at"]:
        db.execute(
            "UPDATE rd_onboarding_records SET status=?, first_log_seen_at=?, first_trace_seen_at=? WHERE id=?",
            (status, first_log_ts, first_trace_ts, rid),
        )
        try:
            db.commit()
        except Exception:
            pass

    troubleshooting: list[str] = []
    if not log_ready:
        troubleshooting.extend([
            "若目标节点 Vector 运行在 Docker 容器中，请确认目标日志目录已通过 -v 挂载进容器（否则容器内看不到宿主机文件）",
            "检查目标服务器的日志目录是否存在配置生效后的新写入日志行（Vector 默认从文件末尾增量采集 read_from=end）",
            "确认目标节点 obshub-collector-sync / vector 进程处于运行状态且能连通中心端 HTTP 端口",
            "检查日志目录与文件的读权限（确认运行 Vector 的用户对目标目录具备 rx、对日志文件具备 r 权限）",
        ])
    if trace_enabled and not trace_ready:
        troubleshooting.extend([
            "确认应用启动参数已携带 OTEL_SERVICE_NAME=" + rec["service_name"] + " 并产生了真实请求流量",
            "检查业务主机到 ObsHub OTLP 端口（4317 gRPC / 4318 HTTP）的网络连通性与防火墙策略",
        ])

    # Inspect real collector node dispatch status for transparency
    node_map = {n["host"]: n for n in collector_hub.list_nodes(db)}
    host_states: list[dict] = []
    for h in rec.get("hosts") or []:
        n = node_map.get(h)
        host_states.append({
            "host": h,
            "online": bool(n and n.get("online")),
            "vector_status": (n or {}).get("vector_status", "unknown"),
            "vector_error": (n or {}).get("vector_error", ""),
        })
    task_ids = rec.get("vector_task_ids") or []
    if rec.get("node_mode") == "online":
        online_cnt = sum(1 for x in host_states if x["online"])
        dispatch_ready = bool(task_ids) and online_cnt > 0
        host_names = ", ".join(x["host"] for x in host_states) or "-"
        dispatch_summary = (
            f"已下发至在线节点 {host_names}（15 秒热加载，{len(task_ids)} 个任务）"
            if dispatch_ready
            else f"已生成采集任务（目标节点 {host_names} 当前未在线）"
        )
    else:
        dispatch_ready = bool(task_ids)
        dispatch_summary = f"日志库与策略已就绪（新服务器模式，请在新节点执行单行安装命令）"

    return {
        "id": rid,
        "service_name": rec["service_name"],
        "env": rec["env"],
        "status": status,
        "elapsed_sec": elapsed_sec,
        "checked_at": now_ts,
        "dispatch": {
            "ready": dispatch_ready,
            "node_mode": rec.get("node_mode", "online"),
            "store_name": rec.get("store_name", ""),
            "task_count": len(task_ids),
            "hosts": host_states,
            "summary": dispatch_summary,
        },
        "log": {
            "ready": log_ready,
            "active_5m": log_active_5m,
            "idle": log_idle,
            "count_5m": log_count,
            "latest_ts": latest_log_ts,
            "first_seen_at": first_log_ts,
            "link": _build_log_link(int(rec["store_id"]), rec["env"], rec["service_name"]),
        },
        "trace": {
            "enabled": trace_enabled,
            "ready": trace_ready,
            "active_5m": trace_active_5m,
            "idle": trace_idle,
            "detail": trace_detail,
            "first_seen_at": first_trace_ts,
            "link": f"/trace-console?service={urllib.parse.quote(rec['service_name'])}" if trace_enabled else "",
        },
        "troubleshooting": troubleshooting if (status != "ready") else [],
    }


def dispatch(db, method: str, path: str, qs: dict, body: dict, actor, *, request_host: str = "", auth_header: str = ""):
    if method == "GET" and path == "/rd/wizard/onboarding/meta":
        return (200, get_meta(db, actor, request_host=request_host))
    if method == "GET" and path == "/rd/wizard/onboarding":
        return (200, {"items": list_records(db, actor)})
    if method == "POST" and path == "/rd/wizard/onboarding/preflight":
        return (200, preflight_onboarding(db, actor, body if isinstance(body, dict) else {}))
    if method == "POST" and path == "/rd/wizard/onboarding":
        return (200, create_onboarding(db, actor, body, request_host=request_host, auth_header=auth_header))
    m_dis = re.fullmatch(r"/rd/wizard/onboarding/(\d+)/disable", path)
    if method == "POST" and m_dis:
        return (200, disable_onboarding(db, actor, int(m_dis.group(1))))
    m = re.fullmatch(r"/rd/wizard/onboarding/(\d+)/verify", path)
    if method == "GET" and m:
        return (200, verify_onboarding(db, actor, int(m.group(1))))
    return None
