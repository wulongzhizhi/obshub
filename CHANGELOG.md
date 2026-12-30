# Changelog · ObsHub（观澜）

所有重要功能融合、界面优化与架构演进均记录于此文件。

## [v0.4.21] - 2026-12-30

### 自监控指标、保留边界透明化与告警归属域闭环（OpenSpec `harden-obshub-arch-boundaries-and-self-observability`, `enhance-alert-domain-routing-and-sidebar-closure`）
- **告警归属域自动分类、左侧子菜单徽标与「立即排查」精准直达（`cockpit_bff.py`, `obshub-menu.js`, `cockpit.html`）**：
  - 修复 `_compute_live_alerts()` 将所有 Nightingale 告警硬编码为 `action_tab: "overview"` 导致点击「立即排查」无法定位主机/服务的闭环断点；新增 `_classify_alert_domain()` 自动归类至 `infra` / `business` / `middleware`，返回 `domain`、`domain_label`、`action_tab`、`action_filter` 与 `domain_counts`。
  - 左侧「监控驾驶舱」子项（「基础设施」「业务监控」「中间件监控」）右侧实时挂载归属域告警数量徽标（0 条自动隐藏，P1 红、P2/P3 琥珀）；「实时告警中心」卡片展示归属域胶囊（如 `基础设施 · jn-lms01`），点击「立即排查」直达目标视图并选中目标主机/服务；「基础设施」主机切换栏同步为正告警主机显示紧凑告警角标。
- **Kafka 死信与日志新鲜度自监控指标（`services/log-engine/engine/log_error_metrics.py`）**：
  - 60s 低开销守护循环新增 `sync_intake_health()`，向 VictoriaMetrics 推送 `obshub_kafka_intake_deadletter_total` 与 `obshub_log_freshness_lag_seconds`（ES/VM 不可达时安全降级）。
- **日志与链路实际保留边界透明化（`log_error_metrics.py`, `app.py`, `app.js`, `trace-console.html`）**：
  - 新增 300s 缓存 `get_retention_boundaries()`，在 `/rd/search/stores` 增量返回 `earliest_date` 与 `retention_days` 并暴露 `GET /rd/trace/retention`；当查询起始时间早于实际保留边界且 0 命中时，前端空态明确告知最早可查日期与保留天数。

## [v0.4.20] - 2026-12-30

### 驾驶舱页内标签切换同步浏览器地址栏（`OBS-SMOKE-01`）
- **页内 Tab 与地址栏双向一致（`services/log-engine/static/cockpit.html` `switchTab`）**：
  - 修复在监控驾驶舱内容区顶部切换「监控总屏 / 业务监控 / 基础设施 / 中间件监控」时，仅高亮左侧菜单而未同步更新浏览器地址栏 `#/view/cockpit?tab=<tab>` 与 iframe URL 的问题（原行为在刷新页面或复制链接分享后会回退至原标签）。
  - 现在 `switchTab()` 会通过无刷新 `history.replaceState` 同步更新自身 `tab` 参数及父壳层 `#/view/cockpit?tab=<tab>`（严格限定仅当父页面处于 `#/view/cockpit` 路由时生效，防止预热隐藏 iframe 误改其他页面地址）；新增单元测试回归验证。

## [v0.4.19] - 2026-12-30

### Kafka 日志摄取毒丸隔离、分区独立提交与消费者复用退避（OpenSpec `fix-kafka-intake-poison-pill-and-ilm-readonly`）
- **ES Bulk 逐项错误分级（`services/log-engine/engine/dataflow.py`）**：
  - 新增 `is_permanent_bulk_error()` 与 `bulk_apply_detailed()`，将 `403 cluster_block_exception`（如跨 UTC 零点迟到日志命中 ILM 只读索引）、`400 mapper_parsing_exception` 等映射/解析冲突、`413` 超限准确识别为不可重试毒丸，将 `429`/`5xx` 归为可重试错误；保持既有 `bulk_apply()` 签名与返回值 100% 向后兼容。
- **毒丸死信分流与按分区独立提交（`services/log-engine/engine/kafka_ingest.py` `Writer.consume`）**：
  - 彻底解决单条 403/400 毒丸导致全部 6 个 Kafka 分区位点回滚卡死、08:00 跨天日志断流数小时以及同批成功文档每 3 秒被重复覆盖写（引发数十万 `docs.deleted` 与 ES CPU 飙升）的问题：不可重试毒丸自动附带 `original_index`、`deadletter_reason`、`deadletter_at` 路由至 `deadletter_index`（死信本身写失败时安全回退重试不丢数据）；仅对受可重试错误影响的分区 `seek` 回滚，其余成功分区正常写回执并 `commit`。
- **ES 异常复用 Consumer、指数退避与排障日志增强（`services/log-engine/engine/kafka_ingest.py` `_run_worker_loop`）**：
  - 捕获 `dataflow.FlowError` 时复用现有 Kafka Consumer 实例不再无脑 `writer.close()`，根除每 3 秒一次的 Kafka GroupCoordinator Rebalance 风暴；仅底层 Kafka/未知异常才销毁重建；重试等待改为 `2s -> 4s -> 8s -> 16s -> 30s`（+ 抖动）指数退避并在恢复后重置；完整输出状态码、错误摘要与连续失败次数，消除只打印 `FlowError` 的排障黑盒。
- **自动化验证**：新增 `services/log-engine/tests/test_kafka_ingest_poison_pill.py` 6 项单测，全量 `89/89` 单元测试通过。

## [v0.4.18] - 2026-12-26

### 驾驶舱 Docker 容器历史 OOM 展示语义区分（`cockpit` UI）
- **历史曾 OOM 与真正 OOM 异常退出解耦（`services/log-engine/static/cockpit.html` `renderDockerTable`）**：
  - 修复仅凭 `oom_killed > 0` 即把仍健康存活的容器标红为 `OOMKilled`、并将运行占比计为异常的问题（典型场景：容器内子进程被 cgroup OOM 杀掉而 PID 1 主进程存活时，Docker `State.OOMKilled` 会长期保持 `true` 直到容器重建）。
  - 现在按实时状态分层展示：仅当 `c.status !== "running" && c.oom_killed > 0` 时展示红色 `OOMKilled` 与 `OOM=是`；当 `c.status === "running" && c.oom_killed > 0` 时展示琥珀色 `运行中(曾OOM)` 与 `OOM=曾触发`，顶部健康圆环“运行中”比例与状态徽章同步区分 `异常停止`（red）与 `曾重启/OOM`（amber），仍保留在“异常 / 有重启”筛选中以便追溯排查。

## [v0.4.17] - 2026-12-26

### Categraf Docker 容器监控低基数高性价比模板固化（`collector_hub` & 运维示例）
- **`input.docker` 下发模板低基数优化（`services/log-engine/engine/collector_hub.py`, `static/operations-workspace.js`, `deploy/agent/examples/docker.toml.example`）**：
  - 当用户在平台勾选 `docker` 指标插件下发配置时，`render_categraf_bundle()` 自动收敛为 `interval >= 30s`、`timeout = "5s"`、`gather_services = false`、`gather_extend_memstats = false`、`container_id_label_enable = false`、`docker_label_exclude = ["*"]`、`container_name_exclude = ["runner-*"]`、`perdevice_include = []` 与 `total_include = ["cpu"]`，消除容器重建引发的 `container_id` 与镜像 `LABEL` 高基数碎片膨胀，单容器时序数直降 ~40% 且显著降低 `dockerd` 探测开销。

## [v0.4.16] - 2026-12-26

### 日志 ERROR 指标闭环、无 OTel 资产发现与单套平台减负治理（OpenSpec `optimize-single-obshub-alerting-storage-and-edge-governance`）
- **日志 ERROR 激增指标闭环（`services/log-engine/engine/log_error_metrics.py`, `app.py`）**：
  - 新增 60s 低开销守护同步器 `LogErrorMetricsSyncer`：基于 ES 原生 `doc_values` `composite` 聚合（`size: 0`、无脚本、无 `_source`、滑动延迟 `lag_sec=35s` 同时覆盖 ES `15s` 刷新与 VictoriaMetrics `30s` `latencyOffset`）统计各 `(env, service_name)` 增量 `ERROR` 计数，以单调计数器格式推送 `obshub_log_error_events_total` 至 VictoriaMetrics `/api/v1/import/prometheus`，彻底打通 `log_error_burst` 与 Nightingale Rule #17；ES/VM 瞬时不可达时保持游标不前移并安全降级，绝不阻塞在线接口。
- **「未覆盖资产巡检」扩展至无 OTel 全量服务（`services/log-engine/engine/alert_wizard.py`, `static/alert-wizard.html`）**：
  - `inspect_uncovered_assets()` 除既有接入记录、日志库与 OTel `traces_span_metrics_calls_total` 外，新增 VictoriaMetrics `procstat_lookup_count`（排除 `java-total-summary`）、`obshub_log_error_events_total` / ES 24h 活跃错误服务及启用中的 `collector_vector_tasks.containers_json`，自动补全 `env` 标签并按 `has_procstat` / `has_log` / `has_trace` 信号精准推荐意图模板；`apply_standard_pack()` 支持按服务 `intents` 列表按需创建（缺省仍兼容既有四件套调用），避免为无 OTel 服务盲目生成无效链路规则。
- **D2 架构评估结论（不冗余改造）**：实测确认 `gateway-default.conf.template` 采用动态变量 `$log_engine_upstream` 解析容器 DNS（防 `--no-deps` 重建后 IP 变更引发 502），单方面修改 `SlimHandler` 为 `HTTP/1.1` 不会启用 Nginx 连接池复用且增导出流挂起风险，故按 ROI 原则跳过 D2。

## [v0.4.15] - 2026-12-26

