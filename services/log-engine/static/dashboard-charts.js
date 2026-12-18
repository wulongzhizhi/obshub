"use strict";
function storeShare(items) {
  const wrap = el("div","share-chart");
  const total = items.reduce((sum,item)=>sum+item.events,0);
  if (!total) return append(wrap,note("该范围内暂无日志"));
  const ring = el("div","share-ring");
  const legend = el("ul","share-legend");
  const colors = ["#29cfe6","#8072f2","#31c183","#f4aa32","#ef6b76","#5098ef","#df93ce","#8ea6be"];
  const filtered = items.filter(item=>item.events>0).sort((a,b)=>b.events-a.events);
  const top = filtered.slice(0,7);
  if (filtered.length>7) top.push({name:"其余日志库",events:filtered.slice(7).reduce((sum,item)=>sum+item.events,0)});
  let start=0;
  const stops=[];
  top.forEach((item,idx)=>{
    const portion=100*item.events/total;
    stops.push(colors[idx]+" "+start+"% "+(start+portion)+"%");
    start+=portion;
    const dot=el("i"); dot.style.background=colors[idx];
    const row=append(el("li"),dot,el("span","",item.name),el("b","mono",portion.toFixed(1)+"%"));
    row.title=item.name+" · "+digits.format(item.events)+" 条";
    legend.append(row);
  });
  ring.style.background="conic-gradient("+stops.join(",")+")";
  ring.setAttribute("role","img");
  ring.setAttribute("aria-label","分库日志比例，共 "+total+" 条");
  append(ring,el("b","mono",digits.format(total)));
  return append(wrap,ring,legend);
}
// 优化（yxl-0.019-ha-rc.1）：首页每分钟接收速率按本地/指定时区格式化时间标签，消除硬编码 UTC 偏差
function minuteBars(series, tzName){
  const wrap=el("div");
  if (!series.length) return append(wrap,note("等待接收速率数据"));
  const tz=tzName||browserTimeZone();
  const fmt=new Intl.DateTimeFormat("zh-CN",{timeZone:tz,hour:"2-digit",minute:"2-digit",hour12:false});
  const pointText=(point)=>{
    const ms=Number.isFinite(point.ts)?point.ts:(Number.isFinite(point.epoch_minute)?point.epoch_minute*60000:null);
    return ms!==null?fmt.format(new Date(ms)):String(point.label??"");
  };
  const chart=el("div","minute-chart");
  const max=Math.max(1,...series.map(x=>x.count));
  for(const point of series){
    const bar=el("span");
    const label=pointText(point)+" · "+point.count+" 条/分";
    bar.title=label; bar.setAttribute("role","img"); bar.setAttribute("aria-label",label);
    bar.style.height=Math.max(2,Math.round(point.count*100/max))+"%";
    chart.append(bar);
  }
  const mid=Math.floor((series.length-1)/2);
  const ticks=series.length>=3
    ?[el("span","",pointText(series[0])),el("span","",pointText(series[mid])),el("span","",pointText(series[series.length-1]))]
    :[el("span","",pointText(series[0])),el("span","",pointText(series[series.length-1]))];
  return append(wrap,chart,append(el("div","minute-labels"),...ticks));
}
const seriesColors=["#39c7dd","#938bfa","#57c088","#fab95d","#ef8293","#84b5ee","#d39cda"];
function boardPanel(pane) {
  const rows=pane.result.items||[];
  const keys=Array.isArray(pane.query.group_by)?pane.query.group_by:
    (pane.query.group_by?[pane.query.group_by]:Object.keys(rows[0]?.dimensions||{}));
  const items=rows.map(row=>({label:keys.map(key=>String(row.dimensions[key]??"（空）")).join(" / ")||"全部",
    x:String(row.dimensions[keys[0]]??"全部"),series:keys.slice(1).map(k=>row.dimensions[k]).join(" / ")||"合计",value:row.value}));
  const block=el("section","panel board-panel");
  const names={line:"折线图",bar:"柱状图",stacked:"堆叠柱状图",pie:"饼图",heatmap:"热力图",table:"数据表"};
  append(block,el("h3","",pane.title+" · "+names[pane.chart]));
  if (!items.length) return append(block,note("所选条件无数据"));
  const plotted=items.filter(row=>typeof row.value==="number" && Number.isFinite(row.value));
  const legend=el("output","chart-observation");
  if (pane.chart!=="table" && plotted.length) {
    const canvas=el("canvas","chart-canvas");
    canvas.width=900;canvas.height=260;canvas.setAttribute("aria-label",pane.title+" "+names[pane.chart]);
    const ctx=canvas.getContext("2d"), boxes=[];
    const color=i=>seriesColors[i%seriesColors.length];
    const text=(s)=>String(s).length>18?String(s).slice(0,17)+"…":String(s);
    const formatter=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2});
    const pointLabel=r=>r.label+" · "+formatter.format(r.value);
    const hotspot=(x,y,w,h,row)=>boxes.push({x,y,w,h,row});
    const xs=[...new Set(plotted.map(r=>r.x))].sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}));
    const categories=[...new Set(plotted.map(r=>r.series))].sort();
    const byX=new Map(xs.map(x=>[x,plotted.filter(r=>r.x===x)]));
    const left=58,right=869,top=18,bottom=213,step=(right-left)/xs.length;
    const xPos=i=>left+(i+.5)*step;
    ctx.font="13px system-ui";ctx.fillStyle="#b5c4d6";
    if (pane.chart==="pie") {
      const total=plotted.reduce((sum,r)=>sum+r.value,0);
      if (total>0 && plotted.every(r=>r.value>=0)){
        let angle=-Math.PI/2;
        plotted.forEach((r,i)=>{
          const next=angle+r.value/total*2*Math.PI;
          ctx.beginPath();ctx.moveTo(447,124);ctx.arc(447,124,106,angle,next);ctx.fillStyle=color(i);ctx.fill();
          boxes.push({angle,next,row:r});angle=next;
        });
      } else ctx.fillText("饼图需要非负值与大于零的合计",80,120);
    } else if (pane.chart==="heatmap"){
      const height=(bottom-top)/categories.length, maximum=Math.max(1,...plotted.map(r=>Math.abs(r.value)));
      categories.forEach((label,j)=>{
        ctx.fillStyle="#b5c4d6";ctx.fillText(text(label),1,top+(j+.5)*height);
        xs.forEach((x,i)=>{
          const value=byX.get(x).find(r=>r.series===label);
          const ax=left+i*step,ay=top+j*height;
          ctx.fillStyle=value?"rgba(63,213,241,"+(.13+.85*Math.abs(value.value)/maximum)+")":"#475668";
          ctx.fillRect(ax+1,ay+1,Math.max(1,step-2),Math.max(1,height-2));
          if(value)hotspot(ax,ay,step,height,value);
        });
      });
    } else {
      const amounts=pane.chart==="stacked"?Array.from(byX.values()).flatMap(group=>[
        group.reduce((s,r)=>s+Math.max(0,r.value),0),group.reduce((s,r)=>s+Math.min(0,r.value),0)]):plotted.map(r=>r.value);
      const low=Math.min(0,...amounts),high=Math.max(low===0?1:0,...amounts);
      const pos=v=>bottom-(v-low)*(bottom-top)/(high-low);
      for(let n=0;n<=4;n++){
        const v=low+(high-low)*n/4,y=pos(v);
        ctx.strokeStyle="#35465b";ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();
        ctx.fillStyle="#b5c4d6";ctx.fillText(formatter.format(v),2,y+4);
      }
      if (pane.chart==="line"){
        categories.forEach((label,j)=>{
          let previous=null;
          xs.forEach((x,i)=>{
            const row=byX.get(x).find(r=>r.series===label);
            if(!row){previous=null;return}
            const px=xPos(i),py=pos(row.value);
            if(previous){ctx.beginPath();ctx.moveTo(...previous);ctx.lineTo(px,py);ctx.lineWidth=2;ctx.strokeStyle=color(j);ctx.stroke()}
            ctx.beginPath();ctx.arc(px,py,4,0,2*Math.PI);ctx.fillStyle=color(j);ctx.fill();hotspot(px-10,py-12,20,24,row);previous=[px,py];
          });
        });
      }else xs.forEach((x,i)=>{
        let positive=0,negative=0;
        const group=byX.get(x);
        group.forEach((r,j)=>{
          const stack=pane.chart==="stacked", start=stack?(r.value>=0?positive:negative):0;
          const width=step*.72/(stack?1:group.length),ax=left+(i+.14)*step+(stack?0:j*width);
          const y0=pos(start),y1=pos(start+r.value),h=Math.max(1,Math.abs(y1-y0));
          ctx.fillStyle=color(categories.indexOf(r.series));ctx.fillRect(ax,Math.min(y0,y1),width,h);
          hotspot(ax,Math.min(y0,y1),width,h,r);
          if(r.value>=0)positive+=r.value;else negative+=r.value;
        });
      });
    }
    if(pane.chart!=="pie"){
      ctx.fillStyle="#b5c4d6";ctx.textAlign="center";
      xs.forEach((x,i)=>{if(i%Math.max(1,Math.ceil(xs.length/7))===0)ctx.fillText(text(x),xPos(i),240,Math.max(45,step*1.4))});
    }
    canvas.addEventListener("pointermove",e=>{
      const rect=canvas.getBoundingClientRect(),x=(e.clientX-rect.left)*900/rect.width,y=(e.clientY-rect.top)*260/rect.height;
      const area=boxes.find(b=>{
        if(b.angle===undefined)return x>=b.x&&x<=b.x+b.w&&y>=b.y&&y<=b.y+b.h;
        let a=Math.atan2(y-124,x-447);if(a< -Math.PI/2)a+=2*Math.PI;
        return Math.hypot(x-447,y-124)<=106&&a>=b.angle&&a<b.next;
      });
      legend.textContent=area?pointLabel(area.row):"";
    });
    canvas.tabIndex=0;
    canvas.setAttribute("aria-description","左右方向键查看各观测点；鼠标悬停显示该点的分组与数值。");
    let activeMark=0;
    canvas.addEventListener("focus",()=>{if(boxes.length)legend.textContent=pointLabel(boxes[activeMark].row)});
    canvas.addEventListener("keydown",event=>{
      if(!boxes.length||!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;
      event.preventDefault();
      if(event.key==="Home") activeMark=0;
      else if(event.key==="End") activeMark=boxes.length-1;
      else activeMark=(activeMark+(event.key==="ArrowRight"?1:-1)+boxes.length)%boxes.length;
      legend.textContent=pointLabel(boxes[activeMark].row);
    });
    if(pane.chart==="heatmap"){
      const absent=xs.length*categories.length-plotted.length;
      block.append(note("空桶 "+absent+" 个；灰色格表示无观测值。"));
    }
    append(block,canvas,legend);
  }
  const accessible=el("details"); accessible.open=pane.chart==="table";
  append(accessible,el("summary","","查看分组及数值"),table(items.map(r=>({分组:r.label,数值:r.value})),["分组","数值"]));
  return append(block,accessible);
}
function savedBoardView(data){
  const container=el("div","board-charts");
  for(const p of data.panels||[])container.append(boardPanel(p));
  return container;
}
function dslResultView(data,body){
  const outer=el("div");
  append(outer, note("Elasticsearch 命中 "+digits.format(data.total)+" 条"),table(data.items||[]));
  const rows=[];
  for(const [name,aggregation] of Object.entries(data.aggregations||{})){
    if(Array.isArray(aggregation.buckets)){
      const points=aggregation.buckets.map(bucket=>({dimensions:{分组:bucket.key_as_string??bucket.key},value:bucket.doc_count}));
      rows.push(...points.map(p=>[name,p.dimensions.分组,p.value]));
      outer.append(boardPanel({title:name,chart:"bar",query:{group_by:"分组"},result:{items:points}}));
    }else if(aggregation.value!==undefined){outer.append(note(name+" · "+aggregation.value));rows.push([name,"",aggregation.value]);}
  }
  if(data.download_url){
    const link=el("a","button",rows.length?"下载聚合 CSV":"下载日志 CSV");
    link.href=data.download_url;
    link.download="rd-es-results.csv";
    const verification=note("");
    verification.setAttribute("role","status");
    const verify=btn("下载并校验 CSV",async()=>{
      verify.disabled=true;
      try {
        const response=await fetch(link.href,{credentials:"same-origin"});
        if(!response.ok || !response.headers.get("content-type")?.includes("text/csv"))
          throw Error("当前文件已过期或不可访问，请重新执行查询。");
        const bytes=await response.arrayBuffer();
        const digest=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),v=>v.toString(16).padStart(2,"0")).join("");
        download("rd-es-results.csv",new Blob([bytes],{type:"text/csv;charset=utf-8"}));
        verification.textContent="已接收 "+bytes.byteLength+" 字节，SHA-256 "+digest;
      }catch(err){verification.textContent=err.message;}
      finally {verify.disabled=false;}
    });
    outer.append(link,verify,verification);
  } else {
    outer.append(btn("下载相同条件的日志 CSV",async()=>returnedFile(await request("/rd/flow/export","POST",body))));
  }
  return outer;
}
