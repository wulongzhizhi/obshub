# Design：零门槛接入、链路指标化、场景化告警与 AI 分级自愈架构设计

## Context

基于对 `/Users/shiguang/Documents/vscode_workerspace/obshub`（基线 `v0.3.18`）的代码核实，ObsHub 已经具备以下关键底座：

1. **采集同步底座已就绪**：`services/log-engine/engine/collector_hub.py` 与 `tools/yxl_collector_sync.py` 已实现被观测节点每 15 秒轮询中心端拉取 Vector 配置并热加载（`vector --watch-config`）；`n9e_bridge/datasource_sync.py` 已支持新建日志库自动同步 ES 索引模式至 Nightingale。
2. **统一网关与壳层通信已打通**：`services/n9e-extension/obshub-menu.js` 已挂载四路 Keep-Alive iframe，支持 `window.postMessage` 跨视图联动与 Nightingale Bearer JWT（`obshub_n9e_token`）统一鉴权。
3. **OTel 与夜莺底座能力充沛**：`obshub-otel-collector` 采用官方 `opentelemetry-collector-contrib:0.114.0`（内置 `spanmetrics` 连接器与 `prometheusremotewrite` 导出器）；`obshub-n9e`（Nightingale v9.4）原生提供告警规则 REST API、事件工作流（Event Pipelines Webhook）、自愈脚本中心（Ibex）以及 `/obshub-ai` LLM 配置。

当前缺失的是**面向非专业用户的编排控制层（BFF）、调用链到时序库的数据桥接、场景化 UI 触发入口，以及具备生产级安全护栏的 AI 诊断与自愈状态机**。

## Goals / Non-Goals

**Goals:**

- 让不了解 Vector、OTel、PromQL 的业务研发在 3 分钟内通过图形化向导完成日志与链路接入，并看到首条数据打钩确认。
- 在零新增容器的前提下将调用链实时转化为服务/接口级 RED 时序指标写入 VictoriaMetrics。
- 支持在链路、日志、驾驶舱、证书及告警通知页面“一键生成告警”，并给出基于真实 24h 历史数据的阈值建议。
- 实现告警触发时的「指标 × 日志 × 链路」自动关联脱敏诊断，以及具备前置现场留证、冷却锁、爆炸半径熔断锁的 L1/L2/L3 分级受控自愈。
- 同时兼容开源内置 Compose 模式与 `dev02-hz` 外接存量中间件模式，支持无损升级与秒级回滚。

**Non-Goals:**

- 不修改 `obshub-n9e` 镜像内的上游编译产物；所有 UI 增强继续通过 `obshub-menu.js` 与 `obshub-log-engine` 页面提供。
- 不允许大模型直接拼接未授权 Shell 命令下发宿主机执行。
- 不引入强状态外部任务编排引擎（如 Temporal / Airflow），所有状态统一持久化在 `log-engine` 现有的 SQLite / MySQL 双引擎数据库中。

## Architecture & End-to-End Data Flow

```mermaid
flowchart TB
    subgraph UI["ObsHub 统一前端界面 (obshub-menu.js + Log Engine Views)"]
        WIZ["🚀 快速接入业务向导<br/>(/view/onboarding)"]
        DRAWER["⚡ 随处一键配告警抽屉<br/>(链路/日志/驾驶舱/证书)"]
        BANNER["✨ 智能告警管家提示条<br/>(浏览告警页时检测漏配资产)"]
        HEALUI["🛡️ AI 诊断与自愈战报中心<br/>(/view/self-healing)"]
    end

    subgraph BFF["obshub-log-engine (编排与治理控制面 BFF)"]
        ONB["Onboarding Orchestrator<br/>建日志库 + 选解析模板 + 下发Vector + 生成OTel命令"]
        COMPILER["Zero-Code Alert Compiler<br/>24h基线计算 + 意图转PromQL + 漏配巡检"]
        DIAG["AI Multi-Signal Diagnoser<br/>聚合±3min指标/ERROR日志/慢Span + 脱敏 + LLM总结"]
        GUARD["Self-Healing Guard & State Machine<br/>前置留证 -> 冷却锁 -> 30%爆炸半径熔断 -> 剧本调度"]
    end

    subgraph Engines["既有核心引擎与存储"]
        OTEL["obshub-otel-collector<br/>(新增 spanmetrics -> VM)"]
        VM[("VictoriaMetrics<br/>主机/中间件 + Trace RED + 日志计数")]
        ES[("SQLite / ES<br/>结构化日志 & Jaeger Span")]
        N9E["obshub-n9e (Nightingale v9)<br/>告警评估 / 事件工作流 / Ibex自愈通道"]
        AGENT["Workload Node Agents<br/>Vector(15s热同步) + Categraf + 受控自愈执行器"]
    end

    WIZ --> ONB
    ONB -->|"1. 建库 & 下发策略"| AGENT
    ONB -->|"2. 同步索引 & 探活"| ES

    AGENT -->|"OTLP Traces"| OTEL
    OTEL -->|"Span 明细"| ES
    OTEL -->|"spanmetrics Remote Write"| VM

    DRAWER --> COMPILER
    BANNER --> COMPILER
    COMPILER -->|"查询24h P95基线"| VM
    COMPILER -->|"创建/更新标准规则"| N9E

    N9E -->|"告警触发 Event Webhook"| DIAG
    DIAG -->|"拉取上下文"| VM
    DIAG -->|"拉取ERROR日志 & Trace"| ES
    DIAG -->|"推送AI根因卡 & 触发分级策略"| GUARD
    GUARD -->|"L2自动 / L3审批通过 -> 先留证再执行白名单剧本"| AGENT
```

