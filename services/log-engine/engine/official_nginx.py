"""Install the unmodified public-release LCA Nginx factory export into a selected R&D store."""
import hashlib

SLUG = 'official-nginx-access'
VERSION = '1.0.0'
SHA256 = 'e235cceda8cc50653f1f42d893a2266bde10b84b2bdeb3d50a22b4dd0a83a65b'

SCHEMA = """
CREATE TABLE IF NOT EXISTS rdlog_factory_pack(
    pack_id INTEGER PRIMARY KEY REFERENCES rdlog_packs(id), original TEXT NOT NULL, rule_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdlog_factory_task(
    pack_id INTEGER NOT NULL REFERENCES rdlog_factory_pack(pack_id), kind TEXT NOT NULL,
    template_id INTEGER NOT NULL, task_id INTEGER NOT NULL, file_task_id INTEGER,
    PRIMARY KEY(pack_id,kind));
CREATE TABLE IF NOT EXISTS rdlog_factory_field(
    field_id INTEGER PRIMARY KEY REFERENCES rdlog_fields(id), source_type TEXT NOT NULL,
    example TEXT NOT NULL, indexed INTEGER NOT NULL);
"""


def install(db, actor, sid, body, bundle, original):
    import logdata
    import ops
    if not isinstance(original,str) or hashlib.sha256(original.encode()).hexdigest() != SHA256:
        logdata.fail('此适配器支持 LCA v2.3.0 的官方 Nginx Access 1.0.0 工厂原件，请选择原始 JSON 文件')
    tasks = bundle['collect_tasks']
    templates = bundle['parse_template_ids']
    paths = {'access':body.get('path'), 'error':body.get('error_path')}
    agent = body.get('agent_id')
    if agent in (None,'') and any(paths.values()):
        logdata.fail('指定本机路径时须选择 Agent')
    if agent not in (None,''):
        agent = logdata.integer(agent,'Agent 编号')
    pack = db.execute('SELECT id FROM rdlog_packs WHERE store_id=? AND name=?',(sid,SLUG)).fetchone()
    already_installed = bool(pack)
    if pack:
        pid = pack[0]
        stored = db.execute('SELECT original,rule_id FROM rdlog_factory_pack WHERE pack_id=?',(pid,)).fetchone()
        if not stored or stored['original'] != original:
            logdata.fail('目标库已有同名内容包且原件不一致',409)
        rule_id = stored['rule_id']
    else:
        for name in templates:
            taken = db.execute('SELECT 1 FROM rdlog_templates WHERE store_id=? AND name=?',(sid,name)).fetchone()
            if taken:
                logdata.fail('目标库已有同名解析模板：' + name,409)
        for entry in bundle['field_dict']:
            name = entry['field_name']
            kind = 'number' if entry['field_type']=='long' else 'text'
            existing = db.execute('SELECT kind,description FROM rdlog_fields WHERE store_id=? AND name=?',(sid,name)).fetchone()
            if existing and (existing['kind']!=kind or existing['description']!=entry['description']):
                logdata.fail('目标库已有不同定义的字段：' + name,409)
            field_id = logdata.catalog_create(db,actor,'fields',dict(store_id=sid,name=name,kind=kind,
                                                                     description=entry['description']))['id']
            db.execute('INSERT OR REPLACE INTO rdlog_factory_field VALUES(?,?,?,?)',
                       (field_id,entry['field_type'],entry['example'],entry['indexed']))
        pid = db.execute('INSERT INTO rdlog_packs(store_id,name,installed_at) VALUES(?,?,?)',
                         (sid,SLUG,logdata.now())).lastrowid
        rule_id = ops.install_lca_nginx_alert(db,sid,actor,bundle['store'])
        db.execute('INSERT INTO rdlog_factory_pack VALUES(?,?,?)',(pid,original,rule_id))
        for kind, template, task in zip(('access','error'),templates,tasks,strict=True):
            tpl = logdata.catalog_create(db,actor,'templates',dict(store_id=sid,name=template,
                format='lca-nginx',pattern=task['parse_config']))['id']
            tid = db.execute('INSERT INTO rdlog_tasks(store_id,name,template_id,active) VALUES(?,?,?,?)',
                             (sid,template,tpl,task['status'])).lastrowid
            db.execute('INSERT INTO rdlog_factory_task VALUES(?,?,?,?,NULL)',(pid,kind,tpl,tid))
    assets = {}
    for kind, template, spec in zip(('access','error'),templates,tasks,strict=True):
        row = db.execute('SELECT * FROM rdlog_factory_task WHERE pack_id=? AND kind=?',(pid,kind)).fetchone()
        file_id = row['file_task_id']
        if agent:
            path = paths[kind] or spec['log_path_pattern']
            if file_id:
                binding = db.execute('SELECT agent_id,path FROM ops_tasks WHERE id=?',(file_id,)).fetchone()
                if not binding or binding['agent_id']!=agent or binding['path']!=path:
                    logdata.fail('内容包已绑定其他文件任务，请在任务管理中编辑',409)
            else:
                try:
                    result = ops.save_task(db,{'name':template,'agent_id':agent,'store_id':sid,'path':path,
                        'format':'raw','template_id':row['template_id'],'enabled':bool(spec['status'])},actor)
                except ops.Problem as exc:
                    logdata.fail(exc.code,exc.status)
                file_id = result['id']
                db.execute('UPDATE rdlog_factory_task SET file_task_id=? WHERE pack_id=? AND kind=?',(file_id,pid,kind))
        prefix = '' if kind=='access' else 'error_'
        assets.update({prefix+'template_id':row['template_id'],prefix+'task_id':row['task_id'],prefix+'file_task_id':file_id})
    return {'id':pid,'name':SLUG,'package_version':VERSION,'release':'v2.3.0','sha256':SHA256,'store_id':sid,
            'rule_id':rule_id,'already_installed':already_installed,**assets}


def export_original(db, sid):
    import logdata
    row = db.execute('SELECT f.original FROM rdlog_factory_pack f JOIN rdlog_packs p ON p.id=f.pack_id '
                     'WHERE p.store_id=? AND p.name=?',(sid,SLUG)).fetchone()
    if not row:
        logdata.fail('本库尚未导入官方 Nginx 原件',404)
    return {'filename':'official-nginx-access-1.0.0.json','text':row[0],'sha256':SHA256}
