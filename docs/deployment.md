# ObsHub 进阶部署与镜像构建指南

> 如果你是第一次接触 Docker 或监控系统，推荐先看：[小白零基础保姆级部署指南](quickstart-beginner.md)。

本文档涵盖 **多场景编排**、**GitHub Actions / GitLab CI/CD 镜像构建与分发** 以及 **进阶排障**。

---

## 一、环境准备

* Docker `>= 24.0`
* Docker Compose `v2.20+`
* 建议最低资源：
  * **轻量体验模式**：2 vCPU / 4 GB RAM
  * **全栈模式（含 Kafka + ES）**：4 vCPU / 8 GB RAM（需保证宿主机 `vm.max_map_count >= 262144`）

```bash
# 如启用 Elasticsearch，请先在 Linux 宿主机执行：
sudo sysctl -w vm.max_map_count=262144
```

---

## 二、按场景选择部署模式

仓库通过 `docker-compose.yaml` Profile 提供 4 种开箱即用的场景，所有模式均内置 `obshub-bootstrap`（自动注册 Nightingale 数据源与 SSL 告警规则）：

### 场景 1：默认全能体验版（`docker compose up -d` 或 `make up`，推荐）
包含：`MySQL` + `Redis` + `VictoriaMetrics` + `Nightingale` + `Log Engine (local)` + `SSL Monitor` + `OTel Collector` + `Jaeger (内存存储)` + `Self Categraf` + `Gateway`。
```bash
cd deploy
docker compose pull && docker compose up -d
# 或本地源码构建：make up
python3 scripts/demo.py   # 可选：注入公开测试链路、日志与 SSL 域名
```
访问 `http://127.0.0.1:18090`，默认账号 `root` / `root.2020`。

### 场景 2：极简轻量版（`make up-lite`）
适合 `2 vCPU / 4 GB` 个人测试机或仅需「指标 + 驾驶舱 + 轻量日志 + SSL 监控」的场景，不启动 OTel Collector 与 Jaeger。
```bash
make up-lite
```

### 场景 3：生产高吞吐全栈版（`make up-full`）
适用于多节点日志集中采集与链路持久化存储（启用 `ZooKeeper` + `Kafka` + `Elasticsearch` + `obshub-log-transfer` 后台消费写 ES）。

1. 编辑 `deploy/.env`，将日志与链路存储切换为全栈模式：
   ```env
   RD_INGEST_MODE=kafka
   RD_KAFKA_BROKERS=obshub-kafka:9092
   RD_ES_HOST=obshub-elasticsearch
   RD_ES_PORT=9200
   SPAN_STORAGE_TYPE=elasticsearch
   ES_SERVER_URLS=http://obshub-elasticsearch:9200
   ```
2. 执行启动：
   ```bash
   make up-full
   ```

### 场景 4：对接外部已有中间件（`make up-external`）
如果企业内已有阿里云 RDS、独立 Redis、VictoriaMetrics 或 Elasticsearch 集群，只需：
1. 编辑 `deploy/.env`，将 `N9E_DB_HOST`、`N9E_DB_PASSWORD`、`N9E_REDIS_ADDR`、`YXL_VM_WRITE_URL`、`OBSHUB_VM_QUERY_URL` 等指向外部实例；
2. 执行 `make up-external`，仅启动 `config-init`、`n9e`、`bootstrap`、`log-engine`、`ssl-monitor`、`jaeger`、`otel-collector`、`gateway`。
   *(如需外部 Kafka+ES 模式，在 `.env` 配好 `RD_INGEST_MODE=kafka`、`RD_KAFKA_BROKERS` 与 `RD_ES_HOST` 后，再额外启动 `obshub-log-transfer` 即可。)*

---

## 三、在 GitLab 中构建与分发 Docker 镜像

仓库根目录已提供 [.gitlab-ci.yml](../.gitlab-ci.yml)，支持自动构建以下三个自包含业务镜像并推送至 GitLab Container Registry（或 Harbor）：
* `obshub-log-engine`（[services/log-engine/Dockerfile](../services/log-engine/Dockerfile)）
* `obshub-ssl-monitor`（[services/ssl-monitor/Dockerfile](../services/ssl-monitor/Dockerfile)）
* `obshub-gateway`（[services/gateway/Dockerfile](../services/gateway/Dockerfile)）

### 1. 配置 GitLab CI/CD 变量
在 GitLab 项目 `Settings -> CI/CD -> Variables` 中确认或覆盖：
* 默认使用 GitLab 内置变量 `CI_REGISTRY`、`CI_REGISTRY_IMAGE`、`CI_REGISTRY_USER`、`CI_REGISTRY_PASSWORD`；
* 如需推送到外部 Harbor，可配置 `CI_REGISTRY`、`HARBOR_USER`、`HARBOR_PASSWORD`；
* 如构建机处于国内网络环境，可设置构建参数 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`。

### 2. 触发构建与使用镜像
* 推送代码到 `main` 分支或打 Git Tag（如 `v0.3.17`）时，流水线会自动构建并打上 `<VERSION>` 与 `latest` 标签。
* 目标服务器拉取运行时，只需在 `deploy/.env` 中设置：
  ```env
  OBSHUB_REGISTRY=registry.example.com/ops/obshub
  OBSHUB_TAG=v0.3.17
  ```
  然后执行 `docker compose pull && docker compose up -d` 即可完成零源码部署与升级。

---

## 四、常见问题排查

1. **Elasticsearch 启动报 `max virtual memory areas vm.max_map_count [65530] is too low`**
   * 在宿主机执行 `sysctl -w vm.max_map_count=262144` 并写入 `/etc/sysctl.conf`。
2. **日志查询报错或无数据**
   * 检查 `obshub-log-engine` 日志确认 `RD_INGEST_MODE` 与实际启动的中间件一致（轻量模式为 `local`，全栈模式为 `kafka`）。
3. **Trace 控制台打开跳转 401/302 登录页**
   * 需先通过 `obshub-gateway` 入口登录 Nightingale（写入 `obshub_n9e_token` Cookie），不要直接绕过网关访问后端端口。
4. **Nightingale 首次启动数据库初始化慢**
   * 首次启动时 `obshub-mysql` 会执行 `deploy/initsql/` 初始化表结构，`obshub-n9e` 会在健康检查通过后自动拉起，请等待约 20~30 秒。