### 全链路卡点治理：ES 多维聚合原生列存化、采集同步自愈与 OTel/VM 并发护栏（OpenSpec `fix-obshub-dev02-bottlenecks-and-alert-closure`）
- **ES 多维 `count` 聚合绕过 Painless 脚本超时（`services/log-engine/engine/pilot_search.py`）**：
  - 新增 `_supports_docvalues_count()` 判定与原生列存路径：当 `POST /rd/query`（`metric="count"`）分组仅由 `level`/`trace_id`/`store_id`/`id`/`bytes`/`ts`、`hour`/`day` 及非派生 `fields.*`（依赖 ES `flattened` 映射原生 `doc_values`）构成时，直接构造无 `runtime_mappings`、无 `PIT` 的原生 `composite` / `terms` 聚合，并借助 `_scoped_index_path` 裁剪索引范围；在千万级文档日志库下将 `['fields.service', 'level']` 从 `3s` `503 Time exceeded` 压降至亚秒级 `200 OK`。
- **采集同步器假报错自清零与版本探测缓存（`services/log-engine/engine/tools/yxl_collector_sync.py`）**：
  - 抽取单轮 `sync_tick()` 函数：当 `/rd/collectors/sync` 恢复成功且目标配置 `revision` 无变化时自动清除前序以 `sync error:` 开头的瞬时错误，同时保留真实的 `vector validate` 校验失败报错；为 `_probe_vector` 与 `_probe_categraf` 增加 `600s` + 状态变更版本探测缓存，消除每 15s 拉起 `docker exec vector --version` 与 `categraf --version` 的重型子进程开销。
- **Cockpit BFF 线程池与 VictoriaMetrics / Jaeger / OTel 护栏对齐（`cockpit_bff.py`, `deploy/docker-compose.yaml`, `deploy/otel-collector.yaml`）**：
  - `cockpit_bff._VM_POOL` 默认并发收敛至 `12`（支持 `OBSHUB_VM_POOL_SIZE` 环境变量与 `[2, 32]` 边界回退），同步为 `victoriametrics` Compose 固化 `-search.maxConcurrentRequests=${OBSHUB_VM_MAX_CONCURRENT_REQUESTS:-16}`；
  - `deploy/otel-collector.yaml` 新增 `batch.send_batch_max_size: 256`、`thread.name =~ "^xxl-job,"` 前置 DB 降噪与 `obshub.noisy_job` 标记、`filter/spanmetrics-drop-high-card` 以及关闭 `resource_to_telemetry_conversion`；`deploy/docker-compose.yaml` 为 `obshub-jaeger` 放宽 `--collector.otlp.grpc.max-message-size=16777216`（16 MiB）并为 `obshub-elasticsearch` 增加 `mem_limit`。

## [v0.4.14] - 2026-12-26

### Vector / Categraf 默认测试环境 & 独立「一键配告警」工作台拆出（OpenSpec `collectors-default-test-and-split-alert-wizard`）
- **采集工作台默认聚焦测试环境（`services/log-engine/engine/collector_hub.py`, `services/log-engine/static/operations-workspace.js`, `services/log-engine/static/index.html`）**：
  - `collector_hub.overview()` 返回 `default_env` 字段（缺省 `"test"`），`/view/collectors` 首次打开默认激活 `测试环境 (test)` 并在增/删/改重绘后保留当前选中环境；
  - 修复工具栏「预览合并配置 / 预览配置包 / 预览下发配置」按钮优先预览当前环境过滤后的节点 `(nodes[0] || allNodes[0])?.host`，并在 `openHttpProbeModal()` 新建时自动预填当前环境的 `env=` 指标标签，静态缓存戳同步至 `?v=0.4.14`。
- **「快速接入业务」彻底剥离告警项（`services/log-engine/static/onboarding.html`）**：
  - 移除右上角 `#btnOpenAlertWizard` 按钮、Step 2 `#chkAlerts`（同步开启基础保底告警包）、实时预览 `保底告警包` 徽标、提交回执 `alert_pack` 提示、探活区 `#btnConfigAlertForSvc` 与列表行告警按钮，提交固定传 `default_alerts_enabled: false`，聚焦日志、OTel 链路、HTTP 拨测与 SSL 证书四位一体接入。
- **同级独立入口与宽屏零代码告警工作台（`services/n9e-extension/obshub-menu.js`, `services/log-engine/static/alert-wizard.html`, `services/log-engine/engine/alert_wizard.py`, `services/log-engine/app.py`）**：
  - 在左侧「快速接入」分组内、紧邻「快速接入业务」下方同级挂载「一键配告警」（`/view/alert-wizard`），新建明暗双主题宽屏页面 `alert-wizard.html`（6 类故障模板卡片、候选对象与环境推荐、24h 基线大图、PromQL 实时预览、未覆盖资产一键防护包与已配规则台账）；
  - 新增 `POST /rd/wizard/alerts/<id>/toggle` 与 `DELETE /rd/wizard/alerts/<id>` 完成工作台规则启停与删除闭环（含 `403` 只读守卫与 Nightingale 容错），快捷抽屉头部新增「完整工作台 ↗」带参跳转。

## [v0.4.13] - 2026-12-26

### 修复已删拨测残影、CDN 多节点聚合失真与轻量异步 HEAD 拨测默认化（OpenSpec `fix-probe-delete-ghost-cdn-aggregation-and-lightweight-async`）
- **删除 Tombstone 瞬时屏蔽（`services/log-engine/engine/cockpit_bff.py`, `services/log-engine/engine/collector_hub.py`）**：新增 600s 内存 Tombstone（`mark_probe_deleted` / `clear_probe_deleted` / `is_host_probe_tombstoned`），删除拨测后驾驶舱与实时告警立即剔除 VictoriaMetrics 3~5 分钟回溯幽灵序列；仅对删除过末项的托管主机下发空清理 `input.http_response/http_response.toml`，严禁误覆未托管主机静态配置。
- **CDN 多边缘 IP（`remote_addr`）聚合修复（`cockpit_bff.py`）**：将 HTTP 拨测 PromQL 升级为 `avg by (...)` / `max by (...)` 并在 Python 装配端对多边缘序列取均值，消除最后一条慢边缘节点覆盖全局均值导致的虚高延迟。
- **轻量 `HEAD` 异步探测默认化与 405 回退（`cockpit_bff.py`, `services/log-engine/static/cockpit.html`）**：快速加入与「+ 添加业务耗时」抽屉默认选用 `HEAD`（Go 异步协程并发，不下载正文），并在连通性预检遇到目标返回 `405` 时自动降级试探 `GET` 返回 `fallback_method`。

## [v0.4.12] - 2026-12-26

### 采集工作台环境筛选与外部拨测发现、证书台账极简收口与 `<3` 天侧栏红点（OpenSpec `collectors-env-filter-and-external-probe-discovery`, `ssl-console-simplify-and-3d-sidebar-badge`）
- **Vector / Categraf 分环境切换与外部非托管拨测发现（`collector_hub.py`, `operations-workspace.js`）**：顶部新增分环境胶囊切换与 VictoriaMetrics 活跃外部拨测只读发现面板（支持一键预填转入托管）。
- **证书管理极简与 `<3` 天侧栏徽标（`services/ssl-monitor/console.html`, `services/n9e-extension/obshub-menu.js`, `cockpit_bff.py`）**：去除证书管理冗余的一键配告警按钮，在左侧「证书监控」旁实时显示剩余有效期不足 3 天的证书数量徽标，并在台账高亮紧急状态。

## [v0.4.11] - 2026-12-26

### 驾驶舱业务延时自服务、链路图标矢量统一与全局分环境联动（OpenSpec `cockpit-probe-visibility-and-lifecycle`, `trace-svg-icons-and-empty-state`, `cockpit-probe-domain-recommend-and-create`, `cockpit-unified-env-strip`）
- 驾驶舱顶部统一为环境切换胶囊条，业务延时排行支持从 SSL 资产推荐域名一键加入、自定义新增拨测、面板隐藏/删除及单探针趋势图。
- 链路追踪详情卡点提示全面替换为线性 SVG 图标并修复空态重置。

## [v0.4.7] - 2026-12-25

### 冒烟测试缺陷修复与高 ROI 体验打磨（OpenSpec `fix-smoke-search-storm-ai-rules-and-ux-polish`）
- **根治驾驶舱预热隐藏日志页触发无限分页风暴（`services/n9e-extension/obshub-menu.js`, `services/log-engine/static/app.js`）**：
  - `prewarmLogIframe()` 后台预热 `/view/search` 时追加 `&defer=1` 延后首查，用户真正点击进入日志查询时再按需拉取首屏数据；
  - `onResultScroll()` 增加可见性熔断护栏（`document.hidden || !resultList.offsetParent || resultList.clientHeight <= 0 || resultList.scrollHeight <= 0` 直接跳过），并限制非人工滚动触发的自动补屏至多 1 页，彻底消除 `display: none` 下 `0 <= 300` 死循环触发 200+ 次 `/rd/search?offset=...` 请求的问题。
- **修复 AI 规则 `"oom"` 无词边界误判并提升翻译降级恢复能力（`services/log-engine/engine/ai_log_explainer.py`, `services/log-engine/engine/ai_alert_diagnoser.py`）**：
  - 将本地兜底规则中的 `"oom"` / `"memory"` 宽泛子串匹配改为严格词边界正则（`_RE_OOM_ERR` / `_RE_ALERT_OOM_ERR`），并增加 `INFO`/`DEBUG`/`TRACE` 无异常栈级别门控，杜绝 `"roomUuid"`、`classroom` 等正常业务 JSON 日志被误译为 `OutOfMemoryError`；
  - 将 `translate` 模式 `max_tokens` 由 `380` 提升至 `520` 降低长结构化 JSON 截断风险，同时将 `degraded_error` / `degraded_timeout` 负向缓存 TTL 缩短至 `60s`，支持瞬时异常后快速刷新恢复。
- **深浅主题切换护栏、品牌收口与空态指引优化（`services/n9e-extension/obshub-menu.js`, `services/log-engine/static/app.js`, `services/log-engine/static/operations-workspace.js`, `services/log-engine/static/cockpit.html`）**：
  - 在 `document.body` 的 `class` `MutationObserver` 中守护 `obshub-embed-active` 类，避免 Nightingale 原生切换深/浅主题重写 `body.className` 时漏出原生菜单高亮重影；
  - 将 `app.js` 残余 `"yxl"` / `" · yxl"` 统一为 `"ObsHub"` / `" · ObsHub"`；将 `/view/stores` 表列正名为「旧版文件任务（启用 / 全部）」并附带「查看 Vector 采集节点 ↗」入口；优化驾驶舱 0 进程无采样点服务抽屉的空态日志跳转提示。

