# Changelog · ObsHub（观澜）

所有重要功能融合、界面优化与架构演进均记录于此文件。

## [v0.2.6] - 2026-12-18

### 日志查询极简高性能优化（仅 ~25 行核心改动）
- **解除 MySQL 模式全局 `DB_LOCK` 串行阻塞**（`services/log-engine/app.py`）：外部 RDS MySQL 模式放开并发查询，前端 `search` / `histogram` / `fields` / `label-values` 真正并行执行，不再排队互锁（本地 SQLite 仍保持线程安全锁）。
- **ES 按查询时间范围精准裁剪日期索引**（`services/log-engine/engine/pilot_search.py`）：14 天内查询自动收缩为命中的 `YYYY-MM-DD` 索引列表，避免跨历史日期分片扇出。
- **单字段 `ts` BKD 树剪枝排序**（`services/log-engine/engine/pilot_search.py`）：移除冗余二级 `id` 排序，千万级单分片下显著降低 ES 排序扫描耗时。

## [v0.2.5] - 2026-12-18

### 日志/采集零白屏秒切与性能全面提速
- **iframe 内 SPA 路由直切（消灭 16 个子菜单切换白屏）**（`services/n9e-extension/obshub-menu.js` + `services/log-engine/static/app.js`）：
  - `log-engine` 暴露 `window.obshubNavigate(href)`，在「日志管理（9 页）」与「日志采集（7 页）」间切换时不再重建 iframe，直接通过 `history.pushState` + `showPage()` 瞬时切页（< 50ms）；
  - 双 iframe 保活（Keep-Alive）：日志 SPA 与「证书管理」各自独立保活，从告警/证书页面切回日志查询时保留原有查询结果与滚动位置；
  - 登录后利用浏览器空闲时间（`requestIdleCallback`）静默预热日志 iframe，并在首次冷启动时展示纤细夜莺紫顶部进度条。
- **Nginx 网关开启 Gzip 压缩**（`deploy/nginx-dev02.conf`）：
  - 对 JS/CSS/JSON/SVG 启用 `gzip on`（5 级压缩），首次公网传输体积压减 ~75%+；`/obshub-menu.js` 附加 `?v=0.2.5` 防缓存。
- **证书管理「刷新列表」加载反馈**（`services/ssl-monitor/console.html`）：点击刷新显示「刷新中...」状态、`cache: "no-store"` 强拉最新数据并弹出条数提示。

## [v0.2.4] - 2026-12-18

### 证书管理防重复与节点同步接管准备
- **证书管理去重、续签友好与单行检测**（`services/ssl-monitor/app.py`、`console.html`）：
  - 域名入库前统一归一化（去空格、转小写、自动剥离 `https://` 与路径、支持直接粘贴 `domain:port`）；
  - 为 `ssl_certs` 建立 `UNIQUE(source, domain, port)` 唯一索引，启动时自动清理历史重复记录（保留最新一条），同时彻底消除 Prometheus `/metrics` 重复标签样本隐患；
  - 重复探测相同域名返回 `409 Conflict` 明确提示；导入证书时同序列号拦截防重、同域名新序列号（续签）自动覆盖更新；
  - 列表每行新增「检测」按钮一键即时刷新证书有效期，并精简与名称完全重复的副标题显示。
- **放行节点采集同步机器接口**（`services/log-engine/app.py`）：
  - 在 `AGENT_OPEN` 白名单新增 `/rd/collectors/agent-sync.py`、`/rd/collectors/heartbeat`、`/rd/collectors/sync`（走节点接入令牌鉴权），支持后续停掉旧 YXL 后直接由 ObsHub `:17000` 接管全部节点同步。

## [v0.2.3] - 2026-12-18

### 全站浅色/深色主题加固与弹窗表格体验修复
- **彻底堵死 `body:has(.shell)` 深色兜底对 `<dialog>` 与 `#toast` 的样式击穿**（`services/log-engine/yxl_embed.css`）：
  - 修复弹窗与全站表头 `th` 浅色下发黑与竖排折行问题（改为浅灰 `#f7f7f9` + 深灰字 `#4b5563` + `white-space: nowrap`）；
  - 修复可点击表格行 `tr.selectable:hover` 浅色下黑底黑字问题（改为淡夜莺紫 `#f3eefc` + 深色字 `#181c25`）；
  - 统一校准浅色/深色模式下弹窗表单控件、`.error` 错误提示、`#toast` 胶囊提示、`.alert-severity` 级别标签与 `.op-badge.on` 在线状态徽章。
- **日志详情抽屉与关联日志弹窗排版修复**（`static/app.js` + `yxl_embed.css`）：
  - 修复日志详情抽屉顶部操作条与第一行 `编号` 重叠挤压，统一为 32px 紧凑单行工具栏 + 底部分割线；
  - 「关联日志」弹窗升级为 `min(1060px, 94vw)` 宽弹窗并支持表格横向平滑滚动。
- **静态资源版本更新**：`index.html` 静态资源版本号升级至 `?v=0.2.3`。

## [v0.2.2] - 2026-12-18

### 全局弹窗/抽屉交互与配置预览优化
- **日志详情升级为右侧滑出抽屉（Drawer）**（`static/app.js` + `yxl_embed.css`）：
  - 「日志详情」「原始日志」改为右侧滑出抽屉（`min(780px, 58vw)` 全高 `100vh`），查看详情时左侧日志列表保持可见；
  - 全局弹窗统一重构为 **固定吸顶头部（`.modal-head`）+ 独立滚动内容区（`.modal-scroll`）**，滚动长内容时右上角 `✕ 关闭` 按钮永不滚出视野且不折行；
  - 非表单类预览/详情弹窗支持**点击灰色遮罩空白处直接关闭** + `ESC` 键关闭。
