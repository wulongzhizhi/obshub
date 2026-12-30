# Proposal: dev02-hz ObsHub 全链路卡点治理、开发必要性评估与分环境优化方案

- **Change ID**: `fix-obshub-dev02-bottlenecks-and-alert-closure`
- **Target Repo**: `/Users/shiguang/Documents/vscode_workerspace/obshub`
- **Baseline Version**: `v0.4.14`（2026-12-26 01:40~02:15 实测基线）
- **Target Release**: `v0.4.15`
- **Created**: `2026-12-26`

---

## Why

### 建设动机与全链路实测卡点梳理

基于 `dev02-hz`（`jn-hz-dev02`，4 vCPU / 30 GiB RAM / 128 GiB `/data`）及纳管全网 5 台节点的只读全链路巡检，当前数据面整体吞吐通畅（Vector 缓冲 `18.95 KB`、Kafka 6 分区 `LAG=0`、ES `green`、VM 写入 0 错误、常规单库日志检索 `0.045s~0.247s`），但仍暴露出 **8 类实际卡点与稳定性风险**：

1. **多维日志聚合触发 ES 503 超时（已复现，代码缺陷）**：
   - 实测 `POST /rd/query` 在 `s8`（单日 709 万条）上执行单字段 `group_by=fields.service` 耗时 `0.871s`，执行 `group_by=level` 耗时 `1.253s`，而执行 **`group_by=['fields.service', 'level']` 直接在 `4.890s` 返回 `503`**（`QueryPhaseExecutionException: Time exceeded`）。
   - 根因定位：`services/log-engine/engine/pilot_search.py#L424-L473` 仅对单字段 `fields.*` 的 `count` 走 ES `flattened` 原生 `doc_values` 快路径；多字段组合或内置字段回退至 `aggregation_field()`（#L375-L397）+ `aggregation_buckets()`（#L400-L418），逐条读取并解压 `_source` 执行 Painless `runtime_mappings` 脚本，且硬编码 `timeout: "3s"`。
2. **采集器节点控制面长期显示假报错（已复现，代码缺陷）**：
   - 实测 `collector_nodes` 表全部 5 台节点（`dev02-hz`、`dev01-hz`、`jn-erp01`、`jn-lms01`、`iZbp17dqa8rwxi68mzmcz6Z`）均显示 `vector_error: sync error: <urlopen error [Errno 111] Connection refused>`，即便控制面已恢复且心跳正常。
   - 根因定位：`services/log-engine/engine/tools/yxl_collector_sync.py#L281-L308` 在 `/rd/collectors/sync` 遇到短暂重启连接拒绝时写入 `v_err`，恢复连通后因 `v_rev == applied_v_rev` 不进入 `_apply_vector` 分支，**永不清空 `v_err`**；同时每 15s 重复拉起 `docker exec vector --version` 与 `169 MB` 的 `categraf --version` 子进程。
3. **OTel Collector → Jaeger 永久丢 Span 与长耗时批处理绕过尾采样（已复现，配置缺陷）**：
   - `obshub-otel-collector` 多次触发 `ResourceExhausted: grpc: received message after decompression larger than max (4194305 vs. 4194304)`，单批丢弃 **`3,944 ~ 12,299` 个 Span**，Jaeger 累计丢弃 **`23,713` 个 Span**（较 12-23 基线 `7,802` 新增约 1.59 万）。
   - `lms-admin-test` 20 条 Trace 响应仍达 `3.49 MB`（`im-meeting-test` 达 `3.77 MB`），其中 `UserLearningActivityDailyXxlJob.refreshUserLearningActivityDaily`（耗时 `11,947.8ms`、`3,020` spans、`errs=0`）仍逃逸入库：因 `tail_sampling.decision_wait=5s` 到期时仅子 SQL Span 到达（带 `thread.name="xxl-job, JobThread-..."`，但不含仅在 11.95s 结束时才生成的 Root Span 属性 `obshub.noisy_job="true"`），导致第 5s 误判 `SAMPLED=TRUE`。
4. **驾驶舱 VM 并发池与查询槽位仍未对齐（代码/模板遗留）**：
   - `services/log-engine/engine/cockpit_bff.py#L104` 仍硬编码 `_VM_POOL = ThreadPoolExecutor(max_workers=24)`（概览并发 37 次、主机详情 41 次 PromQL），大于 `dev02-hz` VM 上限 `16`，已造成 `vm_concurrent_select_limit_reached_total = 27`；仓库 `deploy/docker-compose.yaml` 中 `victoriametrics` 亦未固化 `--search.maxConcurrentRequests`。
