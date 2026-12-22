# ObsHub 进阶部署与镜像构建指南

> 如果你是第一次接触 Docker 或监控系统，推荐先看：[小白零基础保姆级部署指南](quickstart-beginner.md)。

本文档涵盖 **多场景编排**、**GitHub Actions / GitLab CI/CD 镜像构建与分发** 以及 **进阶排障**。

---

## 一、环境准备与资源容量评估

* Docker `>= 24.0`
* Docker Compose `v2.20+`（或兼容 `docker-compose`）
* 如启用内置 Elasticsearch（`full` 模式），请先在 Linux 宿主机调大虚拟内存映射上限：
  ```bash
  sudo sysctl -w vm.max_map_count=262144
  ```

### 1. 整机稳定配置建议（含中间件）

> ObsHub 自身无状态计算层（`n9e` + `log-engine` + `ssl-monitor` + `gateway` + `self-categraf`）实测常驻仅约 **0.5~1 核 CPU、~0.4~1.5 GB 内存**，整机资源大头主要在数据库与检索中间件。

| 部署形态 | 最低起步 | **推荐稳定配置** | 适用规模与说明 |
| --- | --- | --- | --- |
| **仅计算层（全外接外部中间件）**<br>（`docker-compose.external.yaml`） | 1 核 / 1 GB | **2 核 / 2~4 GB** | 企业已有 RDS / Redis / VM / ES 时独立部署控制台 |
| **标准内置版（默认）**<br>（MySQL + Redis + VM + Jaeger 内存 + OTel） | 2 核 / 4 GB | **4 核 / 4~8 GB** | 实测常驻约 `1.0~1.5 GB`，适合个人、测试环境或 1~5 台主机 |
| **全栈内置版（`--profile full`）**<br>（含 Kafka + ZooKeeper + Elasticsearch） | 4 核 / 8 GB | **8 核 / 16 GB** | ES 与 Kafka 占整体资源 70% 以上，适合中小团队 5~20 台主机长期稳定运行 |
| **生产中大型规模**（20~50+ 台主机） | 8 核 / 16 GB | **16 核 / 32 GB**（建议 ES/MySQL 独立拆分） | 保障 ES 堆内存 + OS Page Cache 充裕，建议挂载 **50~100 GB+ SSD** |

### 2. 各中间件 CPU 与内存需求明细

| 中间件 | 角色定位 | 最低 CPU / 内存 | **推荐稳定 CPU / 内存** | 资源特性与调优建议 |
| --- | --- | --- | --- | --- |
| **Elasticsearch** *(全栈模式)* | 日志与链路检索引擎 | 2 核 / 2 GB | **4 核 / 4~8 GB** | **最耗资源组件**。JVM 堆（`.env` 中 `ES_JAVA_OPTS`）建议设为分配内存的 50%（如 `-Xms2g -Xmx2g`），余下留给 OS Page Cache；建议开启 `RD_ES_MESSAGE_WILDCARD=0` 降耗。 |
| **MySQL (8.4)** | 夜莺元数据存储 | 0.5 核 / 512 MB | **1~2 核 / 1~2 GB** | 空载约占 525 MB，生产建议替换外部独立 RDS。 |
| **Kafka** *(全栈模式)* | 日志削峰消息队列 | 0.5 核 / 512 MB | **1~2 核 / 1~2 GB** | 正常负载约占 620 MB，依赖磁盘顺序写与 Page Cache 缓冲突发流量。 |
| **VictoriaMetrics** | 核心时序指标库 (TSDB) | 0.5 核 / 256 MB | **1~2 核 / 1~2 GB** | 极省资源（单机约 70~220 MB），看板高并发或指标基数上涨时优先扩内存。 |
| **OTel Collector** | 链路降噪与尾采样网关 | 0.25 核 / 256 MB | **0.5~1 核 / 512 MB~1 GB** | 尾采样（`tail_sampling`）需在内存暂存 5s 活跃 Trace，`memory_limiter` 建议为容器上限的 75%。 |
| **Jaeger** | 链路查询与存储引擎 | 0.25 核 / 256 MB | **0.5~1 核 / 512 MB~1 GB** | 对接 ES 时自身极轻（~25~50 MB）；内置 `memory` 模式内存随保留 Span 增长，建议 512 MB~1 GB。 |
| **ZooKeeper** *(全栈模式)* | Kafka 元数据协调 | 0.2 核 / 256 MB | **0.5 核 / 512 MB** | 实测仅占 ~80 MB。 |
| **Redis (7)** | 夜莺 JWT 会话与状态缓存 | 0.2 核 / 128 MB | **0.5 核 / 256~512 MB** | 内存型轻量组件（空载 ~6 MB，实网 ~100~256 MB）。 |
| **Nginx** (`obshub-gateway`) | 统一入口网关与鉴权代理 | 0.1 核 / 64 MB | **0.5 核 / 128~256 MB** | 实测仅占 5~15 MB，已开启无临时文件缓冲直透与长连接复用。 |

### 3. 被观测节点（Agent 端）资源开销
* 业务机运行 `categraf` + `vector` + `yxl_collector_sync.py` 实测合计约 **150~250 MB 内存、0.05~0.2 核 CPU**，可通过容器或 systemd 限额保护业务进程。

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

