# 被观测节点（Agent）接入指南

当 ObsHub 中心端启动后，可按本指南将业务服务器（Workload Node）的**指标、日志、链路追踪**接入 ObsHub。下文以中心端地址 `<OBSHUB_HOST>` 为例。

---

## 一、方式 A：Docker 一键接入指标 + 日志（推荐）

仓库在 [deploy/agent/](../deploy/agent) 提供了 `Categraf + Vector + Agent Sync` 容器化一键接入包：

```bash
# 1. 复制配置并填写中心端地址与节点 Token（Token 在 ObsHub 页面「日志采集 -> Vector/Categraf 采集」生成）
cp deploy/agent/.env.example deploy/agent/.env
vi deploy/agent/.env

# 2. 一键渲染配置并启动全部采集容器
bash deploy/scripts/install-agent.sh
```

启动后将自动：
1. 启动 `obshub-agent-categraf` 采集主机 CPU/内存/磁盘/网络指标写入 `<OBSHUB_HOST>:8428` 并向 `<OBSHUB_HOST>:18090` 上报心跳；
2. 启动 `obshub-agent-sync` 每 15 秒从 ObsHub 拉取最新日志采集策略，热更新 `vector.toml` 并驱动 `obshub-agent-vector` 采集推送日志。

---

## 二、方式 B：宿主机 systemd 手动部署

如果不方便在业务节点使用 Docker 跑采集器，可参考 [deploy/agent/examples/](../deploy/agent/examples) 下的示例：

1. **指标采集（Categraf）**：参考 [categraf.toml.example](../deploy/agent/examples/categraf.toml.example)，将 `[[writers]]` 指向 `http://<OBSHUB_HOST>:8428/api/v1/write`，`[heartbeat]` 指向 `http://<OBSHUB_HOST>:18090/v1/n9e/heartbeat`。
2. **日志采集与热更新（Vector + `yxl_collector_sync.py`）**：参考 [yxl-collector-sync.service.example](../deploy/agent/examples/yxl-collector-sync.service.example) 部署 systemd 服务并关联宿主机 Vector 容器或进程。
3. **高基数治理建议**：若节点运行大量 Docker 容器，建议在 `input.net/net.toml` 中仅采集物理网卡（`eth*`/`ens*`/`enp*`），避免 `veth*` 虚拟网卡造成时序库基数膨胀。

---

## 三、分布式链路追踪接入（OpenTelemetry JavaAgent）

无需修改业务代码，只需在 Java 应用启动命令中挂载 `opentelemetry-javaagent.jar` 并注入环境变量（参考 [otel-java.env.example](../deploy/agent/examples/otel-java.env.example)）：

```bash
export OTEL_SERVICE_NAME="my-business-service"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"
export OTEL_EXPORTER_OTLP_ENDPOINT="http://<OBSHUB_HOST>:4318"
export OTEL_METRICS_EXPORTER="none"
export OTEL_INSTRUMENTATION_JDBC_STATEMENT_SANITIZER_ENABLED="true"

java -javaagent:/opt/otel/opentelemetry-javaagent.jar -jar app.jar
```

> **提示**：建议将业务日志格式中的 `trace_id`（MDC `%X{trace_id}`）打印到日志正文，即可在 ObsHub 链路瀑布图中点击「关联日志」一键精确下钻。
