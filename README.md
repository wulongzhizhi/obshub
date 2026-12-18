# ObsHub（观澜 · 统一可观测与运维治理平台）

`ObsHub` 是融合 **Nightingale（指标/告警/AI）**、**YXL（日志管理与日志采集）**、**SSL 证书到期监控（域名探测 + 证书文件导入）** 以及未来 **自定义可视化驾驶舱（Cockpit）** 的一体化可观测平台。

## 核心能力域

| 能力域 | 底层引擎 | 核心能力 |
| --- | --- | --- |
| **监控、告警与 AI** | `Nightingale` | 指标查询、多数据源仪表盘、统一告警流水线、通知渠道、自愈与 AI Agent |
| **日志管理与日志采集** | `services/log-engine`（源自 `yxl-slim`） | 日志库、日志查询、Label Filters、关联时间线、配额死信、Vector/Categraf 采集下发、Grok 解析、Kafka 回执 |
| **SSL 证书到期监控** | `services/ssl-monitor`（吸收 `onetest` 思路并补齐导入） | ① **导入 `.pem/.crt` 证书文件或粘贴 PEM** 实时解析到期时间；② **添加域名 + 端口远程 TLS 探测**；③ 暴露 Prometheus `/metrics`（`obshub_ssl_cert_days_left`）直连夜莺告警 |
| **自定义驾驶舱（规划）** | `web-cockpit/` | 面向领导/运维大屏的聚合视图（指标 × 告警 × 日志速率 × 证书到期风险），支持一键下钻 |

## 目录结构

```text
obshub/
├── README.md
├── VERSION
├── Makefile
├── services/
│   ├── log-engine/         # YXL 瘦身版日志引擎（日志管理 9 页 + 日志采集 7 页）
│   ├── ssl-monitor/        # SSL 证书到期监控服务（PEM 导入 + 域名探测 + Prometheus 指标）
│   └── n9e-extension/      # 夜莺左侧原生菜单扩展（日志管理 / 日志采集 / SSL 证书监控）
├── web-cockpit/            # 后续自定义驾驶舱（React + ECharts）目录
└── deploy/
    ├── docker-compose.yaml # 全套融合栈一键编排
    ├── nginx-obshub.conf   # 统一网关与路由分发
    └── .env.example
```

## 快速启动

```bash
cd /Users/shiguang/Documents/vscode_workerspace/obshub
make up
# 访问统一入口：http://127.0.0.1:18080/landing（默认账号 root / root.2020）
```
