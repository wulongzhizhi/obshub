# 实施与验收任务清单（fix-obshub-dev02-bottlenecks-and-alert-closure）

> 说明：本清单严格区分「必要开发改动」「测试环境配置运维」「生产环境配置运维」，拒绝为优化而过度开发。所有任务须实测验收通过后方可勾选；全网按**单套 ObsHub（不做 HA/独立生产集群）**规划，公网 HTTPS 与访问控制暂不做。

---

## Phase 0：基线复核与备份（已完成）

- [x] **0.1 复核目标仓库状态与现有测试基线**
  - 在 `/Users/shiguang/Documents/vscode_workerspace/obshub` 核对 `main` (`222eb6a`) 工作区干净状态并执行全量单元测试基线（68 个现有测试全部通过）。
- [x] **0.2 备份 `dev02-hz` 线上待变更配置**
  - 已完整备份至 `/data/software/obshub/deploy/backups/20261226023408/`（包含 `docker-compose.dev02.yaml`、`otel-collector-dev02.yaml`、`es-new-docker-compose.yml`、`yxl_collector_sync.py` 及全量 `categraf/conf/`）。

---

## Phase 1：必要代码改造（C1 / C2 / C3）与单元测试（已完成）

### 1.1 C1 — 修复 `pilot_search.py` 多维聚合 503 超时
- [x] **1.1.1 在 `services/log-engine/engine/pilot_search.py` 实现原生 `doc_values` 多维 `count` 聚合快路径**
  - 新增 `_supports_docvalues_count()`、`_docvalue_field()`、`_validate_aggregate_field()`，对 `metric="count"` 且由 `level`/`trace_id`/`store_id`/`id`/`bytes`/`ts`、`hour`/`day` 及非派生 `fields.*` 构成的分组跳过 Painless `_source` `runtime_mappings` 与 `PIT`，直走原生 `composite` / `terms` 聚合（含 `allow_partial=True` 与 `RD_ES_LABEL_AGG_TIMEOUT` 默认 `10s`）。
- [x] **1.1.2 编写并运行 `services/log-engine/tests/test_pilot_search_agg.py`**
  - 4 个测试覆盖 `['fields.service', 'level']`、`['level']`、`['hour', 'level']`、数值 `avg` 脚本回退及派生字段/`message` `409` 拦截，全部通过。

### 1.2 C2 — 修复 `yxl_collector_sync.py` 粘滞报错与版本缓存
- [x] **1.2.1 修改 `services/log-engine/engine/tools/yxl_collector_sync.py`**
  - 抽取单轮 `sync_tick()`，`/rd/collectors/sync` 成功后自动清空 `sync error:` 瞬时错误（保留真实 `vector validate` 错误）；新增 `_probe_version_cached()` 实现 `600s` + 状态变更版本缓存。
- [x] **1.2.2 编写并运行 `services/log-engine/tests/test_collector_sync.py`**
  - 3 个测试覆盖短暂断连恢复自清零、语法报错保留及稳态版本探测 600s 缓存与重启刷新，全部通过。

### 1.3 C3 — 收敛 `cockpit_bff.py` 并发池并固化仓库 Compose 参数
- [x] **1.3.1 修改 `services/log-engine/engine/cockpit_bff.py` 与 `deploy/docker-compose.yaml`**
  - `_resolve_vm_pool_size()` 默认 `12`（支持 `OBSHUB_VM_POOL_SIZE` 与 `[2, 32]` 安全边界）；仓库 `deploy/docker-compose.yaml` 为 `victoriametrics` 固化 `-search.maxConcurrentRequests=${OBSHUB_VM_MAX_CONCURRENT_REQUESTS:-16}`，为 `obshub-jaeger` 补充 `--collector.otlp.grpc.max-message-size=${JAEGER_OTLP_GRPC_MAX_MESSAGE_SIZE:-16777216}`，为 `obshub-elasticsearch` 补充 `mem_limit`。
- [x] **1.3.2 扩展回归测试并打包构建 `obshub-log-engine:v0.4.15-amd64`**
  - 新增 `services/log-engine/tests/test_cockpit_vm_pool.py`（2 个测试），本地运行 `python3 -m unittest discover -s tests -p "test_*.py" -v` 共 77 个测试全部通过；已在 `dev02-hz` 构建 `obshub-log-engine:v0.4.15-amd64` 并同步容器内验证 9 个新增测试全过；更新 `VERSION`、`services/log-engine/VERSION` 与 `CHANGELOG.md`。

---

## Phase 2：测试环境（`dev02-hz`）配置与运维止血

