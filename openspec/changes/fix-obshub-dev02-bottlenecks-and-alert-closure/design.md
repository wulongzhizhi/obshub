# Technical Design: dev02-hz ObsHub 卡点治理与分环境优化方案

## 1. 全链路痛点与目标治理架构

```text
[1. 采集与同步层]
  业务源头：生产 easybiz-oa-prod 关闭 MyBatis/P6Spy SQL 刷屏；测试清理 2.4GB 死文件 & 修正 Worker 探活
  Vector  ：保持 :19881/rd/ingest 直连数据面（绕开 log-engine）
  Categraf：清理 60+ 闲置示例插件，修正 :8090->:8443、:6381->:6389、剔除非本机 :8170
  Syncer  ：yxl_collector_sync.py (C2) —— /sync 成功后自动清空瞬时 sync error，版本探测 600s 缓存

[2. 链路追踪与指标层]
  应用 OTLP (4317/4318) ──→ obshub-otel-collector (O1)
    ├── filter/drop-noise：新增非 ERROR 的 thread.name=~"^xxl-job," DB Client 子 Span 过滤
    ├── transform/tag-noisy-jobs：同步按 thread.name 匹配 "^xxl-job," 打标 obshub.noisy_job="true"
    ├── batch：send_batch_size=128, send_batch_max_size=256（阻断 >4MiB gRPC 溢出丢包）
    └── obshub-jaeger：放宽 --collector.otlp.grpc.max-receive-message-length=16777216
  VictoriaMetrics：--search.maxConcurrentRequests=16(测试)/32(生产) ◄── cockpit_bff._VM_POOL=12 (C3)

[3. 告警通知闭环]
  obshub-n9e (O2)：绑定 17 条规则的通知媒介（飞书/企微/钉钉/AI Webhook）──→ /rd/ai/alert-webhook
  下线遗留：停止空转报 19882 connection refused 的 yxl-metrics-vmalert-1 & alertmanager-1

[4. 日志存储与多维聚合层]
  Elasticsearch：加 mem_limit=4g(测试)/8g(生产)，清理废空索引（分片 76 -> <50）
  pilot_search.py (C1)：POST /rd/query count 多维分组直走 ES 原生 doc_values (flattened + keyword)，
                       完全绕过 Painless _source runtime_mappings，4.89s 503 -> <0.5s 200

[5. 单套架构隔离与证书治理]
  单套 ObsHub 中心（不做 HA / 不拆第二套集群）；测试 vs 生产分库/标签逻辑隔离与中心资源保护；
  7 张临期 SSL 续签与 SAN 修复（公网 HTTPS 与访问控制暂不做，延后按单套架构规划）
```

---

## 2. 必做代码开发项详细设计（仅保留高 ROI 必需改造）

### 2.1 C1：`pilot_search.py` 多维聚合原生列存化（`services/log-engine/engine/pilot_search.py`）

- **现状根因（实测 503）**：
  - `indexed_aggregate`（第 424-520 行）仅当 `metric == "count"` 且 `len(groups) == 1` 且 `groups[0].startswith("fields.")` 时走原生 `terms` 快路径。
  - 当传入 `group_by=['fields.service', 'level']` 或 `group_by='level'` 时，进入通用循环调用 `aggregation_field()`（第 375-397 行），为每个 `fields.*` 生成 Painless 脚本（`params['_source'].get('fields')`）作为 `runtime_mappings`，再通过 `PIT + composite` 与硬编码 `timeout: "3s"` 执行聚合。在 `s8`（单日 709 万文档）上实测 `4.890s` 触发 `Time exceeded` 返回 `503`。
- **改造设计**：
  1. 在 `pilot_search.py` 新增判定函数 `_supports_docvalues_count(groups, derived_names)`：
     - 适用条件：`metric == "count"`、`1 <= len(groups) <= 3`，且每个维度 `g` 满足：
       - `g in ("hour", "day", "level", "trace_id", "store_id")`；或
       - `g.startswith("fields.")` 且 `g[7:] not in derived_names`（ES 中 `fields` 为 `flattened` 映射，子字段 `fields.<name>` 天然拥有有序 `keyword` `doc_values`，支持原生 `terms` 与 `composite.sources`）。
  2. 原生字段映射规则：
     - `hour` / `day` → `{"date_histogram": {"field": "ts", "calendar_interval": g}}`
     - `level` / `trace_id` / `store_id` / `fields.<name>` → `{"terms": {"field": g, "missing_bucket": True}}`
  3. 当命中 `_supports_docvalues_count` 且 `len(groups) >= 1`：
     - 若单字段 `fields.*`：沿用现有超高速单次 `terms` 快路径；
     - 若多字段或含 `level`/`trace_id`/`hour`/`day`：构造无 `runtime_mappings` 的原生 `composite` 聚合（`size: 500` 或按需分页），直接通过 `_scoped_index_path` 裁剪日期索引与 `allow_partial_search_results=true` 查询，超时采用 `RD_ES_LABEL_AGG_TIMEOUT`（默认 `10s`），仅收集最多 1~2 页（或 `deadline = time.monotonic() + 8`）后按 `count` 降序截断 `limit` 返回。
     - 对 `dimension` 解析逻辑兼容原生值（无需剥离 Painless 脚本附加的 `'s'` / `'j'` 类型前缀）。
  4. **回退与边界**：`avg`/`sum`/`min`/`max`/`distinct` 对 `fields.*` 需区分数值与字符串类型，保持现有脚本校验路径；`derived_names` 仍返回 `409`；`message` 仍返回 `409`。