## [v0.4.6] - 2026-12-24

### 链路降噪与关联修复、日志 SRE 深度排查升级、链路慢请求 AI 诊断（OpenSpec `fix-trace-correlation-and-sre-ai-log-trace-diagnosis`）
- **日志「译 中文翻译」与「✨ AI 深度排查」彻底分离（`services/log-engine/engine/ai_log_explainer.py`, `services/log-engine/static/app.js`, `services/log-engine/static/style.css`, `services/log-engine/yxl_embed.css`）**：
  - `translate` 模式零外部查询，仅返回一句话精准中文含义 + 关键字段/错误码拆解，渲染为紧凑蓝紫翻译卡片；
  - `diagnose` 模式升级为 10 年资深 DevOps / SRE 架构师 Prompt，并以**严格只读权限 + 单路 1.5s 超时预算**并发采集 4 路轻量证据（近 15m 同服务频次、前后 `±30s` 最多 5 条上下文日志、关联 Jaeger 链路最多 2 条、同服务近 5m VictoriaMetrics 指标），输出「故障定性」「只读证据链」「可能根因」「立即止血排查」「治本改造建议」「预期收益与防复发效果」；
  - 增强本地规则降级解析，支持第三方开放平台 JSON 错误码（如钉钉 `errcode: 60121`）识别，并透明展示降级原因。
- **链路追踪确定性卡点分析 + AI 性能排查（`services/log-engine/engine/ai_trace_explainer.py`, `services/log-engine/app.py`, `services/n9e-extension/trace-console.html`）**：
  - 瀑布图详情头下方 0ms 本地渲染 **「⚡ 卡点速览条」**（零 LLM 成本自动识别 N+1 循环 SQL/HTTP 热点、最大独占耗时 Self-Time、DB 与外部第三方耗时占比及错误 Span）；
  - 新增无锁只读接口 `POST /rd/ai/trace-explain`（SQLite/MySQL 缓存表 `rd_ai_trace_explains` + L1 LRU + `singleflight` + `BoundedSemaphore(3)`）与瀑布图 **「✨ AI 性能排查」** 卡片，精准指出卡点位置、可执行优化方案、预期收益与长效防退化治理。
- **OTel 链路降噪补全与 Log ↔ Trace 断链治理（`deploy/otel-collector.yaml`, `services/log-engine/engine/logdata.py`, `services/log-engine/static/app.js`, `services/log-engine/static/onboarding.html`）**：
  - 过滤 OTLP 自追踪回环 Span（`:4317` / `:4318/v1/traces`）并扩充高频轮询 Worker 标记（异常仍 100% 保留）；
  - 入库清洗 `unavailable` / `null` / `-` 等无效 `trace_id`；日志详情识别非 OTel 36 位业务 UUID，避免盲跳 Jaeger 报 400 并提供 Java Logback `%X{trace_id}` 一键复制模板。

- **日志详情抽屉宽屏与 AI 输出体验打磨（`services/log-engine/static/app.js`, `services/log-engine/static/style.css`, `services/log-engine/yxl_embed.css`, `services/n9e-extension/trace-console.html`）**：
  - AI 排查与链路分析输出收敛为「结论优先、≤200 汉字、紧凑 3 行卡片」（原因/排查/根治 + 一行收益），去客套铺垫并显著降低生成耗时与 Token 消耗；
  - 加载态去除内部角色文案，升级为「旋转图标 + 实时计时 + 分阶段自然状态 + 骨架占位」；
  - 详情抽屉默认固定加宽视图（`min(1140px, 78vw)`）并记住宽度与自动换行偏好，单行超长日志自动开启换行，宽屏下字段区自动 2 列并排，顶部新增 `‹ 上一条 / 下一条 ›` 按钮并支持键盘 `↑ / ↓` 连续翻阅。

- **Vector 文件采集指纹策略加固与全链路采集健康自检（`services/log-engine/engine/collector_hub.py`, `engine/tools/yxl_collector_sync.py`, `static/operations-workspace.js`, `deploy/templates/`）**：
  - 将自动生成的 `vector.toml` 文件源 `fingerprint.strategy` 从 `device_and_inode` 升级为 `checksum` 并显式配置 `fingerprint.lines = 3`，既根治业务以 `nohup > xxx.log` 或 `copytruncate` 原地截断日志后因 Inode 不变导致的位点卡死与长期漏采，又避免 Vector 0.43 默认 `lines = 1` 在多份 Spring Boot 日志以空行（`\n`）开头时发生指纹碰撞；
  - 新增只读采集健康巡检接口 `GET /rd/collectors/health-audit` 及采集管理页「采集健康自检」卡片，并在节点同步器 `yxl_collector_sync.py` 新增每 60s 轻量只读探测（指纹碰撞次数、`(deleted)` 悬空日志句柄、>200MB 超大单文件），同时在后端自动识别 `*.log.last` 冗余匹配与 Docker+File 双重重复采集风险；
  - 完善默认 `DEFAULT_VECTOR_EXCLUDES` 并新增标准化零断采模板 `deploy/templates/java-service-deploy.sh.tpl` 与 `deploy/templates/logback-spring-rolling.xml`。

## [v0.4.5] - 2026-12-24

### 日志详情抽屉体验重构与低负载「一键翻译 / AI 排查思路」
- **日志详情排版修复与零请求秒开（`services/log-engine/static/app.js`, `services/log-engine/static/style.css`, `services/log-engine/yxl_embed.css`, `services/log-engine/static/index.html`）**：
  - 解决原详情抽屉将 `message` 塞入窄双列 `.pairs` 表格导致的换行符被吞、Java 堆栈类名被 `overflow-wrap: anywhere` 硬劈断问题；
  - 将「日志正文」独立为通栏等宽代码块（默认 `white-space: pre` 横向滚动不折行），提供 `自动换行`、`堆栈高亮`（高亮异常首行与业务帧、折叠冗长框架帧）、`格式化 JSON`、`复制正文`、`加宽视图` 开关；
  - 顶部元信息收拢为紧凑标签条（支持 `trace_id` 及字段值点击复制）；列表项字段完整时直接本地秒开抽屉（免去重复 `GET /rd/search/<id>` 点查）；
  - 修复浅色模式下日志列表行悬停背景过深、对比度偏低的视觉问题，并升级静态资源版本戳 `?v=0.4.5`。
- **轻量单日志 AI 中文翻译与排查思路引擎（`services/log-engine/engine/ai_log_explainer.py`, `services/log-engine/app.py`, `services/log-engine/tests/test_ai_log_explainer.py`）**：
  - 新增 `POST /rd/ai/log-explain`（支持 `diagnose` 排查思路与 `translate` 中文翻译两种模式），复用 N9E 既有 LLM 配置与出站敏感信息脱敏；
  - 面向 `ThreadingHTTPServer` 做了全链路降压设计：浏览器 L0 会话缓存 → 进程 L1 LRU 内存缓存 → SQLite/MySQL L2 指纹持久化缓存（`rd_ai_log_explains`，24h TTL）→ L3 `singleflight` 并发合并 → L4 `BoundedSemaphore(3)` 并发限流 + 8s 硬超时；接口置于全局 `_db_guard()` 之外执行，外部 LLM 网络 I/O 绝不阻塞日志查询与入库；
  - 内置跨环境配置串用检测（如 `env=test` 引用 `-dev` 后缀 Topic/资源名自动警示）及无 LLM/超时场景的本地中文规则降级库（覆盖 RocketMQ `CODE: 17`、OOM、连接拒绝、超时、DNS、鉴权、SSL 证书、空指针等常见故障）。

## [v0.4.4] - 2026-12-24

### 全局告警入口重构：移至「告警通知」侧栏右侧 + 右上角 10s 自动收起（`services/n9e-extension/obshub-menu.js`）
- **移除右上角常驻悬浮告警胶囊**：彻底归还所有页面右上角操作区（AI「分享」、仪表盘工具栏、快速接入「一键配告警」、告警规则按钮零遮挡）。
- **常驻入口迁至左侧「告警通知」菜单项右侧**：以紧凑红/黄数量徽标展示活跃告警数，点击原地弹出侧边「实时告警中心」（不触发子菜单折叠、点击外部自动关闭），内置「智能弹窗 / 静默模式」与「仅监控 prod / 全部环境」切换。
- **右上角弹窗改为事件驱动 + 10 秒自动收起**：仅在「每次刷新/重新登录」或「页面停留期间出现全新严重故障」时短暂浮出提示，10 秒后自动收起归还空间（鼠标悬停卡片自动暂停倒计时）。

## [v0.4.3] - 2026-12-24

### AI 会话归档跳转 Bug 修复与归档对话查看体验优化（`services/n9e-extension/obshub-menu.js`）
- **修复 Toast「查看归档」跳错 URL 变成空白新建会话页的 Bug**：升级 `showGlobalToast(message, actionText, actionHrefOrFn)` 支持传入回调函数，避免将 `() => { ... }` 当作 URL 拼接到 `/obshub-ai/chat/`。
- **修复手动归档后左侧活跃列表行未即时消失的问题**：修正行节点定位为 `btn.closest("div.group")`，归档后立即隐藏整行并自动折叠无剩余会话的空日期分组 `<section>`。
- **优化查看已归档会话顶部标题栏**：从归档抽屉点开历史对话时，自动在标题栏回填真实会话标题 +「已归档」徽标 + 一键「恢复到列表」按钮，消除原生标题栏空白。

## [v0.4.2] - 2026-12-24

