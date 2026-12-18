"""Platform version, heartbeat age and permitted task assignments for ordinary Agents."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_agent_platform (
  agent_id INTEGER PRIMARY KEY REFERENCES ops_agents(id), os_name TEXT, os_release TEXT);
"""


def record(db, agent_id, body):
    import ops
    # Old collectors omit both fields. A legacy heartbeat must preserve an earlier observation.
    if "os_name" not in body and "os_release" not in body:
        return
    values=[]
    for field in ("os_name","os_release"):
        value=body.get(field)
        if value is not None and (not isinstance(value,str) or len(value)>160 or not value.isprintable()):
            raise ops.Problem(400,"invalid_"+field)
        values.append(value)
    db.execute("INSERT INTO ops_agent_platform VALUES(?,?,?) ON CONFLICT(agent_id) DO UPDATE SET "
               "os_name=coalesce(excluded.os_name,os_name),os_release=coalesce(excluded.os_release,os_release)",
               (agent_id,*values))


def enrich(db, actor, agents, now):
    import ops
    if not agents:
        return agents
    by_id={agent["id"]:agent for agent in agents}
    agent_guard,agent_args=ops.scope(actor,"a")
    platforms={r[0]:r[1:] for r in db.execute("SELECT a.id,p.os_name,p.os_release FROM ops_agents a "
                                               "JOIN ops_agent_platform p ON p.agent_id=a.id WHERE "+agent_guard,agent_args)}
    for aid,agent in by_id.items():
        agent["os_name"],agent["os_release"]=platforms.get(aid,(None,None))
        agent["assigned_tasks"]=[]
        age=None if agent["last_seen"] is None else max(0,now-agent["last_seen"])
        agent["seconds_since_heartbeat"]=age
        agent["offline_seconds"]=None if age is None else max(0,age-agent["timeout_sec"])
    store_guard,store_args=ops.scope(actor,"s")
    # Both the requesting viewer and the current task owner must be allowed to see the store/Agent.
    valid_owner = ("u.scope='all' OR (u.scope='department' AND u.department!='' AND u.department=a.department AND u.department=s.department) "
                   "OR ((u.scope='self' OR (u.scope='department' AND u.department='')) AND u.id=a.owner_id AND u.id=s.owner_id)")
    tasks=db.execute("SELECT a.id,t.id,t.name FROM ops_tasks t LEFT JOIN ops_task_modes m ON m.task_id=t.id "
                     "JOIN ops_agents a ON a.id=t.agent_id OR m.mode='all' JOIN rdlog_stores s ON s.id=t.store_id "
                     "JOIN users u ON u.id=t.owner_id AND u.role='admin' AND u.enabled=1 WHERE t.enabled=1 "
                     "AND coalesce(m.deleted,0)=0 AND ("+valid_owner+") AND ("+agent_guard+") AND ("+store_guard+") ORDER BY a.id,t.id",
                     (*agent_args,*store_args))
    for aid,tid,name in tasks:
        if aid in by_id:
            by_id[aid]["assigned_tasks"].append({"id":tid,"name":name})
    return agents