### 2.1 O1 — 修复 OTel Collector 丢包与长耗时 `XxlJob` 逃逸
- [x] **2.1.1 核实 Jaeger `1.62.0` gRPC 接收上限参数名**
  - 实测 `jaegertracing/all-in-one:1.62.0 --help` 确认为 `--collector.otlp.grpc.max-message-size int`（默认 `4194304`）。
- [x] **2.1.2 更新 `deploy/otel-collector.yaml` 与 `dev02-hz` `otel-collector-dev02.yaml`**
  - 增加 `batch.send_batch_size: 128` / `send_batch_max_size: 256`、`thread.name =~ "^xxl-job,"` 非报错 DB 子 Span 过滤与 `obshub.noisy_job` 标记，并同步对齐仓库 `deploy/otel-collector.yaml`（关闭 `resource_to_telemetry_conversion`、`tail_sampling` 排除 `obshub.noisy_job`、增加 `filter/spanmetrics-drop-high-card`）。
- [x] **2.1.3 校验并重启 `obshub-otel-collector` 与 `obshub-jaeger`**
  - `otelcol validate` 通过并重建启动；实测 `obshub-otel-collector` 无 `ResourceExhausted` 报错、`jaeger_collector_spans_dropped_total=0`、重启后 `lms-admin-test` 全量 Trace 仅 3 条 / 5 spans / `12,782 bytes`（无 3,020-span `XxlJob` 逃逸）。

### 2.2 O3 / O2 / O4 — 测试机 Categraf 降噪、磁盘清理与异常容器治理
- [x] **2.2.1 清理 `dev02-hz` Categraf 冗余示例插件与错配探针**
  - 禁用 80 个未启用示例 `.toml` 并移出 60+ 闲置 `input.*` 目录至 `/data/software/categraf/conf.disabled/`；修正 Confluence `:8090`→`https://wiki.eysscm.com/`（VM `result_code=0`）、删除 `:8170`、`:6381`→`:6389`；重启后 `categraf.log` 报错数从刷屏降至 **`0`**。
- [ ] **2.2.2 释放 `dev02-hz` `/data` 磁盘与加固 ES 内存限制**
  - *已完成核心止血*：移除 `2.4 GB` `product-requirements-test.log` 死文件并 HUP 释放 `yxl-vector` 句柄、删除空数据流 `filebeat-8.5.3`、安全清理 65 个无引用历史 Docker 镜像与 BuildCache、`elasticsearch` 加固 `mem_limit: 4g`（`4294967296` bytes，集群 `green` 74 分片）；`/data` 使用率由 `83%`（`101G/128G`, `22G` 可用）降至 **`79%`**（`96G/128G`, `27G` 可用），距离 `<70%` 目标差额主要由业务服务自身数据（ZenTao `19G`、Nexus `13G`、ES 运行日志索引 `11G`、活跃镜像）占用，未盲目删库。
- [ ] **2.2.3 整顿测试异常容器与下线遗留空转告警容器**
  - *部分完成*：已下线移除持续报 `19882` 拒绝连接的 `yxl-metrics-vmalert-1` 与 `yxl-metrics-alertmanager-1`；已为 `yiyunying-agent-runtime-test-{content,lms,other,video}-worker` 补齐 `healthcheck: { disable: true }` 并重建为稳定 `Up` 状态（消除假 `unhealthy`）。保留处理建议：`easybiz_will_learn_server_test`（`Exited (143)`，旧镜像占用 `2.62GB`）与 `enterprise-iam-test-iam-1`（`88.32%` / `1g` 限额）及 `generic-draft-worker` outbox 需业务测试团队确认停用或调整 `.env` 后变更。
- [x] **2.2.4 部署 `obshub-log-engine:v0.4.15-amd64` 与更新全网节点 `yxl_collector_sync.py`**
  - *全网中心与 5 台节点已全部完成*：`dev02-hz` 已上线 `v0.4.15-amd64`，实测 `POST /rd/query`（`['fields.service', 'level']`, 1h）`s8` `200` `0.215s`、`s1` `200` `0.079s`（24h `s8` `2.037s`、`s1` `1.135s`）；`vm_concurrent_select_limit_reached_total` 稳态 `27` 零增长；`dev02-hz`、`dev01-hz`、`jn-erp01` 以及通过 `jnprod01` 免密 SSH 跳转更新的 `jn-lms01`（`172.17.0.92:22122`）、`iZbp17dqa8rwxi68mzmcz6Z`（`172.17.2.93:22`）已全部更新至 `v0.4.15` 版 `yxl_collector_sync.py`（SHA256 `70d47f000bcf992ea251b04f0e1910d277152d496f8da2df9fe8b58df12893f2`，更新前均保留 `.bak` 备份并重启 `obshub-probe-sync.service`）；`collector_nodes` 表 5/5 节点 `vector_error` 已全部自愈清空为 `""` 且均已上报 `vector_health`。

