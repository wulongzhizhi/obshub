#!/usr/bin/env python3
"""Idempotent bootstrapper for ObsHub AI custom Skills.

Version History:
  - v0.4.2 (2026-12-24): 新增 `obshub-product-guide` 全局产品导览 Skill。
    解决问题：
      1) 点击「快速了解 ObsHub」后上游内置 `doc-qa` Skill 仍检索夜莺文档并回复“夜莺 (n9e)”；
      2) 上游 `doc-qa` 多轮调用 `search_n9e_docs`/`verify_answer` 单次消耗 3,000~8,000 tokens，
         通过免工具调用的精简专属 Skill 将单次消耗降至 ~800~1,200 tokens，且对外口径统一为「ObsHub（观澜）」。

Usage:
  OBSHUB_N9E_URL=http://127.0.0.1:17000 OBSHUB_N9E_TOKEN=<bearer_jwt> python3 deploy/scripts/bootstrap_ai_skills.py
  # Or using admin credentials via env vars (never hardcode credentials in repo):
  OBSHUB_N9E_URL=http://127.0.0.1:17000 OBSHUB_ADMIN_USER=root OBSHUB_ADMIN_PASS=<pass> python3 deploy/scripts/bootstrap_ai_skills.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

SKILL_NAME = "obshub-product-guide"

SKILL_DESCRIPTION = (
    "ObsHub（观澜）统一可观测平台官方产品导览与能力介绍助手。"
    "当用户点击「快速了解 ObsHub」或询问 ObsHub / 观澜的核心功能、平台架构、模块组成、"
    "以及「你能帮我做什么」「一分钟介绍下平台」时优先使用本 Skill。"
    "无需调用任何外部文档检索工具，直接输出统一品牌口径的精炼中文回答。"
)

SKILL_INSTRUCTIONS = """# ObsHub（观澜）产品与 AI 助手快速导览规范

当用户询问 ObsHub / 观澜的产品介绍、核心功能或「你能帮我做什么」时，请严格遵守以下规则：

1. **统一品牌口径（强制）**：
   - 平台正式名称为 **ObsHub（观澜）**（简称 **ObsHub**），定位为「企业级一体化可观测与智能运维治理平台」。
   - **禁止**在产品介绍中将平台称为「夜莺」「夜莺 (n9e)」「Nightingale」，**禁止**输出「参考：夜莺官方简介」或外部夜莺文档链接。
   - 仅在用户明确询问采集器配置细节时，可提及底层兼容的开源生态组件（如 Categraf、Vector、OpenTelemetry、Prometheus/VictoriaMetrics）。
2. **零工具调用、低 Token 高信息密度输出（强制）**：
   - 回答本类产品导览问题时，**不要**调用 `search_n9e_docs`、`search_code` 或 `verify_answer` 等检索工具，直接基于下方平台事实作答，控制篇幅在 300~500 字内，结构清晰、重点突出。

## ObsHub（观澜）六大核心能力
- **监控驾驶舱**：统一监控总屏、业务监控（QPS/错误率/P95 黄金指标）、基础设施与中间件监控，实时掌握全局健康度。
- **日志管理与采集引擎**：支持日志库统一治理、毫秒级检索、解析模板、关联时间线与 Vector/Categraf 15 秒热下发采集。
- **分布式链路追踪**：基于 OpenTelemetry + Jaeger 调用链瀑布图，自动桥接生成服务级 RED 黄金指标并支持分环境检索。
- **SSL 证书监控与拨测**：自动巡检站点 HTTPS 证书有效期与 HTTP 可用性拨测，防止证书过期与业务静默不可达。
- **快速接入业务**：图形化 2 步向导，自动关联标准日志库、路径预检试跑、15 秒热下发采集与首条日志/调用链实时探活。
- **智能告警、ObsHub AI 与分级自愈**：零代码告警配额、右上角严重故障实时提醒、AI 多维根因诊断（指标+日志+链路）与留证优先的 L1/L2/L3 受控自愈。

## 我（ObsHub AI）能帮你做什么
- **查**：盘点活跃/历史告警、检索指标与日志、辅助编写 PromQL 或 SQL。
- **排**：分析仪表盘异常、定位告警未触发/通知未送达、排查采集节点或业务故障根因。
- **配**：一句话生成告警规则、配置静默/订阅与通知模板，指导业务快速接入。

结尾可给出 2~3 句实用试用示例，例如：
- 「帮我盘点最近 7 天触发最频繁的告警规则」
- 「当前有哪些严重告警事件？」
- 「帮我生成一条主机内存持续 5 分钟超过 85% 的告警规则」
"""


def _http_json(url: str, method: str = "GET", payload: dict | None = None, token: str = "") -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {body}") from exc


def _login_get_token(base_url: str, username: str, password: str) -> str:
    res = _http_json(
        f"{base_url}/api/n9e/auth/login",
        method="POST",
        payload={"username": username, "password": password},
    )
    dat = res.get("dat") or {}
    tok = str(dat.get("access_token") or "").strip()
    if not tok:
        raise RuntimeError(f"登录失败: {res}")
    return tok


def upsert_product_guide_skill(base_url: str, token: str) -> dict:
    base = base_url.rstrip("/")
    listed = _http_json(f"{base}/api/n9e/ai-skills", method="GET", token=token)
    skills = listed.get("dat") or []
    existing = next((s for s in skills if str(s.get("name") or "").strip() == SKILL_NAME), None)

    # n9e v9.4 requires non-empty user_group_ids when creating/updating a shared (private=0) Skill
    ug_ids: list[int] = []
    try:
        ugs = _http_json(f"{base}/api/n9e/user-groups?limit=100", method="GET", token=token)
        ug_ids = [int(g["id"]) for g in (ugs.get("dat") or []) if isinstance(g, dict) and g.get("id")]
    except Exception:
        ug_ids = []
    if not ug_ids:
        ug_ids = [1]

    payload = {
        "name": SKILL_NAME,
        "description": SKILL_DESCRIPTION,
        "instructions": SKILL_INSTRUCTIONS,
        "enabled": True,
        "private": 0,
        "user_group_ids": ug_ids,
    }
    if existing and int(existing.get("id") or 0) > 0:
        sid = int(existing["id"])
        res = _http_json(f"{base}/api/n9e/ai-skill/{sid}", method="PUT", payload=payload, token=token)
        return {"action": "updated", "id": sid, "name": SKILL_NAME, "response": res}

    res = _http_json(f"{base}/api/n9e/ai-skills", method="POST", payload=payload, token=token)
    return {"action": "created", "name": SKILL_NAME, "response": res}


def main() -> int:
    base_url = os.environ.get("OBSHUB_N9E_URL", "http://127.0.0.1:17000").strip().rstrip("/")
    token = os.environ.get("OBSHUB_N9E_TOKEN", "").strip()
    if not token:
        user = os.environ.get("OBSHUB_ADMIN_USER", "").strip()
        pwd = os.environ.get("OBSHUB_ADMIN_PASS", "").strip()
        if not (user and pwd):
            print("ERROR: set OBSHUB_N9E_TOKEN or OBSHUB_ADMIN_USER + OBSHUB_ADMIN_PASS", file=sys.stderr)
            return 2
        token = _login_get_token(base_url, user, pwd)
    result = upsert_product_guide_skill(base_url, token)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