### 场景 4：自由替换部分或全部外部中间件（`docker-compose.external.yaml`）
ObsHub 的所有核心中间件（MySQL、Redis、VictoriaMetrics、Kafka、Elasticsearch、Jaeger、OTel Collector）均支持**按需单独替换或全部替换**，无需修改代码：

1. 复制环境变量模板：`cp deploy/.env.example deploy/.env`，修改你需要替换的外部中间件地址与凭据（如 `N9E_DB_*`、`N9E_REDIS_*`、`OBSHUB_VM_*`、`RD_ES_URL` / `RD_ES_USER`、`RD_KAFKA_*`、`OBSHUB_JAEGER_UPSTREAM`）。
   * *提示：对接全新的外部空 MySQL 时，只需预先 `CREATE DATABASE <N9E_DB_NAME>;` 并授权，Nightingale 首次启动会自动初始化全部表结构；`obshub-bootstrap` 会自动注册或更新数据源。*
2. **全部使用外部中间件**（仅启动无状态计算层：`config-init`、`n9e`、`bootstrap`、`log-engine`、`ssl-monitor`、`gateway`）：
   ```bash
   cd deploy
   docker compose -f docker-compose.yaml -f docker-compose.external.yaml up -d
   ```
3. **混合模式（只替换部分中间件，其余继续用 Docker 内置）**：
   在 `.env` 中配置 `COMPOSE_FILE` 与 `COMPOSE_PROFILES` 后，依然只需执行 `docker compose up -d`：
   ```env
   COMPOSE_FILE=docker-compose.yaml:docker-compose.external.yaml
   # 按需保留内置组件：internal-mysql, internal-redis, internal-vm, internal-trace, internal-self-monitor
   # 若对接外部 Kafka + ES 需启动日志消费进程，额外加入 transfer
   COMPOSE_PROFILES=internal-vm,internal-trace,internal-self-monitor
   ```

---

## 三、镜像版本矩阵与 GitHub / GitLab CI/CD 分发

### 1. 镜像清单与版本锁定矩阵

ObsHub 平台 5 个核心镜像统一托管于 `ghcr.io/wulongzhizhi/`（或内网 GitLab/Harbor），标签与仓库 `VERSION` 保持一致；所有第三方开源中间件均锁定精确版本（不使用 `:latest`）：

| 类别 | 镜像名 | 锁定版本 / 说明 |
| --- | --- | --- |
| **ObsHub 平台镜像（5 个）** | `obshub-gateway`、`obshub-log-engine`、`obshub-ssl-monitor` | `${OBSHUB_TAG:-v0.3.17}`（其中 `config-init` / `bootstrap` 复用 `obshub-ssl-monitor`） |
| | `obshub-n9e` | `${OBSHUB_TAG:-v0.3.17}`（同时打 `:v9.4.0`，基于 Nightingale `v9.4.0`） |
| | `obshub-categraf` | `${OBSHUB_TAG:-v0.3.17}`（同时打 `:v0.5.29`，Alpine 精简版，体积较官方 656 MB 缩减至 ~281 MB，省 ~375 MB） |
| **公共中间件镜像** | `mysql` / `redis` / `victoriametrics` | `8.4` / `7.4-alpine` / `v1.79.12` |
| | `jaegertracing/all-in-one` / `otel-collector-contrib` | `1.62.0` / `0.114.0` |
| | `elasticsearch` / `kafka` / `zookeeper` *(full)* | `8.5.3` / `2.13-2.8.1` / `3.9` |

### 2. GitHub Actions & GitLab CI/CD 自动构建
* **GitHub Actions**（[.github/workflows/docker-publish.yml](../.github/workflows/docker-publish.yml)）：推送 `main` 或打 `v*` Tag 时自动构建 `linux/amd64` + `linux/arm64` 多架构镜像并推送至 `ghcr.io/wulongzhizhi/`。
* **GitLab CI/CD**（[.gitlab-ci.yml](../.gitlab-ci.yml)）：在 GitLab `Settings -> CI/CD -> Variables` 配置 `CI_REGISTRY` / `CI_REGISTRY_USER` / `CI_REGISTRY_PASSWORD`（国内构建机可附加 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`），自动构建并推送上述 5 个镜像。

### 3. 触发构建与使用镜像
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
4. **Nightingale 首次启动数据库初始化慢 / 外部空库怎么建表**
   * 首次启动时 `obshub-mysql` 会初始化库表，`obshub-config-init` 会自动等待 MySQL 握手与 Redis 就绪，请等待约 20~30 秒；
   * 若切换为外部全新 MySQL/RDS，只需预先 `CREATE DATABASE <N9E_DB_NAME>;` 并授权，Nightingale v9 启动时会自动初始化全部 161 张表，无需手工导入 SQL。
5. **刚启动 15 秒内驾驶舱主机数据为空**
   * 内置 `obshub-self-categraf` 采集周期为 15 秒，加上 VictoriaMetrics 刷盘窗口，首次启动后约 **20~30 秒** 驾驶舱才会展示 `obshub-center` 的 CPU/内存指标，刷新页面即可看到。
