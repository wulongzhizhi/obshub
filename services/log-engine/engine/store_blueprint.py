"""YXL 默认 6 大标准日志库蓝图定义与幂等初始化模块。

职责划分原则（按 SLA、吞吐特征、保留周期与权限边界解耦）：
  1. app-core        : 核心业务应用日志（订单/支付/交易/结算/风控/认证等核心链路，零采样、硬配额）
  2. app-general     : 通用业务与中后台应用日志（常规微服务/BFF/定时任务，支持软配额与错误保底）
  3. edge-gateway    : 边缘接入与网关访问日志（Nginx/OpenResty/Envoy/APISIX/Kong/Ingress/LB/WAF）
  4. data-middleware : 数据层与中间件日志（MySQL/Redis/Kafka/RabbitMQ/ES/ClickHouse/ZooKeeper）
  5. infra-syslog    : 基础设施与网络设备 Syslog 日志（Linux/防火墙/交换机/路由器/K8s 节点，承接 5514）
  6. sec-audit       : 安全审计与合规敏感日志（IAM/SSO/堡垒机/权限变更/安全告警，零采样、建议长保留）

说明：
  - 所有标准库默认遵循全局保留天数 RD_DEFAULT_RETENTION_DAYS（默认 14 天 / 两周），
    管理员可在 Web 界面（日志库 -> 编辑 -> 库设置 / 索引与压缩）或 API 按库单独调节。
  - 平台自身的 5 类内部运维/审计表（login_logs / audit_logs / agent_operation_logs 等）
    独立存储在 MySQL 中，由 RD_INTERNAL_LOG_RETENTION_DAYS（默认 14 天）控制，不占用业务日志库。
"""

import logdata

