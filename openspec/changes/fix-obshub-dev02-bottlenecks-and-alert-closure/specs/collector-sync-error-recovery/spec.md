# 规格增量：采集器同步自愈清错与低开销探测（collector-sync-error-recovery）

## ADDED Requirements

### Requirement: 节点采集同步成功恢复后 MUST 自动清除历史瞬时同步错误
节点同步守护进程 `services/log-engine/engine/tools/yxl_collector_sync.py` 在每轮执行 `GET /rd/collectors/sync` 成功后，MUST 清除此前因控制面短暂重启或网络抖动产生的瞬时同步异常（如 `sync error: ...`），即使远端返回的 `vector.revision` 与本地已应用的 `applied_v_rev` 一致；同时 MUST 保留真实的本地配置校验错误（如 `vector validate failed`）或 Categraf 重载错误，直到下一次新版本校验或重载成功后再清除。

#### Scenario: 控制面重启后恢复正常时假报错自动消退
- **GIVEN** 目标节点 `yxl-collector-sync` 在 `obshub-log-engine` 重启窗口期间请求 `/rd/collectors/sync` 失败，将 `v_err` 置为 `"sync error: <urlopen error [Errno 111] Connection refused>"` 并上报心跳
- **WHEN** 控制面恢复正常后下一轮（15s 内）`GET /rd/collectors/sync` 返回 `200 OK`，且服务端 `vector.revision` 与本地 `applied_v_rev` 相同
- **THEN** 同步器 MUST 将前序以 `"sync error:"` 开头的瞬时错误清为空字符串 `""`，并在同轮 `POST /rd/collectors/heartbeat` 中上报 `vector_error: ""`
- **AND** `/rd/collectors/overview` 与 `/rd/collectors/health-audit` 中该节点不再出现虚假的红灯 `vector_error` 告警

#### Scenario: 真正的 `vector validate` 语法错误在修复前不得被静默吞掉
- **GIVEN** 下发的新版 `vector.toml`（`v_rev = N`）在节点本地执行 `vector validate` 失败，`v_err` 被记录为校验错误详情且 `applied_v_rev` 保持旧版本
- **WHEN** 下一轮同步仍拉取到相同的错误配置（`v_rev == N` 且本地仍未应用成功）
- **THEN** 同步器 SHALL 保留校验错误详情并通过心跳继续上报，直至管理员修正配置使 `v_rev` 更新并验证通过

### Requirement: 节点守护进程版本探测 SHALL 避免高频重复拉起大型二进制子进程
`yxl_collector_sync.py` 对 Vector 与 Categraf 的版本号探测（`docker exec ... vector --version` 与 `categraf --version`）MUST 进行本地缓存，仅在进程启动首轮、容器/服务状态由 `offline` 恢复为 `online`、或距离上次版本探测超过 `600` 秒时执行一次，不得在每 `15` 秒心跳周期内无条件重复创建重型子进程。

#### Scenario: 稳态运行时每 15 秒心跳零高频 `--version` 子进程开销
- **GIVEN** `yxl-vector` 容器与 `categraf` systemd 服务均持续处于 `running` / `active` 状态且已缓存版本字符串
- **WHEN** `yxl-collector-sync` 进入常规 `15` 秒心跳与配置轮询周期
- **THEN** 当轮仅执行轻量的状态检查（`docker inspect` / `systemctl is-active`），不再拉起 `docker exec ... vector --version` 或 `/data/software/categraf/categraf --version`
- **AND** 当检测到 `yxl-vector` 或 `categraf` 发生重启或状态切换时，自动刷新缓存版本号
