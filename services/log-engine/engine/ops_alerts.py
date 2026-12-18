"""Rule automation and the isolated Nginx approval exercise."""
import json
import os
from pathlib import Path
import time

SCHEMA="""
CREATE TABLE IF NOT EXISTS ops_work_queue(job_key TEXT PRIMARY KEY,kind TEXT,payload TEXT,state TEXT,lease INTEGER);
CREATE TABLE IF NOT EXISTS ops_dispatch_lease(category TEXT,delivery_id INTEGER,expires INTEGER,PRIMARY KEY(category,delivery_id));
CREATE TABLE IF NOT EXISTS ops_rule_auto(rule_id INTEGER PRIMARY KEY,scan_interval_sec INTEGER NOT NULL,
 severity TEXT NOT NULL,skill TEXT NOT NULL,agent_id INTEGER,saved_search_id INTEGER,ai_before_skill INTEGER NOT NULL,deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops_auto_runs(incident_id INTEGER PRIMARY KEY,rule_id INTEGER,skill TEXT,status TEXT,elapsed_ms REAL,run_id INTEGER,diagnosis TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS ops_rule_tests(id INTEGER PRIMARY KEY,rule_id INTEGER,channel_id INTEGER,ts INTEGER,kind TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS ops_report_channel(schedule_id INTEGER PRIMARY KEY,channel_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ops_report_inbox(id INTEGER PRIMARY KEY,schedule_id INTEGER,channel_id INTEGER,report_id INTEGER,ts INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS ops_nginx_changes(id INTEGER PRIMARY KEY,owner_id INTEGER,department TEXT,ip TEXT,state TEXT,requested_at INTEGER,approver TEXT DEFAULT '',updated_at INTEGER);
CREATE TABLE IF NOT EXISTS ops_nginx_history(id INTEGER PRIMARY KEY,change_id INTEGER,ts INTEGER,actor TEXT,action TEXT);
"""
FIXTURE_IP="172.30.239.3"
DEFAULT_AUTO={"scan_interval_sec":15,"severity":"warning","skill":"","agent_id":None,
              "saved_search_id":None,"ai_before_skill":0,"deleted":0}


def install_mysql(db):
    if db.execute_native("""SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
            AND TABLE_NAME='ops_work_queue' AND COLUMN_NAME='queue_position'""").fetchone() is None:
        db.execute_native("""ALTER TABLE ops_work_queue ADD COLUMN queue_position BIGINT NOT NULL
            AUTO_INCREMENT, ADD UNIQUE INDEX ops_queue_position (queue_position)""")


def auto(db,rid):
    import ops
    found=ops.rows(db,"SELECT scan_interval_sec,severity,skill,agent_id,saved_search_id,ai_before_skill,deleted FROM ops_rule_auto WHERE rule_id=?",[rid])
    return found[0] if found else dict(DEFAULT_AUTO)
def save_auto(db,rid,actor,b):
    import ops
    scan=ops.integer(b,"scan_interval_sec",15,86400,15)
    sev=ops.choice(b,"severity",("info","warning","critical"),"warning")
    skill=b.get("skill","") or ""
    if skill and skill not in ops.capabilities():raise ops.Problem(400,"unknown_readonly_skill")
    aid=ops.integer(b,"agent_id") if b.get("agent_id") else None
    if aid:ops.visible_object(db,"ops_agents",aid,actor)
    saved=ops.integer(b,"saved_search_id") if b.get("saved_search_id") else None
    if saved:
        spec=json.loads(ops.one(db,"SELECT query_json FROM rdlog_saved WHERE id=? AND owner_id=?",(saved,actor["id"]))["query_json"])
        if spec.get("store_id") and int(spec["store_id"])!=int(b["store_id"]):raise ops.Problem(400,"search_store_mismatch")
    ai=b.get("ai_before_skill") is True
    if ai and not skill:raise ops.Problem(400,"read_only_skill_required")
    db.execute("INSERT OR REPLACE INTO ops_rule_auto VALUES(?,?,?,?,?,?,?,0)",(rid,scan,sev,skill,aid,saved,int(ai)))

