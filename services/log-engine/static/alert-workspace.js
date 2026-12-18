"use strict";

async function alertWorkbench(area, page) {
  const isRule = page.id === "rules";
  const hasAgentFeed = pages.some(p => p.id === "agent-alerts");
  const days = v => v ? timestamp(v) : "—";
  const severityLabel = {info:"提示", warning:"警告", critical:"严重"};
  const source = select([], "全部日志库");
  if (!isRule) {
    const stores = await request(queryURL(page.url,{workbench:"sources"}));
    if (hasAgentFeed) source.add(new Option("Agent 监控", "agent"));
    for (const s of stores.items) source.add(new Option(s.name, String(s.id)));
  }
  const severity = select(Object.entries(severityLabel).map(([value,name]) => ({value,name})), "全部严重程度");
  const find = el("input");
  find.type = "search";
  find.placeholder = "搜索规则名称或日志库";
  find.setAttribute("aria-label", find.placeholder);
  const form = el("form", "alert-filter"), list = el("div"), pager = el("div","alert-pager");
  const size = select([20,50,100].map(n => ({name:n+" 条/页",value:n})));
  size.setAttribute("aria-label","每页条数");
  let offset = 0, requestId = 0, archived = false;
  let shown = [], total = 0;
  let applied = {};
  function apply() {
    applied = isRule ? {q:find.value.trim()} : {store_id:source.value, severity:severity.value};
    offset = 0;
    return load();
  }
  const submit = el("button","primary",isRule ? "搜索" : "查询");
  submit.type = "submit";
  form.onsubmit = e => { e.preventDefault(); apply().catch(showError); };
  const filterArchive = btn("已移出", () => {
    archived = !archived;
    filterArchive.textContent = archived ? "返回告警历史" : "已移出";
    bulk.textContent = archived ? "恢复本页" : "移出本页";
    return apply();
  });
  const bulk = btn("移出本页", () => confirmArchive(shown));
  function confirmArchive(items) {
    if (!items.length) return;
    const caption = archived ? "恢复到告警历史" : "从我的告警历史移出";
    modal(caption, note(archived ? "所选记录会重新显示在告警历史中。" :
      "所选记录将移至当前账户的「已移出」，可随时恢复。"),
      append(el("div","actions"),btn("取消",()=>dialog.close()),btn(caption+"（"+items.length+" 条）",async()=>{
        await request("/rd/incidents","POST",{action:archived?"unarchive":"archive",
          entries:items.map(({id,kind})=>({id,kind}))});
        dialog.close();
        await load();
      },"primary")));
  }
  if (isRule) {
    append(form, find, submit);
    const create = page.actions?.find(a=>a.path==="/rd/alert-rules" && a.fields?.some(f=>f.key==="name"));
    if (create && user.role==="admin")
      form.append(btn("新增规则",()=>actionForm(create)));
  } else {
    append(form,labeled("日志库",source),labeled("严重程度",severity),submit,
      btn("刷新",()=>load()),bulk,filterArchive);
  }
  const card = append(el("section","panel alert-workspace"), form,list,pager);
  area.append(card);
  function cell(row, ...children) {
    const td=el("td"); append(td,...children);row.append(td);return td;
  }
  async function report(item, raw) {
    if(item.kind==="agent"){
      modal("Agent 离线诊断报告",pairs({主机:item.source,告警时间:days(item.opened_at),
        最后心跳:days(item.last_seen),离线阈值秒:item.threshold_sec,恢复时间:days(item.closed_at)}));
      return;
    }
    const d=await request(queryURL("/rd/incident-evidence",{id:item.id})), ev=d.evidence;
    if(raw){
      modal("原始日志",alertEvidenceSamples(ev));
      return;
    }
    const children=[pairs({告警规则:item.rule_name,日志库:item.source,严重程度:severityLabel[item.severity],
      触发时间:days(item.opened_at),命中条数:ev?.hits ?? item.hits,窗口分钟:ev?.rule?.window_min,
      条数阈值:ev?.rule?.threshold})];
    if(ev?.rule) children.push(panel("触发条件",pairs(ev.rule)));
    for(const run of d.automation || []) if(run.diagnosis) children.push(panel("分析摘要",note(run.diagnosis)));
    children.push(panel("处置时间线",table(d.timeline || [],["ts","actor","action","detail"])));
    if((ev?.samples || []).length) children.push(btn("查看原始日志",()=>report(item,true)));
    children.push(btn("处置与证据",()=>rowDetails(page,item)));
    modal("诊断报告",...children);
  }
  function ruleRow(item) {
    const tr=el("tr");
    cell(tr,String(item.id));cell(tr,item.name);cell(tr,item.store_name);
    const toggle=btn(item.enabled?"已启用":"已停用",async()=>{
      toggle.disabled=true;
      try { await request(page.url,"POST",{action:"set-enabled",id:item.id,enabled:!item.enabled});
        await load(); } finally { toggle.disabled=false; }
    },"alert-toggle");
    toggle.setAttribute("role","switch");toggle.setAttribute("aria-checked",String(!!item.enabled));
    toggle.setAttribute("aria-label",item.name+"启用状态"); toggle.disabled=user.role!=="admin";
    cell(tr,toggle);cell(tr,days(item.last_scan));cell(tr,days(item.created_at));
    const actions=el("div","alert-actions");
    const edit=page.actions?.find(a=>a.fields?.some(f=>f.key==="name"));
    if(edit && user.role==="admin"){
      append(actions,btn("编辑",()=>actionForm(edit,item)),btn("删除",()=>modal("删除告警规则",
        note("删除规则「"+item.name+"」后将停止后续扫描。"),
        append(el("div","actions"),btn("取消",()=>dialog.close()),btn("确认删除",async()=>{
          await request(page.url,"POST",{action:"delete",id:item.id});
          dialog.close();await load();
        },"danger"))),"danger"));
    }
    actions.append(btn("详情",()=>rowDetails(page,item))); cell(tr,actions);return tr;
  }
  function historyRow(item) {
    const tr=el("tr"), host=item.kind==="agent";
    const summary=host ? "Agent 离线告警 · "+item.source+" · 最后心跳 "+days(item.last_seen) :
      item.rule_name+" · 命中 "+item.hits+" 条日志";
    cell(tr,String(item.id));
    cell(tr,el("span","alert-source",host?"Agent · "+item.source:item.source));
    cell(tr,el("span","alert-severity "+item.severity,severityLabel[item.severity] || item.severity));
    const text=el("span","alert-summary",summary);text.title=summary;text.tabIndex=0;
    cell(tr,text);cell(tr,days(item.opened_at));
    const buttons=append(el("div","alert-actions"),btn("诊断报告",()=>report(item,false)));
    if(!host && item.has_samples) buttons.append(btn("原始日志",()=>report(item,true)));
    buttons.append(btn(archived?"恢复":"移出",()=>confirmArchive([item])));
    cell(tr,buttons);return tr;
  }
  async function load() {
    const seq=++requestId;
    const data=await request(queryURL(page.url,{...applied, workbench:1,offset,limit:size.value,
      archived:archived?1:0}));
    if(seq!==requestId) return;
    total=data.total;shown=data.items;
    if(offset>=total && offset>0){offset=Math.max(0,Math.floor((Math.max(1,total)-1)/Number(size.value))*Number(size.value));return load();}
    const t=el("table"), head=el("tr"), body=el("tbody");
    const cols=isRule ? ["ID","规则名称","关联日志库","启用状态","上次执行","创建时间","操作"]:
      ["ID","来源","严重程度","告警内容","告警时间","操作"];
    for(const c of cols)head.append(el("th","",c));
    for(const item of shown)body.append(isRule ? ruleRow(item) : historyRow(item));
    append(t,append(el("thead"),head),body);
    list.replaceChildren(shown.length ? append(el("div","tablebox"),t) : el("div","empty","暂无匹配记录"));
    const prev=btn("上一页",()=>{offset-=Number(size.value);return load();});
    const next=btn("下一页",()=>{offset+=Number(size.value);return load();});
    prev.disabled=offset===0;next.disabled=offset+shown.length>=total;
    bulk.disabled=shown.length===0;
    pager.replaceChildren(el("span","",num(total)+" 条记录"),size,prev,
      el("span","","第 "+(Math.floor(offset/Number(size.value))+1)+" 页"),next);
  }
  size.onchange=()=>{offset=0;load().catch(showError);};
  await apply();
}
