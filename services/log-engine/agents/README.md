# 采集 Agent

| 目录 | 构建与运行 |
| --- | --- |
| `guarded-file/` | 带回执的连续按批读取、轮转续读及多行解析。执行 `python3 agents/guarded-file/build.py` 生成 `agents/guarded-file/build/yxl-guarded-file-agent.pyz`。 |
| `remote-file/` | 独立文件采集与游标管理。执行 `python3 agents/remote-file/package.py` 生成 `agents/remote-file/build/yxl-remote-agent-v002.pyz`。 |
| `middleware/` | 独立中间件文件和 journal 采集。执行 `python3 -m zipapp agents/middleware -p '/usr/bin/env python3' -o /tmp/yxl-middleware-agent.pyz`。 |

采集端和服务端使用独立的运行状态目录。从管理端创建 Agent 和采集任务后，在采集主机填写身份、目标库、路径和 CA。身份与令牌放在仅运行用户可读的私有配置中。

- `remote-file` 与 `middleware` 提供 `--help`。使用各自的 `plan`、`init` 和 `status` 核对源路径与游标。
- `guarded-file` 用于已有 Agent 的接续。运行前挂载 `/handoff`，提供 `identity.json`、`mapping.json` 和现有 `offsets.sqlite3`，并为该进程授权读取映射中的源文件。映射需要与现网任务 ID、文件标识及成功回执一致。

## Linux systemd 部署

| 服务 | 新安装目录 | 目录中的程序 |
| --- | --- | --- |
| [`yxl-middleware-agent.service`](middleware/yxl-middleware-agent.service) 与 [`yxl-middleware-journal.service`](middleware/yxl-middleware-journal.service) | `/data/software/yxl-middleware-agent` | `release/yxl-middleware-agent.pyz`、`release/journal_spool.py` |
| [`yxl-remote-burst.service`](remote-file/yxl-remote-burst.service) | `/data/software/yxl-remote-burst` | `release/yxl-remote-agent-v002.pyz` |
| [`yxl-remote-agent.service`](../infra/remote-agent/yxl-remote-agent.service) | `/data/software/yxl-remote-agent` | `remote_agent.py` 及与其配套的同目录 `collector.py` |

## 已安装服务切换

沿用现有安装目录以及其中的 `etc` 和 `state`，使已有 Agent 身份、文件游标和 journal spool 的绝对路径继续匹配。根据对应关系把 YXL 程序放入原目录并保留回退所需的旧程序。

| 旧单元 | 对应的 YXL 单元 | 沿用的目录 |
| --- | --- | --- |
| `wuyz-middleware-agent.service`、`wuyz-middleware-journal.service` | `yxl-middleware-agent.service`、`yxl-middleware-journal.service` | `/data/software/wuyz-middleware-agent` |
| `wuyz-remote-burst.service` | `yxl-remote-burst.service` | `/data/software/wuyz-log-testv0.002-remote-agent` |
| `wuyz-remote-agent.service` | `yxl-remote-agent.service` | `/data/software/wuyz-log-testv0.001-agent` |

在每个 YXL 单元的 systemd drop-in 中指定现有目录。以下是中间件两个单元共用的配置示例。

```ini
[Service]
WorkingDirectory=/data/software/wuyz-middleware-agent
ReadWriteDirectories=
ReadWriteDirectories=/data/software/wuyz-middleware-agent/state
```

在维护窗口停用并停止旧单元。使用新程序在原目录执行 `status`，确认能读到已有游标，再让 systemd 重新加载单元并启动对应的 YXL 服务。中间件单元使用同一目录，并按现有采集配置启用 journal 单元。回退时先停止 YXL 单元，再启用对应旧单元。