def rule_action(db,actor,b,now):
    import ops
    rid=ops.integer(b,"id");r=ops.one(db,"SELECT store_id FROM ops_rules WHERE id=?",[rid])
    ops.visible_object(db,"rdlog_stores",r["store_id"],actor)
    if auto(db,rid)["deleted"]:raise ops.Problem(404,"rule_deleted")
    if b["action"]=="delete":
        db.execute("UPDATE ops_rules SET enabled=0 WHERE id=?",[rid])
        db.execute("INSERT INTO ops_rule_auto VALUES(?,15,'warning','',NULL,NULL,0,1) ON CONFLICT(rule_id) DO UPDATE SET deleted=1",[rid])
        return {"id":rid,"deleted":True}
    channels=ops.rows(db,"SELECT c.id,c.kind FROM ops_rule_channels m JOIN ops_channels c ON c.id=m.channel_id WHERE m.rule_id=?",[rid])
    if not channels:channels=[{"id":None,"kind":"inbox"}]
    received=[]
    for c in channels:
        if c["kind"]!="inbox":continue
        num=db.execute("INSERT INTO ops_rule_tests(rule_id,channel_id,ts,kind,status) VALUES(?,?,?,?,?)",(rid,c["id"],now,"inbox","received")).lastrowid
        received.append(num)
    if not received:raise ops.Problem(409,"test_requires_inbox_channel")
    return {"id":rid,"kind":"manual_rule_test","receipt_ids":received}

def search_conditions(db,r,policy):
    import ops,logdata
    if not policy["saved_search_id"]:return "",[]
    ctx=ops.job_owner(db,r["owner_id"])
    rec=ops.rows(db,"SELECT query_json FROM rdlog_saved WHERE id=? AND owner_id=?",[policy["saved_search_id"],ctx["id"]])
    if not rec:return " AND 0",[]
    try:scope,args=logdata.where_query(db,ctx,json.loads(rec[0]["query_json"]))
    except logdata.Problem:return " AND 0",[]
    return " AND e.id IN (SELECT e.id"+scope+")",args

def trigger(db,incident,rule,policy,evidence,now):
    import ops
    skill=policy["skill"]
    if not skill or ops.rows(db,"SELECT 1 FROM ops_auto_runs WHERE incident_id=?",[incident]):return
    actor=ops.job_owner(db,rule["owner_id"]);beg=time.monotonic();summary="";rid=None
    try:
        source="rule"
        if policy["ai_before_skill"]:
            cfg=ops.model_settings(db)
            if cfg["provider"]!="ollama" or not cfg["enabled"]:raise ops.Problem(503,"local_model_required")
            data={"rule":rule["name"],"incident":incident,"hits":evidence["hits"],"samples":evidence["samples"][:2]}
            if getattr(db, "in_transaction", False):
                db.commit()
            summary=ops.model_answer(db,"请根据这份只读告警证据写一句诊断。\n"+json.dumps(data,ensure_ascii=False))
            source="ai-alert"
        result=ops.run_skill(db,actor,skill,source,now,policy["agent_id"])
        rid=result["id"];status="success";detail="configured read-only skill completed"
    except ops.Problem as err:status="failed";detail=err.code
    elapsed=round((time.monotonic()-beg)*1000,2)
    db.execute("INSERT INTO ops_auto_runs VALUES(?,?,?,?,?,?,?,?)",(incident,rule["id"],skill,status,elapsed,rid,summary,detail))
    db.execute("INSERT INTO ops_incident_events(incident_id,ts,actor,action,detail) VALUES(?,?,'scheduler','skill',?)",(incident,now,skill+": "+status))
    import lca_audit_logs
    lca_audit_logs.update_alert_diagnosis(
        db,
        source_id=incident,
        root_cause=summary or None,
        resolution=f"自动执行运维技能 `{skill}`：{status}（{detail}，耗时 {elapsed} ms）",
        ts=now,
    )

