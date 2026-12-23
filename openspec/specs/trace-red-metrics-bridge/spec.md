# Trace RED Metrics Bridge Delta

## ADDED Requirements

### Requirement: 调用链自动聚合为 RED 时序黄金指标

系统 SHALL 在无需部署额外容器的前提下，将进入 `obshub-otel-collector` 的分布式调用链实时聚合为服务与接口级调用次数（Rate）、错误次数（Errors）和耗时分布（Duration）指标并写入 VictoriaMetrics。

#### Scenario: 接入链路的服务自动生成可查询与可告警指标

- **GIVEN** 业务服务 `order-service` 通过 OTLP 上报包含正常请求与 `500` 错误请求的调用链 Span
- **WHEN** `obshub-otel-collector` 完成一个指标聚合刷盘周期
- **THEN** VictoriaMetrics 中可查询到携带 `service_name="order-service"`、`span_name` 与状态码标签的 `traces_span_metrics_calls_total` 与 `traces_span_metrics_duration_milliseconds_bucket` 指标
- **AND** 监控驾驶舱与零代码告警编译器无需应用额外改造即可直接基于这些指标计算 QPS、错误率与 P95 耗时

### Requirement: 时间序列高基数防护与下游隔离

系统 MUST 对调用链转指标的维度缓存上限进行保护，并确保时序写入链路异常时不阻塞原始调用链明细落盘。

#### Scenario: 高基数动态路径或时序库短暂抖动保护

- **GIVEN** 上报 Span 中出现大量未归一化的动态名称，或 VictoriaMetrics 远程写入端点短暂超时
- **WHEN** `obshub-otel-collector` 处理该批调用链数据
- **THEN** `spanmetrics` 严格受限于配置的 `dimensions_cache_size` 上限，不引发采集器内存无限增长
- **AND** Jaeger 调用链瀑布图明细写入链路保持独立运行，不因指标远端写入短暂失败而丢弃全部原始 Trace
