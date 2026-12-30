"use strict";

const operationPage = id => pages.find(page => page.id === id);
const operationItems = async (id, args = {}) => {
  const page = operationPage(id);
  return page ? (await request(queryURL(page.url, args))).items || [] : [];
};
function opButton(pageId, label, values, caption = label) {
  const spec = operationPage(pageId)?.actions?.find(a => a.label === label);
  if (!spec || (spec.admin && user.role !== "admin")) return null;
  return btn(caption, () => actionForm(spec, values));
}
function opActionBar(page) {
  const more = el("details", "op-more");
  append(more, el("summary", "", "更多操作"), actionBar(page));
  return more;
}
function opGrid(rows, columns, actions, detail) {
  if (!rows.length) return el("div", "empty", "暂无记录");
  const body = el("tbody"), head = el("tr");
  for (const [label] of columns) head.append(el("th", "", label));
  if (actions) head.append(el("th", "", "操作"));
  for (const row of rows) {
    const tr = el("tr");
    if (detail) {
      tr.className = "selectable";
      tr.tabIndex = 0;
      tr.setAttribute("aria-label", "查看记录 " + row.id);
      tr.onclick = () => Promise.resolve(detail(row)).catch(showError);
      tr.onkeydown = e => { if (e.target === tr && e.key === "Enter") tr.click(); };
    }
    for (const [, read] of columns) {
      const value = read(row);
      const td = el("td");
      if (value instanceof Node) td.append(value);
      else { td.textContent = value ?? "—"; td.title = td.textContent; }
      tr.append(td);
    }
    if (actions) {
      const td = el("td", "op-row-actions");
      td.onclick = e => e.stopPropagation();
      append(td, actions(row)); tr.append(td);
    }
    body.append(tr);
  }
  return append(el("div", "tablebox op-grid"), append(el("table"), append(el("thead"), head), body));
}
function opBadge(text, on) { return el("span", "op-badge" + (on ? " on" : ""), text); }
function opSearch(area, page, rows, placeholder, findRow, draw, extra = []) {
  const input = el("input"), out = el("div");
  input.placeholder = placeholder;
  input.setAttribute("aria-label", placeholder);
  function update() {
    const term = input.value.trim().toLowerCase();
    const filtered = rows.filter(row => findRow(row).toLowerCase().includes(term));
    out.replaceChildren(draw(filtered), note("共 " + filtered.length + " 条"));
  }
  input.oninput = update;
  const filter = append(el("form", "toolbar"), input);
  const search = el("button", "", "搜索"); search.type = "submit";
  filter.onsubmit = e => { e.preventDefault(); update(); };
  append(filter, search, ...extra, opActionBar(page), btn("下载 JSON", () => {
    const term = input.value.trim().toLowerCase();
    jsonDownload(page.id + ".json", rows.filter(row => findRow(row).toLowerCase().includes(term)));
  }));
  update();
  area.append(panel(page.title, filter, out));
}
function policyLabel(policy, store) {
  const days = policy ? policy.days : (store && typeof store.retention_days === "number" ? store.retention_days : 0);
  if (!policy) return days ? "每日滚动 / 删 " + days + " 天" : "默认";
  return [policy.rollover_days > 1 ? "每 "+policy.rollover_days+" 天滚动" : "每日滚动", policy.max_index_bytes ? "容量 " + policy.max_index_bytes + " B" : "",
    policy.cold_after_days ? "冷 " + policy.cold_after_days + " 天" : "",
    days ? "删 " + days + " 天" : "不自动删除"].filter(Boolean).join(" / ");
}
async function storeWorkspace(area, page) {
  const canEditStore = user.role === "admin";
  const [stores, policies, repositories, rules, counts] = await Promise.all([
    operationItems("stores"), operationItems("es-policies"), operationItems("object-repos"),
    operationItems("rules"), operationItems("tasks",{group_by:"store"})]);
  const tasksByStore=new Map(counts.map(row=>[row.store_id,row]));
  function taskLink(store) {
    const count=tasksByStore.get(store.id);
    const link=el("a","",count ? count.enabled+" / "+count.total : "0 / 0");
    link.href=uri(operationPage("tasks"))+"?store_id="+store.id;
    link.title="查看 "+store.name+" 的旧版文件采集任务（启用数 / 总数）；Vector/向导采集请前往「Vector / Categraf 采集」查看";
    link.setAttribute("aria-label",link.title);
    link.onclick=event=>event.stopPropagation();
    return link;
  }
  function removeDialog(store) {
    const form=el("form"), [label,input]=field("确认日志库名称"), result=el("div");
    const remove=el("button","","删除空库");
    remove.type="submit";
    remove.disabled=true;
    input.addEventListener("input",()=>{remove.disabled=input.value!==store.name;});
    append(form,note("请输入 "+store.name+"。已有日志、任务、路由、备份或其他关联记录的库会保留。"),
      label,result,remove);
    form.onsubmit=async event=>{
      event.preventDefault();
      if(input.value!==store.name)return;
      remove.disabled=true;result.replaceChildren();
      try{
        await request(page.url+"/"+store.id,"DELETE",{confirm_name:input.value});
        dialog.close();await showPage();toast("已删除空日志库");
      }catch(err){result.append(message(err.message));remove.disabled=false;}
    };
    modal("删除日志库 · "+store.name,form);
  }
  const policiesByStore = new Map(policies.map(x => [x.sid, x]));
  const repos = new Map(repositories.map(x => [x.store_id, x]));
  function editor(store) {
    const policy = policiesByStore.get(store.id), repo = repos.get(store.id);
    const fields = { ...store, store_id: store.id };
    const edit = actionLink(page, "调整摄取策略");
    const desc = {key:"description", label:"说明", kind:"textarea"};
    const tabs=el("nav","op-tabs"), body=el("div","op-tab");
    tabs.setAttribute("aria-label","日志库配置分区");
    const panes=[];
    function add(title, spec, values, text, rotate=false) {
      if (!spec || (spec.admin&&user.role!=="admin")) return;
      const button=btn(title,()=>{
        for(const [other] of panes)other.setAttribute("aria-pressed",String(other===button));
        const f=el("form"),result=el("div"), valuesToRead=[];
        if (text) f.append(note(text));
        for (const item of spec.fields.filter(item=>!["id","store_id"].includes(item.key))) {
          const fieldControl=typedField(item,values[item.key]);
          valuesToRead.push([item,fieldControl]);f.append(fieldControl.node);
        }
        if (rotate) f.append(pairs({"当前写入密钥":"••••••••","日志库":store.name}));
        const save=el("button","primary",rotate?"生成新密钥并替换旧密钥":"保存"+title);
        save.type="submit";append(f,result,save);
        f.onsubmit=async e=>{
          e.preventDefault();save.disabled=true;result.replaceChildren();
          try {
            const payload=spec.path.includes("{id}")?{}:{store_id:store.id};
            for(const [key,c] of valuesToRead){
              const value=c.read();
              if(value!==undefined) payload[key.key]=value;
              else if(key.key==="description")payload.description="";
            }
            const data=await request(spec.path.replace("{id}",encodeURIComponent(store.id)),spec.method||"POST",payload);
            Object.assign(values,payload);
            if (rotate) {
              const key=el("output","mono",data.api_key); result.append(note("新密钥仅在本次显示。"),key);
            } else result.append(note(title+"已保存"));
            await showPage();
          }catch(error){result.append(message(error.message));}finally{save.disabled=false;}
        };
        body.replaceChildren(f);
      });
      panes.push([button,title]);tabs.append(button);
    }
    add("库设置",edit?{...edit,fields:[desc,...edit.fields]}:null,fields);
    add("写入密钥",actionLink(page,"轮换写入密钥"),fields,"生成后，当前使用旧密钥的写入端需要更新。",true);
    const policyAction=operationPage("es-policies")?.actions?.find(a=>a.path==="/rd/flow/policies");
    add("索引与压缩",policyAction?{...policyAction,fields:[{key:"rollover_days",label:"按天滚动周期（1–365 天）",kind:"number",value:1},...policyAction.fields]}:null,
        {store_id:store.id,...policy,retention_days:policy?.days ?? store.retention_days ?? 14},"按 UTC 自然日分桶，写满主分片容量可提前切分。");
    add("对象仓库",operationPage("object-repos")?.actions?.find(a=>a.path==="/rd/flow/repositories"),
        {store_id:store.id,...repo},"对象存储凭据由部署配置管理。");
    if (panes.length) panes[0][0].click();
    else body.append(pairs({"说明":store.description,"索引策略":policyLabel(policy, store),"对象仓库":repo?.repository||"未配置"}));
    modal((canEditStore ? "编辑日志库" : "日志库详情") + " · " + store.name, tabs, body);

  }
  function alerts(store) {
    const relevant = rules.filter(r => r.store_id === store.id), rulePage = operationPage("rules");
    const spec = actionLink(rulePage,"创建或更新告警规则");
    const edit = row => actionForm(spec, row);
    modal("AI 告警配置 · " + store.name,
      btn("新增规则", () => edit({store_id:store.id})),
      opGrid(relevant,[["规则名",r=>r.name],["阈值",r=>r.threshold],["扫描周期",r=>r.scan_interval_sec+" 秒"],["状态",r=>opBadge(r.enabled?"启用":"停用",r.enabled)]],
        r=>[btn("配置",()=>edit(r)),btn("测试告警",()=>actionForm({...actionLink(rulePage,"测试或删除规则"),fields:[{key:"id",label:"规则编号",kind:"number"},{key:"action",label:"操作",kind:"select",choices:["test"]}]},{id:r.id,action:"test"}))]));
  }
  const cols = [["ID", s=>s.id], ["日志库名称",s=>s.name],["说明",s=>s.description || "—"],["API Key",()=> "••••••••"],
    ["索引压缩",s=>({best_compression:"高压缩",default:"默认"}[policiesByStore.get(s.id)?.codec] || "默认")],
    ["生命周期",s=>policyLabel(policiesByStore.get(s.id), s)]];
  if (operationPage("tasks")) cols.splice(2,0,["旧版文件任务（启用 / 全部）",taskLink]);
  if (operationPage("rules")) cols.push(["告警规则",s=>{
    const configured = rules.filter(r => r.store_id === s.id);
    return opBadge(configured.filter(r=>r.enabled).length+" / "+configured.length+" 启用",configured.some(r=>r.enabled));
  }]);
  const collectorsPage = operationPage("collectors");
  const extraActions = [
    opButton("stores","创建日志库",{},"添加日志库"),
    opButton("stores","初始化默认 6 大日志库",{},"初始化默认库"),
  ];
  if (collectorsPage) {
    extraActions.push(btn("查看 Vector 采集节点 ↗", () => navigate(collectorsPage)));
  }
  opSearch(area,page,stores,"筛选当前结果",s=>s.name+" "+s.description,filtered=>opGrid(filtered,cols,
    s=>[btn(canEditStore ? "编辑" : "查看详情",()=>editor(s)),operationPage("rules")&&user.role==="admin"?btn("告警配置",()=>alerts(s)):null,
      user.role==="admin" && user.scope==="all"?btn("删除空库",()=>removeDialog(s)):null],
    s=>rowDetails(page,s)),extraActions);
}
function opChoice(key, label, rows) {
  return {key, label, kind:"select", choices:rows.map(row=>({value:row.id,label:row.name}))};
}
async function taskWorkspace(area, page) {
  const params=new URLSearchParams(location.search), storeId=params.get("store_id");
  const query=storeId ? {store_id:storeId} : {};
  if(storeId && params.has("before_id"))query.before_id=params.get("before_id");
  const [result, agents, stores, templates] = await Promise.all([
    request(queryURL(page.url,query)),operationItems("agents"),
    operationItems("stores"),operationItems("templates")]);
  const tasks=result.items;
  if(storeId){
    const filter=stores.find(item=>String(item.id)===storeId);
    const nav=append(el("div","toolbar"),note("目标日志库 · "+(filter?.name || "#"+storeId)),
      btn("查看全部任务",()=>navigate(page)));
    function pageLink(title, before){
      const link=el("a","",title);
      link.href=queryURL(uri(page),before?{store_id:storeId,before_id:before}:{store_id:storeId});
      nav.append(link);
    }
    if(query.before_id)pageLink("返回本库第一页");
    if(result.next_before_id)pageLink("本库下一页",result.next_before_id);
    area.append(nav);
  }
  const lookup = (rows,id) => rows.find(x=>x.id===id);
  const formatLabels = {raw:"原文",json:"JSON",regex:"正则",multiline:"多行合并",combined:"Nginx combined",delimited:"分隔符",csv:"CSV",cri:"CRI",preset:"内置格式"};
  function edit(task = {}) {
    if(!task.id && storeId && stores.some(s=>String(s.id)===storeId))task={...task,store_id:Number(storeId)};
    const editing = Boolean(task.id), f = el("form"), err = el("div");
    const name = field("任务名","text",task.name || ""), path = field("日志路径","text", task.path || "");
    const store = select(stores.map(s=>({value:s.id,name:s.name})),null);
    const agent = select(agents.map(s=>({value:s.id,name:s.name})),null);
    const target = select([{value:"single",name:"指定 Agent"},{value:"all",name:"所有 Agent"}],null);
    const template = el("select"), parserChoice = select(Object.entries(formatLabels).map(([value,name])=>({value,name})),null);
    const pattern = field("正则命名捕获表达式"), delimiter = field("字段分隔符","text",",");
    const columns = field("字段名（逗号分隔）");
    const presets = actionLink(operationPage("templates") || {},"新增模板")?.fields?.find(f=>f.key==="preset")?.choices || [];
    const preset = select(presets.map(value=>({value,name:value})),null);
    const continuation = select([{value:"stacktrace",name:"堆栈续行及缩进行"},{value:"indent",name:"仅缩进行"}],null);
    const marker = field("多行行首正则（可选）"); marker[1].placeholder=String.raw`^\d{4}-\d{2}-\d{2}`;
    const include = field("仅保留包含文本"), exclude = field("排除包含文本");
    const enabled = el("input"); enabled.type="checkbox"; enabled.checked=editing?Boolean(task.enabled):true;
    name[1].required = path[1].required = true; store.required = true;
    path[1].placeholder = "/var/log/*.log";
    if (task.store_id) store.value=String(task.store_id);
    if (task.agent_id) agent.value=String(task.agent_id);
    target.value=task.target || "single";
    const continuationField=labeled("多行合并",continuation), presetField=labeled("内置模板",preset);
    function options() {
      const chosen=parserChoice.value;
      pattern[0].hidden=chosen!=="regex";
      delimiter[0].hidden=columns[0].hidden=!["csv","delimited"].includes(chosen);
      marker[0].hidden=["multiline","cri"].includes(chosen);
      continuationField.hidden=chosen!=="multiline"; presetField.hidden=chosen!=="preset";
      agent.disabled=target.value==="all";
    }
    function loadTemplate() {
      const source=lookup(templates,Number(template.value));
      parserChoice.value=source?.format || task.format || "raw";
      pattern[1].value=source?.pattern || ""; delimiter[1].value=source?.delimiter || ",";
      columns[1].value=(source?.columns||[]).join(","); continuation.value=source?.continuation || "stacktrace";
      marker[1].value=source?.start_pattern || "";
      include[1].value=source?.include_text || "";exclude[1].value=source?.exclude_text || "";
      if (source?.preset) preset.value=source.preset;
      options();
    }
    function fillTemplates(id) {
      template.replaceChildren(new Option("自定义解析", ""));
      for(const row of templates.filter(r=>r.store_id===Number(store.value))) template.add(new Option(row.name,row.id));
      template.value=id||"";loadTemplate();
    }
    fillTemplates(task.template_id);
    store.onchange=()=>fillTemplates(""); template.onchange=loadTemplate;
    target.onchange=options;parserChoice.onchange=options;
    const spec=()=>({format:parserChoice.value,delimiter:delimiter[1].value||",",columns:columns[1].value.split(",").map(s=>s.trim()).filter(Boolean),
      ...(!marker[0].hidden && marker[1].value?{start_pattern:marker[1].value}:{}),
      ...(parserChoice.value==="regex"?{pattern:pattern[1].value}:{}),...(parserChoice.value==="preset"?{preset:preset.value}:{}),
      ...(parserChoice.value==="multiline"?{continuation:continuation.value}:{}),include_text:include[1].value,exclude_text:exclude[1].value});
    const sample=el("textarea"), samples=el("details"), preview=el("div");
    sample.setAttribute("aria-label","样本日志"); sample.rows=3;
    append(samples,el("summary","","样本分析"),labeled("样本日志",sample),btn("预览解析结果",async()=>{
      preview.replaceChildren();
      try {
        const data=await request("/rd/templates/preview","POST",{store_id:Number(store.value),...spec(),lines:sample.value.split(/\r?\n/)});
        preview.append(note("匹配 "+data.items.length+" 条，过滤 "+data.filtered+" 条"),table(data.items));
      } catch(e){preview.append(message(e.message));}
    }),preview);
    const save=el("button","primary",editing?"保存采集任务":"创建采集任务");save.type="submit";
    append(f,name[0],labeled("分配范围",target),labeled("执行 Agent",agent),labeled("目标日志库",store),path[0],
      labeled("套用模板",template),labeled("解析模式",parserChoice),pattern[0],delimiter[0],columns[0],continuationField,presetField,
      marker[0],include[0],exclude[0],samples,labeled("启用",enabled),err,save);
    f.onsubmit=async e=>{
      e.preventDefault();save.disabled=true;err.replaceChildren();
      try {
        const definition=spec(), body={name:name[1].value,store_id:Number(store.value),path:path[1].value,target:target.value,
          enabled:enabled.checked,format:["raw","json"].includes(definition.format)?definition.format:"raw",parser:definition};
        if (agent.value && target.value!=="all") body.agent_id=Number(agent.value);
        if (template.value) body.template_id=Number(template.value);
        if (editing) body.id=task.id;
        await request(page.url,"POST",body);dialog.close();await showPage();toast("采集任务已保存");
      }catch(e){err.append(message(e.message));}finally{save.disabled=false;}
    };
    modal(editing?"编辑采集任务":"新增采集任务",f);
  }
  const ag=t=>t.target==="all"?"所有 Agent":lookup(agents,t.agent_id)?.name || String(t.agent_id);
  const st=t=>lookup(stores,t.store_id)?.name || String(t.store_id);
  const cols=[["ID",t=>t.id],["任务名",t=>t.name],["执行 Agent",ag],["目标日志库",st],["日志路径",t=>t.path],
    ["解析模式",t=>formatLabels[lookup(templates,t.template_id)?.format || t.format]],
    ["状态",t=>opBadge(t.enabled?"启用":"停用",t.enabled)]];
  const preview=opButton("templates","预览解析样本",{},"样本分析");
  opSearch(area,page,tasks,"按任务、Agent、日志库或路径搜索",t=>[t.name,ag(t),st(t),t.path].join(" "),
    filtered=>opGrid(filtered,cols,t=>[btn("编辑",()=>edit(t)),btn(t.enabled?"禁用":"启用",async()=>{
      await request(page.url,"POST",{id:t.id,action:"set-enabled",enabled:!t.enabled});await showPage();
    }),opButton("tasks","删除指定任务",{id:t.id,action:"delete"},"删除")],t=>rowDetails(page,t)),
    [btn("新增采集任务",()=>edit(),"primary"),preview]);
}