- **单测设计（`services/log-engine/tests/test_pilot_search_agg.py`）**：
  - 构造 Mock ES 客户端断言：
    - `group_by=['fields.service', 'level']` 时请求体 **不包含 `runtime_mappings`**，直接对 `fields.service` 与 `level` 发起原生 `composite` 聚合且不打开 `PIT`；
    - `group_by='level'` 不打开 `runtime_mappings`；
    - `metric='avg', metric_field='fields.latency'` 仍正常构建数值脚本；
    - 传入派生字段或 `message` 时仍返回 `409`。

### 2.2 C2：`yxl_collector_sync.py` 瞬时错误自清零与版本探测缓存（`services/log-engine/engine/tools/yxl_collector_sync.py`）

- **现状根因**：
  - 第 281-308 行 `except Exception as exc:` 设置 `v_err = f"sync error: {exc}"[:300]`；恢复正常时，只要配置未变更（`v_rev == applied_v_rev`），不会走 `v_err = ""`，导致假错误永久保留在控制面数据库。
  - 第 271-272 行每 15s 调用 `_probe_vector` 与 `_probe_categraf`，每次都会拉起 `docker exec ... vector --version` 与 `169 MB` 的 `categraf --version`。
- **改造设计**：
  1. 在 `main()` 中完成 `bundle = _http_json("GET", sync_url, args.token)` 且未抛异常后，立即执行：
     ```python
     if v_err.startswith("sync error:"):
         v_err = ""
     ```
     - 若后续 `_apply_vector` 因语法校验失败，`v_err` 会被立即赋值为真实的 `vector validate` 错误；若 `v_rev == applied_v_rev` 无需重载，则 `v_err` 恢复为 `""`，本轮心跳立即将控制面红灯恢复为绿灯。
  2. 为 `_probe_vector` 与 `_probe_categraf` 引入状态+时间缓存（`_cached_v_ver`、`_cached_c_ver`、`_last_ver_ts`，TTL `600s`）：
     - 仅当版本为空、状态变为 `online`（例如从 `offline` 恢复）、或超过 `600s` 时执行一次 `--version` 子进程；稳态每 15s 仅执行 `docker inspect` 与 `systemctl is-active`。
- **单测设计（`services/log-engine/tests/test_collector_sync.py`）**：
  - 模拟第 1 轮 `_http_json` 抛出 `URLError("Connection refused")` → 心跳带 `sync error:`；第 2 轮 `_http_json` 返回相同 `revision` → 断言心跳上报 `vector_error == ""`；
  - 模拟 `vector validate` 失败后下一轮仍返回同 `revision` → 断言 `vector_error` 保留真实校验报错不被清除；
  - 断言稳态连续 5 轮轮询仅调用 1 次 `--version`。

### 2.3 C3：Cockpit BFF 线程池与 VM 并发槽位对齐（`cockpit_bff.py` & `docker-compose.yaml`）

- **改造设计**：
  1. `services/log-engine/engine/cockpit_bff.py#L104`：
     ```python
     def _resolve_vm_pool_size() -> int:
         raw = os.environ.get("OBSHUB_VM_POOL_SIZE", "12").strip()
         try:
             val = int(raw)
         except ValueError:
             return 12
         return max(2, min(val, 32))

     _VM_POOL = ThreadPoolExecutor(max_workers=_resolve_vm_pool_size())
     ```
  2. `deploy/docker-compose.yaml` 中 `victoriametrics` 的 `command` 补充：
     - `"-search.maxConcurrentRequests=${OBSHUB_VM_MAX_CONCURRENT_REQUESTS:-16}"`（生产建议设为 `32`）。

### 2.4 C4（P1 可选评估）：`obshub-log-engine` HTTP/1.1 Keep-Alive

- **设计说明与风险边界**：
  - 若实施：在 `SlimHandler` 设置 `protocol_version = "HTTP/1.1"` 时，必须保证每个响应头均显式携带准确的 `Content-Length`（`_send_bytes` 已有），且对流式无长度或异常收尾响应强制 `self.send_header("Connection", "close")`，防止 Nginx keepalive 等待 EOF 挂死；同时 `gateway/nginx.conf.template` 需为 `log_engine_backend` 定义静态 `upstream`。
  - 因当前本地 `/rd/*` 延迟仅 `1~11ms`，**仅作为 P1 独立可选演进，不阻塞 P0 交付**。

