# ObsHub（观澜 · 统一可观测与运维治理平台）

**ObsHub** 是融合 **Nightingale（指标/告警/AI）**、**4 层统一监控驾驶舱**、**Log Engine（日志管理与采集控制）**、**OTel + Jaeger（分布式链路追踪）** 与 **SSL 证书到期监控** 的一体化可观测平台。通过 Nginx 网关统一注入导航与鉴权，实现「指标 × 告警 × 日志 × 链路 × 证书」一站式联动排障。

---

## 核心能力域

| 能力域 | 底层引擎 | 核心能力 |
| --- | --- | --- |
| **监控驾驶舱** | `services/log-engine` (`cockpit_bff`) | 4 层聚合视图（监控总屏 / 业务监控 / 基础设施 / 中间件监控），基于 VictoriaMetrics + N9E + SSL 实时聚合与下钻 |
| **指标、告警与 AI** | `Nightingale v9` + `VictoriaMetrics` | 指标查询、多数据源仪表盘、统一告警流水线、通知渠道、自愈与 AI Agent |
| **日志管理与采集** | `services/log-engine`（源自 `yxl-slim`） | 多环境隔离（`test`/`prod`/自定义）、日志库、多行堆栈合并、业务时间戳还原、Vector/Categraf 策略下发、Kafka/ES 检索与配额死信 |
| **分布式链路追踪** | `OTel Collector` + `Jaeger` | OTLP gRPC/HTTP 接入、噪声 Span 过滤、错误/5xx/慢请求尾采样、调用链瀑布图与「TraceID ↔ 关联日志」双向跳转 |
| **SSL 证书到期监控** | `services/ssl-monitor` | `.pem/.crt` 证书导入解析、域名端口远程 TLS 探测、定时自动巡检，暴露 `/metrics` 直连夜莺告警 |

---

## 整体架构概览

```mermaid
flowchart LR
    subgraph Agents["被观测节点 (Workload Nodes)"]
        C[Categraf]
        V[Vector + yxl_collector_sync]
        J[Java / App + OTel Agent]
    end

    subgraph Core["ObsHub 中心端"]
        GW["obshub-gateway (Nginx)"]
        N9E["obshub-n9e (Nightingale)"]
        LOG["obshub-log-engine (日志 + 驾驶舱BFF)"]
        SSL["obshub-ssl-monitor (证书巡检)"]
        OTEL["obshub-otel-collector (降噪 + 尾采样)"]
        JAEGER["obshub-jaeger (链路查询)"]
    end

    subgraph Middleware["存储与消息中间件"]
        VM[(VictoriaMetrics)]
        MYSQL[(MySQL)]
        REDIS[(Redis)]
        KAFKA[(Kafka + ZK)]
        ES[(Elasticsearch)]
    end

    C -->|Remote Write| VM
    C -->|Heartbeat| GW
    V -->|Sync & Ingest| GW
    J -->|OTLP 4317/4318| OTEL --> JAEGER --> ES

    GW --> N9E
    GW --> LOG
    GW --> SSL
    GW --> JAEGER

    N9E --> MYSQL
    N9E --> REDIS
    N9E --> VM
    LOG --> VM
    LOG -->|local / kafka| KAFKA --> ES
```

> 详细数据流、中间件职责与生产拓扑参考，请阅读 [系统架构与中间件说明](docs/architecture.md)。

---

## 5 分钟快速启动（支持按场景一键部署）

前置依赖：`Docker`、`Docker Compose v2.20+`、`Make`（可选）。

```bash
# 1. 克隆仓库并进入目录
git clone <your-repo-url> obshub && cd obshub

# 2. 初始化环境变量（默认即可本地运行，生产请修改密码与密钥）
cp deploy/.env.example deploy/.env

# 3. 按你的使用场景选择一条启动命令：
make up          # 默认全能体验：N9E + VM + 驾驶舱 + 日志 + SSL + OTel/Jaeger + 自监控（推荐）
# make up-lite   # 极简轻量版：不含 OTel/Jaeger，适合 2C4G 小内存测试机
# make up-full   # 生产高吞吐版：启用 ZooKeeper + Kafka + Elasticsearch + Log Transfer
# make up-external # 仅启动无状态计算层，对接外部已有 MySQL / Redis / VictoriaMetrics

# 4. （可选）注入一条带 TraceID 的测试链路与关联日志，立即体验联动排障
make demo

# 5. 查看运行状态
make ps
```

> 启动时 `obshub-config-init` 与 `obshub-bootstrap` 会自动完成配置渲染、Nightingale 默认 `VictoriaMetrics` 数据源注册及 SSL 证书到期告警规则初始化，并由内置 `obshub-self-categraf` 采集本机与各组件指标，15 秒内驾驶舱即可看到实时数据。

* **统一访问入口**：`http://127.0.0.1:18090`（可在 `.env` 中通过 `OBSHUB_PORT` 调整）
* **默认登录账号**：`root` / `root.2020`（登录后请及时修改密码）
* **OTLP 链路接收端口**：`4317`（gRPC）/ `4318`（HTTP）

---

## 文档导航

* [docs/architecture.md](docs/architecture.md) — 整体架构、核心使用场景与中间件作用详解
* [docs/deployment.md](docs/deployment.md) — 轻量体验版 vs Kafka+ES 全栈部署、GitLab CI/CD 镜像构建与排障指南
* [docs/agent-guide.md](docs/agent-guide.md) — 被观测节点接入指南（Categraf、Vector 热更新、OTel JavaAgent）
* [CHANGELOG.md](CHANGELOG.md) — 版本演进与功能变更记录

---

## 目录结构

```text
obshub/
├── README.md
├── VERSION                       # 统一语义化版本号
├── Makefile                      # 本地构建/启停快捷指令
├── .gitlab-ci.yml                # GitLab 镜像自动构建与推送流水线
├── docs/                         # 架构、部署与采集端接入文档
├── services/
│   ├── gateway/                  # obshub-gateway Nginx 镜像构建与路由模板
│   ├── log-engine/               # 日志管理、采集控制与驾驶舱 BFF 服务
│   ├── ssl-monitor/              # SSL 证书解析、探测与 Prometheus Exporter
│   └── n9e-extension/            # 夜莺左侧原生菜单注入脚本与 Trace 控制台
└── deploy/
    ├── .env.example              # 环境变量模板
    ├── docker-compose.yaml       # 多场景统一编排（lite / default / full / external）
    ├── otel-collector.yaml       # OTel Collector 降噪与尾采样配置
    ├── etc-nightingale/          # Nightingale 参数化配置模板与通知脚本
    ├── initsql/                  # MySQL 初始化脚本
    ├── self-monitor/             # 中心端内置 Categraf 自监控配置
    ├── scripts/                  # bootstrap 初始化、demo 造数与 Agent 安装脚本
    └── agent/                    # 被观测节点 Docker 一键接入包与 systemd 示例
```