- **Vector / Categraf 配置预览与节点接入命令全面修复**（`static/operations-workspace.js`）：
  - 移除 3 处内联硬编码 `background:#0d1624`，浅色/深色主题下代码块对比度清晰统一；
  - 拓宽全局弹窗至 `min(860px, 92vw)`，新增**「一键复制」**按钮（兼容 HTTP 与 HTTPS 环境剪贴板复制）与柔和信息提示条。
- **静态资源防缓存**（`static/index.html`）：为 `yxl-embed.css`、`app.js`、`operations-workspace.js` 增加 `?v=0.2.2` 版本号参数，发版后普通刷新即可立即生效。

## [v0.2.1] - 2026-12-18

### 线上问题修复与体验提升
- **修复浅色模式下日志详情「黑底黑字」问题**（`services/log-engine/yxl_embed.css`）：
  - 将详情弹窗与表格内的 `<pre>` 结构化 JSON 代码块改为浅灰底 `#f6f7f9` + 深灰字 `#181c25` + 细边框 `#e2e2e4`；
  - 将日志列表展开区（`.lq-result-detail` / `.lq-result-values`）统一适配为浅灰卡片 `#f9f9fb` + 夜莺紫字段名 `#5720b6` + 深色字段值 `#181c25`；
  - 详情弹窗顶部操作栏设为 `sticky` 吸顶，避免长日志滚动后丢失操作按钮；
  - 同步校准深色模式下 `<pre>` 与展开区的对比度与层级。
- **支持 `dev02-hz` 生产/测试环境复用部署**（`deploy/docker-compose.dev02.yaml`、`deploy/nginx-dev02.conf`）：
  - `log-engine` 支持通过 `RD_ROLES_CONFIG` 直连既有 RDS MySQL（`yxl_db`）+ ES 8.5.3 + Kafka；
  - `ssl-monitor` 补齐夜莺 JWT 登录态鉴权。

## [v0.2.0] - 2026-12-18

### 新增与融合
- **独立自包含 Monorepo**：将合并后的 `log-engine` 全量源码与夜莺初始化 SQL（`deploy/initsql/`）完整收敛至 `obshub/`，消除所有外部路径依赖。
- **SSL 证书管理微服务（`services/ssl-monitor`）**：
  - 菜单更名为「证书监控 → 证书管理」，主界面精简为 4 张统计卡 + 带搜索/状态筛选的证书清单；
  - 右上角新增「+ 添加」统一弹窗，支持 **添加域名（远程 TLS 探测）** 与 **导入证书（`.pem/.crt` 文件上传或粘贴）** 一键切换；
  - 原生暴露 Prometheus 指标 `obshub_ssl_cert_days_left`，支持夜莺告警引擎直接配置到期告警。

### 前端体验与主题优化
- **夜莺原版双主题全量适配（`yxl_embed.css` + `obshub-menu.js`）**：
  - 「日志管理（9 页）」、「日志采集（7 页）」与「证书管理」均自动跟随夜莺原版浅色（`#f7f7f8` / `#6c53b1`）与深色（`#0c0c0e` / `#9470ff`）主题实时切换，首屏同步注入无闪烁。
- **日志查询界面深度瘦身与新手友好化（`services/log-engine/static/app.js`）**：
  - **2 行紧凑工具栏**：顶部 5 行压缩为第 1 行（固定宽日志库 + 级别 + 标签芯片 + 重置）与第 2 行（自适应关键词框 + 三合一时间选择器 + 查询主按钮 + `更多 ▾` 下拉菜单）；
  - **1 行极简摘要条**：将 4 张占高 ~100px 的 KPI 大卡片压成 1 行 38px 摘要条，显著扩大首屏日志列表可视面积；
  - **全中文筛选条件**：默认仅展示 `服务名称`（`service_name`），维度下拉汉化为「服务名称 / 服务器节点 / 运行环境 / 日志类型 / 采集器」，运算符汉化为「等于 / 不等于 / 前缀匹配」；
  - **三合一滚轮时间选择器**：合并开始时间、结束时间与快捷范围为 `🕒 最近 15 分钟 ▾` 按钮，浮层左侧提供快捷范围（新增「今天 / 昨天」），右侧提供开始/结束切换卡 + 日历选择 +「此刻」按钮 + 时/分/秒三列可滚动选时面板；
  - **精细化 UI 修复**：修复浅色模式下候选下拉框深底残留、关键词框拼缝黑角、Label 芯片多重边框挤压与窄屏溢出问题。

---

## [v0.1.0] - 2026-12-18

### 初始融合架构
- 建立 `ObsHub`（观澜）统一可观测平台项目骨架（`Nightingale` + `YXL-Slim` + `SSL-Monitor` + `Nginx 统一网关`）。
- 实现夜莺原生左侧菜单栏无侵入挂载「日志管理（9 页）」与「日志采集（7 页）」。
- 打通夜莺 JWT 单点免登（`n9e_bridge/auth.py`）与 `BusiGroup` 业务组数据范围隔离，彻底消除 `yxl` 二次登录框。
- 完成本地 Docker Compose 一键部署编排（默认暴露 `18090` 端口）。
