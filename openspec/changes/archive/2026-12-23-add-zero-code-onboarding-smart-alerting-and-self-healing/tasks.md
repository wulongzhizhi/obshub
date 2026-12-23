# Tasks：ObsHub 零门槛接入、智能告警与 AI 分级自愈实施清单

## Phase 0. 基线核对与安全回滚准备

- [x] 0.1 核对 `/Users/shiguang/Documents/vscode_workerspace/obshub` Git 工作树、当前 `VERSION`（基线 `v0.3.18`）与本地 / `dev02-hz` 容器镜像 Digest，记录回滚基线。
- [x] 0.2 将本 `openspec/` 规范目录同步纳入 ObsHub 仓库根目录（或建立软链），确保所有新增表结构遵循 SQLite 与 MySQL 双方言“只增不删”契约。

## Phase 1. 极简接入向导、调用链自动指标化与场景化零代码告警（第一期核心交付）

### 1A. 调用链自动转 RED 黄金指标（`trace-red-metrics-bridge`）
- [x] 1.1 在 `deploy/otel-collector.yaml`（及 `dev02-hz` 对应模板）配置 `spanmetrics` connector 与 `prometheusremotewrite` exporter 指向 VictoriaMetrics，并设置 `dimensions_cache_size` 高基数保护。
- [x] 1.2 编写验证脚本发送正常与 `500` 错误 OTLP 演示 Span，断言 VictoriaMetrics 成功生成 `traces_span_metrics_calls_total` 与耗时直方图指标，且 Jaeger 瀑布图查询不受影响。

### 1B. 三步图形化业务快速接入向导（`guided-service-onboarding`）
- [x] 1.3 在 `services/log-engine` 新增 `rd_onboarding_records` 表（SQLite/MySQL 兼容）与 `engine/onboarding.py` 编排模块，内置 `SpringBoot` / `Nginx` / `Python` / `Go` / `JSON` 5 类日志解析预设模板。
- [x] 1.4 实现严格的日志目录规范化校验与敏感系统路径黑名单拦截，并编写路径穿越（`..`、`/etc/shadow`、`/.ssh`、相对路径）负向单元测试。
- [x] 1.5 打通在线节点 15 秒 Vector 配置自动热下发、新节点单行安装命令 + 多语言 OTel 启动参数渲染，以及 `GET /rd/wizard/onboarding/{id}/verify` 真实首条日志/链路探活接口（含单元与集成测试）。
- [x] 1.6 开发 `/view/onboarding` 三步图形化向导前端页面（适配亮/暗双主题），并在 `obshub-menu.js` 左侧导航栏挂载「🚀 快速接入」入口与浏览器端到端交互验证。

### 1C. 零代码图形化告警、随处一键配告警与智能管家推荐（`contextual-zero-code-alerting`）
- [x] 1.7 在 `services/log-engine` 新增 `rd_wizard_alert_bindings` 表与 `engine/alert_wizard.py`，实现 5 类核心故障症状意图到 Nightingale 标准规则 JSON/PromQL 的双向编译与幂等创建/更新接口。
- [x] 1.8 实现 `GET /rd/wizard/alert-baseline` 接口：查询 VictoriaMetrics 过去 24h P95/峰值生成阈值建议，并覆盖无历史数据/查询超时时的诚实降级单元测试。
- [x] 1.9 实现 `GET /rd/wizard/uncovered-assets` 巡检接口：比对实时已接入日志库、链路服务、在线主机与现有 Nightingale 告警规则，识别“裸奔”未覆盖资产。
- [x] 1.10 在 `obshub-menu.js` 实现全局「⚡ 一键配告警」滑出抽屉，在链路瀑布图、日志查询、监控驾驶舱、SSL 证书页接入上下文唤起按钮，并在浏览告警通知/规则页时挂载可静默 7 天的「✨ 智能告警管家」一键开通标准防护包横幅；完成亮/暗主题与只读账号权限回归测试。

## Phase 2. AI 告警伴随多维根因诊断（第二期交付：`ai-contextual-alert-diagnosis`）

- [x] 2.1 在 `services/log-engine` 新增 `rd_ai_diagnoses` 表与 `engine/ai_alert_diagnoser.py`，实现告警触发时间窗 `[T - 3m, T + 1m]` 内的指标、Top ERROR 日志堆栈与异常 Trace Span 并行拉取器。
- [x] 2.2 实现出站前敏感凭据本地强制脱敏（Token、密码、AK/SK、手机号）与「同规则+同对象 5 分钟防抖缓存 + 12 秒硬超时」，编写含敏感字段脱敏与 LLM 超时降级的专项测试。
- [x] 2.3 对接 `/obshub-ai` 已配置的 LLM 接口输出结构化根因定位 JSON（附日志时间线与调用链深链），支持回推飞书/钉钉 Webhook 通知卡片并在前端抽屉展示；验证未配 LLM 时自动无损降级为确定性三态证据卡。

## Phase 3. 留证优先与三级受控告警自愈（第三期交付：`graduated-alert-self-healing`）

- [x] 3.1 在 `services/log-engine` 新增 `rd_heal_playbooks` 与 `rd_heal_executions` 表及 `engine/self_healing.py` 状态机，固化 L1（仅诊断）、L2（低风险自动）、L3（人工一键审批）三级流转契约。
- [x] 3.2 实现**前置现场留证器（Forensics Capture）**与**双锁安全守卫**（单目标默认 15 分钟冷却锁 + 同服务 ≥30% 实例异常防雪崩熔断锁），编写冷却期重复触发、集群雪崩熔断、留证失败中止重启等安全边界单元测试。
- [x] 3.3 封装首批 4 个参数强校验白名单幂等剧本（`disk_safe_cleanup`、`container_forensic_restart`、`collector_self_recover`、`gateway_ip_rate_limit`），严格禁止拼接任意未审计 Shell。
- [x] 3.4 开发 `/view/self-healing` 自愈战报与现场留证查阅页，并在「⚡ 一键配告警」抽屉中集成自愈等级与白名单剧本勾选开关、L3 审批按钮及完整操作审计。

## Phase 4. 多架构镜像构建、双环境灰度验证与回滚演练

- [x] 4.1 在本地开源内置模式（`deploy/docker-compose.yaml`，SQLite/内置 MySQL + 内置中间件）完成全量自动化测试、从零业务接入、一键配告警、模拟故障 AI 诊断与 L2 自愈恢复端到端验收。
- [x] 4.2 更新 `VERSION`、`CHANGELOG.md`、新手快速上手文档与界面截图，确保公开仓库零内网敏感域名/IP 残留，构建并推送 GHCR 多架构镜像。
- [x] 4.3 备份 `dev02-hz` 存量配置与数据库，使用 `--no-deps` 按序灰度升级 `obshub-otel-collector`、`obshub-log-engine` 与 `obshub-gateway`（保持 `17000` 端口与双网络存量中间件不变），完成 Chrome 用户可见冒烟验证。
- [x] 4.4 在测试窗口验证单组件回切 `v0.3.18` 镜像的无损回滚能力与恢复速度，记录完整发布证据后执行 OpenSpec 归档。