---

## 3. 纯配置与运维治理详细设计（0 业务代码开发）

### 3.1 O1：`otel-collector` 批处理封顶与 `xxl-job` 线程降噪

- 目标文件：仓库 `deploy/otel-collector.yaml` 与 `dev02-hz` `/data/software/obshub/deploy/otel-collector-dev02.yaml`
  1. `processors.transform/tag-noisy-jobs` 增加线程名匹配：
     ```yaml
     - set(attributes["obshub.noisy_job"], "true") where IsMatch(name, "^[A-Za-z0-9_]+(XxlJob|BusinessJob|EventJobs|ScanWorker|EventPublisher|SyncDispatcher|SyncJob)\\.") or IsMatch(attributes["thread.name"], "^xxl-job,")
     ```
  2. `processors.filter/drop-noise.traces.span` 增加前置拦截（保报错、砍无错循环 DB 子 Span）：
     ```yaml
     - 'status.code != STATUS_CODE_ERROR and attributes["db.system"] != nil and IsMatch(attributes["thread.name"], "^xxl-job,")'
     ```
  3. `processors.batch` 显式限制单批尺寸，防止 4 MiB gRPC 溢出：
     ```yaml
     batch:
       timeout: 2s
       send_batch_size: 128
       send_batch_max_size: 256
     ```
  4. `deploy/docker-compose.yaml` 与 `dev02-hz` `docker-compose.dev02.yaml` 中 `obshub-jaeger` 增加环境变量/参数：
     - 补充 `--collector.otlp.grpc.max-receive-message-length=16777216`（或 `COLLECTOR_OTLP_GRPC_MAX_RECEIVE_MESSAGE_LENGTH` / command 参数，变更前以 `docker run --rm jaegertracing/all-in-one:1.62.0 --help | grep max-receive` 验证准确参数名）。
  5. 同步修正仓库 `deploy/otel-collector.yaml` 与 `dev02-hz` 一致：在 `tail_sampling` `slow-traces-policy` 与 `normal-probabilistic-10pct` 使用 `and + invert_match` 排除 `obshub.noisy_job="true"`，并关闭 `resource_to_telemetry_conversion`（仓库模板当前仍为 `enabled: true`！）。

### 3.2 O2 ~ O5：测试环境 vs 生产环境差异化治理

- **测试环境（`dev02-hz`）**：
  - 磁盘止血：清理 60+ 冗余历史镜像、`2.4 GB` `product-requirements-test.log`、`.ds-filebeat-*` 空索引；ES 容器加 `mem_limit: 4g`；
  - 容器整顿：处置 `easybiz_will_learn_server_test`、`yiyunying-agent-runtime-test-*-worker` 误配健康检查、`enterprise-iam-test-iam-1` 内存限额、`generic-draft-worker` outbox 94 条积压与空轮询日志级别；
  - Categraf 清理：移除 60+ 示例插件，修正 `:8090`→`:8443`、`:8170` 删除、`:6381`→`:6389`；下线 `yxl-metrics-vmalert-1` / `alertmanager-1`，测试 N9E 配通 Webhook 演练。
- **生产环境（接入当前单套 ObsHub，不做 HA）**：
  - 逻辑隔离与护栏：保持 `jn-erp01`、`jn-lms01`、`iZbp17dqa8rwxi68mzmcz6Z` 内网（`172.17.124.147`）接入当前唯一中心，不做物理拆集群与高可用；通过生产独立日志库 `s8`、环境标签与告警分组隔离，并与测试侧低留存/降噪共同保护中心资源；
  - 告警必达：N9E 立即绑定生产通知群与 `/rd/ai/alert-webhook`，核实处理 `jn-erp01` `easybiz-gateway-prod` 进程数 `0` 及 `jn-lms01` 内存高占用；
  - 日志瘦身：业务侧关闭 `easybiz-oa-prod` 等生产服务的 MyBatis `StdOutImpl` + P6Spy 全量输出，规范使用 `logback-spring-rolling.xml` 消除 `(deleted)` 句柄，减缓共用 ES 写入压力；
  - 证书治理（HTTPS/访问控制暂不做）：公网 `:17000` HTTPS 与白名单访问控制暂缓实施；重点修正 `minio.test.eysscm.com` SAN 错配并完成 7 张临期证书续签。

---

## 4. 验证与 1 分钟回滚方案

- **单元测试**：在 `/Users/shiguang/Documents/vscode_workerspace/obshub/services/log-engine` 运行 `python3 -m unittest discover -s tests -p "test_*.py"`。
- **配置预检**：在目标主机执行 `otelcol validate` 与 `vector validate` 后滚动重建单个服务（`docker compose up -d --no-deps <svc>`）。
- **回滚**：每项配置变更保留 `.bak.<timestamp>` 备份；代码发版保留上一版镜像 Tag（`v0.4.14-amd64`），异常时单条 `docker compose up -d --no-deps` 秒级回滚。
