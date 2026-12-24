"""ObsHub AI Chat Session Archive & Delete Audit BFF module.

Version History:
  - v0.4.2 (2026-12-24): 新增 AI 会话归档与删除审计能力（OpenSpec: ai-session-archive-and-delete）。
    解决问题：
      1) 上游 Nightingale v9.4 AI 侧栏会话堆积缺少归档与删除入口，但严禁侵入修改上游源码；
      2) 在 obshub-log-engine 中维护轻量化双引擎表 `rd_ai_chat_archives`（支持 SQLite 与 MySQL），
         按登录用户名强隔离，支持「默认超过 30 条自动归档」「手动归档」「恢复并豁免自动归档」；
      3) 配合前端二次确认调用原生 `DELETE /api/n9e/assistant/chat/:chatId` 后，清理归档索引并落库审计
         `rd_ai_chat_delete_audit`，满足生产防误删与可追溯要求。
"""

from __future__ import annotations

import os
import time
import logdata

SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_ai_chat_archives(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'archived',
  reason TEXT NOT NULL DEFAULT 'manual',
  title_snapshot TEXT NOT NULL DEFAULT '',
  archived_at INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0,
  UNIQUE(username, chat_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_chat_archives_user_state ON rd_ai_chat_archives(username, state, archived_at DESC);

CREATE TABLE IF NOT EXISTS rd_ai_chat_delete_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  title_snapshot TEXT NOT NULL DEFAULT '',
  deleted_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ai_chat_del_audit_user ON rd_ai_chat_delete_audit(username, deleted_at DESC);
"""

MYSQL_SCHEMAS = (
    """
    CREATE TABLE IF NOT EXISTS rd_ai_chat_archives (
      id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      username VARCHAR(128) NOT NULL,
      chat_id VARCHAR(128) NOT NULL,
      state VARCHAR(16) NOT NULL DEFAULT 'archived',
      reason VARCHAR(32) NOT NULL DEFAULT 'manual',
      title_snapshot VARCHAR(255) NOT NULL DEFAULT '',
      archived_at BIGINT NOT NULL DEFAULT 0,
      updated_at BIGINT NOT NULL DEFAULT 0,
      UNIQUE KEY uk_ai_chat_user_id (username, chat_id),
      KEY idx_ai_chat_user_state (username, state, archived_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS rd_ai_chat_delete_audit (
      id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
      username VARCHAR(128) NOT NULL,
      chat_id VARCHAR(128) NOT NULL,
      title_snapshot VARCHAR(255) NOT NULL DEFAULT '',
      deleted_at BIGINT NOT NULL DEFAULT 0,
      KEY idx_ai_chat_del_user (username, deleted_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)

VALID_REASONS = {"manual", "auto_overflow"}


def _now() -> int:
    return int(time.time())


def get_active_chat_limit() -> int:
    raw = os.environ.get("OBSHUB_AI_ACTIVE_CHAT_LIMIT", "30").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 30
    return max(1, min(500, val))


def _require_username(actor: dict | None) -> str:
    username = str((actor or {}).get("username") or "").strip()
    if not username:
        logdata.fail("请先登录 ObsHub 后再管理 AI 会话归档", 401)
    return username[:128]


def _normalize_chat_id(raw) -> str:
    cid = str(raw or "").strip()
    if not cid or len(cid) > 128:
        logdata.fail("无效的 chat_id", 400)
    return cid


def _normalize_title(raw) -> str:
    return str(raw or "").strip()[:255]


def list_archives(db, actor: dict | None) -> dict:
    username = _require_username(actor)
    rows = db.execute(
        """SELECT chat_id, state, reason, title_snapshot, archived_at, updated_at
           FROM rd_ai_chat_archives
           WHERE username=?
           ORDER BY archived_at DESC, id DESC""",
        (username,),
    ).fetchall()
    archived: list[dict] = []
    exempt_ids: list[str] = []
    for r in rows:
        st = str(r["state"] or "archived")
        cid = str(r["chat_id"] or "")
        if st == "exempt":
            exempt_ids.append(cid)
        else:
            archived.append(
                {
                    "chat_id": cid,
                    "reason": str(r["reason"] or "manual"),
                    "title_snapshot": str(r["title_snapshot"] or ""),
                    "archived_at": int(r["archived_at"] or 0),
                    "updated_at": int(r["updated_at"] or 0),
                }
            )
    return {
        "default_limit": get_active_chat_limit(),
        "archived": archived,
        "exempt_ids": exempt_ids,
    }


def archive_chats(db, actor: dict | None, body: dict) -> dict:
    username = _require_username(actor)
    raw_items = body.get("items")
    if isinstance(raw_items, list):
        items = raw_items
    elif body.get("chat_id"):
        items = [body]
    else:
        logdata.fail("缺少待归档会话参数 items 或 chat_id", 400)

    if len(items) > 200:
        logdata.fail("单次批量归档最多支持 200 条会话", 400)

    now_ts = _now()
    affected = 0
    skipped_exempt = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = _normalize_chat_id(it.get("chat_id"))
        title = _normalize_title(it.get("title") or it.get("title_snapshot"))
        reason = str(it.get("reason") or "manual").strip().lower()
        if reason not in VALID_REASONS:
            reason = "manual"

        existing = db.execute(
            "SELECT id, state, title_snapshot, archived_at FROM rd_ai_chat_archives WHERE username=? AND chat_id=?",
            (username, cid),
        ).fetchone()
        if existing is not None:
            # Auto-overflow must NEVER override a user's explicit unarchive exemption
            if reason == "auto_overflow" and str(existing["state"] or "") == "exempt":
                skipped_exempt += 1
                continue
            keep_archived_at = int(existing["archived_at"] or 0) or now_ts
            new_title = title or str(existing["title_snapshot"] or "")
            db.execute(
                """UPDATE rd_ai_chat_archives
                   SET state='archived', reason=?, title_snapshot=?, archived_at=?, updated_at=?
                   WHERE id=?""",
                (reason, new_title, keep_archived_at, now_ts, int(existing["id"])),
            )
        else:
            db.execute(
                """INSERT INTO rd_ai_chat_archives(username, chat_id, state, reason, title_snapshot, archived_at, updated_at)
                   VALUES(?, ?, 'archived', ?, ?, ?, ?)""",
                (username, cid, reason, title, now_ts, now_ts),
            )
        affected += 1

    res = list_archives(db, actor)
    res["affected"] = affected
    res["skipped_exempt"] = skipped_exempt
    return res


def unarchive_chat(db, actor: dict | None, body: dict) -> dict:
    username = _require_username(actor)
    cid = _normalize_chat_id(body.get("chat_id"))
    title = _normalize_title(body.get("title") or body.get("title_snapshot"))
    now_ts = _now()

    existing = db.execute(
        "SELECT id, title_snapshot FROM rd_ai_chat_archives WHERE username=? AND chat_id=?",
        (username, cid),
    ).fetchone()
    if existing is not None:
        new_title = title or str(existing["title_snapshot"] or "")
        db.execute(
            "UPDATE rd_ai_chat_archives SET state='exempt', title_snapshot=?, updated_at=? WHERE id=?",
            (new_title, now_ts, int(existing["id"])),
        )
    else:
        db.execute(
            """INSERT INTO rd_ai_chat_archives(username, chat_id, state, reason, title_snapshot, archived_at, updated_at)
               VALUES(?, ?, 'exempt', 'manual', ?, 0, ?)""",
            (username, cid, title, now_ts),
        )
    res = list_archives(db, actor)
    res["unarchived_chat_id"] = cid
    return res


def purge_record(db, actor: dict | None, body: dict) -> dict:
    username = _require_username(actor)
    raw_items = body.get("items")
    if isinstance(raw_items, list):
        items = raw_items
    elif body.get("chat_id"):
        items = [body]
    else:
        logdata.fail("缺少待清理记录参数 chat_id 或 items", 400)

    now_ts = _now()
    purged: list[str] = []
    for it in items[:200]:
        if not isinstance(it, dict):
            continue
        cid = _normalize_chat_id(it.get("chat_id"))
        title = _normalize_title(it.get("title") or it.get("title_snapshot"))
        existing = db.execute(
            "SELECT title_snapshot FROM rd_ai_chat_archives WHERE username=? AND chat_id=?",
            (username, cid),
        ).fetchone()
        if existing is not None and not title:
            title = str(existing["title_snapshot"] or "")
        db.execute(
            "DELETE FROM rd_ai_chat_archives WHERE username=? AND chat_id=?",
            (username, cid),
        )
        db.execute(
            """INSERT INTO rd_ai_chat_delete_audit(username, chat_id, title_snapshot, deleted_at)
               VALUES(?, ?, ?, ?)""",
            (username, cid, title, now_ts),
        )
        purged.append(cid)

    res = list_archives(db, actor)
    res["purged"] = purged
    return res


def dispatch(db, method: str, path: str, qs: dict, body: dict, actor: dict | None):
    if method == "GET" and path == "/rd/ai/chat-archives":
        return (200, list_archives(db, actor))
    if method == "POST" and path == "/rd/ai/chat-archives/archive":
        return (200, archive_chats(db, actor, body if isinstance(body, dict) else {}))
    if method == "POST" and path == "/rd/ai/chat-archives/unarchive":
        return (200, unarchive_chat(db, actor, body if isinstance(body, dict) else {}))
    if method == "POST" and path == "/rd/ai/chat-archives/purge-record":
        return (200, purge_record(db, actor, body if isinstance(body, dict) else {}))
    return None