### AI 品牌去夜莺与低 Token 导览、侧栏收纳重叠 Bug 修复、会话归档删除与快速接入升级（OpenSpec `optimize-ai-brand-session-layout-and-onboarding`）
- **AI 品牌去夜莺与低 Token 专属导览（`services/gateway/nginx.conf.template`, `deploy/scripts/bootstrap_ai_skills.py`）**：
  - 解决点击「快速了解 ObsHub」后提示词仍发出“一分钟介绍下夜莺监控的核心功能”且回复出现“夜莺 (n9e)”的问题；
  - 补全网关 `sub_filter` 覆盖简/繁/英快捷卡片提示词并升级静态资源缓存戳 `?bv=2`，统一对外品牌为 **ObsHub（观澜）**；
  - 新增幂等初始化脚本与全局 Skill `obshub-product-guide`，免工具检索直出平台六大核心能力，单次导览消耗从 ~3,000~8,000 tokens 降至 ≤1,200 tokens；同步清理 `log-engine` 与 `ssl-monitor` 中面向用户的残留“夜莺”文案。
- **AI 侧栏收纳重叠 Bug 修复（`services/n9e-extension/obshub-menu.js`）**：
  - 解决 `/obshub-ai*` 收起左侧 AI 侧栏后，绝对定位的「展开 AI 侧栏」按钮与会话标题首字重叠 20px 的问题（通过路由隔离 `body.obshub-ai-route` + CSS `:has()` + `.obshub-ai-sidebar-collapsed` 兜底类为标题栏预留 `padding-left: 48px`）；
  - 同步处理右上角全局严重告警角标 `#obshub-alert-corner` 显示时对会话标题栏右侧「分享」按钮的遮挡。
- **AI 会话自动归档与二次确认彻底删除（`services/log-engine/engine/ai_chat_archive.py`, `services/n9e-extension/obshub-menu.js`）**：
  - 零侵入上游 `obshub-n9e`，新增 SQLite/MySQL 双引擎表 `rd_ai_chat_archives` 与 `rd_ai_chat_delete_audit` 及 `/rd/ai/chat-archives*` 接口（按 JWT 用户强隔离）；
  - 前端拦截 `/api/n9e/assistant/chat/history` 默认活跃区保留最新 30 条会话、超额自动归档，活跃项 `...` 菜单新增「归档会话」，侧栏底部挂载「已归档会话 (N)」管理抽屉（搜索/查看/恢复豁免/单删/批量清理）；
  - 彻底删除仅限归档区内执行，强制弹出二次确认框后调用原生 `DELETE /api/n9e/assistant/chat/:chatId` 并写入删除审计日志。
- **「快速接入业务」宽屏高密重构与 P0 运维闭环（`services/log-engine/static/onboarding.html`, `services/log-engine/engine/onboarding.py`）**：
  - 解决 1920px/2K 宽屏下 `1120px` 窄容器留白与右侧探活卡片空置问题：放宽容器至 `1520px`、新增顶部 4 格 KPI 概览条、3 步精简为 2 步高密流，右侧升级为「实时配置预览 ↔ 实时探活」双态面板；
  - 新增 `POST /rd/wizard/onboarding/preflight` 日志路径安全预检与 ≤4KB 样本解析试跑（Dry-run）；
  - 新增跨环境一键克隆（`test` ↔ `prod`，强制清空测试主机并重推目标库）、`POST /rd/wizard/onboarding/:id/disable` 受控下线停用（二次确认，仅停用 Vector 采集任务，严禁删除 ES 历史日志与告警规则），以及可选 HTTP 拨测与 HTTPS SSL 证书监控联动。

## [v0.4.1] - 2026-12-23

### 链路分环境隔离、右上角全局严重告警弹窗与驾驶舱长列表吸顶滑动（OpenSpec `enhance-trace-env-global-alert-popup-and-cockpit-scroll`）
- **链路追踪分环境切换（`services/n9e-extension/trace-console.html`）**：复用 `/rd/search/envs` 新增顶部运行环境切换栏，隔离多环境服务并降噪内部组件，打通 Trace↔Log↔Alert 环境上下文。
- **全局右上角实时严重告警弹窗（`services/n9e-extension/obshub-menu.js`, `services/log-engine/engine/cockpit_bff.py`）**：新增轻量聚合接口 `/rd/cockpit/alerts-live`（10s 单飞缓存）与壳层右上角告警铃铛/严重故障弹出栈（指纹去重、30m 静默、后台标签页暂停轮询），解决非总屏页面感知不到核心进程停服的问题。
- **驾驶舱滑动容器与进程停服告警模板（`services/log-engine/static/cockpit.html`, `services/log-engine/engine/alert_wizard.py`）**：长列表新增固定高度内部滚动与吸顶表头、筛选态胶囊与一键展开，并在零代码告警向导补齐 `procstat_lookup_count == 0` P1 进程停服模板。

## [v0.4.0] - 2026-12-23

### 零门槛三步业务接入、零代码告警、AI 多维根因诊断与分级受控自愈（OpenSpec 里程碑大版本）
- **Phase 1 · 零门槛业务接入、调用链 RED 指标化与场景化零代码告警**：
  - **OTel RED 黄金指标桥接（`deploy/otel-collector.yaml`）**：启用内置 `spanmetrics` connector 直写 VictoriaMetrics（配置 `dimensions_cache_size: 1000` 基数保护），零新增容器为所有链路服务自动生成接口级 QPS / 5xx 错误率 / P95 耗时指标。
  - **三步图形化快速接入向导（`services/log-engine/engine/onboarding.py`, `static/onboarding.html`）**：内置 SpringBoot / Nginx / Python / Go / JSON 5 类解析预设与 6 语言 OTel 挂载参数，支持测试库（`test-*`）共享复用、3 层防重与路径重叠拦截、路径穿越及敏感系统目录黑名单、在线节点 15 秒 Vector 热下发、Nginx 精准与静默探活。
  - **零代码告警向导与智能告警管家（`services/log-engine/engine/alert_wizard.py`, `obshub-menu.js`）**：5 类故障意图双向编译 PromQL、过去 24h VictoriaMetrics 真实历史基线阈值建议（无数据时诚实降级）、全局「一键配告警」抽屉及「智能告警管家」未覆盖资产一键防护包。
  - **网关首屏降载与视觉统一（`services/gateway/nginx.conf.template`, `obshub-menu.js`）**：环回层 `proxy_cache` + `gzip -9` + `304` 校验、`?bv=1` 缓存解耦、31.6MB 中文字体 `204` 降载回退至系统原生字体，全站图标统一为企业级单色线性 SVG。
- **Phase 2 · AI 告警伴随多维根因诊断（`services/log-engine/engine/ai_alert_diagnoser.py`, `obshub-menu.js`）**：
  - 告警回调 `POST /rd/ai/alert-webhook` 自动并行聚合 `[T - 3m, T + 1m]` 窗口内的 VictoriaMetrics 指标波动、Top 10 去重 ERROR 日志堆栈与 Jaeger Top 5 异常/慢 Trace Span，持久化至 `rd_ai_diagnoses`（SQLite / MySQL 双方言兼容）。
  - 强制出站前本地敏感凭据脱敏（Bearer/Basic Token、密码、AK/SK、JWT、DSN、PEM 私钥、手机号替换为 `[REDACTED]`）、同规则+同对象 5 分钟防抖缓存防告警风暴、12 秒硬超时无损降级为确定性三态证据卡。
  - 自动对接 `/obshub-ai` 已配置大模型输出结构化根因 JSON，支持飞书/钉钉签名卡片回推及告警页「AI 告警根因诊断」工具条与抽屉（附一键跳转日志时间线与调用链瀑布图深链），暴露 `/rd/ai/metrics` 自观测指标。
- **Phase 3 · 留证优先与三级受控告警自愈（`services/log-engine/engine/self_healing.py`, `static/self-healing.html`, `obshub-menu.js`）**：
  - 新增 `rd_heal_playbooks` 与 `rd_heal_executions` 增量表及 L1（仅诊断）/ L2（低风险自动）/ L3（人工一键审批）严格状态机，自动与 `/rd/ai/alert-webhook` 及「一键配告警」抽屉联动。
  - 实现**前置现场留证（Forensics First，强依赖留证失败中止重启）**、**15 分钟单目标冷却锁（`COOLDOWN_SKIPPED`）**与 **30% 集群爆炸半径防雪崩熔断（`CIRCUIT_BROKEN`）**。
  - 封装 4 类参数强校验白名单幂等剧本（`disk_safe_cleanup`、`container_forensic_restart`、`collector_self_recover`、`gateway_ip_rate_limit` [仅 L3]），严格拦截自由 Shell 字段、路径穿越及有状态数据库容器 L2 自动重启；默认审计演练模式（`OBSHUB_HEAL_IBEX_ENABLED=0`），提供 `/view/self-healing` 自愈战报与现场留证中心及 `/rd/heal/metrics`。
- **测试与验证**：全量单元与 HTTP 端到端测试 **26/26 通过**（覆盖路径安全、24h 基线、脱敏/防抖/超时降级、冷却锁/爆炸半径熔断/留证中止/L3 审批与 MySQL 8 严格模式 DDL）。

## [v0.3.18] - 2026-12-22

### ObsHub 原创品牌图标、路由统一与网关性能优化（`services/gateway`, `services/n9e-extension` `v0.3.23`）
- **新增 100% 原创纯代码 SVG 品牌视觉资产（`services/n9e-extension/brand/`）**：
  - 设计并纳入 **OH 脉冲合体（OH Monogram）** 鲜亮电光紫原创矢量徽标，提供浅色/深色展开版（`obshub-logo-light.svg` / `obshub-logo-dark.svg`）与折叠/Favicon 图标版（`obshub-icon.svg` / `obshub-icon-dark.svg`），零版权风险且高分屏清晰无锯齿。
- **网关层无侵入品牌与路由统一（`services/gateway/nginx.conf.template`, `Dockerfile`）**：
  - 拦截 `/favicon.ico`、`/image/obshub-favicon.svg`、`/image/logo*.png|svg`、`/image/login-logo.png` 并以 `image/svg+xml` 输出，保持 `obshub-n9e` 上游内核 100% 纯净；
  - 对入口 JS（`/assets/index-*.js`）执行源头 `sub_filter`：将 `/nightingale-ai` 路由整体迁移为 `/obshub-ai`（兼容旧路径相对 `302` 跳转），并将打字机欢迎语与引导卡片源头替换为 `ObsHub AI` / `快速了解 ObsHub`，彻底消除打字机闪烁；
  - **性能优化**：入口 JS 启用 `Cache-Control: public, max-age=31536000, immutable` 强缓存（上游请求清空 `If-Modified-Since`/`If-None-Match` 保证首次拉取必经 `sub_filter`），`index.html` 保持 `no-cache`，并在 Docker 构建期自动注入根目录 `VERSION` 作为 `?v=<VERSION>` 版本戳，实现零手动维护的发版自动清缓存。
