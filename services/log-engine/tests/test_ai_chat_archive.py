"""Unit tests for ObsHub AI Chat Session Archive & Delete Audit (v0.4.2)."""

from __future__ import annotations

import os
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import ai_chat_archive  # noqa: E402
import logdata  # noqa: E402


class TestAiChatArchive(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(ai_chat_archive.SCHEMA)
        self.alice = {"id": 1, "username": "alice", "role": "admin"}
        self.bob = {"id": 2, "username": "bob", "role": "member"}

    def tearDown(self):
        self.conn.close()

    def test_archive_unarchive_exempt_and_auto_overflow_protection(self):
        # 1. Default limit is 30
        old_env = os.environ.pop("OBSHUB_AI_ACTIVE_CHAT_LIMIT", None)
        try:
            init_state = ai_chat_archive.list_archives(self.conn, self.alice)
            self.assertEqual(init_state["default_limit"], 30)
            self.assertEqual(init_state["archived"], [])
            self.assertEqual(init_state["exempt_ids"], [])
        finally:
            if old_env is not None:
                os.environ["OBSHUB_AI_ACTIVE_CHAT_LIMIT"] = old_env

        # 2. Manual + auto_overflow batch archive
        res = ai_chat_archive.archive_chats(
            self.conn,
            self.alice,
            {
                "items": [
                    {"chat_id": "c-1", "title": "盘点告警规则", "reason": "manual"},
                    {"chat_id": "c-2", "title": "历史查询", "reason": "auto_overflow"},
                ]
            },
        )
        self.assertEqual(res["affected"], 2)
        self.assertEqual({x["chat_id"] for x in res["archived"]}, {"c-1", "c-2"})

        # 3. Unarchive marks session as exempt so auto_overflow will not re-archive it
        u_res = ai_chat_archive.unarchive_chat(self.conn, self.alice, {"chat_id": "c-2"})
        self.assertIn("c-2", u_res["exempt_ids"])
        self.assertEqual([x["chat_id"] for x in u_res["archived"]], ["c-1"])

        re_auto = ai_chat_archive.archive_chats(
            self.conn,
            self.alice,
            {"items": [{"chat_id": "c-2", "title": "历史查询", "reason": "auto_overflow"}]},
        )
        self.assertEqual(re_auto["skipped_exempt"], 1)
        self.assertIn("c-2", re_auto["exempt_ids"])

        # 4. Explicit manual archive DOES override exempt
        re_manual = ai_chat_archive.archive_chats(
            self.conn,
            self.alice,
            {"chat_id": "c-2", "title": "历史查询", "reason": "manual"},
        )
        self.assertEqual(re_manual["affected"], 1)
        self.assertNotIn("c-2", re_manual["exempt_ids"])
        self.assertEqual({x["chat_id"] for x in re_manual["archived"]}, {"c-1", "c-2"})

    def test_user_isolation_and_delete_audit(self):
        ai_chat_archive.archive_chats(self.conn, self.alice, {"chat_id": "shared-id", "title": "Alice私密会话"})
        bob_list = ai_chat_archive.list_archives(self.conn, self.bob)
        self.assertEqual(bob_list["archived"], [])

        # Unauthenticated rejected with 401
        with self.assertRaises(logdata.Problem) as ctx:
            ai_chat_archive.list_archives(self.conn, None)
        self.assertEqual(ctx.exception.status, 401)

        # Purge removes archive entry and writes delete audit log
        p_res = ai_chat_archive.purge_record(self.conn, self.alice, {"chat_id": "shared-id"})
        self.assertEqual(p_res["purged"], ["shared-id"])
        self.assertEqual(p_res["archived"], [])

        audit = self.conn.execute(
            "SELECT username, chat_id, title_snapshot, deleted_at FROM rd_ai_chat_delete_audit WHERE username='alice'"
        ).fetchall()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["chat_id"], "shared-id")
        self.assertEqual(audit[0]["title_snapshot"], "Alice私密会话")
        self.assertGreater(audit[0]["deleted_at"], 0)

    def test_mysql_ddl_syntax_well_formed(self):
        self.assertEqual(len(ai_chat_archive.MYSQL_SCHEMAS), 2)
        for ddl in ai_chat_archive.MYSQL_SCHEMAS:
            self.assertIn("ENGINE=InnoDB", ddl)
            self.assertIn("utf8mb4", ddl)


if __name__ == "__main__":
    unittest.main()