5. **告警机制“有警无送达”与遗留组件空转（纯运维配置问题）**：
   - Nightingale 17 条启用规则的 `notify_rule_ids`、`notify_channels`、`notify_groups` 均为空 `[]`，当前 2 条活跃内存告警（#366 生产 `jn-lms01` 可用内存 `15.56%`、#365 测试 `jn-hz-dev02` `20.06%`）无人接收；遗留 `yxl-metrics-vmalert-1` 与 `yxl-metrics-alertmanager-1` 持续向已下线端口 `172.17.124.147:19882/alert` 推送报错。
6. **Categraf 失效探针与 60+ 未使用插件刷屏（纯运维配置问题）**：
   - `categraf.log` 膨胀至 `46 MB`：12-25~26 对 Confluence 旧端口 `:8090` 产生 `3,087` 次 `connection refused`；`input.net_response` 探活本机不存在的 `:8170` 与错误 Redis 端口 `:6381`（实际 `:6389`）；`dev01-hz` GitLab `:8088` 协议超时/错配；60+ 示例插件未加 `.disabled`。
7. **源头日志洪峰、混部容量告警与容器/业务异常（运维与业务治理问题）**：
   - `dev02-hz` 同时承载测试业务与 3 台生产节点全量可观测中心数据，当前 `/data` 盘 **83%（仅余 22 GiB）**、Docker 镜像 `30.75 GiB`（`6.83 GiB` 可直接回收）、可用内存 **20.06%（6.0 GiB）**、ES 容器无 `mem_limit`（分片 `76` 个）。
   - 生产 `s8`（`prod-app-core`）单日写入 **709 万条 / 1.1 GB**，主要由 `easybiz-oa-prod` 开启 MyBatis `StdOutImpl` + P6Spy 全量 SQL 且无时间戳被拆分为 7~10 条独立文档；`dev02-hz` 上 `generic-draft-worker-1/2/3` 空轮询/重复对账 355 万条、`product-requirements-test.log` 残留 `2.4 GB` 死文件。
   - 测试容器异常：`easybiz_will_learn_server_test` 重启 1,337 次后退出、`4` 个 `yiyunying-agent-runtime-test-*-worker` 持续 `unhealthy`、`enterprise-iam-test-iam-1` 内存占 `89.24%`；生产异常：`jn-erp01` 上 `easybiz-gateway-prod` 进程数 `0`、`iowait=21.5%`、`disk=75.7%`，`jn-lms01` 内存 `84.4%`。
8. **HTTP/1.0 短连接与 SSL 证书临期**：
   - `minio.test.eysscm.com` 证书 SAN 错配（`san_match=0`），**7 张证书 30 天内到期**（最早 `2027-01-05`）；`obshub-log-engine` 使用 `HTTP/1.0` 且网关动态 `proxy_pass` 未复用长连接。（注：公网 `:17000` HTTPS 与白名单访问控制按决策暂不做，后续按单套架构统一延后规划。）

---

## 2. 功能开发必要性与 ROI 评估（拒绝为了优化而优化）

每一项优化先判定 **“是否真正需要改代码开发”**，凡配置/运维可解决的绝不堆砌代码；凡高代价低收益的明确拒绝。