- **前端体验与性能打磨（`services/n9e-extension/obshub-menu.js` `v0.3.23`）**：
  - 登录后及点击「首页」默认直达「监控驾驶舱 · 监控总屏」，隐藏商业推广按钮；
  - 移除 `1.5s` `setInterval` 全量 DOM 轮询，改为节流事件驱动（`MutationObserver` + SPA 路由钩子）且仅扫描侧边栏与顶部 Header，消除大页面主线程开销。
- **文档与预览图更新**：
  - 重新截取 `docs/images/01-cockpit-overview.png` ~ `05-ssl-monitor.png` 全部 5 张 1440×900 高清界面预览图，并在 `README.md` 展示新品牌标识与 Apache-2.0 上游致谢（Powered by Nightingale）。

## [v0.3.17] - 2026-12-22

### 日志查询环境切换栏浅色主题视觉修复与交互打磨（`services/log-engine` `v0.3.16`）
- **修复 Nightingale 浅色主题下分段按钮“黑角缝隙”与选中态对比度丢失（`services/log-engine/static/style.css`, `yxl_embed.css`）**：
  - `.lq-env-seg` 此前引用未在 `yxl_embed.css` 定义的 `--rd-field` 导致容器回退为深色底，配合全局 `button` 圆角样式在按钮交界处透出黑色三角缝隙；现改为 `var(--rd-surface)` + `padding: 2px; gap: 2px;` 内嵌胶囊布局，彻底消除缝隙；
  - 在 `yxl_embed.css` 增加 `html[data-n9e-theme="light/dark"] .lq-env-btn.active` 高优先级样式，使 `test`（蓝底高亮）、`prod`（红底警示高亮）在浅色/深色模式下均清晰可辨，且状态圆点 `●` 始终按环境语义色渲染；
  - 统一 `⚙ 自定义` 按钮为实线边框，与左侧采集域胶囊风格一致。
- **全部环境混合检索卡片标识与非管理员防呆（`services/log-engine/static/app.js`）**：
  - `logResultCards()` 在选择「全部」环境时自动展示 `env=<环境>` 标签（`prod` 红色高亮、`test` 蓝色高亮），避免混合日志难以区分；
  - `openEnvManageModal()` 对非管理员账号展示只读提示并隐藏编辑/删除/保存表单，防止提交时触发 403。

## [v0.3.16] - 2026-12-22

### 日志查询支持自定义运行环境与默认测试环境隔离（`services/log-engine` `v0.3.15`）
- **后端环境字典与自动发现接口（`services/log-engine/engine/logdata.py`, `app.py`）**：
  - 新增 `rdlog_envs` 配置表（兼容 SQLite 与外部 MySQL 自动建表），首次查询自动初始化 `test`（测试环境，默认启用）与 `prod`（生产环境，红色警示）；
  - 新增 `GET /rd/search/envs`、`POST /rd/search/envs`、`DELETE /rd/search/envs/<code>` 接口，支持管理员自定义环境编码、中文名称、标识颜色、排序权重与默认环境，并自动从 `collector_nodes.host_group` 与近期日志 `fields.env` 发现未录入环境。
- **日志查询顶部环境切换栏与联动（`services/log-engine/static/app.js`, `style.css`）**：
  - 参考统一监控驾驶舱在「采集域」同排右侧新增「环境」切换栏：环境数量 `≤4` 时展示分段按钮、`>4` 时自动切换下拉选择器，并附带 `⚙ 自定义` 管理弹窗（支持一键录入自动发现的环境）；
  - 默认选中测试环境（`test`），支持 URL `env` 参数与 `query_string` 中 `fields.env` 条件双向回显；
  - 切换环境自动联动过滤日志库下拉候选、`service_name` / `server_name` 标签联想候选与结果区范围徽标；针对「平台与审计库（YXL）」「指标告警事件（Categraf）」等跨环境共享库自动跳过 `fields.env` 强过滤，避免无 `env` 字段日志被误过滤。
- **回归单测（`services/log-engine/tests/test_search_envs.py`）**：
  - 覆盖默认 `test` 环境初始化、自定义环境增删改、非管理员权限拦截、最后环境删除保护及节点/日志自动发现校验。

## [v0.3.15] - 2026-12-22

### 日志采集多行合并固化与 `[otel.javaagent]` 拆行修复（`services/log-engine` `v0.3.14`）
- **正式合入多行合并与日志清洗流水线（`services/log-engine/engine/collector_hub.py`）**：
  - 将此前仅通过宿主机 `:ro` 挂载生效的多行合并优化正式合入 `obshub-log-engine` 源码并构建 `v0.3.14-amd64` 镜像，彻底消除容器升级后配置回退的风险；
  - 包含 File/K8s CRI `multiline.mode = "halt_before"`、Docker `reduce`（`max_events = 256`）多行合并、空白行短路丢弃（`strip_whitespace`）、`48KB` 截断上限与 `_vrl_level_lines` 首行级别判定（避免 `INFO`/`WARN` 业务字段含 `Exception` 字样误标 `ERROR`）。
- **修复 `[otel.javaagent ...]` 前缀异常堆栈拆行与时间提取失败**：
  - 扩展 `head_pat_inner` 与 `_vrl_timestamp_lines()`，支持 `[组件名 YYYY-MM-DD HH:MM:SS[:.,]SSS +0800]`（如 `[otel.javaagent 2026-12-22 10:55:27:566 +0800]`）格式，确保 `easybiz-dealer-academy-test` 等 Java 应用的 OTel Agent 报错堆栈合并为单条 `ERROR` 并准确还原日志时间；
  - 新增 `services/log-engine/tests/test_collector_hub.py` 回归单测，固化 Spring Boot、`[otel.javaagent]`、MyBatis SQL、K8s CRI、Docker 多行与空白行校验。

## [v0.3.14] - 2026-12-22

### 证书管理自动巡检、交互体验升级与持久化固化（`services/ssl-monitor` `v0.2.1`）
- **定时自动检查与手动触发（`services/ssl-monitor/app.py`, `console.html`）**：
  - 修复点击「刷新」仅重载列表缓存的问题，支持触发实时 TLS 探测刷新全部受管证书到期时间；
  - 新增「自动检查」调度器与配置弹窗，默认每 `3` 天凌晨 `01:00` 自动全量复检（可选 `3`/`5`/`7` 天），并保留「临期（≤7 天）或异常证书每天凌晨 1 点额外复检」兜底开关；
  - 表格新增单行「检测」「详情」操作、本地时间/UTC 双显及 SAN 匹配状态，并将标题与按钮图标统一升级为线性 SVG（含刷新旋转态）。
- **容器镜像与挂载固化（`deploy/docker-compose.dev02.yaml`）**：
  - 升级 `obshub-ssl-monitor` 镜像至 `v0.2.1-amd64`，同时以只读方式挂载 `app.py`、`cert_parser.py`、`console.html`，避免容器重建后回退到旧版镜像代码。

### 链路采集扩容、存储收敛与控制台查询加速
- **OTel Collector 内存与尾采样扩容（`deploy/docker-compose.dev02.yaml`, `deploy/otel-collector-dev02.yaml`）**：
  - 将 `obshub-otel-collector` 容器内存限额由 `256m` 提升至 `512m`（`memory_limiter.limit_mib: 384`, `spike_limit_mib: 96`），`tail_sampling.num_traces` 由 `5000` 扩容至 `20000`（`expected_new_traces_per_sec: 500`），避免高峰期提前驱逐未完成 Trace 导致断链；
  - `filter/drop-noise` 补充过滤短耗时（`< 5ms`）非错误事务/连接池噪声 Span（`Set transaction isolation`、`Set transaction access mode 'read-only'`、`Rollback`）。
- **Jaeger 存储保留期收敛（`deploy/docker-compose.dev02.yaml`）**：
  - 将 `obshub-jaeger` 的 `ES_MAX_SPAN_AGE` 从 `72h0m0s` 收敛为 `48h0m0s`，降低单节点 ES 分片与文档膨胀压力。
- **Nginx 网关吞吐与长连接优化（`deploy/nginx-dev02.conf`）**：
  - `location /rd/` 增加 `client_body_buffer_size 512k;` 与 `proxy_request_buffering off;`，消除 Vector 批量上报日志写 `/var/cache/nginx/client_temp` 临时文件的磁盘 I/O 阻塞；
  - 为 `n9e_backend`、`log_engine_backend`、`jaeger_backend` 启用 `keepalive 32` 长连接复用（覆盖 `/jaeger/api/` 与 `/_auth/n9e`）。
- **链路控制台首屏加速与 TraceID 透传（`services/n9e-extension/trace-console.html` `v0.3.4`, `obshub-menu.js` `v0.3.17`）**：
  - `init()` 在存在 `traceId` 或缓存 `prefs.service` 时并行发起 `/services` 与 `/traces` 请求，消除首屏串行等待；
  - 为服务/时间/条数下拉切换增加 `150ms` 防抖，减少频繁切换引起的 `broken pipe` 无效查询；
  - `obshub-menu.js` 与 `trace-console.html` 自动识别外层 URL hash 中的 32 位十六进制 TraceID 并直查，绕过默认时间窗限制。

## [v0.3.13] - 2026-12-21

### 调用链「关联日志」跨 iframe 导航 Bug 修复与两级降级关联优化
- **修复 Keep-Alive 同路径导航丢失参数 Bug（`services/log-engine/static/app.js`）**：
  - `window.obshubNavigate()` 此前仅比对 `location.pathname !== basePath`，当日志查询页已处于 Keep-Alive 缓存态（`/view/search`）时，再次从调用链点击「关联日志」会跳过 `history.pushState` 与 `showPage()`，导致关联参数未生效；现改为同时比对 `location.pathname !== basePath || location.search !== nextSearch`，确保每次携带新参数或重置视图均触发重新检索。
  - `logSearchWorkbench()` 新增 `correlate_mode` 关联状态横幅（`lq-correlate-banner`），明确提示当前是「按 TraceID 精确关联」还是「未采集到 TraceID 降级为 服务+环境+时间窗 检索」。
