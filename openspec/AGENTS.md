# OpenSpec AI 协作与实施指南（ObsHub · 观澜）

本目录采用 **OpenSpec（`spec-driven` 规范驱动开发）** 管理 ObsHub 下一代演进方案（零门槛业务接入、链路自动指标化、场景化零代码告警与 AI 分级受控自愈）。

## 1. 目录结构

```text
openspec/
├── config.yaml                 # 项目架构上下文、安全红线与 OpenSpec 编写/执行规则
├── AGENTS.md                   # AI 编码助手协作规范（本文件）
├── specs/                      # 已归档的系统基线规格（Source of Truth）
└── changes/                    # 进行中的变更提案（Delta Specs）
    ├── archive/                # 已完成并归档的历史变更
    └── add-zero-code-onboarding-smart-alerting-and-self-healing/
        ├── .openspec.yaml      # 变更元数据与目标版本
        ├── proposal.md         # 变更提案（痛点、范围、能力清单、预期收益、边界）
        ├── design.md           # 技术架构设计（数据流、关键决策、安全熔断、兼容与回滚）
        ├── tasks.md            # 分阶段可独立验证的实施任务清单
        └── specs/              # 按能力域拆分的增量行为契约（SHALL/MUST + GIVEN/WHEN/THEN）
            ├── guided-service-onboarding/spec.md
            ├── trace-red-metrics-bridge/spec.md
            ├── contextual-zero-code-alerting/spec.md
            ├── ai-contextual-alert-diagnosis/spec.md
            └── graduated-alert-self-healing/spec.md
```

## 2. AI 助手工作流约束

1. **规划与评审阶段（Propose / Review）**：
   - 修改任何规格前必须先阅读 `openspec/config.yaml`。
   - 所有新增或变更的需求必须体现在 `changes/<change-id>/specs/<capability>/spec.md` 中，使用 `## ADDED Requirements` / `## MODIFIED Requirements` / `## REMOVED Requirements`，且每条 `Requirement` 必须包含 `SHALL`/`MUST` 与 `GIVEN`/`WHEN`/`THEN` 场景。
2. **编码实施阶段（Apply）**：
   - 严格按照 `tasks.md` 从上到下逐项推进，每完成一项先运行对应验证用例，通过后再勾选 `- [x]`。
   - **零侵入上游原则**：绝不 Fork 修改 `obshub-n9e`（Nightingale）内部源码；统一通过 `obshub-gateway`、`obshub-menu.js`、`obshub-log-engine` BFF、`otel-collector.yaml` 与 Nightingale 公开 HTTP API / 事件工作流 / 自愈脚本中心完成集成。
   - **安全第一原则**：所有路径采集、告警下发、LLM 诊断脱敏与 L2/L3 自愈执行必须通过 `specs/` 中定义的安全边界测试（路径防穿越、冷却锁、集群爆炸半径熔断锁、留证优先）。
3. **验收与归档阶段（Archive）**：
   - 全部任务验证通过后，将 `changes/<change-id>/specs/` 合并沉淀至顶层 `openspec/specs/`，并将变更目录移入 `changes/archive/YYYY-MM-DD-<change-id>/`。
