# 规格增量：OTel 批处理防溢出、线程降噪与 VM 并发配额对齐（otel-batch-cap-and-vm-pool-alignment）

## ADDED Requirements

### Requirement: OTel Collector 导出 Jaeger MUST 具备单批体积上限与 gRPC 接收防溢出护栏
`deploy/otel-collector.yaml`（及 `dev02-hz` 运行配置）MUST 在 `processors.batch` 显式限制 `send_batch_max_size`（推荐 `send_batch_size: 128`、`send_batch_max_size: 256`），同时 `obshub-jaeger` MUST 放宽 OTLP gRPC 单消息接收上限（如 `16 MiB`），避免大批次 Span 在导出阶段触及 gRPC 默认 `4 MiB` 上限被永久丢弃。

#### Scenario: 大批次 Span 导出 Jaeger 不再触发 4 MiB gRPC `ResourceExhausted` 丢包
- **GIVEN** `obshub-otel-collector` 批处理器已配置 `send_batch_size: 128` 与 `send_batch_max_size: 256`，且 `obshub-jaeger` 已放宽 gRPC 最大接收消息体至 `16 MiB`
- **WHEN** 多服务并发上报含长 SQL `db.statement` 的 Span 批次
- **THEN** `obshub-otel-collector` 导出至 `otlp/jaeger` 不再出现 `received message after decompression larger than max (4194305 vs. 4194304)` 永久错误
- **AND** `jaeger_collector_spans_dropped_total` 维持零新增

### Requirement: 长耗时定时批处理作业 MUST 支持基于线程属性的前置降噪且异常全量保留
`deploy/otel-collector.yaml` MUST 在 `transform/tag-noisy-jobs` 与 `filter/drop-noise` 中补充识别 `attributes["thread.name"]` 匹配 `^xxl-job,` 的线程链路（过滤无报错的高频 DB Client 子 Span 并提前打标 `obshub.noisy_job="true"`），防止耗时超过 `tail_sampling.decision_wait`（`5s`）的无错批处理 Trace 在 Root Span 到达前误触发采样逃逸；任意报错或 `5xx` 链路 MUST 仍全量保留。

#### Scenario: 长耗时（>5s）无报错 XXL-Job Trace 不再绕过 `tail_sampling`
- **GIVEN** `lms-admin-test` 执行耗时 `12s`、含 `3,000+` 次 DB 查询且无报错的 `UserLearningActivityDailyXxlJob.refreshUserLearningActivityDaily` 作业，其子 Span 在第 1~5 秒携带 `thread.name="xxl-job, JobThread-..."` 先行上报
- **WHEN** Span 经过 `filter/drop-noise`、`transform/tag-noisy-jobs` 与 `tail_sampling`
- **THEN** 非错误 XXL-Job 线程的 DB 子 Span 被前置降噪，且子 Span 在第 5 秒决策前已带 `obshub.noisy_job="true"` 标记，不再命中 `slow-traces-policy` 与 10% 概率采样
- **AND** 若该作业某次执行抛出异常（`status.code == STATUS_CODE_ERROR`），错误 Span 与关联 Root Trace MUST 仍被保留写入 Jaeger

### Requirement: Cockpit BFF 并发查询池 SHALL 与 VictoriaMetrics 最大并发槽位对齐
`services/log-engine/engine/cockpit_bff.py` 中的 `_VM_POOL` 线程池大小 MUST 支持通过环境变量 `OBSHUB_VM_POOL_SIZE` 配置且默认值为 `12`（不得高于目标 VictoriaMetrics 实例的 `-search.maxConcurrentRequests`），同时 `deploy/docker-compose.yaml` 中 `victoriametrics` 默认启用 `--search.maxConcurrentRequests=16`（生产建议 `32`），避免单次或并发刷新驾驶舱引发 VM 查询排队。

#### Scenario: 刷新监控驾驶舱概览与主机详情不触发 VM 并发限流计数增长
- **GIVEN** `victoriametrics` 配置 `--search.maxConcurrentRequests=16` 且 `cockpit_bff._VM_POOL` 为 `12`（环境变量未设时默认 `12`）
- **WHEN** 用户刷新监控驾驶舱概览与节点详情页（单页聚合 37~41 条 PromQL）
- **THEN** 并发请求由 `_VM_POOL` 有序限流在 `12` 以内送达 VictoriaMetrics
- **AND** VictoriaMetrics 指标 `vm_concurrent_select_limit_reached_total` 在稳态下不再增长
- **AND** 若配置了非法或过小的 `OBSHUB_VM_POOL_SIZE`（如 `<=0` 或非数字），后端 MUST 安全回退至默认值 `12`（并限制最大安全上限如 `32`）防止启动崩溃