- **调用链关联探测与降级增强（`services/n9e-extension/trace-console.html` `v0.3.3`）**：
  - `openRelatedLogs()` 新增并发防抖锁（`relatedLogsLoading`）与 `credentials: "same-origin"` Cookie 鉴权兼容，避免 `access_token` 失效时静默跨库；
  - 第一阶段优先按 `trace_id:"<id>" OR "<id>"` 精确探测（`±30s`）；第二阶段降级检索时区分环境时间窗（测试环境 `±60s`、生产环境 `±30s` 保护 ES），若携带 `level=ERROR` 未命中则自动放宽级别再探测，避免遗漏 `WARN`/`INFO` 异常日志。

## [v0.3.12] - 2026-12-21

### 全链路性能与基数治理（OTel 采样 · Categraf 网卡收敛 · 摄取并发解锁）
- **链路追踪噪声过滤与采样收敛（`deploy/otel-collector-dev02.yaml`）**：
  - `tail_sampling` 移除无条件放行全部 HTTP 请求的策略，改为保留全部 `ERROR`、HTTP `5xx`、慢请求（`>= 500ms`），其余正常请求按 `10%` 概率采样（`probabilistic`）；
  - `filter/drop-noise` 新增短耗时（`< 5ms`）非错误 JDBC/连接池噪声子 Span 过滤（`Set variable 'autocommit'`、`Get variable '@@session.transaction_read_only'`、`Commit`、`Prepare statement`、`Ping`），大幅压降 ES 链路日增体量与 Jaeger 查询超时。
- **指标采集高基数治理（`services/log-engine/engine/collector_hub.py`）**：
  - `render_categraf_bundle()` 为 `net` 插件注入 `[[instances]]` 物理网卡白名单（`eth*`/`ens*`/`enp*`/`eno*`/`em*`/`bond*`），避免容器频繁启停产生的大量 `veth*`/`br-*` 虚拟网卡造成 VictoriaMetrics 时序基数膨胀。
- **日志摄取并发解锁（`services/log-engine/app.py`）**：
  - `POST /api/v1/log/push` 与 `/rd/ingest` 改用 `_db_guard()`，在外部 MySQL + Kafka 模式下消除全局 `DB_LOCK` 导致的跨节点上报串行阻塞。

## [v0.3.11] - 2026-12-19

### 采集时间戳精准还原、多行/排重治理与毫秒级检索展示
- **Vector VRL 业务时间戳提取（`services/log-engine/engine/collector_hub.py`）**：
  - 新增 `_vrl_timestamp_lines()` 共享转换片段，`file` 与 `docker_logs` 采集流水线优先提取日志正文首部的业务时间戳（支持 `YYYY-MM-DD HH:MM:SS.SSS` / 逗号毫秒、带时区 ISO-8601、无日期 `HH:MM:SS.SSS` 以及 JSON 日志 `ts`/`time`/`timestamp`/`@timestamp` 字段）；
  - 自动在 `Asia/Shanghai (+08:00)` 与 `UTC` 之间按采集时刻合理窗口（`-3600s ~ +300s`）校准无时区日志时间，异常或超窗回退至 Vector 采集时刻 `.timestamp`，彻底解决突发批量读取导致跨秒日志被压成同一秒的问题；
  - `multiline.start_pattern` / `condition_pattern` 兼容 `[HH:MM:SS` 与 IPv4 访问日志行首，防止非堆栈行误合并。
- **ES 检索排序稳定性修复（`services/log-engine/engine/pilot_search.py`）**：
  - `kafka_read()` 恢复 `[{"ts": direction}, {"id": direction}]` 双字段稳定排序，避免同一毫秒内大量并发日志在分页加载时出现排序抖动或跨页重复。
- **日志查询前端毫秒展示（`services/log-engine/static/app.js`）**：
  - `timestamp(v, withMs)` 支持毫秒格式化（`.SSS`），在日志卡片与表格行时间列直观展示毫秒精度，消除同秒不同毫秒日志时间显示完全一致的困惑。
- **测试环境采集去重与同步切换（`dev01-hz`）**：
  - 将 `dev01-hz` 的 `yxl-collector-sync` 切换接入 ObsHub 控制面（`:17000`）以启用 `multiline` 多行合并与 VRL 业务时间戳提取，并在任务 `#1` 中排除同一应用重复落盘的 logback 副本文件，大幅压降冗余写入。

## [v0.3.10] - 2026-12-19

### 生产环境日志隔离接入与 Vector 多行/CRI 解析增强
- **采集渲染与环境标签隔离（`services/log-engine/engine/collector_hub.py`）**：
  - `render_vector_toml()` 根据 `collector_nodes.host_group` 自动推导 `env`（`prod` / `test`），并在文件及 Docker 日志清洗中注入 `fields.env`；
  - 新增 Java/Python 多行堆栈合并（`multiline.mode = "halt_before"`）与 K8s `/var/log/pods/<ns>_<pod>/<container>/` CRI 前缀解析。
- **采集入库网关兼容增强（`services/log-engine/app.py`）**：
  - `POST /rd/ingest` 兼容 Vector 原生 `Content-Encoding: gzip` 压缩、顶层 JSON 数组事件批与 `X-YXL-Store-Id` 请求头，复用已有 `17000` 端口安全入库 Kafka。
- **驾驶舱「日志 ↗」精准跳转（`services/log-engine/static/cockpit.html`）**：
  - 业务服务表与详情抽屉跳往 `/view/search` 时改传原生 `query_string`（`fields.service_name` + 按环境注入 `fields.env:"prod"` 或 `store_id=1`），实现按环境隔离直查对应服务日志。
- **生产日志灰度接入（`jn-erp01`）**：
  - 新增生产专用日志库 `prod-app-core`（独立 `store_id`、独立 `api_key`、独立 ES 索引与 7 天留存策略），并在 `jn-erp01` 以 Docker 限额容器运行 `obshub-vector`（`0.15 CPU / 256MB`）完成灰度双写接入，不影响原有 Promtail/Loki。

## [v0.3.9] - 2026-12-19

### 驾驶舱 BFF 性能调优、长连接池、Docker 标签瘦身与存储清理
- **Cockpit BFF 并发与连接复用优化（`services/log-engine/engine/cockpit_bff.py`）**：
  - 引入 `requests.Session` HTTP Keep-Alive 连接池（`pool_connections=16, pool_maxsize=32`）与模块级共享线程池（`_VM_POOL`，24 线程），消除频繁创建/销毁 TCP 短连接导致的 `TIME_WAIT` 堆积；
  - 将 `CACHE_TTL_SEC` 由 `12.0s` 调整为 `22.0s`，覆盖前端 15 秒自动刷新周期，使连续定时刷新命中内存缓存；
  - 新增按 `cache_key` 粒度的 Single-Flight 防缓存击穿机制（`_cached_compute` + `_KEY_LOCKS`），避免多页签或多用户同时刷新时重复并发冲击 VictoriaMetrics。
- **ObsHub 容器内存限额（`deploy/docker-compose.dev02.yaml`）**：
  - 为 `obshub-n9e`（`768m`）、`obshub-log-engine`（`512m`）、`obshub-ssl-monitor`（`256m`）、`obshub-gateway`（`128m`）补齐容器内存上限，避免宿主混跑相互挤占。
- **运维调优（`dev02-hz` / `dev01-hz`）**：
  - 持久化关闭 ES X-Pack Monitoring 并清理 10 个 `.monitoring-*` 历史监控索引与陈旧 `gc.log`、退役容器 `nightingale` 及历史旧镜像；
  - 修正两台开发机 `categraf` 的 `docker_label_exclude`（覆盖点号 `.` 与连字符 `-` 命名的 `com.docker.*` / `org.*` / `io.*` 冗余容器标签），消除 VictoriaMetrics `dropping labels` 告警并保护 `team="ops"` 等自定义标签。

## [v0.3.8] - 2026-12-19

### 全驾驶舱视觉统一升级（业务监控 · 基础设施 · 中间件监控）
- **通用可视化组件库（`services/log-engine/static/cockpit.html`）**：
  - 复用 `v0.3.7` 监控总屏视觉语言，新增 `.kpi-grid-4` 四联环形 KPI 卡布局、`renderGenericDonut` 通用分布圆环、`.tbl-bar-cell` 表格内嵌迷你进度条与 `renderSimpleHBar` 水平渐变排行条；所有 18 组折线图统一启用半透明渐变填充（独立 `gradPrefix` 隔离防跨页签 SVG ID 冲突）。
- **业务监控页升级**：
  - 顶部新增 4 张环形 KPI 卡：**业务服务健康率**、**拨测可用率 · 平均延迟**、**Java 峰值内存 / CPU**、**SSL 证书安全率**（点击直达对应区域）；
  - 异常服务概览左侧新增 **站点健康分布圆环**（正常 / 预警 / 异常），拨测延迟与 Java CPU/内存/线程趋势升级为渐变面积折线图（含 80%/85% 警戒线）；
  - 业务应用服务总览表 `CPU%` / `内存%` 列嵌入迷你进度条，SSL 证书监控升级为 30 天内到期倒计时进度条。
- **基础设施（服务器 + Docker 容器）升级**：
  - 服务器子视图顶部新增 4 张动态环形 KPI 卡（随聚焦主机或集群均值自动切换）：**集群/单机健康评分**、**CPU 使用率**、**内存使用率**、**最高磁盘分区占用**；
  - 9 张系统趋势图全部升级为渐变面积折线图；**最耗资源业务进程排行**重构为可点击的水平渐变排行条；
  - Docker 容器监控新增顶部可视化行（**容器健康分布圆环** + **内存占用 Top 5 水平柱状图**）及表格 `CPU%` / `内存占比%` 迷你进度条。
