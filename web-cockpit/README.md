# ObsHub 自定义驾驶舱（Web Cockpit）预留目录

后续基于 `n9e/fe`（React 18 + TypeScript + Ant Design + ECharts）开发自定义大屏与多维驾驶舱时，将源码放置于此目录。

## 规划核心视图
1. **全局运行态势驾驶舱**：夜莺活跃告警 + 主机/采集器在线率 + 日志摄取速率 + SSL 证书即将到期预警；
2. **业务链路驾驶舱**：核心服务黄金指标（QPS/延迟/错误率）联动 YXL 关联时间线（`trace_id`）；
3. **聚合 BFF 缓存层**：统一通过 15~30s SWR/Redis 缓存汇聚 N9E、Log-Engine 与 SSL-Monitor 数据，避免大屏轮询打爆 ES。
