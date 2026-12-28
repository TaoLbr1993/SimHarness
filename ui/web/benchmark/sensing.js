const sensingGrids = JSON.parse($("grids").textContent);
const sweep = {index:0, metric:"min_gap_m", focus:null};
const sweepUnits = {min_gap_m:"m",hard_brakes:"",risk_ms:"ms",distance_m:"m",min_ttc_s:"s"};

function gridLabel(g, i) {
  const index = g.indices.flat().find(Number.isInteger);
  const c = data.cases[index], s = c.spec;
  const engine = s.engine === "sumo" ? "SUMO" : "HighwayEnv";
  return {
    name: text(g.driver),
    context: [engine,text(s.scene),fmt(s.duration_ms/1000)+" s",
      t("接管 ","Takeover ")+fmt(s.branch_ms/1000)+" s",
      s.pulse ? t("前车目标 ","Lead target ")+fmt(s.pulse.speed_mps)+" m/s · "+
        fmt(s.pulse.start_ms/1000)+"–"+fmt(s.pulse.end_ms/1000)+" s" : t("无干预","No pulse")
    ].join(" · "),
    choice: (i+1)+" · "+text(g.driver)+" · "+text(s.scene)+" · "+engine,
    hash: c.asset_sha256.slice(0,8)
  };
}

function gridValue(index,driver,metric) {
  if (!Number.isInteger(index)) return null;
  const row = data.cases[index].drivers.find(item => item.driver === driver);
  const grid = sensingGrids[sweep.index];
  if (!row || !data.cases[index].prefix_matches ||
      row.metrics.observed_ms !== data.cases[index].spec.duration_ms ||
      (driver === grid.driver && grid.unavailable[index])) return null;
  return Number.isFinite(row.metrics[metric]) ? row.metrics[metric] : null;
}

// Numeric intensity, independent of pass/fail. A larger value is not a rank.
function shade(fraction) {
  const stops=[[30,50,82],[37,103,132],[66,176,174],[151,241,192]];
  const k = fraction * (stops.length-1);
  const a = Math.min(stops.length-2,Math.floor(k)), b = k-a;
  const color = stops[a].map((v,i)=>Math.round(v+(stops[a+1][i]-v)*b));
  return "rgb("+color.join(",")+")";
}

function replayLink(index) {
  return "reports/"+data.cases[index].report_id+"/report.html";
}

function speedProfile(c, driver) {
  const paths=traces[c.report_id];
  const lines=driver==="native"?["native"]:["native",driver];
  const top=Math.max(1,...lines.flatMap(d=>paths[d]).filter(Number.isFinite));
  return '<svg class="profile" viewBox="0 0 310 64" preserveAspectRatio="none" aria-hidden="true">'+
    '<path d="M1 3H309M1 32H309M1 61H309" stroke="#223343" fill="none"/>'+
    lines.map(d=>{
      let line="",pen="M";
      paths[d].forEach((value,i,values)=>{
        if(!Number.isFinite(value)){pen="M";return;}
        line+=pen+fmt(1+308*i/Math.max(values.length-1,1))+" "+fmt(61-57*value/top);
        pen="L";
      });
      return '<path fill="none" vector-effect="non-scaling-stroke" stroke-width="2" '+
        (d==="native"?'stroke="#92aff5" stroke-dasharray="4 3"':'stroke="#6be4bf"')+' d="'+line+'"/>';
    }).join("")+'</svg>';
}

function inspectGrid(index) {
  const g=sensingGrids[sweep.index], metric=sweep.metric;
  sweep.focus=index;
  $("sensing").querySelectorAll("[data-case]").forEach(cell=>{
    cell.setAttribute("aria-current",String(Number(cell.dataset.case)===index));
  });
  const c=data.cases[index], s=c.spec;
  const row=c.drivers.find(item=>item.driver===g.driver);
  const value=gridValue(index,g.driver,metric);
  const native=gridValue(index,"native",metric);
  const reason=g.unavailable[index] || (value===null?"missing_metric":null);
  const gap = native!==null && value!==null ? value-native : null;
  const note = reason ? text(reason) : g.driver==="native"
    ? t("全程由引擎控制主车","Native driving throughout")
    : t("同条件引擎默认值 ","Native under these settings ")+fmt(native)+
      (gap===null?"":" · Δ "+(gap>0?"+":"")+fmt(gap));
  $("grid-inspector").innerHTML=
    '<div class="flex"><h3>'+s.radius_m+' m · '+s.decision_ms+' ms</h3>'+
      '<a class="open" href="'+replayLink(index)+'">'+t("查看回放","Open replay")+' ↗</a></div>'+
    '<div class="flex summary"><div><div class="focus-label">'+text(metric)+'</div>'+
      '<div class="focus-number">'+fmt(value)+' <small>'+sweepUnits[metric]+'</small></div></div>'+
      '<div class="tidbit">'+note+'</div></div>'+
    '<div><div class="flex"><span class="stamp base">'+text("native")+'</span>'+
      (g.driver==="native"?"":'<span class="stamp">'+text(g.driver)+'</span>')+
      '<span class="tidbit">'+t("车速","Speed")+' · m/s</span></div>'+
      speedProfile(c,g.driver)+'<div class="flex tidbit"><span>0 s</span><span>'+
      fmt(s.duration_ms/1000)+' s</span></div></div>'+
    '<div class="flex tidbit"><span>'+t("接管后决策 ","New decisions ")+
      row.metrics.decisions+'</span><span>'+t("拒绝指令 ","Rejected commands ")+
      row.metrics.rejected+'</span></div>';
}