### 2.3 P1 可选评估（按需决策）
- [ ] **2.3.1 [可选] 评估 `obshub-log-engine` HTTP/1.1 Keep-Alive 改造**
  - 按 OpenSpec 决策暂不合入 P0，避免流式导出长连接兼容性风险（当前本地代理延迟 `<11ms`）。

---

## Phase 3：单套 ObsHub 逻辑隔离保护、告警必达与源头/证书治理（待协同推进）

> 架构调整说明（2026-12-26）：确认采用**单套 ObsHub 系统**规划，不做高可用（HA）、不再新部署独立生产中心集群；公网 HTTPS 与访问控制暂不做（延后规划）。当前由 `dev02-hz` 唯一中心统一承载测试与生产可观测，重点保障逻辑/资源隔离、告警送达闭环、源头降噪与业务证书治理。

### 3.1 O5（按单套架构调整）— 单套中心逻辑隔离与资源防护
- [ ] **3.1.1 落实单套 ObsHub 下的测试/生产逻辑隔离与中心资源防护**
  - 保持 `jn-erp01`、`jn-lms01`、`iZbp17dqa8rwxi68mzmcz6Z` 通过 VPC 内网（`172.17.124.147`）接入当前唯一中心，确保生产/测试日志分库（`s8` 独立生产库）、`host_group=prod/test` 与告警规则按环境分组；严格控制测试侧留存（`RD_DEFAULT_RETENTION_DAYS=1`）与 OTel 降噪采样，变更中心组件坚持 `--no-deps` 单容器滚动更新以保护生产观测不断档。
- *已取消（移出范围）*：不再部署独立生产 ObsHub 中心集群、不做高可用，不再迁移 3 台生产节点采集/OTel 上报目标。
- *已暂缓（移出本次变更）*：公网入口 HTTPS 加固与白名单访问控制暂不做，后续按单套架构另行排期。

### 3.2 O2 / O4 — 生产告警闭环、源头 SQL 降噪与证书治理
- [ ] **3.2.1 在 Nightingale 配置生产通知媒介并绑定全量生产规则（对接 `/rd/ai/alert-webhook`）**（当前 `dev02-hz` 测试 N9E 仅 17 条测试/通用规则且 `obshub-ai.env` 未配置飞书/钉钉群机器人 Webhook）
- [ ] **3.2.2 排查并处置生产节点现存告警与故障**（已只读核实 `jn-erp01` `/data/application/easybiz-gateway-prod/easybiz-gateway-prod.log` 末次更新 `Dec 23 16:02` 且当前无运行进程，`iowait` 当前恢复 `0.25%`；`jn-lms01` 4C30G 内存可用 `4.9G`）
- [ ] **3.2.3 关闭生产服务 MyBatis/P6Spy 全量 SQL 调试日志并标准化滚动脚本**（已只读核实 `jn-erp01` `easybiz-oa-prod.log` 已写入 `1.9 GB` 且 `easybiz-dealer-academy-prod` PID `32571` 仍持有 `159.8 MB` `.tmp (deleted)` 句柄）
- [ ] **3.2.4 修复 `minio.test.eysscm.com` SSL SAN 错配并续签 7 张 30 天内到期证书**

---

## Phase 4：全链路量化回归与 OpenSpec 归档

- [ ] **4.1 执行端到端压测与浏览器可见交互验收**
  - *部分完成*：已通过签名 HTTP 验证 `/rd/query`（`200 OK`）、`/rd/collectors/overview`（`200 OK`）、`/rd/cockpit/overview`（`200 OK`, `8ms`）及 Chrome 浏览器实测 `http://121.196.42.134:17000/landing` 跳转 `ObsHub · 观澜` 登录页无静态资源报错或 `502/503/504`；鉴权后控制台各页（`search`/`collectors`/`trace-console`/`cockpit`）可视交互需用户在浏览器完成登录后联调确认。
- [ ] **4.2 合并增量规格并归档本变更**
  - 因 Phase 3 单套资源防护及待运维/业务协同项尚未闭环，本变更保留在 `openspec/changes/fix-obshub-dev02-bottlenecks-and-alert-closure/` 暂不归档。
