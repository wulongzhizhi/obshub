# ObsHub 系统架构与中间件说明

本文档结合典型运维与研发排障场景，说明 ObsHub 的整体架构、数据流向以及各中间件在系统中的职责。

---

## 一、核心使用场景与数据流

### 1. 统一监控驾驶舱（总屏 / 业务 / 基础设施 / 中间件）
* **入口**：左侧菜单「监控驾驶舱」（`/view/cockpit?tab=overview|business|infra|middleware`）。
* **实现机制**：前端通过 Keep-Alive iframe 加载，后端由 `obshub-log-engine` 内的 `cockpit_bff.py` 承担 BFF 聚合层角色：
  * 并发查询 **VictoriaMetrics**（CPU、内存、磁盘、TCP 状态、Nginx/Redis/MySQL/Kafka/ES 等中间件指标）；
  * 查询 **Nightingale** 活跃告警与主机在线状态；
  * 查询 **SSL Monitor** 证书到期风险；
  * 内置 `22s` 内存缓存 + Single-Flight 防击穿锁，避免多用户同时刷新冲击底层时序库。

### 2. 指标监控与统一告警
* **数据流**：`被观测节点 Categraf` → `Remote Write` → `VictoriaMetrics (:8428)` ← `Nightingale 告警引擎定期评估` → `通知渠道（钉钉/飞书/Webhook 等）`。
* **心跳与自愈**：Categraf 每 10 秒向 `/v1/n9e/heartbeat` 上报节点存活状态，Nightingale 负责主机资产发现与告警静默/收敛。

### 3. 日志管理与可视化采集控制
* **控制流（配置热下发）**：运维在「日志采集」页面配置采集任务（如多行合并规则、环境标签 `test`/`prod`、排除副本日志等）→ 业务节点上的 `yxl_collector_sync.py` 每 15 秒轮询 `/rd/collectors/sync` → 自动更新本地 `vector.toml` 与 `categraf` 配置并热重载。
* **数据流**：
  * **轻量本地模式（`RD_INGEST_MODE=local`）**：Vector 批量推送 `/rd/ingest` → `obshub-log-engine` 本地检索/存储（适合单机快速体验）。
  * **高吞吐生产模式（`RD_INGEST_MODE=kafka`）**：Vector（gzip JSON）→ Nginx 网关（无缓冲直透）→ `log-engine / yxl-ingest` → **Kafka** 削峰 → `yxl-transfer` 消费写入 **Elasticsearch** → 前端按 `env`、`service_name`、时间线及毫秒精度检索。

### 4. 分布式链路追踪与「链路 ↔ 日志」联动
* **数据流**：业务应用挂载 OTel JavaAgent → 上报 OTLP (`:4317` / `:4318`) → `obshub-otel-collector` 执行两级治理：
  1. `filter/drop-noise`：丢弃高频无价值健康检查及 `< 5ms` 的短耗时非错误 JDBC/事务子 Span；
  2. `tail_sampling`：全量保留 `ERROR`、HTTP `5xx`、慢请求（`≥ 500ms`），其余正常请求按 `10%` 概率采样。
* **查询与联动**：采样后的 Span 写入 `obshub-jaeger`（底层可为内存或 Elasticsearch）。用户在 `/trace-console` 查看瀑布图时，点击「关联日志」会优先按 `TraceID` 精确检索日志，未命中时自动降级为「服务名 + 环境 + 时间窗」检索。

### 5. SSL 证书到期监控
* 支持导入 `.pem/.crt` 证书或添加 `域名:端口` 进行远程 TLS 探测；
* 后台调度器定期全量复检（默认每 3 天凌晨 01:00，临期 ≤7 天或异常证书每日复检）；
* 暴露 Prometheus `/metrics`（如 `obshub_ssl_cert_days_left`），直接由 Nightingale 抓取并触发到期告警。

---

## 二、中间件清单与系统角色

| 中间件 | 角色定位 | 作用与关键配置说明 |
| --- | --- | --- |
| **Nginx** | 统一接入网关 | 1. 通过 `sub_filter` 向 Nightingale HTML 注入 `/obshub-menu.js`，实现无侵入式原生菜单融合；<br>2. 通过 `auth_request /_auth/n9e` 为 Jaeger 与 Trace 控制台提供统一 JWT/Cookie 鉴权；<br>3. 开启 `proxy_request_buffering off` 与 `keepalive`，提升日志上报吞吐。 |
| **MySQL** | 关系型元数据存储 | 存储 Nightingale 的用户、权限、业务组、告警规则、大盘配置及数据源定义（生产环境推荐使用独立 RDS）。 |
| **Redis** | 缓存与会话存储 | 存储 Nightingale 的 JWT 登录态（`/jwt/`）、Token 缓存及告警状态中间数据。 |
| **VictoriaMetrics** | 核心时序数据库 (TSDB) | 接收 Categraf 与 Nightingale Pushgw 写入的所有主机、容器、中间件及 SSL 指标，支撑高频 PromQL 查询。 |
| **Kafka + ZooKeeper** | 日志削峰消息队列 | *（全栈/生产模式启用）* 解耦日志接收与 ES 写入，支持多分区与 LZ4 压缩，应对日志突发洪峰。 |
| **Elasticsearch** | 日志与链路检索引擎 | *（全栈/生产模式启用）* 承担日志全文/标签检索（建议配 IK 分词）及 Jaeger Span 持久化存储（按 `ES_MAX_SPAN_AGE` 自动过期）。 |
| **OTel Collector** | 链路接收与采样网关 | 统一接收 OTLP gRPC/HTTP 流量，执行内存限流、噪声 Span 过滤与尾采样，保护下游存储。 |
| **Jaeger** | 链路存储与查询引擎 | 提供调用链聚合、依赖拓扑与 `/jaeger/api/` 瀑布图查询接口。 |
| **SQLite** | 轻量本地状态库 | 内嵌于 `ssl-monitor` 与 `log-engine`（`/state` 卷），用于保存证书台账、巡检调度配置及本地节点状态。 |

---

## 三、典型部署拓扑参考

在实际多机环境中，通常划分为**观测中心端**与**被观测业务端**：

* **观测中心端（如 `obs-center`）**：运行 `obshub-gateway`、`obshub-n9e`、`obshub-log-engine`、`obshub-ssl-monitor`、`obshub-otel-collector`、`obshub-jaeger`，以及 `VictoriaMetrics`、`Kafka`、`Elasticsearch`、`Redis`、`MySQL`。统一对外暴露 `:18090`（或 `:17000`）Web 入口与 `:4317/4318` OTLP 接收端口。
* **被观测业务端（如 `app-node-01`）**：仅运行轻量采集器，占用极低资源：
  * `categraf`：采集主机与中间件指标写中心端 VictoriaMetrics，心跳发往中心端网关；
  * `vector` + `yxl_collector_sync.py`：同步中心端下发的采集规则，清洗日志后压缩推送至中心端；
  * 业务进程挂载 `opentelemetry-javaagent.jar`：异步发送 Trace 至中心端 `:4318`。