## Decisions

### 1. 极简三步业务接入编排（`guided-service-onboarding`）

在 `services/log-engine/engine/onboarding.py` 新增接入编排模块，前端挂载为 `/view/onboarding` 并在左侧菜单置顶展示：

1. **三步最小输入契约**：
   - **Step 1（业务标识）**：`service_name`（规范化为 `[a-z0-9][a-z0-9-_]{1,62}`）、`env`（默认复用 `rdlog_envs`，如 `test` / `prod`）、所属业务组。
   - **Step 2（日志采集）**：选择目标节点（从已在线 `collector_nodes` 勾选，或选“新服务器”），填写日志目录或文件路径（如 `/data/app/order/logs/*.log`），点选日志预设模板（`springboot`、`nginx-access`、`python-traceback`、`go-zap-json`、`plain-multiline`）。
   - **Step 3（链路追踪与默认防护）**：勾选是否启用 OTel 链路追踪（选择 `Java` / `Python` / `Go` / `Node.js` / `Docker Compose`）及是否同步开启“基础保底告警包”。
2. **后台原子化编排与实时探活**：
   - 幂等创建/复用日志库 `{service_name}-{env}`，绑定对应多行合并与时间戳提取模板，调用 `datasource_sync` 同步至 Nightingale；
   - 若选择了在线节点，直接写入 `collector_hub` 任务表，节点端 `yxl_collector_sync.py` 在 15 秒内自动拉取更新 `vector.toml` 并热重载；
   - 若为新节点或启用了 OTel，自动渲染带服务端地址与一次性受限接入 Token 的单行安装脚本与各语言启动参数（如 `-javaagent:/opt/obshub/opentelemetry-javaagent.jar -Dotel.service.name=order-service -Dotel.resource.attributes=deployment.environment=prod`）；
   - 前端轮询 `GET /rd/wizard/onboarding/{id}/verify`，分别探测日志库与 VictoriaMetrics/Jaeger 中该 `service_name` 最近 5 分钟是否有数据到达，实现“等待数据 → ✅ 首条日志已就绪 / ✅ 首条调用链已就绪”闭环。

### 2. 零新增容器实现调用链自动转 RED 黄金指标（`trace-red-metrics-bridge`）

利用 `obshub-otel-collector`（`contrib:0.114.0`）内置的 `spanmetrics` 连接器，在 `otel-collector.yaml` 中将 `traces` pipeline 同时桥接至 `metrics` pipeline 并通过 `prometheusremotewrite` 写入 VictoriaMetrics（`${OBSHUB_VM_URL}/api/v1/write`）：

- **生成的标准指标**：
  - 调用总数：`traces_span_metrics_calls_total{service_name, span_name, span_kind, status_code, http_status_code, deployment_environment}`
  - 耗时直方图：`traces_span_metrics_duration_milliseconds_bucket{...}`
- **基数保护（Cardinality Guard）**：
  - 仅对入口与客户端关键 Span（或经 URL 模板归一化后的 `span_name`）聚合，在 `spanmetrics` 中显式设置 `dimensions_cache_size: 1000` 与 `aggregation_temporality: AGGREGATION_TEMPORALITY_CUMULATIVE`，防止随机 URL 参数打爆 VictoriaMetrics 时间序列基数。

