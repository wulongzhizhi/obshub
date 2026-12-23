"""Navigation metadata and action forms for the independent application."""
import os
import format_registry

def _default_retention_days():
    try:
        v = int(os.environ.get("RD_DEFAULT_RETENTION_DAYS", "14").strip())
        return v if 0 <= v <= 3650 else 14
    except ValueError:
        return 14

DEFAULT_RETENTION_DAYS = _default_retention_days()
def field(key, label, kind="text", value=None, choices=()):
    return dict(key=key,label=label,kind=kind,value=value,choices=choices)

def action(label, path, *fields, method="POST", admin=True):
    return dict(label=label,path="/rd/"+path,fields=fields,method=method,admin=admin)

def page(slug, title, group, url, description, *actions, admin=False, items="items", kind="list"):
    return dict(id=slug,title=title,group=group,url="/rd/"+url,description=description,
                actions=actions,admin=admin,items=items,kind=kind)

name=field("name","名称")
sid=field("store_id","日志库编号","number")
aid=field("agent_id","Agent 编号","number")
snap=field("snapshot_id","快照编号","number")
username=field("username","用户名")
role=field("role","角色","select","analyst",["analyst","admin"])
scope=field("scope","可见范围","select","self",["self","department","all"])
department=field("department","部门")
post=field("post","岗位")
skill=field("skill","检查项","select","agent-health",["agent-health","ingest-summary","error-summary","redis-get","mysql-lookup"])
qspec=field("query","聚合定义","json",{"group_by":"level","metric":"count"})
period=field("period","周期","select","daily",["daily","weekly"])
PAGES=[
 page("overview","仪表盘","工作台","dashboard","查看授权范围内的日志规模、摄取趋势和操作记录。",kind="dashboard"),
 page("stores","日志库","日志与检索","stores","按业务创建日志库并管理写入配额。创建时仅显示一次写入密钥。",
      action("创建日志库","stores",name,field("quota_daily","每日最大条数，0 表示不限","number",0),field("sample_rate","采样比例（0 至 1）","decimal",1),field("drop_fields","丢弃字段","json",[]),field("soft_daily","每日预警条数，0 表示关闭","number",0),field("quota_mode","配额模式","select","hard",["hard","soft"]),field("keep_levels","免采样级别","json",["ERROR"]),field("description","日志库说明"),field("retention_days","保留天数（默认 14 天，0 表示不清理）","number",DEFAULT_RETENTION_DAYS)),
      action("调整摄取策略","stores/{id}",field("id","日志库编号","number"),field("name","日志库名称（建议 {env}-{domain} 格式，如 test-app-core）"),field("quota_daily","每日条数上限","number"),field("sample_rate","保留比例（0 至 1）","decimal"),field("drop_fields","丢弃字段","json"),field("soft_daily","预警条数","number"),field("quota_mode","配额模式","select","hard",["hard","soft"]),field("retention_days","保留天数（0 表示不清理）","number",DEFAULT_RETENTION_DAYS)),
      action("轮换写入密钥","stores/{id}/rotate-key",field("id","日志库编号","number")),
      action("调整归属","stores/{id}/assignment",field("id","日志库编号","number"),field("unassigned","设为未分配","boolean",False),field("user_id","接收用户编号（分配时必填）","number")),
      action("初始化默认 6 大日志库","stores/bootstrap-defaults",field("env","目标环境前缀（如 test、prod、uat；留空按默认环境）","text",""))),
 page("search","日志查询","日志与检索","search","按日志库、关键词或时间检索。点击结果行查看完整字段。",
      action("检索时间直方图","search/histogram",field("q","关键词，可留空"),field("bucket","时间粒度","select","hour",["minute","hour","day"]),field("tz","时区，默认 Asia/Shanghai"),method="GET",admin=False),
      action("查看字段分布","search/facets",field("store_id","日志库编号，可留空","number"),method="GET",admin=False),kind="search"),
 page("saved","保存的检索","日志与检索","saved-searches","保存个人使用的关键词、字段条件和时间范围，每次运行重新检查数据范围。",
      action("保存检索","saved-searches",name,field("query","检索条件","json",{"query_string":"level:ERROR"}),admin=False),
      action("执行已存检索","saved-searches/{id}",field("id","搜索编号","number"),method="GET",admin=False)),
 page("timeline","关联时间线","日志与检索","correlate","按 Trace ID 查找授权范围内多个日志库的关联事件。",kind="trace"),
 page("fields","字段字典","日志与检索","fields","维护字段类型和业务含义。",action("添加字段","fields",sid,name,field("kind","字段类型","select","text",["text","number","boolean","object"]),field("description","说明")),action("预览 ES 映射","flow/mapping",sid,method="GET",admin=False),action("从 ES 映射导入","flow/mapping",sid),action("配置派生字段","fields",sid,name,field("derive","派生规则","json",{"source":"fields.status","transform":"status_class"}))),
 page("packs","内容包","日志与检索","packs","导入 HTTP 日志的采集、字段与告警配置，或下载已导入的官方原件。",
      action("安装 HTTP 内容包","packs",sid,field("name","包名称","select","nginx-combined",["nginx-combined","http-access"]),field("agent_id","绑定文件采集 Agent，可留空","number"),field("path","该 Agent 上的日志路径，可留空")),
      action("导出本库配置","packs/export",sid,method="GET",admin=False),
      action("下载官方 Nginx 原件","packs/original",sid,method="GET",admin=False),
      action("导入字段与模板","packs/import",sid,field("pack","内容包 JSON","json",{"version":1,"fields":[],"templates":[]}),field("agent_id","绑定内置包的 Agent 编号，可留空","number"),field("path","Agent 上的访问日志路径，可留空"),field("error_path","官方包的错误日志路径，可留空"))),
 page("exports","导出任务","日志与检索","exports","按查询条件生成 CSV，在结果行中下载文件。",
      action("提交 CSV 导出","exports",field("store_id","日志库编号，可留空","number"),field("q","关键词，可留空"),field("async","后台生成","boolean",True),admin=False)),
 page("templates","解析模板","采集与节点","templates","按日志库定义日志行的解析方式。",
      action("查看内置格式和用途","templates/presets",method="GET",admin=False),
      action("新增模板","templates",sid,name,field("format","格式","select","raw",["raw","json","csv","delimited","regex","multiline","cri","combined","preset"]),field("preset","内置来源格式","select","HTTPD_COMBINEDLOG",sorted(format_registry.registry())),field("delimiter","分隔符","text",","),field("columns","列名","json",["time","message"]),field("pattern","锚定的命名捕获表达式（正则格式）"),field("continuation","多行合并规则","select","stacktrace",["stacktrace","indent"]),field("include_text","仅保留包含此文本的事件，可留空"),field("exclude_text","忽略包含此文本的事件，可留空")),
      action("预览解析样本","templates/preview",sid,field("format","格式","select","json",["raw","json","csv","delimited","regex","multiline","cri","combined","preset"]),field("preset","内置来源格式","select","HTTPD_COMBINEDLOG",sorted(format_registry.registry())),field("lines","原始文本行","json",['{"message":"sample"}']),field("pattern","正则格式使用的表达式"),field("columns","分隔格式使用的列名","json",["message"]),field("include_text","仅保留包含此文本的事件，可留空"),field("exclude_text","忽略包含此文本的事件，可留空"))),
 page("parsers","样本解析任务","采集与节点","collect-tasks","基于日志库和模板创建解析任务，可以提交样本行并查看实际写入结果。",
      action("新建解析任务","collect-tasks",sid,name,field("template_id","模板编号","number")),
      action("更新样本任务","collect-tasks/{id}",field("id","解析任务编号","number"),name,field("template_id","模板编号","number"),field("active","启用","boolean",True)),
      action("删除样本任务","collect-tasks/{id}",field("id","解析任务编号","number"),field("action","操作","select","delete",["delete"])),
      action("执行解析写入","collect-tasks/{id}/run",field("id","解析任务编号","number"),field("lines","原始文本行","json",[]))),
 page("agents","Agent 管理","采集与节点","agents","登记受管节点、查看心跳和获取独立采集客户端。",
      action("登记节点","agents",name),action("下载采集器","collector",method="GET"),
      action("配置离线通知","agent-notifications",aid,field("timeout_sec","心跳超时秒数","number",180),field("enabled","启用","boolean",True),field("channel_ids","渠道编号列表","json",[]))),
 page("agent-alerts","Agent 离线记录","采集与节点","agent-alerts","查看按心跳超时策略实际登记的离线事件。"),
 page("metrics","主机监控","采集与节点","agent-metrics","选择已登记的 Agent，查看该节点最近上报的指标。",
      action("保存监控配置","monitor-config",aid,field("interval_sec","采样间隔秒数","number",10),field("window_min","显示窗口分钟","number",60),field("store_id","可选指标日志库","number")),
      action("查看进程列表","processes",aid,method="GET",admin=False),kind="agent"),
 page("collectors","Vector / Categraf 采集","采集与节点","collectors/overview","统一管理 Vector 日志采集与 Categraf 指标采集节点、可视化配置、语法校验与热下发。",admin=True),
 page("tasks","文件采集任务","采集与节点","tasks","在节点允许读取的目录内采集文件，目标由日志库和任务确定。",
      action("创建任务","tasks",name,aid,sid,field("path","允许目录内的绝对路径 / Glob"),field("format","格式","select","raw",["raw","json"]),field("template_id","选用本库解析模板编号，可留空","number"),field("target","目标","select","single",["single","all"])),
      action("查看采集诊断","task-diagnostics",field("id","任务编号","number"),method="GET",admin=False),
      action("编辑采集任务","tasks",field("id","任务编号","number"),name,aid,sid,field("path","允许目录内的绝对路径 / Glob"),field("format","格式","select","raw",["raw","json"]),field("template_id","选用本库解析模板编号，可留空","number"),field("target","目标","select","single",["single","all"]),field("enabled","启用","boolean",True)),
      action("删除指定任务","tasks",field("id","任务编号","number"),field("action","操作","select","delete",["delete"])),admin=True),
 page("runs","采集运行记录","采集与节点","task-runs","查看采集器对任务的上报和执行结果。"),
 page("syslog","Syslog 接入","采集与节点","syslog","本机使用 UDP/TCP 接收 Syslog，按报文主机名路由到日志库。",
      action("配置主机映射","syslog",field("hostname","Syslog 主机名"),sid),admin=True),
 page("query","聚合查询","分析与 AI","query","按日志字段过滤、分组，计算数量、均值或极值。",kind="query"),
 page("boards","多维看板","分析与 AI","boards","保存查询定义，点击结果行查看按当前数据计算的聚合。",
      action("创建分析看板","boards",name,qspec,admin=False),
      action("编辑面板","boards/{id}",field("id","看板编号","number"),field("panels","面板定义","json",[{"title":"日志级别","chart":"bar","query":{"group_by":"level"}}]),admin=False)),
 page("chat","AI 对话","分析与 AI","chat","模型配置成功后，可用自然语言提问并查看基于数据的回答。",action("已保存会话","conversations",method="GET",admin=False),action("新建只读会话","conversations",field("title","会话名称"),sid,field("model","已启用模型","text","qwen2.5:0.5b"),admin=False),action("模型配置状态","ai-config",method="GET",admin=False),
      action("模型偏好设置","ai-config",field("provider","提供方","select","ollama",["ollama","openai","deepseek","qwen"]),field("model","已配置的模型名"),field("max_rows","检索返回上限","number",10),field("max_groups","聚合分组上限","number",8),field("max_steps","只读取数步骤上限","number",2),field("max_tokens","最大生成长度","number",128),field("temperature","温度","decimal",0.2),field("enabled","启用","boolean",True)),kind="chat"),
 page("reports","日报与周报","分析与 AI","reports","按 UTC 时间汇总日志活动，有可用模型时可追加分析。",
      action("生成报告","reports",period,field("use_model","添加模型摘要","boolean",False),admin=False)),
 page("skills","运维技能","自动化与告警","skills","使用具名、定型的检查项读取运行状态。",
      action("执行检查","skill-runs",skill,field("agent_id","可选 Agent 编号","number"),field("key","只读数据项","select","demo",["demo","build"]),field("object_id","S3 对象编号","number"))),
 page("skillruns","技能执行记录","自动化与告警","skill-runs","按执行时间查看检查项的结果。"),
 page("schedules","定时任务","自动化与告警","schedules","选择技能及运行间隔，持久化下次运行时间。",
      action("新建定时任务","schedules",name,skill,field("interval_min","运行间隔（分钟）","number",60),field("cron_expr","可选 Cron 表达式")),action("定期生成报告","schedules",name,field("skill","报告类型","select","report-daily",["report-daily","report-weekly"]),field("interval_min","间隔分钟","number",1440),field("cron_expr","可选 Cron 表达式"),field("channel_id","可选站内收件箱渠道编号","number"),field("use_model","使用模型摘要","boolean",False)),admin=True),
 page("mcp","MCP 连接","自动化与告警","mcp","读取服务端预配置的连接状态，可发起标准初始化检查。",
      action("检查预配置连接","mcp"),
      action("保存连接","mcp",field("action","操作","select","save",["save"]),field("id","已有连接编号，可留空","number"),field("kind","类型","select","redis",["redis","mysql","s3"]),name,field("enabled","启用","boolean",True)),
      action("检查或读取","mcp",field("id","连接编号","number"),field("action","操作","select","check",["check","read"]),field("key","只读数据项","select","demo",["demo","build"]),field("object_id","已授权的快照对象编号","number")),
      action("删除指定连接","mcp",field("id","连接编号","number"),field("action","操作","select","delete",["delete"])),admin=True),
 page("rules","告警规则","自动化与告警","alert-rules","以时间窗、日志级别和计数阈值判断是否触发告警。",
      action("创建或更新告警规则","alert-rules",field("id","更新规则时填写编号","number"),name,sid,field("enabled","启用","boolean",True),field("level","级别","select","ERROR",["ANY","TRACE","DEBUG","INFO","NOTICE","WARN","ERROR","FATAL","CRITICAL"]),field("threshold","条数阈值","number",1),field("window_min","窗口（分钟）","number",5),field("channel_ids","通知渠道编号列表","json",[]),field("keywords","关键词列表","json",[]),field("filters","结构化字段条件","json",[]),field("match_mode","条件模式","select","all",["all","any"]),field("maintenance_start","维护窗口开始 UTC，可留空"),field("maintenance_end","维护窗口结束 UTC，可留空"),field("silence_minutes","同类静默分钟","number",0),field("scan_interval_sec","扫描间隔秒数","number",60),field("saved_search_id","已保存检索编号，可留空","number"),field("skill","命中时执行的已启用只读技能，可留空"),field("agent_id","技能目标 Agent，可留空","number"),field("ai_before_skill","技能前执行 AI 分析","boolean",False),field("severity","严重级别","select","warning",["info","warning","critical"])),
      action("测试或删除规则","alert-rules",field("id","告警规则编号","number"),field("action","动作","select","test",["test","delete"])),admin=True),
 page("report-inbox","报告收件箱","分析与 AI","report-inbox","查看已投递给当前账号的定时报告。"),
 page("nginx-changes","Nginx 访问变更","自动化与告警","nginx-changes","对专用测试 Nginx 实例提交、审核或回滚来源地址规则。",
      action("提交申请","nginx-changes",field("action","动作","select","request",["request"]),field("ip","受测地址","select","172.30.239.3",["172.30.239.3"])),
      action("审核或回滚","nginx-changes",field("id","申请编号","number"),field("action","动作","select","approve",["approve","rollback"])),admin=True),
 page("incidents","告警历史","自动化与告警","incidents","查看告警命中及处置状态。",
      action("按条件查询事件","incidents",field("store_id","日志库编号，可留空","number"),field("severity","严重级别，可留空","select","",["","info","warning","critical"]),method="GET",admin=False),
      action("更新事件","incidents",field("id","事件编号","number"),field("state","处置状态","select","acknowledged",["open","acknowledged","silenced","resolved"]),admin=False),action("认领或升级","incidents",field("id","事件编号","number"),field("action","操作","select","claim",["claim","escalate"]),admin=False),action("标记误报","incidents",field("id","事件编号","number"),field("action","操作","select","false_positive",["false_positive"]),field("note","说明"),admin=False),
      action("查看命中证据","incident-evidence",field("id","事件编号","number"),method="GET",admin=False),action("处置历史","incident-history",field("id","事件编号","number"),method="GET",admin=False)),
 page("channels","通知渠道","自动化与告警","channels","维护站内收件箱及由部署者配置地址的外部通知。",
      action("添加渠道","channels",name,field("kind","渠道","select","inbox",["inbox","webhook","wecom","dingtalk","feishu","email","aliyun-sms"])),admin=True),
 page("deliveries","通知记录","自动化与告警","deliveries","查看通知发送结果。",admin=True),
 page("agent-files","Agent 文件备份","备份与合规","vault/agent-files","核对节点上传文件的大小、摘要、来源与时间。",
      action("下载备份","vault/agent-files/{id}",field("id","备份编号","number"),method="GET"),
      action("删除指定备份","vault/agent-files/{id}/delete",field("id","备份编号","number")),admin=True),
 page("snapshots","备份快照","备份与合规","vault","将指定日志库的内容保存成可核验的快照。",
      action("创建快照","vault/snapshots",sid),items="snapshots",admin=True),
 page("policies","备份策略","备份与合规","vault","设置自动快照频率和最近成功时效目标。",
      action("保存策略","vault/policies",sid,field("interval_minutes","备份间隔（分钟）","number",60),field("slo_minutes","成功时效（分钟）","number",120),field("failure_window_minutes","失败率统计窗口（分钟）","number",60),field("max_failure_percent","失败率上限（%）","decimal",10),field("enabled","启用","boolean",True),field("keep_last","最多保留的成功快照数，0 表示不限","number",0)),items="policies",admin=True),
 page("backups","备份任务","备份与合规","vault","查看备份作业的时间、来源和执行结果。",items="jobs",admin=True),
 page("restores","恢复任务","备份与合规","vault","从已有快照恢复到新日志库。",
      action("恢复到新库","vault/restore",snap,name),items="jobs",admin=True),
 page("slo","备份 SLO","备份与合规","vault/slo","检查各日志库上次备份是否达到时效目标。",admin=True),
 page("drills","恢复演练","备份与合规","vault/drills","核验快照，进行恢复演练并登记结果。",
      action("运行演练","vault/drills",snap),items="items",admin=True),
 page("recall","冷数据回灌","备份与合规","vault","按快照与时间范围建立新的可检索日志库。",
      action("回灌到新库","vault/rehydrate",snap,name,field("from","开始时间（必填，UTC ISO）"),field("to","结束时间（必填，UTC ISO）")),items="jobs",admin=True),
 page("evidence","合规证据包","备份与合规","vault/evidence-packs","按时间范围保存审计、告警及导出活动的证据包。",
      action("查看备份审计","vault/audit",method="GET"),
      action("即时下载证据 ZIP","vault/evidence",field("incident_id","告警编号，可留空","number"),field("store_id","日志库编号，可留空","number"),field("from","开始时间（UTC，可留空）"),field("to","结束时间（UTC，可留空）"),field("module","证据模块","select","all",["all","backup","alerts","exports","platform"]),method="POST"),admin=True),
 page("ingest","摄取看板","系统与权限","stats","查看各库接收、拒绝、采样条数与存储量。"),
 page("services","服务监控","系统与权限","system/services","查看应用组件和授权校验状态。",action("生成采集端启动命令","agent-setup",aid,field("platform","操作系统","select","linux",["linux","macos","windows"]),field("network","访问网络","select","local",["local","private","public"]),field("directory","允许采集的绝对目录")),admin=True),
 page("users","用户管理","系统与权限","system/users","创建独立账号并分配角色。",
      action("创建用户","system/users",username,field("password","初始密码（至少 10 位）","password"),role,scope,department,post),admin=True),
 page("roles","角色与数据范围","系统与权限","system/roles","调整用户角色和可访问的数据范围。",
      action("分配角色","system/roles",username,role,scope,department,post),admin=True),
 page("menus","菜单权限","系统与权限","system/menus","控制分析员可见业务页面；菜单规则同时作用于对应服务端接口。",
      action("调整权限","system/menus",field("slug","菜单标识"),field("analyst","授予分析员","boolean",True)),admin=True),
 page("depts","部门管理","系统与权限","system/departments","维护部门名称。",action("添加部门","system/departments",name),admin=True),
 page("posts","岗位管理","系统与权限","system/posts","维护岗位名称。",action("添加岗位","system/posts",name),admin=True),
 page("audit","操作日志","系统与权限","system/audit","追踪本应用的用户变更和运行事件。",
      action("清理历史操作日志","system/audit",field("action","动作","select","clear",["clear"]),field("days","保留最近天数，0 表示全部清理","number",DEFAULT_RETENTION_DAYS)),admin=True),
 page("logins","登录记录","系统与权限","system/logins","查看账号登录结果。",
      action("清理历史登录记录","system/logins",field("action","动作","select","clear",["clear"]),field("days","保留最近天数，0 表示全部清理","number",DEFAULT_RETENTION_DAYS)),admin=True),
 page("online","在线用户","系统与权限","system/online","选中记录可查看会话详情，或撤销其他账号的全部会话。",admin=True),

 page("deadletters","配额死信","日志与检索","deadletters","查看超过硬配额的记录。每库最多保留最近 500 条。",action("按当前策略重新摄取","deadletters/{id}/replay",field("id","死信编号","number"))),
 page("skill-review","技能提交与审核","自动化与告警","custom-skills","从现有检查项派生具名技能，记录提交、审核和启停状态。",
      action("编辑并重新提交","custom-skills",field("id","技能编号","number"),field("action","操作","select","update",["update"]),name,field("base_skill","基础技能")),action("提交技能","custom-skills",name,field("base_skill","基础检查","select","agent-health",["agent-health","ingest-summary","error-summary","redis-get","mysql-lookup"]),admin=False),
      action("审核或启停","custom-skills",field("id","技能编号","number"),field("action","操作","select","approve",["approve","reject","enable","disable"]))),
 page("replicas","异地副本","备份与合规","vault","复制已验证快照到配置的 S3 兼容端点，并记录校验结果。",
      action("复制快照","vault/replicas",snap),admin=True,items="replicas"),

 page("flow","传输与索引","采集与节点","flow/status","逐库查看待发布、已获 Kafka 确认及等待索引的操作数。",
      action("核对写入回执","flow/trace",field("receipt_id","写入回执 ID"),field("verify","实时回读 Kafka 与 ES","boolean",True),method="GET",admin=False)),
 page("es-search","ES 检索","分析与 AI","flow/search","在已索引且有权访问的日志库内检索。",
      action("搜索索引","flow/search",field("store_id","日志库编号，可留空","number"),field("q","关键词"),method="GET",admin=False)),
 page("es-query","Elasticsearch DSL","分析与 AI","flow/query","在有权访问的索引上执行受限原生 JSON 查询和聚合。",
      action("执行 DSL","flow/query",field("dsl","Elasticsearch DSL","json",{"size":10,"query":{"match_all":{}}}),admin=False),
      action("导出同一查询","flow/export",field("store_id","日志库编号，可留空","number"),field("dsl","Elasticsearch DSL","json",{"size":10,"query":{"match_all":{}}}),admin=False)),
 page("es-policies","索引生命周期","备份与合规","flow/policies","按库配置每日索引的 ILM 保留时长与新索引压缩。",
      action("保存策略","flow/policies",sid,field("retention_days","删除前天数（默认 14 天，0 表示不删除）","number",DEFAULT_RETENTION_DAYS),field("cold_after_days","进入冷阶段前的天数，0 表示关闭","number",0),field("codec","新索引编码","select","default",["default","best_compression"]),field("max_index_bytes","主分片滚动字节阈值，0 表示关闭","number",0)),action("检查实际索引","flow/indices",sid,method="GET"),action("查看实际生命周期阶段","flow/lifecycle",sid,method="GET"),admin=True),
 page("object-repos","对象仓库策略","备份与合规","flow/repositories","按日志库保存 OSS 或 MinIO 仓库与分块策略，凭据由部署者持有。",
      action("保存对象仓库","flow/repositories",sid,field("repository","仓库名称"),field("endpoint","部署者允许的 OSS 或 MinIO 端点","text","http://127.0.0.1:18724"),field("bucket","已批准的 Bucket 名称"),field("prefix","对象前缀","text","snapshots"),field("chunk_mib","分块大小 MiB","number",5)),admin=True),
 page("object-copies","对象快照副本","备份与合规","flow/objects","上传本库逻辑快照，并按已登记的对象编号校验完整内容。",
      action("写入对象仓库","flow/objects",snap),action("校验存储对象","flow/objects/read",field("id","对象编号","number"),method="GET",admin=False)),
 page("es-snapshots","索引快照","备份与合规","flow/snapshots","将日志库索引保存到文件系统快照仓库，或从已成功的快照恢复到新日志库。",
      action("创建索引快照","flow/snapshots",sid),admin=True),
 page("es-restores","ES 恢复任务","备份与合规","es-restores","查看索引快照恢复到新日志库的任务，并核对索引转存。",admin=True),
 page("role-profiles","自定义角色","系统与权限","system/role-profiles","定义角色的页面权限和数据范围，为用户分配一个或多个已启用的角色。",
      action("保存角色","system/role-profiles",field("id","已有角色编号，可留空","number"),name,scope,field("pages","授权页面标识列表","json",["overview","search"]),field("active","启用","boolean",True)),
      action("分配自定义角色","system/role-profiles/assign",username,field("profile_ids","角色编号列表","json",[])),admin=True),
 page("profile","个人中心","账户","profile","维护个人资料和密码。",action("编辑个人资料","profile",field("nickname","昵称"),field("email","邮箱"),field("old_password","当前密码（改密时填写）","password"),field("new_password","新密码（可留空）","password"),admin=False)),
 page("license","产品授权","账户","license","查看当前实例的授权状态和到期时间。"),
]