| 编号 | 候选优化项 | 评估结论 | 必要性依据（为何做 / 为何不开发） | 优化后解决的问题 | 对使用体验的明显提升 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **C1** | 修复 `pilot_search.py` 多维聚合走 `doc_values` 跳过 Painless 脚本 | **P0 必做（代码开发）** | 无法靠改 ES 参数消除 700 万条 `_source` 解压+脚本执行瓶颈；仅约 40 行后端改动 | 消除 `/rd/query` 多字段分组（如 `['fields.service','level']`）及 `level` 聚合 `4.89s` 503 超时 | 多维日志分析与看板分布图从 **503 报错** 变为 **亚秒级稳定出图** |
| **C2** | 修复 `yxl_collector_sync.py` `v_err` 粘滞不清空与 15s 版本命令探测 | **P0 必做（脚本修复）** | 守护进程局部变量缺陷，必须修改脚本约 15 行；不改则控制面假红灯永远存在 | 彻底消除全网 5 节点长期误报 `sync error: Connection refused` 及每 15s fork 169MB 进程开销 | 「采集管理」与「采集健康自检」显示真实状态，恢复运维对红灯告警的信任 |
| **C3** | 收敛 `cockpit_bff.py` `_VM_POOL` 至 `12` 并固化 Compose VM 并发参数 | **P0 必做（1 行收口）** | 2026-12-23 遗留未合入代码库；确保驾驶舱查询线程不超过 VM 并发槽位 | 消除 `vm_concurrent_select_limit_reached_total`（已累计 27 次）排队 | 多人同时浏览驾驶舱与主机详情时响应更稳，不出现偶发图表排队超时 |
| **C4** | `obshub-log-engine` 启用 `HTTP/1.1` Keep-Alive 与静态上游复用 | **P1 条件评估（轻量改动）** | 当前内网 `/rd/*` `1~11ms` 已达标；若实施需严防破坏无 `Content-Length` 流式下载，可作 P1 独立小验证项 | 减少 `obshub-gateway` ↔ `log-engine` 频繁 `/_auth/n9e` 与 API 短连接 TIME_WAIT | 高并发或频繁切页时网关并发承载力提升，减少连接抖动 |
| **O1** | `otel-collector` 加 `send_batch_max_size`、Jaeger 放宽 gRPC 上限、按 `thread.name` 拦截 `xxl-job` | **P0 必做（纯配置，不开发）** | 标准 OTel Collector OTTL/YAML 能力即可解决，无需自研采集器插件 | 消除 4 MiB `ResourceExhausted` 永久丢 Span（23,713）及 `11.95s` 3,020-span 逃逸 | Trace 列表查询体积从 `3.5MB` 降至 `<500KB`，链路不丢关键错误且瀑布图秒开 |
| **O2** | 接入 Nightingale 通知渠道并下线遗留 `vmalert/alertmanager` | **P0 必做（纯运维配置）** | N9E 原生具备通知规则与 `/rd/ai/alert-webhook` 接收端，绝不重造告警引擎 | 解决 17 条规则“有警无送达”（2 条现网内存告警失声）与 `19882` 死端口空转报错 | P1/P2 告警实时触达值班群并附带 AI 诊断卡，停服/内存告急不再漏报 |
| **O3** | 清理 Categraf 死目标（`8090`/`8170`/`6381`/`8088`）与冗余示例插件 | **P0/P1（纯运维配置）** | 纯 TOML 文件清理，0 开发必要 | 停止 `categraf.log`（46 MB）每日数千条无效错误刷屏与无效端口探测 | 采集端日志干净可读，磁盘与 CPU 消耗降低，拨测面板不再混入假故障 |
| **O4** | 源头日志降噪（关生产 SQL 调试日志）、死文件/镜像清理、故障容器与 ES 限额治理 | **P0/P1（业务/运维治理）** | 应在业务侧关闭 MyBatis/P6Spy 输出，不应在 ObsHub 写复杂正则去强行拼装/脱敏 SQL | 砍掉 `s8` 日均数百万条调试日志、释放 `/data` 10~15GB+ 空间、消除 4 个测试 Worker 假 unhealthy | ES 与宿主磁盘水位回归安全线（`<70%`），测试机不再被死日志与冗余镜像卡死 |
| **O5** | 单套 ObsHub 逻辑/资源隔离保护与业务 SSL 证书续签（不做 HA/第二套集群；HTTPS 与访问控制暂不做） | **P0/P1（运维与容量治理）** | 全网按单套 ObsHub 规划，无需拆集群或搭建高可用；仅需在现有中心保持分库/标签逻辑隔离、控制测试资源占用，并完成业务侧临期 SSL 证书修复与续签 | 防止测试日志/容器挤占中心磁盘导致生产盲区；消除 `minio.test.eysscm.com` SAN 错配与 7 张证书过期停服风险 | 唯一中心稳定承载全网采集与查询，业务证书到期前可追踪处置 |
| **X1** | 将 `obshub-log-engine` 拆分为 FastAPI/Go 多进程微服务 | **❌ 明确拒绝开发** | 当前单进程驾驶舱 `0.12s`、检索 `0.05~0.25s`，瓶颈在 ES 查询脚本，重写收益极低、风险高 | — | — |
| **X2** | 在采集层自研 SQL 多行重组/脱敏引擎或重建第二套通知/ACME 系统 | **❌ 明确拒绝开发** | 典型的“用可观测平台复杂度替业务改配置偷懒”，ROI 极低且耗费大量 CPU | — | — |

---

## What Changes

### 分环境优化实施方案