### 3. 声明式零代码告警编译、24h 基线推荐与智能巡检提醒（`contextual-zero-code-alerting`）

在 `services/log-engine/engine/alert_wizard.py` 构建“意图 → PromQL → Nightingale 规则”编译器：

1. **内置 5 大零代码告警意图模板**（完全隐藏 PromQL，高级用户可点“展开查看生成的 PromQL”）：
   - `trace_error_rate`：业务接口异常/5xx 比例过高
   - `trace_p95_latency`：业务接口 P95 响应变慢
   - `log_error_burst`：业务日志 `ERROR` / 指定异常关键词激增（由 `log-engine` 入库计数器输出至 VM 或走夜莺 ES 日志规则）
   - `host_resource_high`：服务器 CPU / 内存 / 磁盘使用率超限
   - `ssl_expiry_soon`：SSL 证书剩余有效天数不足
2. **基于真实历史数据的动态阈值建议**：
   - 用户选择业务或主机后，`GET /rd/wizard/alert-baseline` 实时查询 VictoriaMetrics 过去 24 小时的 P95 与峰值（如 P95 耗时 `140ms`），自动推荐合理阈值（如 `max(300ms, 2.5 * P95)`）并展示一行迷你历史参考线，无历史数据时明确标注“暂无 24h 基线，已填充行业经验默认值”。
3. **跨页面“随处一键配告警”抽屉 + 告警页智能管家**：
   - 在 `obshub-menu.js` 注册全局抽屉组件 `window.ObsHubAlertDrawer.open(context)`，支持子 iframe 通过 `postMessage({ type: "obshub-open-alert-wizard", payload })` 唤起，自动带入当前正在查看的 `service_name`、`span_name`、`log_keyword`、`host` 或 `domain`；
   - 当用户进入 Nightingale 原生「活跃告警（`/alert-cur-events`）」「历史告警（`/alert-his-events`）」或「告警规则（`/alert-rules`）」路由时，`obshub-menu.js` 调用 `GET /rd/wizard/uncovered-assets` 非阻塞检查已接入但缺少核心告警的服务/主机，若存在未覆盖资产则在顶部展示可折叠、可“7 天内不再提示”的 **`✨ 智能告警管家`** 提示卡，支持一键勾选批量开通标准告警包。

### 4. 告警伴随多维上下文 AI 根因诊断（`ai-contextual-alert-diagnosis`）

1. **联动链路**：配置 Nightingale 事件工作流（或告警规则回调 `callbacks`）指向 `http://obshub-log-engine:19680/rd/ai/alert-webhook`。
2. **多信号自动拼图与脱敏**：
   - 从告警载荷提取触发时间 `T`、标签（`service_name`、`ident`/`host`、`env`、规则名与当前触发值）；
   - 并行拉取 `[T - 3m, T + 1m]` 窗口内的：① 相关黄金指标变化摘要（VM）、② Top 10 去重后的 `ERROR`/`WARN` 日志堆栈样本（Log Engine）、③ Top 5 最慢或报错 Trace Span 摘要（Jaeger API）；
   - 经 `flow_redaction` + 正则脱敏器剥离 `Authorization`、`password`、`token`、`secret`、手机号与密钥后，调用 `/obshub-ai` 已配置的 LLM 接口（设置 12 秒硬超时与同一规则+对象 5 分钟防抖缓存，防止告警风暴刷爆 Token 额度）。
3. **可追溯输出**：生成结构化 JSON（`summary`、`probable_causes`、`evidence_links`、`recommended_action`），存入 `rd_ai_diagnoses` 表，既回推至钉钉/飞书通知卡片（附带一键跳回对应 Trace/日志时间线的深链），也可在 ObsHub 界面直接查阅。若未配置 LLM 或调用超时，优雅降级为纯确定性“三态证据摘要卡”（不阻塞原始告警发送）。

### 5. “留证优先 + 双锁护栏”的三级受控自愈（`graduated-alert-self-healing`）

为彻底杜绝自动化自愈引发二次生产事故，自愈引擎采用严格的**有限状态机 + 白名单剧本制**：