function renderSensing() {
  const g=sensingGrids[sweep.index], metric=sweep.metric, label=gridLabel(g,sweep.index);
  const ids=g.indices.flat().filter(Number.isInteger);
  const values=ids.map(i=>gridValue(i,g.driver,metric)).filter(Number.isFinite);
  const low=Math.min(...values), high=Math.max(...values);
  const spread=values.length>0 && high>low;
  const scalar=v=>spread?(v-low)/(high-low):0.5;
  const colors=spread?"linear-gradient(90deg,"+[0,1/3,2/3,1].map(shade).join(",")+")":shade(0.5);
  const legend=values.length?'<span>'+fmt(low)+'</span><span class="scale-bar" style="background:'+
    colors+'"></span>'+(spread?'<span>'+fmt(high)+'</span>':"")+
    '<em>'+ (spread?t("浅色数值更大","Lighter is higher"):t("有效值相同","Constant"))+'</em>':text("missing_metric");
  function cell(index,r,i) {
    if(index===null)return '<td><span class="cell absent" title="'+t("未运行","No run")+'">—</span></td>';
    const value=gridValue(index,g.driver,metric), f=scalar(value);
    const title=g.radii[r]+" m · "+g.intervals[i]+" ms · "+text(metric)+" "+
      (value===null?text(g.unavailable[index]||"missing_metric"):fmt(value));
    const style=value===null?"":' style="--shade:'+shade(f)+';--ink:'+(f>0.52?"#071b22":"#f3fcff")+'"';
    return '<td><a class="cell'+(value===null?" absent":"")+'"'+style+
      ' data-case="'+index+'" title="'+title+'" aria-label="'+title+' · '+t("查看回放","Open replay")+
      '" href="'+replayLink(index)+'">'+fmt(value)+'</a></td>';
  }
  $("sensing").innerHTML=
    '<div class="top flex"><div><h2>'+t("感知半径 × 决策间隔","Sensing radius × decision interval")+'</h2>'+
    '<div class="meta">'+label.context+'</div></div>'+
    '<select id="grid-choice" aria-label="'+t("实验条件与策略","Case and driver")+'">'+
    sensingGrids.map((item,i)=>'<option value="'+i+'"'+(i===sweep.index?" selected":"")+'>'+
      gridLabel(item,i).choice+'</option>').join("")+'</select></div>'+
    '<div class="controls">'+Object.keys(sweepUnits).map(key=>
      '<button class="'+(metric===key?"active":"")+'" data-metric="'+key+
      '" aria-pressed="'+(metric===key)+'">'+text(key)+'</button>').join("")+'</div>'+
    '<div class="layout"><div class="grid-wrap">'+
    '<div class="period axis">'+t("决策间隔","Decision interval")+'</div><div class="scroll">'+
    '<table style="min-width:'+(68+g.intervals.length*79)+'px" aria-label="'+text(g.driver)+" · "+text(metric)+'">'+
    '<thead><tr><th class="axis">'+t("半径","Radius")+'</th>'+
    g.intervals.map(ms=>'<th scope="col">'+ms+' ms</th>').join("")+'</tr></thead><tbody>'+
    g.indices.map((row,r)=>'<tr><th scope="row">'+g.radii[r]+' m</th>'+
      row.map((index,i)=>cell(index,r,i)).join("")+'</tr>').join("")+'</tbody></table></div>'+
    '<div class="flex scale">'+legend+'</div></div><aside class="side" id="grid-inspector"></aside></div>'+
    '<div class="hint flex"><span>'+t("悬停或聚焦查看同条件对照，点击格子打开回放。— 表示缺测。","Hover or focus to compare with native. Open any cell for its replay. A dash indicates missing data.")+
    '</span><span>'+t("地图校验值 ","Map checksum ")+'<code>'+label.hash+'</code></span></div>';
  $("grid-choice").onchange=event=>{
    sweep.index=Number(event.target.value);sweep.focus=null;
    renderSensing();$("grid-choice").focus({preventScroll:true});
  };
  $("sensing").querySelectorAll("[data-metric]").forEach(button=>{
    button.onclick=()=>{
      sweep.metric=button.dataset.metric;
      renderSensing();$("sensing").querySelector(".controls .active").focus({preventScroll:true});
    };
  });
  $("sensing").querySelectorAll("[data-case]").forEach(link=>{
    link.onmouseenter=link.onfocus=()=>inspectGrid(Number(link.dataset.case));
  });
  inspectGrid(ids.includes(sweep.focus)?sweep.focus:ids[0]);
}