async function agentsWorkspace(area,page) {
  const agents=await operationItems("agents"), metrics=operationPage("metrics");
  function open(agent) {
    history.pushState({},"",uri(metrics)+"?agent_id="+encodeURIComponent(agent.id));
    showPage();
  }
  const cols=[["ID",a=>a.id],["主机名",a=>a.name],["上报主机",a=>a.host],["系统",a=>a.os_name],
    ["版本",a=>a.version],["状态",a=>opBadge(a.online?"在线":"离线",a.online)],
    ["最后心跳",a=>timestamp(a.last_seen)],["所属任务",a=>a.assigned_tasks?.length ?? 0]];
  opSearch(area,page,agents,"搜索主机名、系统或 Agent",a=>[a.name,a.host,a.os_name,a.id].join(" "),
    rows=>opGrid(rows,cols,metrics?a=>[btn("详情",()=>open(a))]:null,a=>rowDetails(page,a)),
    [opButton("agents","配置离线通知",{},"通知管理")]);
}
function bucketMetrics(items,key,start,end) {
  const seconds=Math.max(1,Math.ceil((end-start+1)/48)), buckets=new Map();
  for(const row of items) {
    if(!Number.isFinite(row[key]) || row.ts<start || row.ts>end)continue;
    const slot=start+Math.floor((row.ts-start)/seconds)*seconds;
    let bucket=buckets.get(slot);
    if(!bucket){bucket={at:slot,min:row[key],max:row[key],sum:0,count:0};buckets.set(slot,bucket);}
    bucket.min=Math.min(bucket.min,row[key]);bucket.max=Math.max(bucket.max,row[key]);
    bucket.sum+=row[key];bucket.count++;
  }
  return {seconds,points:[...buckets.values()].sort((a,b)=>a.at-b.at).map(b=>({...b,avg:b.sum/b.count}))};
}
function opMetricChart(items,key,label,unit,bounds) {
  const card=panel(label+"趋势"), canvas=el("canvas","op-metric-chart");
  const {start,end}=bounds, {seconds,points}=bucketMetrics(items,key,start,end);
  if(!points.length) return append(card,note("该时段暂无指标"));
  const count=points.reduce((n,p)=>n+p.count,0);
  canvas.width=740;canvas.height=208;
  canvas.setAttribute("role","img"); canvas.tabIndex=0;
  canvas.setAttribute("aria-label",label+"趋势，"+count+" 个样本，使用左右方向键查看分桶均值、最小值和最大值");
  const ctx=canvas.getContext("2d"), pad=48,right=720,top=16,bottom=167;
  const high=Math.max(1,...points.map(p=>p.max))*1.07;
  const fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:3});
  ctx.font='15px system-ui';
  for(let i=0;i<=4;i++){
    const y=bottom-(bottom-top)*i/4;
    ctx.strokeStyle="#38556a";ctx.fillStyle="#9db2c6";ctx.beginPath();ctx.moveTo(pad,y);ctx.lineTo(right,y);ctx.stroke();
    ctx.fillText(fmt.format(high*i/4),2,y+4);
  }
  const series=[["avg","平均","#63acff"],["min","最小","#3acfaa"],["max","最大","#f5bb60"]];
  const xPos=p=>pad+(right-pad)*(Math.min(end,p.at+seconds/2)-start)/Math.max(1,end-start);
  const yPos=v=>bottom-(bottom-top)*v/high;
  const legend=el("div","op-series-legend");
  for(const [key,title,color] of series) {
    const line=el("span","",title);line.style.setProperty("--op-color",color);legend.append(line);
    ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=2;ctx.beginPath();
    let lastAt;
    for(const p of points) {
      const x=xPos(p),y=yPos(p[key]);
      if(lastAt===undefined || p.at-lastAt>seconds)ctx.moveTo(x,y);else ctx.lineTo(x,y);
      lastAt=p.at;
    }
    ctx.stroke();
    for(const p of points){ctx.beginPath();ctx.arc(xPos(p),yPos(p[key]),2.6,0,Math.PI*2);ctx.fill();}
  }
  const labelTime=ts=>new Date(ts*1000).toLocaleTimeString("zh-CN",{hour12:false});
  ctx.fillStyle="#9db2c6";ctx.textAlign="left";ctx.fillText(labelTime(start),pad,bottom+25);
  ctx.textAlign="right";ctx.fillText(labelTime(end),right,bottom+25);
  const readout=el("output","op-readout");
  let selected=points.length-1;
  const show=()=>{
    const p=points[selected];
    readout.textContent=labelTime(p.at)+" · "+p.count+" 个样本 · "+series.map(([k,title])=>title+" "+fmt.format(p[k])+unit).join(" · ");
  };
  canvas.onpointermove=e=>{
    const rect=canvas.getBoundingClientRect(), target=(e.clientX-rect.left)*740/rect.width;
    selected=points.reduce((best,p,i)=>Math.abs(xPos(p)-target)<Math.abs(xPos(points[best])-target)?i:best,0);show();
  };
  canvas.onkeydown=e=>{
    if(!["ArrowRight","ArrowLeft","Home","End"].includes(e.key))return;
    e.preventDefault();selected=e.key==="Home"?0:e.key==="End"?points.length-1:
      Math.max(0,Math.min(points.length-1,selected+(e.key==="ArrowRight"?1:-1)));show();
  };
  show();
  const list=el("details");
  append(list,el("summary","","分桶数据"),opGrid(points,[
    ["起始时间",p=>timestamp(p.at)],["采样数",p=>p.count],["平均",p=>fmt.format(p.avg)+unit],
    ["最小",p=>fmt.format(p.min)+unit],["最大",p=>fmt.format(p.max)+unit]]));
  return append(card,legend,canvas,readout,note("每桶 "+seconds+" 秒，范围内共 "+count+" 个有效样本。"),list);
}
function nodeAction(pageId,label,presets,title=label) {
  const spec=operationPage(pageId)?.actions?.find(a=>a.label===label);
  if(!spec || (spec.admin && user.role!=="admin")) return null;
  const fields=spec.fields.filter(f=>f.key!=="agent_id");
  fields.push({key:"agent_id",label:"关联 Agent 编号",kind:"select",choices:[{label:String(presets.agent_id),value:presets.agent_id}]});
  return btn(title,()=>actionForm({...spec,fields},presets));
}
async function agentWorkspace(area,p) {
  const agents=operationPage("agents")?await operationItems("agents"):(await request(queryURL(p.url,{list:"1"}))).items;
  const params=new URLSearchParams(location.search), requested=params.get("agent_id");
  const agent=requested?agents.find(a=>String(a.id)===requested):agents[0];
  if (!agent) return append(area,note(requested?"节点不存在或不可访问":"尚无已登记节点"));
  const choices=select(agents.map(a=>({value:a.id,name:a.name})),null);
  choices.value=String(agent.id);choices.onchange=()=>go(choices.value, "metrics");
  const header=panel(agent.name,labeled("Agent",choices),
    agent.online===undefined?null:append(el("div","op-host-summary"),opBadge(agent.online?"在线":"离线",agent.online),
      el("span","","主机 "+(agent.host||"—")),el("span","","系统 "+(agent.os_name || "—")+" "+(agent.os_release||"")),
      el("span","","版本 "+(agent.version||"—")),el("span","","最后心跳 "+timestamp(agent.last_seen))));
  const definitions=[["metrics","主机监控"],["skills","运维操作"],["skillruns","操作记录"],["mcp","MCP 服务"],["schedules","定时任务"],["agent-files","备份记录"]]
    .filter(([id])=>operationPage(id));
  const active=definitions.find(([id])=>id===params.get("tab"))?.[0] || "metrics";
  function go(id,tab) {
    history.pushState({},"",uri(p)+"?"+new URLSearchParams({agent_id:id,tab}));
    showPage();
  }
  const bar=el("nav","op-tabs"), content=el("div","op-tab");
  bar.setAttribute("aria-label","节点详情");
  for(const [id,title] of definitions) {
    const a=el("a","",title);a.href=uri(p)+"?"+new URLSearchParams({agent_id:agent.id,tab:id});
    if(active===id)a.setAttribute("aria-current","page");
    a.onclick=e=>{if(!e.metaKey&&!e.ctrlKey&&!e.shiftKey){e.preventDefault();go(agent.id,id);}};
    bar.append(a);
  }
  append(area,header,bar,content);
  if(active==="metrics")return metricsPage(content,p,agent);
  const ownerPage=operationPage(active), linked={agent_id:agent.id};
  const rows=await operationItems(active,linked);
  if(active==="skills"){
    const side=el("div","op-skills"), detail=el("div","op-skill-detail"), search=el("input");
    search.placeholder="搜索技能";search.setAttribute("aria-label","搜索技能");
    const list=el("div");side.append(search,list);
    function show(item) {
      const run=ownerPage.actions.find(a=>a.path==="/rd/skill-runs");
      const execute=run && user.role==="admin"?btn("执行检查",()=>{
        const fields=run.fields.map(f=>f.key==="skill"?{...f,choices:[item.id],value:item.id}:f.key==="agent_id"?
          {key:"agent_id",label:"关联 Agent 编号",kind:"select",choices:[agent.id],value:agent.id}:f);
        actionForm({...run,fields},{skill:item.id,agent_id:agent.id});
      }):null;
      detail.replaceChildren(el("h3","",item.name),note(item.purpose),pairs({"风险等级":item.risk,"超时":item.timeout_sec+" 秒",
        "执行预览":item.preview,"参数":item.parameters,"凭据":item.credentials}),...(execute?[execute]:[]));
    }
    function draw(){list.replaceChildren();for(const s of rows.filter(r=>r.name.toLowerCase().includes(search.value.trim().toLowerCase())))
      list.append(btn(s.name,()=>show(s)));if(!list.children.length)list.append(note("没有匹配的技能"));}
    draw();search.oninput=draw;detail.append(note("请选择技能查看执行信息"));
    return append(content,panel("技能库",append(el("div","op-skill-grid"),side,detail)));
  }
  if(active==="mcp"){
    const cards=el("div","op-mcp-grid");
    for(const link of rows){
      const read=ownerPage.actions.find(a=>a.label==="检查或读取");
      const check=btn("测试连接",()=>{
        if(!link.id)return actionForm(ownerPage.actions[0]);
        return actionForm(read,{id:link.id,action:"check"},[link]);
      });
      const actions=el("div","toolbar");append(actions,check);
      if(link.id)append(actions,opButton(active,"保存连接",link,"编辑"),opButton(active,"删除指定连接",{id:link.id,action:"delete"},"删除"));
      cards.append(panel(link.name,opBadge(link.enabled||link.configured?"启用":"停用",link.enabled||link.configured),
        note((link.kind || "MCP")+" · "+(link.agent_id?"当前节点":"平台共享")),actions));
    }
    return append(content,nodeAction("mcp","保存连接",linked,"新增节点连接"),cards,!rows.length?note("暂无连接"):null);
  }
  if(active==="schedules"){
    return append(content,nodeAction("schedules","新建定时任务",linked),
      panel("节点定时任务",opGrid(rows,[["任务名",r=>r.name],["关联技能",r=>r.skill],["Cron 表达式",r=>r.cron_expr||"—"],
        ["运行间隔",r=>r.interval_min+" 分钟"],["下次运行",r=>timestamp(r.next_at)],["状态",r=>opBadge(r.enabled?"启用":"停用",r.enabled)]],null,r=>rowDetails(ownerPage,r))));
  }
  const backup=active==="agent-files";
  const cols=backup?[["ID",r=>r.id],["备份时间",r=>timestamp(r.created)],["任务编号",r=>r.task_id],["文件名",r=>r.filename],
    ["文件大小",r=>num(r.size_bytes)+" B"],["状态",r=>opBadge(r.status==="saved"?"已保存":r.status,r.status==="saved")],["耗时",r=>r.duration_ms+" ms"]]:
    [["ID",r=>r.id],["执行时间",r=>timestamp(r.ts)],["操作来源",r=>r.source],["技能",r=>r.skill],["执行器",r=>r.executor],["耗时",r=>r.elapsed_ms+" ms"]];
  const search=el("input"), list=el("div");
  search.placeholder=backup?"筛选任务或文件名":"筛选技能或操作来源";search.setAttribute("aria-label",search.placeholder);
  const draw=()=>list.replaceChildren(opGrid(rows.filter(row=>cols.some(([,f])=>String(f(row)).toLowerCase().includes(search.value.trim().toLowerCase()))),
    cols,backup?r=>[btn("下载",async()=>returnedFile(await request("/rd/vault/agent-files/"+r.id))),
      opButton("agent-files","删除指定备份",{id:r.id},"删除")]:r=>[btn("查看详情",()=>rowDetails(ownerPage,r))],r=>rowDetails(ownerPage,r)));
  draw();search.oninput=draw;
  return append(content,panel(backup?"备份记录":"操作记录",search,list));
}