```text
告警触发 (Alert Fired)
  -> [L1] AI 多维根因诊断 + 只读预检
  -> 检查规则绑定的自愈等级:
       ├── L1 (仅诊断): 推送根因+建议卡 -> 结束
       ├── L2 (自动自愈): 校验[剧本白名单] -> 校验[单对象15m冷却锁] -> 校验[集群<30%异常熔断锁]
       │                     -> 全部通过 -> 步骤A: 强制抓取故障现场留证 (Forensics)
       │                                 -> 步骤B: 执行幂等自愈剧本 (Ibex / Agent 受控执行器)
       │                                 -> 步骤C: 等待90s复测 VictoriaMetrics 指标是否恢复
       │                                 -> 输出「✅ 自愈成功」或「❌ 未恢复转人工升级」审计战报
       └── L3 (审批自愈): 生成含审批令牌的待办卡 -> 管理员一键批准 -> 走步骤A/B/C闭环
```

- **首批内置 4 个白名单安全剧本**（参数全校验、无自由拼接 Shell）：
  1. `disk_safe_cleanup`：清理指定超期归档日志（仅限白名单日志目录且保留最近 N 天）与 `/tmp` 过期临时文件；
  2. `container_forensic_restart`：针对健康检查连续失败的无状态业务容器，**先抓取末尾 300 行容器日志、`docker inspect` 状态与进程资源快照持久化至 ObsHub 留证库**，再对单个容器执行受控 `docker restart`；
  3. `collector_self_recover`：采集器心跳超时但宿主机存活时，重启异常的 `vector` / `categraf` 采集服务；
  4. `gateway_ip_rate_limit`（默认 L3 审批）：针对单一来源 IP 引发 5xx/4xx 洪峰，下发带 TTL（如 30 分钟自动过期解封）的临时限流规则。

## Security & Safety Guardrails

- **日志目录防穿越与敏感路径黑名单**：接入向导校验规范化绝对路径，拒绝包含 `..`、控制字符，以及 `/etc/shadow`、`/etc/passwd`、`/root/.ssh`、`/.ssh`、`/proc`、`/sys`、`/var/run/docker.sock` 等系统敏感路径。
- **权限边界（RBAC）**：浏览诊断结果允许授权业务组成员只读查看；创建采集策略、下发告警规则、配置及审批 L2/L3 自愈剧本必须具备 Nightingale `Admin` 或对应业务组写权限，并记录操作人、IP 与前后配置快照。
- **防雪崩熔断锁**：当同一业务组或同一 `service_name` 下同时处于告警状态的实例比例 `>= 30%`（且实例总数 `>= 2`），或同一目标在冷却窗口（默认 `15 分钟`）内已执行过一次 L2 自愈仍未恢复时，系统 MUST 立即熔断自动重启，改为发送最高优人工介入告警（防止因下游 DB 故障导致上游所有应用容器被轮番重启雪崩）。
- **LLM 隐私与额度保护**：脱敏在出站前本地完成；当 LLM 未配置、不可达或触发速率限制时，绝不影响原始夜莺告警通道的秒级送达。

## Data and API Compatibility

- 在 `obshub-log-engine` 新增以下增量表（同时提供 SQLite 与 MySQL `CREATE TABLE IF NOT EXISTS` 幂等建表语句，不修改任何既有表列）：
  - `rd_onboarding_records`：记录接入向导配置、状态与探活时间戳；
  - `rd_wizard_alert_bindings`：记录零代码向导创建的规则与 Nightingale `rule_id` 映射，支持后续图形化二次编辑而不影响用户在夜莺原生界面手动创建的规则；
  - `rd_ai_diagnoses`：记录告警事件关联的多维证据快照与 AI 根因结论；
  - `rd_heal_playbooks` / `rd_heal_executions`：记录白名单剧本参数、前置留证文件路径/摘要、冷却锁时间戳、审批人与执行结果。
- 所有新增 HTTP 接口统一收敛在 `/rd/wizard/*`、`/rd/ai/*`、`/rd/heal/*` 下，完全复用现有网关 `/rd/` 反代规则，`dev02-hz` 无需更改任何端口或防火墙策略。

## Observability & Rollback Plan

- **自身可观测性**：自愈执行次数、熔断拦截次数、AI 诊断耗时与失败降级次数均以 Prometheus 指标暴露并在审计日志可查。
- **平滑回滚方案**：
  - `otel-collector.yaml` 的 `spanmetrics` 可通过还原配置文件单容器重启 `obshub-otel-collector` 在 5 秒内关闭；
  - `obshub-gateway` 与 `obshub-log-engine` 均保留上一健康版本镜像标签（`v0.3.18`），由于数据库遵循“只增新表、不改旧表”，回切镜像标签并执行 `--no-deps` 重建可在 15 秒内无损回滚至 `v0.3.18`。
