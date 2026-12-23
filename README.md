# <img src="services/n9e-extension/brand/obshub-icon.svg" width="34" align="absmiddle" alt="ObsHub" /> ObsHub（观澜 · 统一可观测与运维治理平台）

> Powered by [Nightingale](https://github.com/ccfos/nightingale) (Apache-2.0) · 融合统一监控驾驶舱、日志管理、分布式链路追踪与 SSL 证书监控。

**ObsHub** 是融合 **Nightingale（指标/告警/AI）**、**4 层统一监控驾驶舱**、**Log Engine（日志管理与采集控制）**、**OTel + Jaeger（分布式链路追踪）** 与 **SSL 证书到期监控** 的一体化可观测平台。通过 Nginx 网关统一注入导航与鉴权，实现「指标 × 告警 × 日志 × 链路 × 证书」一站式联动排障。

---

## 核心能力域

| 能力域 | 底层引擎 | 核心能力 |
| --- | --- | --- |
| **快速接入向导** | `services/log-engine` (`onboarding`) | 3 步图形化业务接入（5 类日志模板 + 6 语言 OTel 参数 + 在线节点 15s Vector 热下发 + 实时首条日志/链路探活 + 路径安全防护） |
| **监控驾驶舱** | `services/log-engine` (`cockpit_bff`) | 4 层聚合视图（监控总屏 / 业务监控 / 基础设施 / 中间件监控），基于 VictoriaMetrics + N9E + SSL 实时聚合与下钻 |
| **零代码告警与 AI 诊断** | `Nightingale v9` + `alert_wizard` + `ai_alert_diagnoser` | 5 类意图免写 PromQL + 24h 基线建议 + 智能告警管家；告警触发自动串联 `[T-3m, T+1m]` 指标/日志/链路、本地脱敏、5m 防抖与 12s 超时降级 |
| **分级受控自愈** | `services/log-engine` (`self_healing`) | L1/L2/L3 分级状态机、前置现场留证（Forensics First）、15m 冷却锁 + 30% 爆炸半径熔断、4 类白名单幂等剧本与 `/view/self-healing` 战报审批中心 |
| **日志管理与采集** | `services/log-engine`（源自 `yxl-slim`） | 多环境隔离（`test`/`prod`/自定义）、日志库、多行堆栈合并、业务时间戳还原、Vector/Categraf 策略下发、Kafka/ES 检索与配额死信 |
| **分布式链路追踪** | `OTel Collector` + `Jaeger` | OTLP gRPC/HTTP 接入、`spanmetrics` 自动转 RED 黄金指标、噪声 Span 过滤、尾采样、调用链瀑布图与「TraceID ↔ 关联日志」双向跳转 |
| **SSL 证书到期监控** | `services/ssl-monitor` | `.pem/.crt` 证书导入解析、域名端口远程 TLS 探测、定时自动巡检，暴露 `/metrics` 直连夜莺告警 |

---

## 界面预览

> 统一访问入口融合夜莺原生能力与 ObsHub 观澜四大核心控制台，支持浅色/深色主题实时同步。

![监控驾驶舱总屏](docs/images/01-cockpit-overview.png)

| 日志查询（多环境隔离 & 毫秒级检索） | 分布式链路追踪（OTel + Jaeger 瀑布图） |
| --- | --- |
| ![日志查询](docs/images/02-log-search.png) | ![链路追踪瀑布图](docs/images/03-trace-waterfall.png) |
| **关联时间线（TraceID ↔ 日志双向串联）** | **SSL 证书到期监控（导入 + 远程 TLS 探测）** |
| ![关联时间线](docs/images/04-log-timeline.png) | ![SSL 证书管理](docs/images/05-ssl-monitor.png) |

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

## 3 分钟快速启动（支持直接 `docker compose up -d`）

> 零基础新手推荐先看保姆级图文步骤：[小白零基础保姆级部署指南](docs/quickstart-beginner.md)

前置依赖：`Docker`、`Docker Compose`（同时兼容 `docker compose` 与旧版 `docker-compose`，无需 `make`、无需手动配置 `.env`）。

> **资源建议**：默认内置版最低 `2C4G`（推荐 `4C4~8G`）；全栈 Kafka+ES 版最低 `4C8G`（推荐 `8C16G`）；纯计算层外接已有中间件仅需 `2C2~4G`。详见 [各中间件 CPU/内存评估表](docs/deployment.md#一环境准备与资源容量评估)。

```bash
# 1. 克隆仓库并进入 deploy 目录
git clone https://github.com/wulongzhizhi/obshub.git && cd obshub/deploy

# 2. 方式 A：直接拉取预构建镜像并启动（推荐，无需本地编译）
docker compose pull && docker compose up -d

#    方式 B：本地从源码构建并启动（适合二次开发或内网离线环境）
# docker compose up -d --build

# 3. （可选）注入一条带 TraceID 的测试链路、关联日志与公开 SSL 监控（www.baidu.com）
python3 scripts/demo.py

# 4. 查看运行状态（obshub-config-init 与 obshub-bootstrap 为 Exited(0) 属正常完成）
docker compose ps
```

> 习惯使用 `Makefile` 的研发也可在仓库根目录执行 `make up`（默认全能体验）、`make up-lite`（2C4G 极简版）、`make up-full`（Kafka+ES 高吞吐版）、`make up-external`（对接外部 DB/Redis/VM）或 `make demo`。

> 启动时 `obshub-config-init` 与 `obshub-bootstrap` 会自动完成配置渲染、Nightingale 默认 `VictoriaMetrics` 数据源注册及 SSL 证书到期告警规则初始化，并由内置 `obshub-self-categraf` 采集本机与各组件指标，15 秒内驾驶舱即可看到实时数据。

* **统一访问入口**：`http://127.0.0.1:18090`（如需修改端口，复制 `.env.example` 为 `.env` 后调整 `OBSHUB_PORT`）
* **默认登录账号**：`root` / `root.2020`（登录后请及时修改密码）
* **OTLP 链路接收端口**：`4317`（gRPC）/ `4318`（HTTP）

---

## 文档导航

* [docs/quickstart-beginner.md](docs/quickstart-beginner.md) — **小白零基础保姆级部署指南（推荐新手先看）**
* [docs/architecture.md](docs/architecture.md) — 整体架构、核心使用场景与中间件作用详解
* [docs/deployment.md](docs/deployment.md) — 多场景进阶部署、**各中间件资源容量评估**、外部中间件替换与 CI/CD 镜像构建指南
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