// ---------------------------------------------------------------------------
// Vector（日志面）与 Categraf（指标面）统一可视化采集工作台
// v0.4.12: 顶部环境切换条与外部非托管静态拨测只读发现/转入托管
// v0.4.14: 默认选中测试环境（test）并保持会话选择，修复筛选态预览目标与新建拨测 env= 默认标签
// ---------------------------------------------------------------------------
let collectorHubActiveTab = "nodes";
let collectorHubEnvFilter = null;

async function collectorHubWorkspace(area, page) {
  const data = await request("/rd/collectors/overview");
  const allNodes = data.nodes || [];
  const allVectorTasks = data.vector_tasks || [];
  const allCategrafConfigs = data.categraf_configs || [];
  const allHttpProbes = data.http_probes || [];
  const allExternalProbes = data.external_probes || [];
  const envs = (data.envs && data.envs.length) ? data.envs : [
    { code: "test", name: "测试环境", color: "blue" },
    { code: "prod", name: "生产环境", color: "red" },
  ];
  const tokens = data.tokens || [];
  const stores = data.stores || [];
  const healthAudit = data.health_audit || { status: "ok", summary: {}, findings: [] };

  const matchCollectorEnv = (itemEnv, host) => {
    if (collectorHubEnvFilter === "all") return true;
    const e = String(itemEnv || "").toLowerCase();
    if (e === "all" || host === "*") return true;
    return e === collectorHubEnvFilter;
  };
  const hostChoices = [
    { value: "*", name: "*（全部已接入节点）" },
    ...allNodes.map((n) => ({ value: n.host, name: `${n.host}（${n.online ? "在线" : "离线"}${n.ip ? " · " + n.ip : ""}）` })),
  ];

  function makeCodePreview(text, label = "复制配置") {
    const wrap = el("div", "code-preview-wrap");
    const bar = el("div", "code-preview-bar");
    const copyBtn = btn(label, () => {
      copyText(text).then(() => {
        copyBtn.textContent = "已复制 ✓";
        toast("已复制到剪贴板");
        setTimeout(() => { copyBtn.textContent = label; }, 1800);
      });
    });
    copyBtn.className = "code-copy-btn";
    append(bar, copyBtn);
    const pre = el("pre", "mono code-preview", text);
    append(wrap, bar, pre);
    return wrap;
  }

  async function previewVector(host) {
    const target = host && host !== "*" ? host : (allNodes[0]?.host || "app-node-01");
    try {
      const res = await request("/rd/collectors/vector-preview?host=" + encodeURIComponent(target));
      const hint = el("div", "modal-info-banner",
        "页面预览自动脱敏 X-YXL-Key；节点通过接入 Token 同步时自动下发真实密钥并经 vector validate 校验后热重载。");
      modal(`Vector 配置预览 · ${res.host}（rev=${res.revision}）`,
        hint,
        makeCodePreview(res.toml || "", "复制 Vector 配置"));
    } catch (e) { toast(e.message); }
  }

  async function previewCategraf(host) {
    const target = host && host !== "*" ? host : (allNodes[0]?.host || "app-node-01");
    try {
      const res = await request("/rd/collectors/categraf-preview?host=" + encodeURIComponent(target));
      const files = res.files || {};
      const text = Object.keys(files).length
        ? Object.entries(files).map(([k, v]) => `### ${k}\n${v}`).join("\n")
        : "# 该主机尚未匹配到已启用的 Categraf 指标配置";
      const hint = el("div", "modal-info-banner",
        `采集间隔：${res.interval_sec}s · 上报地址：${res.remote_write_url || "未配置"}`);
      modal(`Categraf 配置预览 · ${res.host}（rev=${res.revision}）`,
        hint,
        makeCodePreview(text, "复制 Categraf 配置"));
    } catch (e) { toast(e.message); }
  }

  function openTokenModal() {
    const f = el("form", "stack"), err = el("div"), out = el("div");
    const [nameWrap, nameInput] = field("令牌名称", "text", "node-" + new Date().toISOString().slice(0, 10));
    nameInput.required = true;
    const submit = el("button", "primary", "生成接入令牌与命令");
    submit.type = "submit";
    append(f, note("在目标服务器运行下方同步脚本后，节点会自动上报心跳并出现在「目标主机」下拉框中。"), nameWrap, err, submit, out);
    f.onsubmit = async (e) => {
      e.preventDefault(); submit.disabled = true; err.replaceChildren(); out.replaceChildren();
      try {
        const res = await request("/rd/collectors/tokens", "POST", { name: nameInput.value.trim() });
        const origin = location.origin;
        const cmd = [
          `curl -fsSL "${origin}/rd/collectors/agent-sync.py" -o /usr/local/bin/yxl_collector_sync.py`,
          `chmod +x /usr/local/bin/yxl_collector_sync.py`,
          `python3 /usr/local/bin/yxl_collector_sync.py --server "${origin}" --token "${res.token}" --host "$(hostname)" --vector-container yxl-vector --vector-config /data/software/yxl/vector.toml`,
        ].join(" && \\\n");
        out.append(
          el("div", "modal-info-banner", "接入令牌仅显示一次，请立即复制保存："),
          el("output", "mono", res.token),
          note("目标服务器执行命令："),
          makeCodePreview(cmd, "复制接入命令")
        );
        await showPage();
      } catch (ex) { err.append(message(ex.message)); submit.disabled = false; }
    };
    modal("生成节点接入命令", f);
  }

  function openVectorTaskModal(task = {}) {
    const editing = Boolean(task.id);
    const f = el("form", "stack"), err = el("div");
    const [nameWrap, nameInput] = field("任务名称", "text", task.name || "");
    nameInput.required = true;
    const hostSel = select(hostChoices, null);
    if (task.host && hostChoices.some((h) => h.value === task.host)) hostSel.value = task.host;
    else if (nodes.length) hostSel.value = nodes[0].host;
    const [customHostWrap, customHostInput] = field("或手动输入目标主机名（可选，优先级高于下拉）", "text",
      task.host && !hostChoices.some((h) => h.value === task.host) ? task.host : "");
    const storeSel = select(stores.map((s) => ({ value: String(s.id), name: `#${s.id} ${s.name}` })), null);
    if (task.store_id) storeSel.value = String(task.store_id);
    const kindSel = select([
      { value: "file", name: "宿主机文件日志（file）" },
      { value: "docker", name: "Docker 容器日志（docker_logs）" },
      { value: "both", name: "文件 + Docker 容器（both）" },
    ], null);
    kindSel.value = task.source_kind || "file";

    const incArea = el("textarea"); incArea.rows = 3;
    incArea.value = (task.include || ["/data/application/**/*.log"]).join("\n");
    const excArea = el("textarea"); excArea.rows = 4;
    excArea.value = (task.exclude || data.default_excludes || []).join("\n");
    const ctrArea = el("textarea"); ctrArea.rows = 4;
    ctrArea.placeholder = "每行一个容器名前缀，如：\nnginx-gateway\norder-service";
    ctrArea.value = (task.containers || []).join("\n");
    const [keyWrap, keyInput] = field("目标日志库 API Key（该库首次托管时填写，已绑定可留空）", "password", "");
    const enabledBox = el("input"); enabledBox.type = "checkbox"; enabledBox.checked = editing ? Boolean(task.enabled) : true;

    const incWrap = labeled("文件采集路径 include（每行一条 Glob）", incArea);
    const excWrap = labeled("文件排除路径 exclude（默认内置低 CPU 规则）", excArea);
    const ctrWrap = labeled("Docker 容器名前缀（每行一条）", ctrArea);
    function toggleKind() {
      const k = kindSel.value;
      incWrap.hidden = excWrap.hidden = k === "docker";
      ctrWrap.hidden = k === "file";
    }
    kindSel.onchange = toggleKind;
    toggleKind();

    const save = el("button", "primary", editing ? "保存并递增版本" : "创建 Vector 任务");
    save.type = "submit";
    append(f, nameWrap, labeled("目标主机（来自已心跳节点）", hostSel), customHostWrap,
      labeled("目标日志库", storeSel), labeled("采集类型", kindSel),
      incWrap, excWrap, ctrWrap, keyWrap, labeled("启用任务", enabledBox), err, save);
    f.onsubmit = async (e) => {
      e.preventDefault(); save.disabled = true; err.replaceChildren();
      try {
        const payload = {
          ...(editing ? { id: task.id } : {}),
          name: nameInput.value.trim(),
          host: customHostInput.value.trim() || hostSel.value,
          store_id: Number(storeSel.value),
          source_kind: kindSel.value,
          include: incArea.value,
          exclude: excArea.value,
          containers: ctrArea.value,
          enabled: enabledBox.checked,
          ...(keyInput.value.trim() ? { api_key: keyInput.value.trim() } : {}),
        };
        await request("/rd/collectors/vector-tasks", "POST", payload);
        dialog.close(); toast("Vector 采集任务已保存，节点将在下一轮心跳自动校验并热重载"); await showPage();
      } catch (ex) { err.append(message(ex.message)); save.disabled = false; }
    };
    modal(editing ? `编辑 Vector 任务 · ${task.name}` : "新增 Vector 日志采集任务", f);
  }

  function openCategrafModal(cfg = {}) {
    const editing = Boolean(cfg.id);
    const f = el("form", "stack"), err = el("div");
    const [nameWrap, nameInput] = field("配置名称", "text", cfg.name || "");
    nameInput.required = true;
    const hostSel = select(hostChoices, null);
    if (cfg.host && hostChoices.some((h) => h.value === cfg.host)) hostSel.value = cfg.host;
    else hostSel.value = "*";
    const [customHostWrap, customHostInput] = field("或手动输入目标主机名（可选）", "text",
      cfg.host && !hostChoices.some((h) => h.value === cfg.host) ? cfg.host : "");
    const selected = new Set(cfg.plugins || ["cpu", "mem", "disk", "diskio", "net", "system", "processes"]);
    const pluginBox = el("div", "toolbar");
    pluginBox.style.cssText = "flex-wrap:wrap;gap:8px;";
    const boxes = [];
    for (const p of (data.available_plugins || [])) {
      const cb = el("input"); cb.type = "checkbox"; cb.value = p; cb.checked = selected.has(p);
      boxes.push(cb);
      const lbl = el("label", "");
      if (p === "docker") {
        lbl.title = "自动按低基数模板下发（>=30s 间隔、关闭 container_id 与镜像标签透传、剔除 blkio/network 冗余指标）";
      }
      lbl.style.cssText = "display:inline-flex;align-items:center;gap:4px;padding:4px 8px;border:1px solid var(--rd-line,#25364d);border-radius:6px;cursor:pointer;";
      lbl.append(cb, document.createTextNode(p));
      pluginBox.append(lbl);
    }
    const [intWrap, intInput] = field("采集间隔（秒）", "number", String(cfg.interval_sec || 15));
    const [urlWrap, urlInput] = field("VictoriaMetrics 上报地址", "text", cfg.remote_write_url || data.default_vm_url || "");
    const extraArea = el("textarea"); extraArea.rows = 3; extraArea.value = cfg.extra_toml || "";
    const enabledBox = el("input"); enabledBox.type = "checkbox"; enabledBox.checked = editing ? Boolean(cfg.enabled) : true;
    const save = el("button", "primary", editing ? "保存并递增版本" : "创建 Categraf 配置");
    save.type = "submit";
    append(f, nameWrap, labeled("目标主机", hostSel), customHostWrap,
      labeled("启用指标插件", pluginBox), intWrap, urlWrap,
      labeled("附加自定义 TOML（可选）", extraArea), labeled("启用配置", enabledBox), err, save);
    f.onsubmit = async (e) => {
      e.preventDefault(); save.disabled = true; err.replaceChildren();
      try {
        const plugins = boxes.filter((b) => b.checked).map((b) => b.value);
        await request("/rd/collectors/categraf-configs", "POST", {
          ...(editing ? { id: cfg.id } : {}),
          name: nameInput.value.trim(),
          host: customHostInput.value.trim() || hostSel.value,
          plugins,
          interval_sec: Number(intInput.value || 15),
          remote_write_url: urlInput.value.trim(),
          extra_toml: extraArea.value,
          enabled: enabledBox.checked,
        });
        dialog.close(); toast("Categraf 指标配置已保存"); await showPage();
      } catch (ex) { err.append(message(ex.message)); save.disabled = false; }
    };
    modal(editing ? `编辑 Categraf 配置 · ${cfg.name}` : "新增 Categraf 指标采集配置", f);
  }

  const probeCategoryNames = {
    esa: "阿里云 ESA",
    cdn: "阿里云 CDN",
    frontend: "业务前端",
    site: "其他站点/接口",
  };

  function openProbeAlertGuide() {
    const promql = [
      "# 1. 域名/CDN/ESA 不可达或状态码异常（持续 2 分钟触发）",
      'http_response_result_code != 0',
      "",
      "# 2. 访问总延迟超过 2 秒（按拨测任务与目标 URL 维度告警）",
      'http_response_response_time > 2',
      "",
      "# 3. 仅监控阿里云 ESA 或 CDN 分类的慢响应（超过 1.5 秒）",
      'http_response_response_time{category=~"esa|cdn"} > 1.5',
      "",
      "# 4. HTTP 状态码返回 5xx（边缘或回源故障）",
      'http_response_http_response_code >= 500',
    ].join("\n");
    // v0.4.2: 统一对外品牌文案为 ObsHub（观澜），消除面向用户的“夜莺”残留
    modal("ObsHub 延迟与可用性告警参考（可直接复制）",
      el("div", "modal-info-banner",
        "保存拨测任务后，Categraf 会自动生成 input.http_response/http_response.toml 并将指标写入 VictoriaMetrics。前往 ObsHub「告警规则」粘贴下方 PromQL 即可完成告警配置。"),
      makeCodePreview(promql, "复制告警 PromQL"));
  }

  function openHttpProbeModal(probe = {}) {
    const editing = Boolean(probe.id);
    const f = el("form", "stack"), err = el("div");
    const [nameWrap, nameInput] = field("任务名称（如：阿里云ESA主站、CDN静态资源）", "text", probe.name || "");
    nameInput.required = true;
    const catSel = select([
      { value: "esa", name: "阿里云 ESA（边缘安全加速）" },
      { value: "cdn", name: "阿里云 CDN（静态内容分发）" },
      { value: "frontend", name: "业务前端（页面 / API 入口）" },
      { value: "site", name: "其他站点 / 健康检查接口" },
    ], null);
    catSel.value = probe.category || "esa";

    const hostSel = select(hostChoices, null);
    if (probe.host && hostChoices.some((h) => h.value === probe.host)) hostSel.value = probe.host;
    else hostSel.value = "*";
    const [customHostWrap, customHostInput] = field("或手动输入指定探测节点主机名（可选，留空按上方选择）", "text",
      probe.host && !hostChoices.some((h) => h.value === probe.host) ? probe.host : "");

    const targetArea = el("textarea"); targetArea.rows = 4;
    targetArea.required = true;
    targetArea.placeholder = "每行一个完整 URL，例如：\nhttps://www.example.com/\nhttps://cdn.example.com/favicon.ico\nhttps://api.example.com/health";
    targetArea.value = (probe.targets || []).join("\n");

    const methodSel = select([
      { value: "GET", name: "GET（推荐，测完整响应耗时）" },
      { value: "HEAD", name: "HEAD（轻量，仅测响应头与首包）" },
      { value: "POST", name: "POST" },
    ], null);
    methodSel.value = probe.method || "GET";

    const [intWrap, intInput] = field("探测间隔（秒，阿里云 ESA 建议 30~60 秒防频控）", "number", String(probe.interval_sec || 30));
    const [timeoutWrap, timeoutInput] = field("超时时间（秒）", "number", String(probe.timeout_sec || 5));
    const [codeWrap, codeInput] = field("期望 HTTP 状态码（填 0 表示不校验状态码）", "number", String(probe.expect_code ?? 200));

    const headerArea = el("textarea"); headerArea.rows = 3;
    headerArea.placeholder = "每行一条 Key: Value（阿里云 ESA 建议配置专属 Header 并在控制台放行）\nUser-Agent: ObsHub-Probe/1.0\nX-ObsHub-Probe: allow-probe";
    const defaultHeaders = editing
      ? Object.entries(probe.headers || {}).map(([k, v]) => `${k}: ${v}`).join("\n")
      : "User-Agent: ObsHub-Probe/1.0";
    headerArea.value = defaultHeaders;

    const labelArea = el("textarea"); labelArea.rows = 2;
    labelArea.placeholder = "可选，每行一条 key=value，用于 ObsHub 看板按业务/环境筛选：\nenv=prod\nbiz=mall";
    const defaultLabelsText = Object.entries(probe.labels || {}).map(([k, v]) => `${k}=${v}`).join("\n")
      || (!editing && collectorHubEnvFilter && collectorHubEnvFilter !== "all" ? `env=${collectorHubEnvFilter}` : "");
    labelArea.value = defaultLabelsText;

    const followBox = el("input"); followBox.type = "checkbox";
    followBox.checked = editing ? Boolean(probe.follow_redirects) : true;
    const insecureBox = el("input"); insecureBox.type = "checkbox";
    insecureBox.checked = editing ? Boolean(probe.insecure_skip_verify) : false;
    const enabledBox = el("input"); enabledBox.type = "checkbox";
    enabledBox.checked = editing ? Boolean(probe.enabled) : true;

    const save = el("button", "primary", editing ? "保存并下发新版本" : "创建站点拨测任务");
    save.type = "submit";
    append(f,
      el("div", "modal-info-banner",
        "保存后将自动生成 Categraf 标准 input.http_response/http_response.toml 配置并热下发到所选节点。若目标接入了阿里云 ESA，建议在 ESA 控制台放行探测机 IP 或下方自定义 Header。"),
      nameWrap,
      labeled("业务分类", catSel),
      labeled("探测节点（* 表示全部已接入 Categraf 节点）", hostSel),
      customHostWrap,
      labeled("目标 URL 列表（每行一个 http:// 或 https:// 地址）", targetArea),
      labeled("请求方式", methodSel),
      intWrap, timeoutWrap, codeWrap,
      labeled("自定义请求头（可选，每行 Key: Value）", headerArea),
      labeled("自定义指标标签（可选，每行 key=value）", labelArea),
      labeled("自动跟随 301/302 重定向", followBox),
      labeled("忽略自签名 TLS 证书错误", insecureBox),
      labeled("启用拨测任务", enabledBox),
      err, save);

    f.onsubmit = async (e) => {
      e.preventDefault(); save.disabled = true; err.replaceChildren();
      try {
        await request("/rd/collectors/http-probes", "POST", {
          ...(editing ? { id: probe.id } : {}),
          name: nameInput.value.trim(),
          category: catSel.value,
          host: customHostInput.value.trim() || hostSel.value,
          targets: targetArea.value,
          method: methodSel.value,
          interval_sec: Number(intInput.value || 30),
          timeout_sec: Number(timeoutInput.value || 5),
          expect_code: Number(codeInput.value === "" ? 200 : codeInput.value),
          headers: headerArea.value,
          labels: labelArea.value,
          follow_redirects: followBox.checked,
          insecure_skip_verify: insecureBox.checked,
          enabled: enabledBox.checked,
        });
        dialog.close();
        toast("站点拨测任务已保存，Categraf 节点将自动同步");
        await showPage();
      } catch (ex) { err.append(message(ex.message)); save.disabled = false; }
    };
    modal(editing ? `编辑站点拨测 · ${probe.name}` : "新增站点 / CDN / ESA 延迟拨测", f);
  }

  // 页面顶部环境切换条 + 标签切换（原位重绘，避免 app.js staging 节点转移后失联）
  const envBar = el("div", "lq-env-bar");
  envBar.style.marginBottom = "10px";
  const envLabel = el("span", "muted", "运行环境：");
  envLabel.style.fontSize = "12px";
  envLabel.style.fontWeight = "600";
  const envSeg = el("div", "lq-env-seg");
  envBar.append(envLabel, envSeg);

  const tabs = el("nav", "op-tabs"), body = el("div", "op-tab");
  const envItems = [...envs, { code: "all", name: "全部", color: "slate" }];
  if (collectorHubEnvFilter === null || !envItems.some((it) => it.code === collectorHubEnvFilter)) {
    collectorHubEnvFilter = envItems.some((it) => it.code === "test")
      ? "test"
      : (data.default_env && envItems.some((it) => it.code === data.default_env) ? data.default_env : (envItems[0]?.code || "all"));
  }
  let activeTab = ["nodes", "vector", "categraf", "http_probes", "tokens"].includes(collectorHubActiveTab)
    ? collectorHubActiveTab : "nodes";

  function renderEnvFilteredWorkspace() {
    const nodes = allNodes.filter((n) => matchCollectorEnv(n.env, n.host));
    const vectorTasks = allVectorTasks.filter((t) => matchCollectorEnv(t.env, t.host));
    const categrafConfigs = allCategrafConfigs.filter((c) => matchCollectorEnv(c.env, c.host));
    const httpProbes = allHttpProbes.filter((p) => matchCollectorEnv(p.env, p.host));
    const externalProbes = allExternalProbes.filter((p) => matchCollectorEnv(p.env, p.host));

    envSeg.replaceChildren();
    envItems.forEach((it) => {
      const label = it.code === "all" ? "全部" : (it.name && it.name !== it.code ? `${it.name} (${it.code})` : it.code);
      const b = el("button", `lq-env-btn${collectorHubEnvFilter === it.code ? " active" : ""}`);
      b.type = "button";
      b.dataset.color = it.color || "slate";
      if (it.code !== "all") {
        b.append(el("span", "lq-env-dot"));
      }
      b.append(document.createTextNode(label));
      b.onclick = () => {
        collectorHubEnvFilter = it.code;
        renderEnvFilteredWorkspace();
      };
      envSeg.append(b);
    });

    const tabDefs = [
      ["nodes", `节点状态（${nodes.length}）`],
      ["vector", `Vector 日志采集（${vectorTasks.length}）`],
      ["categraf", `Categraf 指标采集（${categrafConfigs.length}）`],
      ["http_probes", `站点 / CDN 拨测（${httpProbes.length}）`],
      ["tokens", `接入令牌（${tokens.length}）`],
    ];
    const tabButtons = [];
    tabs.replaceChildren();
    for (const [key, label] of tabDefs) {
      const b = btn(label, () => { activeTab = key; collectorHubActiveTab = key; drawTab(); });
      tabButtons.push([key, b]);
      tabs.append(b);
    }

  // v0.4.6.6: 采集健康巡检卡片（展示重复采集、指纹碰撞、悬空句柄、超大单文件等只读体检结果）
  function buildHealthAuditCard() {
    const findings = healthAudit.findings || [];
    const sum = healthAudit.summary || {};
    const statusText = healthAudit.status === "error"
      ? `发现 ${sum.error_count || 0} 项严重异常、${sum.warn_count || 0} 项优化建议`
      : healthAudit.status === "warn"
        ? `全部节点正常，发现 ${sum.warn_count || 0} 项配置/磁盘优化建议`
        : `全量采集健康（${sum.nodes_online ?? nodes.length}/${sum.nodes_total ?? nodes.length} 节点在线，0 异常）`;
    const banner = el("div", "modal-info-banner");
    banner.style.display = "flex";
    banner.style.justifyContent = "space-between";
    banner.style.alignItems = "center";
    banner.style.gap = "12px";
    banner.style.marginBottom = findings.length ? "10px" : "0";
    append(banner,
      el("span", "", `采集健康巡检：${statusText}`),
      opBadge(healthAudit.status === "ok" ? "健康" : (healthAudit.status === "error" ? "异常" : "待优化"), healthAudit.status === "ok"));
    if (!findings.length) {
      return panel("采集健康自检", banner);
    }
    const fCols = [
      ["级别", (f) => opBadge(f.severity === "error" ? "严重" : "提醒", f.severity !== "error")],
      ["主机", (f) => f.host],
      ["问题项", (f) => f.title],
      ["实测详情", (f) => f.detail],
      ["零中断优化建议", (f) => f.suggestion],
    ];
    return panel("采集健康自检（只读巡检）", banner, opGrid(findings, fCols));
  }

  function formatNodeHealthHint(n) {
    const msgs = [];
    if (n.vector_error) msgs.push(n.vector_error);
    if (n.categraf_error) msgs.push(n.categraf_error);
    const vh = (n.meta && n.meta.vector_health) || {};
    if (vh.fingerprint_collisions > 0) msgs.push(`指纹碰撞 ${vh.fingerprint_collisions} 次`);
    if (Array.isArray(vh.deleted_open_logs) && vh.deleted_open_logs.length) msgs.push(`悬空日志句柄 ${vh.deleted_open_logs.length} 个`);
    if (Array.isArray(vh.oversized_logs) && vh.oversized_logs.length) msgs.push(`超大日志 ${vh.oversized_logs.length} 个`);
    return msgs.length ? msgs.join(" · ") : "正常";
  }

  function drawTab() {
    for (const [key, b] of tabButtons) b.setAttribute("aria-pressed", String(key === activeTab));
    if (activeTab === "nodes") {
      const top = append(el("div", "toolbar"), btn("生成节点接入命令", openTokenModal), btn("刷新状态", () => showPage()));
      const cols = [
        ["主机名", (n) => n.host],
        ["IP", (n) => n.ip || "—"],
        ["在线状态", (n) => opBadge(n.online ? "在线" : "离线", n.online)],
        ["Vector（日志）", (n) => opBadge(n.vector_status + (n.vector_rev ? ` · r${n.vector_rev}` : ""), n.vector_status === "online")],
        ["Categraf（指标）", (n) => opBadge(n.categraf_status + (n.categraf_rev ? ` · r${n.categraf_rev}` : ""), n.categraf_status === "online")],
        ["最后心跳", (n) => n.last_seen ? timestamp(new Date(n.last_seen * 1000).toISOString()) : "—"],
        ["告警/健康状态", (n) => formatNodeHealthHint(n)],
      ];
      body.replaceChildren(
        buildHealthAuditCard(),
        panel("已接入采集节点（Vector + Categraf）", top,
          nodes.length ? opGrid(nodes, cols, (n) => [
            btn("预览 Vector 配置", () => previewVector(n.host)),
            btn("预览 Categraf 配置", () => previewCategraf(n.host)),
          ]) : note("暂无已上报心跳的节点，点击「生成节点接入命令」在目标服务器执行即可自动上线。"))
      );
      return;
    }
    if (activeTab === "vector") {
      const top = append(el("div", "toolbar"), btn("新增 Vector 采集任务", () => openVectorTaskModal()),
        btn("预览合并配置", () => previewVector((nodes[0] || allNodes[0])?.host || "app-node-01")));
      const cols = [
        ["任务名称", (t) => t.name],
        ["目标主机", (t) => t.host],
        ["目标日志库", (t) => `${t.store_name} (#${t.store_id})`],
        ["采集类型", (t) => ({ file: "文件", docker: "Docker", both: "文件+Docker" }[t.source_kind] || t.source_kind)],
        ["路径 / 容器摘要", (t) => [...(t.include || []), ...(t.containers || []).map((c) => "docker:" + c)].slice(0, 3).join(" , ") || "—"],
        ["密钥", (t) => opBadge(t.key_bound ? "已托管" : "待绑定", t.key_bound)],
        ["状态", (t) => opBadge(t.enabled ? `启用 · v${t.revision}` : "停用", t.enabled)],
      ];
      body.replaceChildren(panel("Vector 可视化日志采集任务", top,
        vectorTasks.length ? opGrid(vectorTasks, cols, (t) => [
          btn("编辑", () => openVectorTaskModal(t)),
          btn("预览", () => previewVector(t.host)),
          btn("删除", async () => {
            await request("/rd/collectors/vector-tasks/" + t.id, "DELETE");
            toast("已删除 Vector 任务"); await showPage();
          }),
        ]) : note("暂无 Vector 采集任务，点击「新增 Vector 采集任务」可视化配置。")));
      return;
    }
    if (activeTab === "categraf") {
      const top = append(el("div", "toolbar"), btn("新增 Categraf 指标配置", () => openCategrafModal()),
        btn("预览配置包", () => previewCategraf((nodes[0] || allNodes[0])?.host || "app-node-01")));
      const cols = [
        ["配置名称", (c) => c.name],
        ["目标主机", (c) => c.host],
        ["启用插件", (c) => (c.plugins || []).join(", ")],
        ["采集间隔", (c) => c.interval_sec + " s"],
        ["上报地址", (c) => c.remote_write_url || "—"],
        ["状态", (c) => opBadge(c.enabled ? `启用 · v${c.revision}` : "停用", c.enabled)],
      ];
      body.replaceChildren(panel("Categraf 指标采集配置", top,
        categrafConfigs.length ? opGrid(categrafConfigs, cols, (c) => [
          btn("编辑", () => openCategrafModal(c)),
          btn("预览", () => previewCategraf(c.host)),
          btn("删除", async () => {
            await request("/rd/collectors/categraf-configs/" + c.id, "DELETE");
            toast("已删除 Categraf 配置"); await showPage();
          }),
        ]) : note("暂无 Categraf 指标配置，点击「新增 Categraf 指标配置」勾选主机与组件插件。")));
      return;
    }
    if (activeTab === "http_probes") {
      const top = append(el("div", "toolbar"),
        btn("新增 CDN / ESA / 前端拨测", () => openHttpProbeModal()),
        btn("预览下发配置", () => previewCategraf((nodes[0] || allNodes[0])?.host || "app-node-01")),
        btn("ObsHub 告警 PromQL 参考", openProbeAlertGuide));
      const cols = [
        ["任务名称", (p) => p.name],
        ["分类", (p) => probeCategoryNames[p.category] || p.category],
        ["探测节点", (p) => p.host],
        ["目标 URL", (p) => {
          const list = p.targets || [];
          return list.length <= 2 ? list.join(" , ") : `${list.slice(0, 2).join(" , ")} 等 ${list.length} 个`;
        }],
        ["周期 / 超时", (p) => `${p.interval_sec}s / ${p.timeout_sec}s`],
        ["期望码", (p) => p.expect_code ? String(p.expect_code) : "不限"],
        ["状态", (p) => opBadge(p.enabled ? `启用 · v${p.revision}` : "停用", p.enabled)],
      ];
      const managedPanel = panel("站点 / 阿里云 CDN & ESA 延迟拨测（Categraf http_response）", top,
        httpProbes.length ? opGrid(httpProbes, cols, (p) => [
          btn("编辑", () => openHttpProbeModal(p)),
          btn("预览 TOML", () => previewCategraf(p.host)),
          btn("删除", async () => {
            await request("/rd/collectors/http-probes/" + p.id, "DELETE");
            toast("已删除站点拨测任务"); await showPage();
          }),
        ]) : note("当前筛选条件下暂无已托管的站点拨测任务。点击「新增 CDN / ESA / 前端拨测」创建，或查看下方外部上报拨测。"));

      if (!externalProbes.length) {
        body.replaceChildren(managedPanel);
        return;
      }
      const extDetails = el("details");
      extDetails.style.marginTop = "12px";
      const extSummary = el("summary", "", `发现 ${externalProbes.length} 项外部静态配置上报的拨测（未由 ObsHub 托管，点击展开）`);
      extSummary.style.cursor = "pointer";
      extSummary.style.fontWeight = "600";
      extSummary.style.fontSize = "13px";
      extSummary.style.padding = "8px 0";
      const extCols = [
        ["探测名称", (p) => p.probe_name],
        ["环境", (p) => p.env || "—"],
        ["上报节点", (p) => p.host || "—"],
        ["目标 URL", (p) => p.target],
        ["最近延迟", (p) => p.latency_ms != null ? `${p.latency_ms} ms` : "—"],
      ];
      const extHint = el("div", "modal-info-banner",
        "以下拨测由宿主机本地配置文件直接上报至 VictoriaMetrics，因此在监控驾驶舱可见但不在上方托管列表中；点击右侧「转入托管」可快速接管到 ObsHub 统一管理（不会自动修改原主机本地文件）。");
      extDetails.append(
        extSummary,
        extHint,
        opGrid(externalProbes, extCols, (p) => [
          btn("转入托管", () => openHttpProbeModal({
            name: p.probe_name,
            category: "frontend",
            host: allNodes.some((n) => n.host === p.host) ? p.host : "*",
            targets: [p.target],
            labels: p.env && p.env !== "default" ? { env: p.env } : {},
          })),
        ])
      );
      body.replaceChildren(managedPanel, panel("外部非托管站点拨测发现（只读）", extDetails));
      return;
    }
    const top = append(el("div", "toolbar"), btn("生成接入令牌", openTokenModal));
    const cols = [
      ["ID", (t) => t.id],
      ["名称", (t) => t.name],
      ["令牌前缀", (t) => t.token_prefix],
      ["创建时间", (t) => timestamp(new Date(t.created_at * 1000).toISOString())],
    ];
    body.replaceChildren(panel("节点接入令牌", top,
      tokens.length ? opGrid(tokens, cols, (t) => [
        btn("吊销", async () => {
          await request("/rd/collectors/tokens/" + t.id, "DELETE");
          toast("已吊销节点令牌"); await showPage();
        }),
      ]) : note("暂无节点接入令牌。")));
  }

  drawTab();
  } // end renderEnvFilteredWorkspace

  renderEnvFilteredWorkspace();
  area.replaceChildren(envBar, tabs, body);
}