# ---------------------------------------------------------------------------
# 6 大标准默认日志库蓝图（Single Source of Truth）
# ---------------------------------------------------------------------------
DEFAULT_STORES = (
    {
        "name": "app-core",
        "description": "核心业务应用日志（订单、支付、交易、账务、风控、认证等核心链路；零采样）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "hard",
        "sample_rate": 1.0,
        "keep_levels": ["ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "A(Vector/SDK)",
        "codec": "default",
    },
    {
        "name": "app-general",
        "description": "通用业务与中后台应用日志（常规微服务、BFF、定时任务、运营后台；异常级别保底）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "soft",
        "sample_rate": 1.0,
        "keep_levels": ["ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "A(Vector/SDK)",
        "codec": "default",
    },
    {
        "name": "edge-gateway",
        "description": "边缘接入与网关访问日志（Nginx、OpenResty、Envoy、APISIX、Kong、Ingress、LB、WAF）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "soft",
        "sample_rate": 1.0,
        "keep_levels": ["WARN", "ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "A(Vector)",
        "codec": "best_compression",
    },
    {
        "name": "data-middleware",
        "description": "数据层与中间件日志（MySQL 慢查询/错误、Redis、Kafka、RabbitMQ、ES、ClickHouse、ZK）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "hard",
        "sample_rate": 1.0,
        "keep_levels": ["WARN", "ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "A(Vector)",
        "codec": "default",
    },
    {
        "name": "infra-syslog",
        "description": "基础设施与网络设备 Syslog 日志（Linux systemd/auth/kernel、防火墙、交换机、路由器，对接 5514）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "soft",
        "sample_rate": 1.0,
        "keep_levels": ["WARN", "ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "A(Syslog/Vector)",
        "codec": "best_compression",
    },
    {
        "name": "sec-audit",
        "description": "安全审计与合规敏感日志（IAM/SSO、权限变更、堡垒机、密钥证书、安全告警；零采样，可按合规调长保留期）",
        "quota_daily": 0,
        "soft_daily": 0,
        "quota_mode": "hard",
        "sample_rate": 1.0,
        "keep_levels": ["INFO", "NOTICE", "WARN", "ERROR", "CRITICAL", "FATAL"],
        "drop_fields": [],
        "tier": "B(YXL Agent)",
        "codec": "best_compression",
        "shared_env": True,
    },
)

# 便于外部脚本或校验逻辑快速按名称查询蓝图元数据
BLUEPRINT_BY_NAME = {spec["name"]: spec for spec in DEFAULT_STORES}


def resolve_store_name(spec, env_code=""):
    """按环境前缀生成规范库名；平台级共享库（如 sec-audit）不加环境前缀。"""
    base = spec["name"]
    if spec.get("shared_env") or not env_code:
        return base
    return f"{env_code}-{base}"


def _resolve_bootstrap_actor(db, actor=None):
    """解析用于执行默认库初始化的全局管理员身份。"""
    if actor is not None:
        logdata.require_admin(actor)
        return actor
    row = db.execute(
        "SELECT id, username, role, scope, department FROM users "
        "WHERE role='admin' AND scope='all' AND enabled=1 ORDER BY id LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "scope": row["scope"],
        "department": row["department"] or "",
    }


def ensure_default_stores(db, actor=None, *, only_when_empty=False, env=None):
    """幂等初始化 6 大标准默认日志库（支持按环境前缀 `{env}-{domain}` 生成）。

    Args:
        db: 数据库连接（SQLite 或 MySQL 兼容句柄）。
        actor: 触发操作的管理员字典；为 None 时自动选取首个启用的全局 admin。
        only_when_empty: 若为 True，则仅在系统当前没有任何日志库（含已删除历史）时执行初始化，
            用于冷启动自动建库，避免管理员手动删除某库后重启又被强行重建。
        env: 目标环境前缀（如 'test'、'prod'、'uat'）；为 None 或空字符串时采用系统默认环境。

    Returns:
        dict: 包含 created（本次新建库列表，含一次性 api_key）、skipped（已存在跳过库名）、
              retention_days（本次采用的默认保留天数）、env（采用的环境前缀）。
    """
    retention = logdata.default_retention_days()
    if env is None or str(env).strip() == "":
        env_code = logdata.default_search_env(db) if hasattr(logdata, "default_search_env") else "test"
    else:
        env_code = str(env).strip().lower()
        if not env_code or len(env_code) > 32 or not logdata.STORE_RENAME_RE.fullmatch(env_code) and len(env_code) != 1:
            logdata.fail("环境前缀格式非法（须为小写字母、数字或连字符，长度 1~32）")
    target_names = [resolve_store_name(s, env_code) for s in DEFAULT_STORES]
    if only_when_empty:
        has_any = db.execute("SELECT 1 FROM rdlog_stores LIMIT 1").fetchone()
        has_removed = db.execute("SELECT 1 FROM rdlog_removed_stores LIMIT 1").fetchone()
        if has_any or has_removed:
            return {"created": [], "skipped": target_names, "retention_days": retention, "env": env_code}

    effective_actor = _resolve_bootstrap_actor(db, actor)
    if effective_actor is None:
        return {"created": [], "skipped": [], "retention_days": retention, "env": env_code}

    existing_names = {
        row[0] for row in db.execute("SELECT name FROM rdlog_stores")
    }
    created = []
    skipped = []
    for spec in DEFAULT_STORES:
        target_name = resolve_store_name(spec, env_code)
        if target_name in existing_names:
            skipped.append(target_name)
            continue
        desc = spec["description"]
        if not spec.get("shared_env") and env_code:
            desc = f"[{env_code}] {desc}"
        payload = {
            "name": target_name,
            "description": desc,
            "quota_daily": spec["quota_daily"],
            "soft_daily": spec["soft_daily"],
            "quota_mode": spec["quota_mode"],
            "sample_rate": spec["sample_rate"],
            "keep_levels": list(spec["keep_levels"]),
            "drop_fields": list(spec["drop_fields"]),
            # 默认遵循 RD_DEFAULT_RETENTION_DAYS（默认 14 天），后续可按库单独调节
            "retention_days": retention,
        }
        res = logdata.create_store(db, payload, effective_actor)
        res["retention_days"] = retention
        res["description"] = desc
        created.append(res)
    return {"created": created, "skipped": skipped, "retention_days": retention, "env": env_code}
