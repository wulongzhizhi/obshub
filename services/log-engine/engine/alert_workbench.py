"""Paginated alert lists and personal, reversible history archiving."""
import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS rd_rule_created(rule_id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS rd_capture_rule_created AFTER INSERT ON ops_rules BEGIN
  INSERT INTO rd_rule_created VALUES(NEW.id,unixepoch());
END;
CREATE TABLE IF NOT EXISTS rd_alert_archives(
  user_id INTEGER NOT NULL, kind TEXT NOT NULL, event_id INTEGER NOT NULL,
  PRIMARY KEY(user_id,kind,event_id));
"""


def install_mysql(db):
    if db.execute_native("""SELECT 1 FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()
            AND TRIGGER_NAME='rd_capture_rule_created'""").fetchone() is None:
        db.execute_native("""CREATE TRIGGER rd_capture_rule_created AFTER INSERT ON ops_rules
            FOR EACH ROW INSERT INTO rd_rule_created(rule_id,created_at) VALUES(NEW.id,UNIX_TIMESTAMP())""")


def _page(db, source, args, query, order):
    import ops
    size = ops.integer(query, "limit", 1, 100, 20)
    offset = ops.integer(query, "offset", 0, default=0)
    total = db.execute("SELECT count(*) FROM (" + source + ") AS page_rows", args).fetchone()[0]
    items = ops.rows(db, source + " ORDER BY " + order + " LIMIT ? OFFSET ?", [*args, size, offset])
    return {"items": items, "total": total}


def rules(db, query, actor):
    import ops
    scope, args = ops.scope(actor, "s")
    statement = """SELECT r.*,s.name AS store_name,c.created_at FROM ops_rules r
      JOIN rdlog_stores s ON s.id=r.store_id LEFT JOIN rd_rule_created c ON c.rule_id=r.id
      LEFT JOIN ops_rule_auto t ON t.rule_id=r.id WHERE coalesce(t.deleted,0)=0 AND """ + scope
    needle = str(query.get("q", "")).strip()[:256]
    if needle:
        statement += " AND (instr(lower(r.name),lower(?))>0 OR instr(lower(s.name),lower(?))>0)"
        args.extend((needle, needle))
    result = _page(db, statement, args, query, "r.id DESC")
    ids = [row["id"] for row in result["items"]]
    marks = ",".join("?" * len(ids))
    autos = ({row["rule_id"]: row for row in ops.rows(
        db, "SELECT rule_id,scan_interval_sec,severity,skill,agent_id,saved_search_id,ai_before_skill,deleted "
        "FROM ops_rule_auto WHERE rule_id IN (" + marks + ")", ids)} if ids else {})
    options = ({row["rule_id"]: row for row in ops.rows(
        db, "SELECT rule_id,options,muted_until FROM ops_rule_options WHERE rule_id IN (" + marks + ")", ids)}
        if ids else {})
    channels = {}
    if ids:
        for rule_id, channel_id in db.execute(
                "SELECT rule_id,channel_id FROM ops_rule_channels WHERE rule_id IN (" + marks + ") "
                "ORDER BY rule_id,channel_id", ids):
            channels.setdefault(rule_id, []).append(channel_id)
    for row in result["items"]:
        mark = autos.get(row["id"])
        row.update({key: value for key, value in mark.items() if key != "rule_id"}
                   if mark else dict(ops.automation.DEFAULT_AUTO))
        option = options.get(row["id"])
        row.update({**ops.DEFAULT_RULE, **json.loads(option["options"]), "muted_until": option["muted_until"]}
                   if option else {**ops.DEFAULT_RULE, "muted_until": 0})
        row["channel_ids"] = channels.get(row["id"], [])
    return result


def history(db, query, actor, allow_agents):
    import ops
    scope, args = ops.scope(actor, "s")
    length = "JSON_LENGTH" if getattr(db, "dialect", None) == "mysql" else "json_array_length"
    source = f"""SELECT 'rule' AS kind,i.id,i.opened_at,i.store_id,s.name AS source,
        coalesce(json_extract(v.evidence,'$.rule.severity'),a.severity,'warning') AS severity,
        coalesce(json_extract(v.evidence,'$.rule.name'),r.name) AS rule_name,i.hits,i.state,
        i.rule_id,NULL AS last_seen,NULL AS threshold_sec,NULL AS closed_at,
        coalesce({length}(v.evidence,'$.samples'),0)>0 AS has_samples
        FROM ops_incidents i JOIN rdlog_stores s ON i.store_id=s.id
        JOIN ops_rules r ON i.rule_id=r.id LEFT JOIN ops_evidence v ON v.incident_id=i.id
        LEFT JOIN ops_rule_auto a ON a.rule_id=r.id WHERE """ + scope
    if allow_agents:
        scope, extra = ops.scope(actor, "g")
        source += """ UNION ALL SELECT 'agent',o.id,o.opened_at,NULL,g.name,'warning',NULL,NULL,
            CASE WHEN o.closed_at IS NULL THEN 'open' ELSE 'resolved' END,
            NULL,o.last_seen,o.threshold_sec,o.closed_at,0 FROM ops_agent_outages o
            JOIN ops_agents g ON g.id=o.agent_id WHERE """ + scope
        args.extend(extra)
    statement = "SELECT e.* FROM (" + source + """) e LEFT JOIN rd_alert_archives h ON
        h.user_id=? AND h.kind=e.kind AND h.event_id=e.id WHERE h.user_id IS """
    args.append(actor["id"])
    statement += "NOT NULL" if query.get("archived") == "1" else "NULL"
    if query.get("store_id") == "agent":
        statement += " AND e.kind='agent'"
    elif query.get("store_id"):
        sid = ops.integer(query, "store_id")
        ops.visible_object(db, "rdlog_stores", sid, actor)
        statement += " AND e.store_id=?"
        args.append(sid)
    if query.get("severity"):
        statement += " AND e.severity=?"
        args.append(ops.choice(query, "severity", ("info", "warning", "critical")))
    return _page(db, statement, args, query, "e.opened_at DESC,e.kind,e.id DESC")


def archive(db, body, actor, allow_agents):
    import ops
    from ops import Problem
    entries = body.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise Problem(400, "invalid_entries")
    values = []
    for item in entries:
        if not isinstance(item, dict):
            raise Problem(400, "invalid_entry")
        kind = ops.choice(item, "kind", ("rule", "agent"))
        event_id = ops.integer(item, "id")
        if kind == "agent":
            if not allow_agents:
                raise Problem(403, "agent_history_forbidden")
            agent = ops.one(db, "SELECT agent_id FROM ops_agent_outages WHERE id=?", [event_id])
            ops.visible_object(db, "ops_agents", agent["agent_id"], actor)
        else:
            incident = ops.one(db, "SELECT store_id FROM ops_incidents WHERE id=?", [event_id])
            ops.visible_object(db, "rdlog_stores", incident["store_id"], actor)
        values.append((actor["id"], kind, event_id))
    if body["action"] == "archive":
        db.executemany("INSERT OR IGNORE INTO rd_alert_archives VALUES(?,?,?)", values)
    else:
        db.executemany("DELETE FROM rd_alert_archives WHERE user_id=? AND kind=? AND event_id=?", values)
    return {"ok": True}