### 3.1 测试环境（`dev02-hz` / `dev01-hz` 研发测试场景）

测试环境以 **“单机资源止血、消除噪声干扰、代码缺陷修复先行验证”** 为核心目标：

1. **执行代码侧 P0 修复并在测试环境灰度验收**：
   - 合入 **C1**（`pilot_search.py` 多维 `doc_values` 聚合）、**C2**（`yxl_collector_sync.py` 清除瞬时 `sync error` + 版本缓存）、**C3**（`cockpit_bff.py` `_VM_POOL=12` + `deploy/docker-compose.yaml` 固化 VM 并发参数）。
   - 修复 **O1**：更新 `deploy/otel-collector.yaml` 与线上 `otel-collector-dev02.yaml`，`batch` 增加 `send_batch_max_size: 256`（`send_batch_size: 128`），Jaeger 增加 `--collector.otlp.grpc.max-receive-message-length=16777216`，`transform/tag-noisy-jobs` 与 `filter/drop-noise` 增加基于 `attributes["thread.name"]` 匹配 `^xxl-job,` 的非错误 DB Span 过滤与标记；测试环境正常概率采样可由 `10%` 下调至 `5%` 以节省内存与 ES 空间。
2. **立即执行测试机磁盘/内存与冗余容器止血**：
   - 清理无用 Docker 镜像（`docker image prune -a`，确认保留当前在用及近 2 个回滚版本后释放 `6.8~15+ GiB`）；
   - 清理 `/data/application/product-requirements-test/product-requirements-test.log`（`2.4 GB` 历史死文件），为 `elasticsearch` 容器加上 `mem_limit: 4g`，清理 `.ds-filebeat-*` 空索引；
   - 修复/下线测试异常服务：停止无限重启后退出的 `easybiz_will_learn_server_test`；修正 `yiyunying-agent-runtime-test-*-worker` 误配的 `8151` HTTP 健康检查；排查 `im_analysis_project` outbox 94 条反复对账记录并降低空轮询日志级别；将 `enterprise-iam-test-iam-1` 内存限额调整至 `1.5G`；将 `litellm`/`qdrant`/`redis-stack` 等按需纳入测试机采集白名单。
3. **测试环境 Categraf 与旧告警组件收口**：
   - 清理 `/data/software/categraf/conf/` 下 60+ 未启用示例插件（加 `.disabled`）；修正 `http_response.toml`（Confluence `:8090` → `https://172.17.124.147:8443/`，修复 GitLab `:8088` URL）和 `net_response.toml`（删本机不存在的 `:8170`、`:6381` → `:6389`）；
   - 下线不再使用的 `yxl-metrics-vmalert-1` 与 `yxl-metrics-alertmanager-1`，并在测试 N9E 中完成 Webhook 对接 `/rd/ai/alert-webhook` 演练。

### 3.2 生产环境（生产业务节点接入单套 ObsHub 场景）

按**单套 ObsHub、不做高可用（HA）**架构规划，生产与测试共用 `dev02-hz` 中心端，生产环境以 **“逻辑/资源隔离护栏、告警通知必达、源头日志瘦身与业务证书治理”** 为核心目标：

1. **单套 ObsHub 下的逻辑隔离与中心防护（不做 HA、不拆独立生产集群）**：
   - 保持 `jn-erp01`、`jn-lms01`、`iZbp17dqa8rwxi68mzmcz6Z` 通过 VPC 内网（`172.17.124.147`）接入当前唯一 ObsHub 中心，不做第二套集群部署与高可用拆分。
   - 通过独立生产日志库（`s8`）、`host_group=prod` / `env=prod` 标签及 Nightingale 环境隔离规则区分生产与测试数据；配合测试侧低留存/降噪与中心单容器 `--no-deps` 滚动变更，避免测试操作影响生产监控与告警。
2. **立即打通生产告警通知闭环并排查生产现存隐患**：
   - 在 Nightingale 配置生产通知媒介（飞书/企微/钉钉机器人 + `/rd/ai/alert-webhook`）并绑定全部生产规则，确保不再出现“有警无送达”；
   - 立即处置现网正触发的生产风险：核实 `jn-erp01` 上 `easybiz-gateway-prod` 进程数为 `0` 的真实情况（已迁 ACK 则清理 `procstat.toml`，异常宕机则立即拉起）及磁盘空间变化；排查 `jn-lms01` 内存高占用的进程并评估扩容或限流。
