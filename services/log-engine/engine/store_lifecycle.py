import json

"""Empty-store removal and ID reservation shared by log store creation and deletion."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS rdlog_removed_stores(
 id INTEGER PRIMARY KEY,name TEXT NOT NULL,removed_at TEXT NOT NULL,removed_by INTEGER NOT NULL);
"""

LABELS = {
    "ops_tasks": "文件采集任务或其历史", "syslog_routes": "Syslog 路由",
    "rdlog_events": "日志事件", "ops_rules": "告警规则", "ops_incidents": "告警事件",
    "rdlog_saved": "保存的检索", "rdlog_boards": "看板", "rdlog_board_panels": "看板面板",
    "rdlog_exports": "导出记录", "rdlog_export_queue": "导出任务", "rdflow_outbox": "转存记录",
    "rdlog_usage": "摄取记录", "rdlog_kafka_intake_stores": "Kafka 直写启用记录", "rdflow_downloads": "有效下载", "ops_chat_visibility": "会话引用",
    "rdflow_full_stores": "完整消息转存配置", "rd_search_pilots": "检索切换配置",
    "rdlog_redacted_stores": "入库脱敏配置",
    "rdflow_snapshots": "索引快照", "rdflow_policy": "索引策略", "rdflow_restore_jobs": "索引恢复任务",
}
SETTINGS = {"rdlog_lifecycle", "rdlog_store_policy"}
# References embedded in serialized search specifications and lists of visible stores.
JSON_REFS = {
    ("rdlog_boards", "query_json"): "query", ("rdlog_saved", "query_json"): "query",
    ("rdlog_export_queue", "query_json"): "query", ("rdlog_board_panels", "panels_json"): "query",
    ("rdlog_exports", "store_ids"): "array", ("rdflow_downloads", "scopes"): "array",
}


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def references(value, sid, shape):
    if isinstance(value, list):
        return any(str(item) == sid for item in value) if shape == "array" else any(references(item, sid, shape) for item in value)
    if isinstance(value, dict) and shape == "query":
        return str(value.get("store_id")) == sid or any(references(item, sid, shape) for item in value.values())
    return False


def mysql_first_reference(db, sid):
    columns = db.execute_native("""
        SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA=DATABASE() ORDER BY CASE TABLE_NAME WHEN 'ops_tasks' THEN 0
          WHEN 'rdlog_events' THEN 1 WHEN 'syslog_routes' THEN 2 ELSE 3 END, TABLE_NAME
    """)
    for table, column in columns:
        if table in SETTINGS or table in ("rd_store_registry", "rd_ingest_store_policy"):
            continue
        t, c = quote(table), quote(column)
        shape = "array" if column == "store_ids" else JSON_REFS.get((table, column))
        if column in ("store_id", "sid", "source_store", "target_store"):
            exists = db.execute(f"SELECT 1 FROM {t} WHERE {c}=? LIMIT 1", (sid,)).fetchone()
        elif shape:
            where = " WHERE expires>unixepoch()" if table == "rdflow_downloads" else ""
            exists = any(references(json.loads(value), str(sid), shape)
                         for (value,) in db.execute(f"SELECT {c} FROM {t}" + where))
        else:
            continue
        if exists:
            return LABELS.get(table, "配置或历史记录（" + table + "）")
    return None


def first_reference(db, sid):
    if getattr(db, "dialect", None) == "mysql":
        return mysql_first_reference(db, sid)
    # Include newer module tables with a store reference, even when the column has no SQL FK.
    columns = db.execute("""
        SELECT m.name,p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p
        WHERE m.type='table' AND substr(m.name,1,7)<>'sqlite_' ORDER BY
          CASE m.name WHEN 'ops_tasks' THEN 0 WHEN 'rdlog_events' THEN 1
                      WHEN 'syslog_routes' THEN 2 ELSE 3 END, m.name
    """)
    for table, column in columns:
        if table in SETTINGS:
            continue
        t, c = quote(table), quote(column)
        if column in ("store_id", "sid", "source_store", "target_store"):
            sql = f"SELECT 1 FROM {t} WHERE {c}=? LIMIT 1"
        elif column == "store_ids" or JSON_REFS.get((table,column)) == "array":
            valid = "r.expires>unixepoch() AND" if table == "rdflow_downloads" else ""
            sql = f"SELECT 1 FROM {t} r,json_each(r.{c}) j WHERE {valid} CAST(j.value AS TEXT)=CAST(? AS TEXT) LIMIT 1"
        elif JSON_REFS.get((table,column)) == "query":
            sql = f"SELECT 1 FROM {t} r,json_tree(r.{c}) j WHERE j.key='store_id' AND CAST(j.atom AS TEXT)=CAST(? AS TEXT) LIMIT 1"
        else:
            continue
        if db.execute(sql, (sid,)).fetchone():
            return LABELS.get(table, "配置或历史记录（" + table + "）")
    return None


def remove_empty(db, actor, sid, confirmation):
    import logdata
    import runtime_mysql
    logdata.require_admin(actor)
    if actor.get("scope") != "all":
        logdata.fail("删除日志库需要全局管理权限",403)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if hasattr(db, "acquire_catalog_lock"):
        db.acquire_catalog_lock()
    row = logdata.visible_store(db,actor,sid)
    if confirmation != row["name"]:
        logdata.fail("请输入完整日志库名称确认删除")
    dependency = first_reference(db,row["id"])
    if dependency:
        logdata.fail("日志库仍关联"+dependency+"，已保留。",409)
    if row["key_hash"].startswith(runtime_mysql.MARKER):
        # Revoke this immutable incarnation first; retries of the same revocation are idempotent.
        runtime_mysql.set_enabled(db,row,False)
    for table in sorted(SETTINGS):
        db.execute("DELETE FROM "+table+" WHERE store_id=?", (row["id"],))
    db.execute("INSERT INTO rdlog_removed_stores VALUES (?,?,?,?)",
               (row["id"],row["name"],logdata.now(),actor["id"]))
    db.execute("DELETE FROM rdlog_stores WHERE id=?", (row["id"],))
    return {"deleted": True, "id": row["id"], "name": row["name"]}