- **中间件监控升级**：
  - 顶部新增 4 张环形 KPI 卡：**中间件健康率**、**最高句柄占用 (FD%)**、**最高内存占用**、**1 小时内重启**；
  - 中部新增 2 列视觉区（**中间件分类分布圆环** + **文件句柄风险排行 Top 6 水平条**），表格 `CPU%` / `内存%` 列补充迷你进度条；
  - Nginx 连接/RPS 与 Redis 性能/内存深度趋势图升级为渐变面积折线图。

## [v0.3.7] - 2026-12-19

### 监控总屏可视化大屏改版（环形百分比 · 渐变折线图 · 分组柱状图 · 告警圆环）
- **第 1 层 KPI 卡升级（`services/log-engine/static/cockpit.html`、`engine/cockpit_bff.py`）**：
  - 6 张核心 KPI 卡全部嵌入 **SVG 环形百分比进度图**（在线率、健康率、拨测可用率、SSL 证书安全率），视觉层次更直观；
  - BFF 新增 `kpis.alerts_p3` 字段，修正活跃告警副标题仅展示 P1/P2 的统计遗漏（完整展示 `P1 · P2 · P3`）。
- **第 2 层双渐变面积折线图（新增）**：
  - 新增 **「核心资源均值趋势（CPU / 内存 %）」**（含 80% 警戒虚线）与 **「业务访问延迟趋势（ms）」**，曲线下方配备柔和半透明渐变填充，一眼洞察 15m/1h/6h/24h 趋势与抖动毛刺。
- **第 3 层业务线水平柱状图 & 告警等级圆环**：
  - `biz_summary` 新增各业务线总内存/CPU 占用字段，原方卡矩阵重构为 **「业务线健康与内存占比」水平渐变柱状图**（彻底消除留白，按异常/资源占用排序，点击直达对应业务线）；
  - 活跃告警区域新增 **P1/P2/P3 占比圆环图**（无告警时展示绿色 `100% 健康` 满环）。
- **第 4 层分组柱状图 & 中间件句柄条**：
  - 服务器水位改为 **CPU% / 内存% / 磁盘% 三色分组柱状图**（柱顶直标百分比，≥80% 自动橙/红高亮，点击整组跳至该主机详情）；
  - 中间件摘要改为 **在线率 + 最高文件句柄占比（FD%）水平柱状图**。
- **顶部风险待办条优化**：超过 2 项时默认折叠为首条高危摘要，点击标题可展开/收起全部，确保首屏核心图表一屏呈现。

## [v0.3.6] - 2026-12-19

### 业务延时排行可视化配置 & 生产 `jn-erp01` 拨测接管
- **业务延时排行「⚙ 排行设置」弹窗（`services/log-engine/static/cockpit.html`、`engine/cockpit_bff.py`）**：
  - 支持网页自定义 **统计窗口**（`1m / 3m / 5m / 15m`，后端 `/rd/cockpit/overview?probe_window=...` 动态聚合并按窗口独立缓存）、**显示条数**（`Top 5 / 8 / 12 / 20 / 全部`）、**预警/严重阈值（ms）**，以及按环境勾选/隐藏参与排行的探测项（全选 / 反选 / 恢复默认），偏好自动保存在浏览器 `localStorage`。
  - 异常双统计（平均/峰值预警、严重数与异常探测项）实时跟随自定义阈值与勾选过滤结果更新；接口上限从 25 项放宽至 100 项。
- **拨测 TOML 渲染器增强与节点同步插件隔离（`services/log-engine/engine/collector_hub.py`、`engine/tools/yxl_collector_sync.py`）**：
  - `_render_http_response_toml()` 默认开启 `trace = true`（确保 DNS / TCP / TLS / TTFB 链路分解可用），`expect_code = 200` 自动输出 `expect_response_status_codes = "200|301|302"`，并无损保留用户自定义 `probe / compare_group / probe_type / env / service / team` 等标签；
  - `yxl_collector_sync.py` 新增 `--categraf-plugins` 白名单参数（如 `--categraf-plugins http_response`），允许生产节点仅托管拨测插件，**绝不触碰** `config.toml`、`procstat.toml`、`nginx.toml` 与 Vector。
- **生产 `jn-erp01` 接入**：已将原有 3 个生产探测项（`供应链首页`、`lms-管理`、`lms-学员`）无损迁入 `collector_http_probes`，并在 `jn-erp01` 启用轻量受限服务 `obshub-probe-sync.service`（`CPUQuota=5%`、`MemoryLimit=64M`），实现网页修改拨测后 15 秒内自动热同步生效。

## [v0.3.5] - 2026-12-19

### 业务应用服务总览表统一升级
- **业务监控页表格化重构（`services/log-engine/static/cockpit.html`）**：
  - 将原先按业务线分散的卡片矩阵重构为与「服务器资源总览表」「中间件运行总览表」风格 100% 统一的 **「业务应用服务总览表」**（11 列：服务名称、业务线、语言、所在主机、状态、进程数、CPU%、内存%、线程数、连续运行时长与操作）；
  - 复用紧凑型 **「全部业务线 + 内嵌默认全部下拉框」** 筛选交互，支持按 `风险优先`、`按内存%`、`按 CPU%`、`最近重启` 4 种维度一键排序；
  - 每行直接提供 `6h趋势`（右侧趋势抽屉）与 `日志 ↗`（直达实时日志查询）双快捷入口，并支持监控总屏点击业务线卡片自动联动筛选对应业务线。

## [v0.3.4] - 2026-12-19

### 监控驾驶舱（Cockpit）4 屏体系与 Grafana 级可视化落地
- **后端聚合 BFF（`services/log-engine/engine/cockpit_bff.py`、`app.py`）**：
  - 新增 `/rd/cockpit/overview`、`/rd/cockpit/infra`、`/rd/cockpit/service-detail` 三组聚合接口，内置 12 秒内存 SWR 缓存与多线程并发查询，汇总 VictoriaMetrics、Nightingale 活跃告警与主机备注、SSL-Monitor 证书预警；
  - 自动生成面向运维新手的中文「待关注风险待办清单（Risk Action Center）」，覆盖活跃告警、停运进程、高水位主机、异常拨测与 30 天内临期证书；
  - 精准隔离 `env` 维度，支持纯业务应用与中间件自动分类、单机/集群双模式切换、每台主机 0~100 系统健康评分计算，以及 Nginx / Redis / Docker 深度指标聚合。
- **4 屏一体化前端驾驶舱（`services/log-engine/static/cockpit.html`）**：
  - **监控总屏**：置顶风险待办条 + 6 张核心 KPI 卡 + 业务线健康摘要卡 + 全局活跃告警流 + 服务器/中间件速览，支持跨屏一键跳转定位；
  - **业务监控**：对标 Grafana `v12` 业务延迟总览，提供 3 分钟平均/最大 BarGauge 延时排行、500ms/3s 异常双统计、总延迟与 DNS/TCP/TLS/TTFB 链路耗时分解趋势、Java 多服务 CPU/内存/线程数三联图、业务进程健康矩阵（点击弹出 6 小时趋势抽屉与一键查实时日志）与 SSL 证书预警；
  - **基础设施**：顶部支持「服务器 / ECS 监控」与「Docker 容器监控」双视图切换；服务器视图提供 16 列全维度资源总览表（点击行即聚焦单机）、9 张带 `Last / Max` 统计的深度趋势图（CPU/IOwait、内存、磁盘吞吐、网络带宽、网络错误/丢弃、Load 1/5/15、进程与线程、磁盘 IOUtil、TCP TimeWait/活跃连接）及最耗资源业务进程排行；Docker 视图提供容器状态、内存/CPU、重启数与 OOM 总览表；
  - **中间件监控**：采用「上表下专」统一结构——顶部为「中间件运行总览表」（含「全部分类 + 默认全部下拉框」紧凑筛选、风险优先排序、文件句柄 `FD / limit` 占比预警进度条、1 小时内重启提示），下方提供可切换的 `Nginx 网关` / `Redis 缓存` 专属深度趋势面板；
  - 修复「立即刷新」按钮体验：增加防缓存时间戳、`刷新中...` 禁用态与 `已刷新 ✓` 反馈。
- **侧边栏菜单体验彻底优化（`services/n9e-extension/obshub-menu.js`）**：
  - 挂载「监控驾驶舱（监控总屏 / 业务监控 / 基础设施 / 中间件监控）」4 个子菜单，独立保活 `#obshub-iframe-cockpit` 并支持毫秒级零刷新切页；
  - 三重保障修复首次访问/登录后菜单不显示问题（监听 `characterData` 异步 i18n 文案、Hook `history.pushState/replaceState` SPA 路由、首屏短时轮询兜底，兼容中英文锚点）；
  - 所有扩展菜单默认改为折叠状态（与夜莺原生一致），并通过 `localStorage` 自动记住用户展开/折叠习惯。

## [v0.2.7] - 2026-12-18

### 站点 / 阿里云 CDN & ESA 延迟拨测可视化配置
- **Categraf `http_response` 可视化托管（`services/log-engine/engine/collector_hub.py`、`static/operations-workspace.js`、`app.py`）**：
  - 新增 `collector_http_probes` 数据表（兼容本地 SQLite 与外部 RDS MySQL 幂等自动建表）及 `/rd/collectors/http-probes` 增删改接口；
  - `render_categraf_bundle()` 自动合并全局 `*` 与节点专属拨测任务，渲染标准 Categraf `input.http_response/http_response.toml`（支持自定义请求头以配合阿里云 ESA 白名单放行、期望状态码、超时与指标标签）；
  - 在「Vector / Categraf 采集」页面新增「站点 / CDN 拨测」标签页与「夜莺告警 PromQL 参考」弹窗。

## [v0.2.6] - 2026-12-18

### 日志查询极简高性能优化（仅 ~25 行核心改动）
- **解除 MySQL 模式全局 `DB_LOCK` 串行阻塞**（`services/log-engine/app.py`）：外部 RDS MySQL 模式放开并发查询，前端 `search` / `histogram` / `fields` / `label-values` 真正并行执行，不再排队互锁（本地 SQLite 仍保持线程安全锁）。
- **ES 按查询时间范围精准裁剪日期索引**（`services/log-engine/engine/pilot_search.py`）：14 天内查询自动收缩为命中的 `YYYY-MM-DD` 索引列表，避免跨历史日期分片扇出。
- **单字段 `ts` BKD 树剪枝排序**（`services/log-engine/engine/pilot_search.py`）：移除冗余二级 `id` 排序，千万级单分片下显著降低 ES 排序扫描耗时。

