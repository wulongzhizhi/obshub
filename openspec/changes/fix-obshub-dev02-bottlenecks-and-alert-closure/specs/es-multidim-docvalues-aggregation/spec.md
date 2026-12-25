# 规格增量：ES 多维聚合原生列存化（es-multidim-docvalues-aggregation）

## ADDED Requirements

### Requirement: 多字段 count 分组聚合 SHALL 优先使用原生 doc_values 规避 Painless 脚本解压
系统在 `POST /rd/query`（`pilot_search.indexed_aggregate`）处理 `metric="count"` 的多维分组查询（`len(groups) >= 1`）时，若分组维度仅由可原生聚合的内置字段（`level`、`trace_id`、`store_id`）、时间桶（`hour`、`day`）及非派生 `fields.*` 字段（依赖 ES `flattened` 映射原生子字段 `doc_values`）组成，MUST 直接使用 ES 原生 `composite` / `terms` 聚合而不生成 Painless `_source` `runtime_mappings` 脚本，且不强制启用慢速 `PIT` 脚本扫描；仅当查询涉及 `avg`/`sum`/`min`/`max`/`distinct` 对 `fields.*` 数值/类型判别时才保留脚本回退路径。

#### Scenario: 多字段组合 `['fields.service', 'level']` 在百万级日志库上稳定快速返回
- **GIVEN** 日志库 `s8`（`prod-app-core`）24 小时索引包含超过 500 万条日志文档，`fields` 字段为 ES `flattened` 类型且 `level` 为 `keyword` 类型
- **WHEN** 用户或看板调用 `POST /rd/query`，请求参数为 `{"store_id": 8, "group_by": ["fields.service", "level"], "metric": "count", "start": ..., "end": ...}`
- **THEN** 查询引擎 MUST 跳过 Painless `_source` `runtime_mappings` 脚本，直接构造基于 `fields.service` 与 `level` 原生 `doc_values` 的 `composite` 聚合
- **AND** 接口 MUST 返回 `200 OK` 与各 `(service, level)` 组合的准确计数，不再在 `3s` 处触发 `503 Elasticsearch: search_phase_execution_exception`

#### Scenario: 单字段内置维度（如 `group_by="level"`）直接命中列存聚合
- **GIVEN** 用户请求 `POST /rd/query` 按 `level` 或 `["hour", "level"]` 统计各级别日志分布
- **WHEN** 后端执行 `indexed_aggregate`
- **THEN** 系统 MUST 直接使用 `level`（`keyword`）与 `date_histogram(ts)` 聚合，不开启无意义的 Painless 脚本计算与多余分片超时失败

#### Scenario: 查询涉及派生字段、未知字段或超过安全超时的边界保护
- **GIVEN** 请求中的 `group_by` 包含已在 `rdlog_derived` 定义的派生字段名，或传入 `message` 正文字段、超过 3 个分组字段，或 ES 索引发生部分超时
- **WHEN** `indexed_aggregate` 执行前置校验与检索
- **THEN** 派生字段与 `message` 字段 MUST 返回明确中文错误（`409`），超限分组数返回 `400`，确保不会对 ES 集群发起全字段文本 `fielddata` 内存爆炸查询
- **AND** 查询超时阈值可使用环境变量 `RD_ES_LABEL_AGG_TIMEOUT`（默认 `10s`）并在单次 `count` 分组时支持按 `allow_partial` 与时间窗口索引裁剪（`_scoped_index_path`）降低大跨度超时概率
