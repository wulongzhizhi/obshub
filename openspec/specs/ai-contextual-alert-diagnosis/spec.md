# AI Contextual Alert Diagnosis Delta

## ADDED Requirements

### Requirement: 告警触发时自动关联指标、日志与链路生成 AI 根因诊断

系统 SHALL 在收到告警触发事件回调时，自动聚合故障时间窗前后关联对象的黄金指标波动、去重后的异常日志样本与慢/错误调用链 Span，并调用已配置的 LLM 输出结构化根因定位与排查建议。

#### Scenario: 业务接口错误率告警触发多维根因分析

- **GIVEN** `/obshub-ai` 已配置可用大模型，且 `order-service` 触发“接口 5xx 错误率 > 5%”告警
- **WHEN** Nightingale 事件工作流将告警载荷回调至 `obshub-log-engine` 诊断端点
- **THEN** 系统自动拉取触发时刻 `[T - 3m, T + 1m]` 内 `order-service` 的指标变化、ERROR 日志堆栈摘要及异常 TraceID/Span 信息
- **AND** 生成包含「可能根因」「关键证据引用（含一键跳转日志时间线与调用链瀑布图链接）」「建议处置步骤」的结构化诊断记录，同步关联至告警详情与通知卡片

### Requirement: 出站敏感信息强制脱敏与 LLM 故障无损降级

系统 MUST 在向任何大模型发送日志或调用链文本前完成本地敏感凭据脱敏，且在大模型未配置、超时或限流时保证原始告警通知零阻塞并优雅降级。

#### Scenario: 日志包含令牌密码或大模型超时

- **GIVEN** 采集到的异常日志正文中包含 `Authorization: Bearer xxx`、`password=...`、密钥或手机号，或当前 LLM 接口响应超过 12 秒超时阈值
- **WHEN** 系统执行告警伴随诊断流程
- **THEN** 所有发送至 LLM 及写入诊断摘要的敏感字段均被替换为 `[REDACTED]`
- **AND** 若 LLM 超时或不可用，系统不阻塞原始夜莺告警送达，自动降级输出确定性的「同时段 Top 错误日志 + 异常 Trace 摘要卡」，并在同一规则+对象 5 分钟防抖窗口内抑制重复大模型调用以防告警风暴耗尽配额
