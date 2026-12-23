# 小白零基础保姆级部署指南

哪怕你之前没接触过监控系统，只要电脑或服务器上装好了 Docker，跟着下面的步骤 **3 分钟就能把 ObsHub 跑起来**。

---

## 一、先准备 Docker 环境（已安装可跳过）

先在终端运行下面这行命令检查环境：

```bash
docker --version && (docker compose version || docker-compose --version)
```

如果能正常打印版本号，说明环境已经 OK，直接跳到 **「二、3 条命令极简启动」**。

如果提示找不到 `docker`：
* **macOS（Intel / Apple Silicon）**：推荐安装 [OrbStack](https://orbstack.dev/) 或 [Docker Desktop](https://www.docker.com/products/docker-desktop/)，安装后打开软件即可。
* **Windows 10/11**：安装 [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/)（安装向导勾选 WSL2）。
* **Linux（Ubuntu / Debian / CentOS / Rocky）**：
  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo systemctl enable --now docker
  ```

> **机器配置参考**：
> - **默认内置版**（最推荐）：最低 **2 核 4G**，长期稳定建议 **4 核 4~8G**；
> - **全栈版（含 Kafka + ES）**：最低 **4 核 8G**，稳定运行建议 **8 核 16G**；
> - **已有外部数据库/中间件**：只需 **2 核 2~4G** 跑 ObsHub 控制台即可。
>
> 各中间件详细 CPU / 内存占用表见：[资源容量与中间件配置评估](deployment.md#一环境准备与资源容量评估)。

---

## 二、3 条命令极简启动（无需 `make`，无需手改配置）

打开终端，依次复制运行下面 3 条命令：

```bash
# 1. 下载代码
git clone https://github.com/wulongzhizhi/obshub.git

# 2. 进入部署目录
cd obshub/deploy

# 3. 拉取镜像并后台启动（支持 docker compose 或旧版 docker-compose）
docker compose pull && docker compose up -d
# 如果你用的是旧版命令：
# docker-compose pull && docker-compose up -d
```

> **如果拉取镜像较慢或你想直接用本地源码构建启动**：
> 可以直接运行 `docker compose up -d --build`（无需提前 `pull`）。

---

## 三、等待 20 秒，检查是否全部启动成功

运行下面这条命令查看容器状态：

```bash
docker compose ps
```

看到下面这个结果，就说明 **部署成功** 了：

| 容器名称 | 正常状态 | 作用说明（不用记，了解即可） |
| --- | --- | --- |
| `obshub-config-init` | **`Exited (0)`** | **正常现象！** 负责启动前生成配置文件，干完活自动退出 |
| `obshub-bootstrap` | **`Exited (0)`** | **正常现象！** 负责自动配置数据源和 SSL 告警规则，干完活自动退出 |
| `obshub-mysql` | `Up (healthy)` | 存账号、告警规则和看板 |
| `obshub-redis` | `Up (healthy)` | 存登录态缓存 |
| `obshub-victoriametrics` | `Up` | 存监控曲线指标 |
| `obshub-n9e` | `Up` | Nightingale 监控与告警核心 |
| `obshub-log-engine` | `Up (healthy)` | 日志管理与监控驾驶舱后端 |
| `obshub-ssl-monitor` | `Up (healthy)` | SSL 证书到期检查服务 |
| `obshub-otel-collector` | `Up` | 接收应用链路追踪数据 |
| `obshub-jaeger` | `Up` | 调用链瀑布图查询服务 |
| `obshub-self-categraf` | `Up` | 自动采集当前机器的 CPU / 内存 / 磁盘 |
| `obshub-gateway` | `Up (healthy)` | 统一网页入口（端口 `18090`） |

---

## 四、打开网页，3 分钟动手体验

1. **打开浏览器访问**：
   * 本机部署：`http://127.0.0.1:18090`
   * 云服务器部署：`http://你的服务器公网IP:18090`
2. **输入默认账号密码登录**：
   * 账号：`root`
   * 密码：`root.2020`（首次登录后建议在右上角修改密码）
3. **体验核心功能（v0.4.0 新增零门槛闭环）**：
   * **3 步零门槛接入业务**：点击左侧 **「快速接入 → 快速接入业务」**，只需填业务名与日志目录，自动建库/下发采集策略并实时探活确认首条日志与调用链。
   * **看监控驾驶舱**：点击左侧 **「监控驾驶舱 → 监控总屏」**，顶部环境切到 `全部`，你就能直接看到当前机器的 CPU、内存使用率。
   * **随处一键配告警 & AI 根因诊断**：在链路追踪、日志查询或告警页点「一键配告警」免手写 PromQL（自动拉取 24h 基线建议阈值）；在告警页可直接体验 **「AI 告警根因诊断」** 抽屉与 **「自愈中心 → 自愈战报与留证」**。
   * **一键造一条“真实报错链路 + 日志”来体验**：在 `obshub/deploy` 目录下执行：
     ```bash
     python3 scripts/demo.py
     ```
     然后去网页左侧点击：
     * **「日志管理 → 日志查询」**：能看到 `obshub-demo-api` 的 `INFO`、`WARN`、`ERROR` 日志；
     * **「链路追踪 → 调用链瀑布图」**：点开 `GET /api/orders/checkout` 报错链路，点击右侧 **「关联日志」**，会自动跳转到对应日志；
     * **「证书监控 → 证书管理」**：可以看到已自动添加的 `www.baidu.com:443` 证书到期监控，你也可以点右上角 **「+ 添加」** 输入任意网站域名体验！

---

## 五、按需修改配置（端口 / 密码）

默认情况下**不需要建 `.env` 文件**。如果你想改访问端口或数据库密码，只需在 `obshub/deploy` 目录下执行：

```bash
cp .env.example .env
```

用记事本或 `vi` 打开 `.env`，只关注下面这几个常用参数即可（其他保持默认）：

| 参数名 | 默认值 | 什么时候需要改 |
| --- | --- | --- |
| `OBSHUB_PORT` | `18090` | 本机 `18090` 端口被占用了，想改成比如 `8080` |
| `MYSQL_ROOT_PASSWORD` | `1234` | **正式环境使用建议改复杂密码**（如已启动过，需先删旧库再改） |
| `N9E_BRIDGE_SECRET` | `change-me-in-production` | **正式环境建议改成随机字符串** |
| `OBSHUB_REGISTRY` | `ghcr.io/wulongzhizhi` | 从公司内部 GitLab / Harbor 拉镜像时修改 |

修改保存后执行 `docker compose up -d` 即可生效。

---

## 六、防火墙端口清单（仅云服务器需要看）

如果你部署在阿里云 / 腾讯云 / 华为云等服务器上，记得在控制台 **安全组 / 防火墙** 放行：

| 端口 | 用途 | 谁需要放行 |
| --- | --- | --- |
| `18090` | ObsHub 网页控制台入口 | **必放**（浏览器访问用） |
| `8428` | VictoriaMetrics 指标接收 | 只有当你还要监控**其他服务器**时才放行 |
| `4317` / `4318` | OpenTelemetry 链路接收 | 只有当**其他服务器**的应用要发链路过来时才放行 |

---

## 七、小白急救箱（常见问题 FAQ）

1. **报错 `Bind for 0.0.0.0:18090 failed: port is already allocated`**
   * 说明 `18090` 端口被别的软件占用了。复制 `cp .env.example .env`，把里面的 `OBSHUB_PORT=18090` 改成 `OBSHUB_PORT=18091`，再重新 `docker compose up -d`。
2. **某个容器一直显示 `Restarting`，怎么看哪里错了？**
   * 运行 `docker compose logs --tail 50 容器名`（例如 `docker compose logs --tail 50 obshub-n9e`）就能看到具体报错原因。
3. **改了 `.env` 里的 `MYSQL_ROOT_PASSWORD` 之后报错连不上数据库？**
   * MySQL 第一次启动时已经把旧密码写进数据卷了。如果是测试环境想彻底重置重来，运行下面命令清空旧数据并重启：
     ```bash
     docker compose down -v
     docker compose up -d
     ```
     *(注意：`-v` 会清空测试数据，正式环境不要随便加 `-v`。)*
4. **想停止或卸载整个 ObsHub 怎么办？**
   * 仅停止容器（保留数据）：`cd obshub/deploy && docker compose down`
   * 停止并清理全部测试数据：`cd obshub/deploy && docker compose --profile full down -v`
5. **想接其他服务器进来监控怎么办？**
   * 继续看下一篇保姆教程：[被观测节点（Agent）接入指南](agent-guide.md)。