## [v0.2.5] - 2026-12-18

### 日志/采集零白屏秒切与性能全面提速
- **iframe 内 SPA 路由直切（消灭 16 个子菜单切换白屏）**（`services/n9e-extension/obshub-menu.js` + `services/log-engine/static/app.js`）：
  - `log-engine` 暴露 `window.obshubNavigate(href)`，在「日志管理（9 页）」与「日志采集（7 页）」间切换时不再重建 iframe，直接通过 `history.pushState` + `showPage()` 瞬时切页（< 50ms）；
  - 双 iframe 保活（Keep-Alive）：日志 SPA 与「证书管理」各自独立保活，从告警/证书页面切回日志查询时保留原有查询结果与滚动位置；
  - 登录后利用浏览器空闲时间（`requestIdleCallback`）静默预热日志 iframe，并在首次冷启动时展示纤细夜莺紫顶部进度条。
- **Nginx 网关开启 Gzip 压缩**（`deploy/nginx-dev02.conf`）：
  - 对 JS/CSS/JSON/SVG 启用 `gzip on`（5 级压缩），首次公网传输体积压减 ~75%+；`/obshub-menu.js` 附加 `?v=0.2.5` 防缓存。
- **证书管理「刷新列表」加载反馈**（`services/ssl-monitor/console.html`）：点击刷新显示「刷新中...」状态、`cache: "no-store"` 强拉最新数据并弹出条数提示。

## [v0.2.4] - 2026-12-18

### 证书管理防重复与节点同步接管准备
- **证书管理去重、续签友好与单行检测**（`services/ssl-monitor/app.py`、`console.html`）：
  - 域名入库前统一归一化（去空格、转小写、自动剥离 `https://` 与路径、支持直接粘贴 `domain:port`）；
  - 为 `ssl_certs` 建立 `UNIQUE(source, domain, port)` 唯一索引，启动时自动清理历史重复记录（保留最新一条），同时彻底消除 Prometheus `/metrics` 重复标签样本隐患；
  - 重复探测相同域名返回 `409 Conflict` 明确提示；导入证书时同序列号拦截防重、同域名新序列号（续签）自动覆盖更新；
  - 列表每行新增「检测」按钮一键即时刷新证书有效期，并精简与名称完全重复的副标题显示。
- **放行节点采集同步机器接口**（`services/log-engine/app.py`）：
  - 在 `AGENT_OPEN` 白名单新增 `/rd/collectors/agent-sync.py`、`/rd/collectors/heartbeat`、`/rd/collectors/sync`（走节点接入令牌鉴权），支持后续停掉旧 YXL 后直接由 ObsHub `:17000` 接管全部节点同步。

## [v0.2.3] - 2026-12-18

### 全站浅色/深色主题加固与弹窗表格体验修复
- **彻底堵死 `body:has(.shell)` 深色兜底对 `<dialog>` 与 `#toast` 的样式击穿**（`services/log-engine/yxl_embed.css`）：
  - 修复弹窗与全站表头 `th` 浅色下发黑与竖排折行问题（改为浅灰 `#f7f7f9` + 深灰字 `#4b5563` + `white-space: nowrap`）；
  - 修复可点击表格行 `tr.selectable:hover` 浅色下黑底黑字问题（改为淡夜莺紫 `#f3eefc` + 深色字 `#181c25`）；
  - 统一校准浅色/深色模式下弹窗表单控件、`.error` 错误提示、`#toast` 胶囊提示、`.alert-severity` 级别标签与 `.op-badge.on` 在线状态徽章。
- **日志详情抽屉与关联日志弹窗排版修复**（`static/app.js` + `yxl_embed.css`）：
  - 修复日志详情抽屉顶部操作条与第一行 `编号` 重叠挤压，统一为 32px 紧凑单行工具栏 + 底部分割线；
  - 「关联日志」弹窗升级为 `min(1060px, 94vw)` 宽弹窗并支持表格横向平滑滚动。
- **静态资源版本更新**：`index.html` 静态资源版本号升级至 `?v=0.2.3`。

## [v0.2.2] - 2026-12-18

### 全局弹窗/抽屉交互与配置预览优化
- **日志详情升级为右侧滑出抽屉（Drawer）**（`static/app.js` + `yxl_embed.css`）：
  - 「日志详情」「原始日志」改为右侧滑出抽屉（`min(780px, 58vw)` 全高 `100vh`），查看详情时左侧日志列表保持可见；
  - 全局弹窗统一重构为 **固定吸顶头部（`.modal-head`）+ 独立滚动内容区（`.modal-scroll`）**，滚动长内容时右上角 `✕ 关闭` 按钮永不滚出视野且不折行；
  - 非表单类预览/详情弹窗支持**点击灰色遮罩空白处直接关闭** + `ESC` 键关闭。
- **Vector / Categraf 配置预览与节点接入命令全面修复**（`static/operations-workspace.js`）：
  - 移除 3 处内联硬编码 `background:#0d1624`，浅色/深色主题下代码块对比度清晰统一；
  - 拓宽全局弹窗至 `min(860px, 92vw)`，新增**「一键复制」**按钮（兼容 HTTP 与 HTTPS 环境剪贴板复制）与柔和信息提示条。
- **静态资源防缓存**（`static/index.html`）：为 `yxl-embed.css`、`app.js`、`operations-workspace.js` 增加 `?v=0.2.2` 版本号参数，发版后普通刷新即可立即生效。

## [v0.2.1] - 2026-12-18

### 线上问题修复与体验提升
- **修复浅色模式下日志详情「黑底黑字」问题**（`services/log-engine/yxl_embed.css`）：
  - 将详情弹窗与表格内的 `<pre>` 结构化 JSON 代码块改为浅灰底 `#f6f7f9` + 深灰字 `#181c25` + 细边框 `#e2e2e4`；
  - 将日志列表展开区（`.lq-result-detail` / `.lq-result-values`）统一适配为浅灰卡片 `#f9f9fb` + 夜莺紫字段名 `#5720b6` + 深色字段值 `#181c25`；
  - 详情弹窗顶部操作栏设为 `sticky` 吸顶，避免长日志滚动后丢失操作按钮；
  - 同步校准深色模式下 `<pre>` 与展开区的对比度与层级。
- **支持 `dev02-hz` 生产/测试环境复用部署**（`deploy/docker-compose.dev02.yaml`、`deploy/nginx-dev02.conf`）：
  - `log-engine` 支持通过 `RD_ROLES_CONFIG` 直连既有 RDS MySQL（`yxl_db`）+ ES 8.5.3 + Kafka；
  - `ssl-monitor` 补齐夜莺 JWT 登录态鉴权。

## [v0.2.0] - 2026-12-18

### 新增与融合
- **独立自包含 Monorepo**：将合并后的 `log-engine` 全量源码与夜莺初始化 SQL（`deploy/initsql/`）完整收敛至 `obshub/`，消除所有外部路径依赖。
- **SSL 证书管理微服务（`services/ssl-monitor`）**：
  - 菜单更名为「证书监控 → 证书管理」，主界面精简为 4 张统计卡 + 带搜索/状态筛选的证书清单；
  - 右上角新增「+ 添加」统一弹窗，支持 **添加域名（远程 TLS 探测）** 与 **导入证书（`.pem/.crt` 文件上传或粘贴）** 一键切换；
  - 原生暴露 Prometheus 指标 `obshub_ssl_cert_days_left`，支持夜莺告警引擎直接配置到期告警。

### 前端体验与主题优化
- **夜莺原版双主题全量适配（`yxl_embed.css` + `obshub-menu.js`）**：
  - 「日志管理（9 页）」、「日志采集（7 页）」与「证书管理」均自动跟随夜莺原版浅色（`#f7f7f8` / `#6c53b1`）与深色（`#0c0c0e` / `#9470ff`）主题实时切换，首屏同步注入无闪烁。
- **日志查询界面深度瘦身与新手友好化（`services/log-engine/static/app.js`）**：
  - **2 行紧凑工具栏**：顶部 5 行压缩为第 1 行（固定宽日志库 + 级别 + 标签芯片 + 重置）与第 2 行（自适应关键词框 + 三合一时间选择器 + 查询主按钮 + `更多 ▾` 下拉菜单）；
  - **1 行极简摘要条**：将 4 张占高 ~100px 的 KPI 大卡片压成 1 行 38px 摘要条，显著扩大首屏日志列表可视面积；
  - **全中文筛选条件**：默认仅展示 `服务名称`（`service_name`），维度下拉汉化为「服务名称 / 服务器节点 / 运行环境 / 日志类型 / 采集器」，运算符汉化为「等于 / 不等于 / 前缀匹配」；
  - **三合一滚轮时间选择器**：合并开始时间、结束时间与快捷范围为 `🕒 最近 15 分钟 ▾` 按钮，浮层左侧提供快捷范围（新增「今天 / 昨天」），右侧提供开始/结束切换卡 + 日历选择 +「此刻」按钮 + 时/分/秒三列可滚动选时面板；
  - **精细化 UI 修复**：修复浅色模式下候选下拉框深底残留、关键词框拼缝黑角、Label 芯片多重边框挤压与窄屏溢出问题。

---

## [v0.1.0] - 2026-12-18

### 初始融合架构
- 建立 `ObsHub`（观澜）统一可观测平台项目骨架（`Nightingale` + `YXL-Slim` + `SSL-Monitor` + `Nginx 统一网关`）。
- 实现夜莺原生左侧菜单栏无侵入挂载「日志管理（9 页）」与「日志采集（7 页）」。
- 打通夜莺 JWT 单点免登（`n9e_bridge/auth.py`）与 `BusiGroup` 业务组数据范围隔离，彻底消除 `yxl` 二次登录框。
- 完成本地 Docker Compose 一键部署编排（默认暴露 `18090` 端口）。
