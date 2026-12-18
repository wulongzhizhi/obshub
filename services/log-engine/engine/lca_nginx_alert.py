"""Map the v2.3.0 official Nginx recipe to the development console's alert engine."""
import json

PROFILE = "lca-v2.3.0-nginx"
SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_lca_nginx_rules(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id),
 rule_id INTEGER NOT NULL UNIQUE REFERENCES ops_rules(id));
"""
# Regex captures from the shipped parser are strings. Accept only three ASCII digits
# for a string status so SQLite cannot coerce malformed values such as "503abc".
STATUS_FILTER = """(SELECT ((typeof(v) IN ('integer','real')) OR
 (typeof(v)='text' AND v GLOB '[0-9][0-9][0-9]')) AND CAST(v AS REAL)>=500
 FROM (SELECT json_extract(e.fields_json,'$.status') AS v))"""


def install(db, sid, actor, store):
    import ops
    ops.require_admin(actor)
    ops.visible_object(db, "rdlog_stores", sid, actor)
    try:
        config = json.loads(store["ai_alert_config"])
    except (KeyError, TypeError, ValueError) as err:
        raise ops.Problem(400, "invalid_lca_nginx_alert_config") from err
    expected = {
        "error_threshold":20, "scan_interval_minutes":5, "silence_minutes":30,
        "keywords":[" 500 ", " 502 ", " 503 ", " 504 "], "notify_channels":[],
        "field_conditions":[{"field":"status", "logic_operator":"AND", "operator":">=", "value":"500"}],
    }
    if store.get("ai_alert_enabled") is not False or config != expected:
        raise ops.Problem(400, "unsupported_lca_nginx_alert_config")
    existing = db.execute("SELECT rule_id FROM ops_lca_nginx_rules WHERE store_id=?", (sid,)).fetchone()
    if existing:
        if ops.automation.auto(db, existing[0])["deleted"]:
            raise ops.Problem(409, "previously_installed_lca_nginx_rule_deleted")
        return existing[0]
    interval = config["scan_interval_minutes"]
    rule = ops.save_rule(db, {
        "store_id":sid, "name":"官方 Nginx Access · 错误告警", "level":"ANY", "enabled":False,
        "threshold":config["error_threshold"], "window_min":interval, "scan_interval_sec":interval*60,
        "silence_minutes":config["silence_minutes"],
    }, actor)
    rid = rule["id"]
    opts = ops.rule_options(db, rid)
    opts.pop("muted_until")
    opts.update(profile=PROFILE, keywords=config["keywords"], field_conditions=config["field_conditions"],
                error_count_comparison=">", keyword_count_above=5)
    db.execute("UPDATE ops_rule_options SET options=? WHERE rule_id=?", (json.dumps(opts), rid))
    db.execute("INSERT INTO ops_lca_nginx_rules(store_id,rule_id) VALUES(?,?)", (sid,rid))
    return rid


def hit_clause(db, rule, opts, clause, args):
    """Count distinct rows per trigger and return just the records responsible for an open alert."""
    in_scope = clause + " AND " + STATUS_FILTER
    errors = "e.level IN ('ERROR','FATAL')"
    keywords = "(" + " OR ".join("instr(e.message,?)>0" for _ in opts["keywords"]) + ")"
    counts = db.execute(f"""SELECT count(*) FILTER (WHERE {errors}), count(*) FILTER (WHERE {keywords})
        FROM rdlog_events e WHERE {in_scope}""", [*opts["keywords"], *args]).fetchone()
    groups = []
    matched_args = list(args)
    if counts[0] > rule["threshold"]:
        groups.append(errors)
    if counts[1] > opts["keyword_count_above"]:
        groups.append(keywords)
        matched_args.extend(opts["keywords"])
    if not groups:
        return None
    return in_scope + " AND (" + " OR ".join(groups) + ")", matched_args