def bulletin(db,schedule,report,now):
    cur=db.execute("""SELECT c.id FROM ops_report_channel m JOIN ops_channels c ON c.id=m.channel_id
      WHERE m.schedule_id=? AND c.kind='inbox'""",(schedule["id"],)).fetchone()
    if cur:db.execute("INSERT INTO ops_report_inbox(schedule_id,channel_id,report_id,ts,status) VALUES(?,?,?,?,?)",(schedule["id"],cur[0],report["id"],now,"received"))

def nginx(db,actor,method,b,now):
    import ops
    if method=="GET":
        acl,args=ops.scope(actor,"c")
        records=ops.rows(db,"SELECT c.* FROM ops_nginx_changes c WHERE "+acl+" ORDER BY id DESC LIMIT 200",args)
        for r in records:r["history"]=ops.rows(db,"SELECT ts,actor,action FROM ops_nginx_history WHERE change_id=? ORDER BY id",[r["id"]])
        return {"fixture_ip":FIXTURE_IP,"items":records}
    ops.require_admin(actor)
    action=ops.choice(b,"action",("request","approve","rollback"))
    if action=="request":
        if b.get("ip")!=FIXTURE_IP:raise ops.Problem(400,"fixture_ip_only")
        rid=db.execute("INSERT INTO ops_nginx_changes(owner_id,department,ip,state,requested_at,updated_at) VALUES(?,?,?,'pending',?,?)",
                       (actor["id"],actor.get("department",""),FIXTURE_IP,now,now)).lastrowid
    else:
        if actor.get("scope")!="all":raise ops.Problem(403,"global_approval_required")
        rid=ops.integer(b,"id")
        row=ops.one(db,"SELECT id,state,owner_id FROM ops_nginx_changes WHERE id=?",[rid])
        if row["owner_id"]==actor["id"]:raise ops.Problem(403,"independent_approval_required")
        if action=="approve" and row["state"]=="pending":
            if db.execute("SELECT 1 FROM ops_nginx_changes WHERE state IN ('approved','applied','rollback_requested') AND id<>?",[rid]).fetchone():
                raise ops.Problem(409,"fixture_change_in_progress")
            state="approved"
        elif action=="rollback" and row["state"]=="applied":state="rollback_requested"
        else:raise ops.Problem(409,"invalid_state_transition")
        db.execute("UPDATE ops_nginx_changes SET state=?,approver=?,updated_at=? WHERE id=?",(state,actor["username"],now,rid))
    db.execute("INSERT INTO ops_nginx_history(change_id,ts,actor,action) VALUES(?,?,?,?)",(rid,now,actor["username"],action))
    import lca_audit_logs
    lca_audit_logs.record_agent_operation(
        db,
        agent_id=0,
        skill_name="nginx-ip-block",
        risk_level="dangerous",
        operator_id=actor["id"],
        operator_name=actor["username"],
        command=f"nginx {action} deny {FIXTURE_IP}",
        params={"action": action, "change_id": rid, "ip": FIXTURE_IP},
        result={"change_id": rid, "action": action},
        status="success",
        reason=str(b.get("reason") or f"Nginx 访问控制变更: {action}"),
        started_at=now,
        finished_at=now,
        duration_ms=0,
    )
    return {"id":rid,"action":action}
def reconcile_nginx(db,now):
    root=os.environ.get("RD_STATE_DIR")
    if not root:return
    path=Path(root)/"rd-nginx-fixture/rules"
    if not path.is_dir() or path.is_symlink() or path.resolve()!=Path(root).resolve()/"rd-nginx-fixture/rules":return
    for rid,state in db.execute("SELECT id,state FROM ops_nginx_changes WHERE state IN ('approved','rollback_requested') ORDER BY id").fetchall():
        marker=path/FIXTURE_IP
        if state=="approved":
            tmp=path/(FIXTURE_IP+".pending")
            with tmp.open("w") as handle:handle.write("deny\n")
            os.replace(tmp,marker); state="applied"
        else:marker.unlink(missing_ok=True);state="reverted"
        db.execute("UPDATE ops_nginx_changes SET state=?,updated_at=? WHERE id=?",(state,now,rid))
        db.execute("INSERT INTO ops_nginx_history(change_id,ts,actor,action) VALUES(?,?,'fixture-worker',?)",(rid,now,state))