3. **生产应用日志治理与轮转标准化**：
   - 在生产业务（重点 `easybiz-oa-prod`）关闭 MyBatis `StdOutImpl` 与 P6Spy 全量 SQL/ResultSet 日志（SQL 耗时由 OTel Trace 覆盖，慢查询由 MySQL Slow Log 归集），预计可直接消减 `s8` (`prod-app-core`) **60%+** 写入量与磁盘占用（减缓共用 ES 与 `/data` 盘压力）；
   - 修复 `jn-erp01` 上 `easybiz-dealer-academy-prod` 的 `159.8 MB` `(deleted)` 悬空句柄（使用 `deploy/templates/logback-spring-rolling.xml` 与 `java-service-deploy.sh.tpl`，禁止 `-Dlogging.file.name` 与 `>` 重定向混用），并对 `easybiz-oa-prod.log` 等配置按大小滚动切分。
4. **SSL 证书治理（公网 HTTPS 与访问控制暂不做）**：
   - 公网 `:17000` HTTPS 与白名单访问控制暂不做（延后按单套架构统一规划）；
   - 立即修正 `minio.test.eysscm.com` 的 TLS 证书 SAN 错配问题，并为 30 天内到期的 **7 张域名证书**（最早 `oss-lms.eysscm.com` 于 `2027-01-05` 到期）安排续签更新。

---

## 4. Capabilities

### New Capabilities
- `es-multidim-docvalues-aggregation`：日志多维分组查询（`POST /rd/query`）基于原生 `doc_values` 跳过 Painless `_source` 脚本解压，根治大索引 503 超时。
- `collector-sync-error-recovery`：采集节点守护进程 `yxl_collector_sync.py` 具备同步恢复自清零瞬时报错与低开销版本探测缓存能力。
- `otel-batch-cap-and-vm-pool-alignment`：OTel Collector 批处理上限与 Jaeger gRPC 接收配额护栏、`thread.name` 维度长耗时 XXL-Job 降噪，以及 Cockpit BFF 与 VM 查询并发配额对齐。

---

## 5. 预期量化提升

| 指标项 | 优化前实测基线 | 优化后目标 |
| :--- | :--- | :--- |
| `POST /rd/query`（`s8` 24h `['fields.service','level']`） | **`503`（`4.890s` 超时）** | **`200 OK`（`<0.50s`）** |
| `POST /rd/query`（`s8` 24h `group_by=level`） | `1.253s` | **`<0.30s`** |
| `collector_nodes` 全网假报错节点数 | **5 / 5 节点全部显示 `Connection refused`** | **0 节点假报错（真实同步状态）** |
| `obshub-otel-collector` 4 MiB gRPC 丢 Span | 单批丢 `3,944~12,299`，累计 `23,713` | **0 新增 gRPC 超限丢包** |
| `lms-admin-test` 20 条 Trace 体积（含长耗时 XxlJob） | `3.49 MB`（含 3,020-span 逃逸 Trace） | **`<500 KB`**（异常 100% 保留） |
| `vm_concurrent_select_limit_reached_total` | 已达 `27` 次 | **稳态 0 新增排队** |
| 生产/测试告警实际通知送达率 | **0%（17 条规则全无渠道）** | **100% 规则绑定有效渠道** |
| `dev02-hz` `/data` 磁盘使用率 & `s8` 日写入量 | `83%`（仅余 22 GiB）；`s8` 709 万条/日 | **`<70%`；`s8` 写入量降 60%+** |

---

## 6. Impact & Rollback Boundary

- **代码涉及文件**：
  - `services/log-engine/engine/pilot_search.py`
  - `services/log-engine/engine/tools/yxl_collector_sync.py`
  - `services/log-engine/engine/cockpit_bff.py`
  - `deploy/otel-collector.yaml`、`deploy/docker-compose.yaml`（同步 `dev02-hz` 线上 `otel-collector-dev02.yaml` 与 `docker-compose.dev02.yaml`）
- **平滑回滚边界**：所有代码改动零表结构变更、零破坏性 API 改动；配置与容器升级前保留时间戳备份，任意环节异常可在 1 分钟内还原镜像 Tag 或配置文件回滚。
- **Out of Scope**：不部署第二套独立生产 ObsHub 集群、不做高可用（HA）架构，公网 HTTPS 与访问控制暂不做（延后规划）；不拆分 `obshub-log-engine` 为多微服务架构、不自研 SQL 日志解析/脱敏引擎、不自建第二套告警系统或 ACME 签发平台、不修改 N9E 上游 Go/React 源码。
