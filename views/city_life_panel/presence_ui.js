(() => {
  const root = document.getElementById("presence-app");
  const names = {creative:"创作",study:"学习",game:"游戏",media:"看教程",music:"音乐"};
  const status = {disabled:"投屏已关闭",idle:"等待前台活动",pending_hit:"等待前台活动",
    active:"正在接收主人电脑投屏",locked:"已锁屏",paused_idle:"键鼠空闲 · 暂停",unavailable:"探针不可用"};
  const formatTime = t => [Math.floor(t/3600),Math.floor(t/60)%60,t%60]
    .map(v=>String(v).padStart(2,"0")).join(":");
  const api = (path,body) => window.cityLifeV2Fetch("/api/v2/presence/"+path,
    body ? {method:"POST",body:JSON.stringify(body)} : {});
  const post = (action,fields={}) => api("action",{action,...fields});
  const node = (tag,parent,text="",cls="") => {
    const n=document.createElement(tag);
    n.textContent=text;
    n.className=cls;
    parent.append(n);
    return n;
  };
  root.replaceChildren();
  const notice=node("p",root);
  notice.setAttribute("role","status");
  let saved="", manualKey="", generation=0, busy=false, polling=false, timer;
  const guard = fn => async () => {
    if(busy)return;
    busy=true;
    notice.textContent="";
    try {await fn();}
    catch(e){notice.textContent="操作未完成 · "+e.message;}
    finally {busy=false;}
  };
  const cast=node("article",root,"","pr-cast-card");
  const row=node("div",cast,"","pr-cast-status");
  node("i",row,"","pr-cast-dot");
  const stateText=node("span",row);
  const enabled=check(row,"开启投屏陪伴",false,v=>update({enabled:v}));
  const labelText=node("h3",cast);
  const clock=node("b",cast,"00:00:00","pr-time");
  clock.style.fontVariantNumeric="tabular-nums";
  const pill=node("span",cast,"已同步至合租小屋 · 主人此刻状态","pr-sync-pill");
  pill.hidden=true;
  const banner=node("div",cast,"","pr-peek-banner");
  banner.hidden=true;
  button(cast,"检测当前软件",async()=>{
    const p=await api("probe");
    notice.textContent=!p.available?"探针不可用，可手动报备":p.locked?"已锁屏":
      p.active?.label||p.reason||"没有命中已授权的前台应用";
  });
  node("small",cast,"仅同步授权的应用状态和时长，不传输屏幕画面。");
  const tabs=node("nav",root,"","pr-tabs");
  tabs.setAttribute("aria-label","投屏功能");
  const panels=["live","apps","receipts","couse"].map(key=>node("article",root,"","pr-panel pr-"+key));
  const [today,auth,history,couse]=panels;
  const live=node("div",today,"","pr-timeline"), manual=node("div",today,"","pr-manual");
  function selectTab(index){
    panels.forEach((panel,i)=>{
      panel.hidden=i!==index;
      tabs.children[i].classList.toggle("is-active",i===index);
      tabs.children[i].setAttribute("aria-pressed",String(i===index));
    });
    if(index===3)loadCouse();
  }
  ["实况","软件","小票","借电脑"].forEach((title,i)=>button(tabs,title).onclick=()=>selectTab(i));
  selectTab(0);
  let couseTimer=null;
  const couseEventMap={
    lease_borrowing:"预约借入",
    lease_playing:"开始借用",
    action_executed:"执行动作",
    lease_revoked:"已交还",
    lease_done:"已收工",
    borrow_denied:"已拦截",
    action_blocked:"禁区拦截",
  };
  const couseModeText={
    idle:"待命",
    overlay_demo:"光标演示中",
    sandbox_demo:"记事本试跑中",
    edge_demo:"Edge沙盒试跑中",
    paint_demo:"画板涂鸦中",
    music_demo:"音乐小站中",
    idle_watcher:"闲置守候中",
  };
  function renderCouse(cs){
    couse.replaceChildren();
    const head=node("div",couse,"","pr-couse-head");
    node("h3",head,"闲置借电脑 · 5.9 完整版");
    const badge=node("span",head,cs.running?(couseModeText[cs.mode]||"运行中"):"待命",
      "pr-couse-badge"+(cs.running?" is-running":""));
    badge.title=cs.running?`已运行 ${cs.elapsed_sec}s`:"未占用任何输入";
    node("small",couse,"UIA 优先 · 视觉每轮≤5次 · 仅碰专属沙盒（记事本/Edge/画板/音乐）· 动鼠标或 Esc 秒还");
    if(!cs.available){
      node("p",couse,"未检测到本地 city_life_59_lab 原型脚本，请确认实验目录存在。","pr-couse-warn");
      return;
    }
    const c=cs.config;
    const form=node("div",couse,"","pr-couse-form");
    const petRow=node("label",form,"借用伙伴");
    const petSel=node("select",petRow);
    for(const p of cs.pets)petSel.add(new Option(p.name,p.id,false,p.id===c.pet_id));

    const styleRow=node("label",form,"光标样式");
    const styleSel=node("select",styleRow);
    [["arrow","真实箭头（推荐）"],["ring","发光圆环"],["custom",cs.has_custom_cursor?"自定义皮肤（已上传）":"自定义皮肤（未上传）"]].forEach(([val,lbl])=>
      styleSel.add(new Option(lbl,val,false,val===c.cursor_style)));

    const colorRow=node("label",form,"光标颜色");
    const colorWrap=node("div",colorRow,"","pr-couse-color");
    const colorIn=node("input",colorWrap);
    colorIn.type="color";colorIn.value=c.cursor_color||"#7DD3FC";
    const colorHex=node("code",colorWrap,colorIn.value.toUpperCase());
    colorIn.oninput=()=>{colorHex.textContent=colorIn.value.toUpperCase();};
    const blueChip=button(colorWrap,"淡蓝默认",()=>{
      colorIn.value="#7DD3FC";colorHex.textContent="#7DD3FC";
      saveCouse({cursor_color:"#7DD3FC"});
    });
    blueChip.className="pr-couse-chip";

    const sizeRow=node("label",form,"光标大小");
    const sizeWrap=node("div",sizeRow,"","pr-couse-size");
    const sizeIn=node("input",sizeWrap);
    Object.assign(sizeIn,{type:"range",min:24,max:56,value:c.cursor_size||32});
    const sizeOut=node("output",sizeWrap,`${sizeIn.value} px`);
    sizeIn.oninput=()=>{sizeOut.textContent=`${sizeIn.value} px`;};

    const skinRow=node("label",form,"自定义皮肤");
    const skinWrap=node("div",skinRow,"","pr-couse-skin");
    const fileIn=node("input",skinWrap);
    fileIn.type="file";fileIn.accept="image/png,image/jpeg,image/bmp,image/x-icon";fileIn.hidden=true;
    const bUp=button(skinWrap,cs.has_custom_cursor?"更换图片":"上传 PNG",()=>fileIn.click());
    bUp.className="pr-couse-chip";
    if(cs.has_custom_cursor){
      const bClr=button(skinWrap,"清除皮肤",async()=>{
        const next=await api("couse/action",{action:"clear_cursor"});
        renderCouse(next);
        notice.textContent="已恢复默认淡蓝箭头";
      });
      bClr.className="pr-couse-chip";
    }
    fileIn.onchange=guard(async()=>{
      const f=fileIn.files?.[0];
      if(!f)return;
      if(f.size>512*1024){notice.textContent="图片不能超过 512 KB";return;}
      const dataUrl=await new Promise((res,rej)=>{
        const r=new FileReader();r.onload=()=>res(r.result);r.onerror=rej;r.readAsDataURL(f);
      });
      const next=await api("couse/action",{action:"upload_cursor",base64:dataUrl});
      renderCouse(next);
      notice.textContent="自定义光标皮肤已保存";
    });

    const targetRow=node("label",form,"闲置活动区");
    const targetSel=node("select",targetRow);
    [["auto","按伙伴性格自动选"],["notepad","沙盒记事本"],["edge","独立 Edge 本地页"],["paint","沙盒画板涂鸦"],["music","沙盒音乐小站"]].forEach(([val,lbl])=>
      targetSel.add(new Option(lbl,val,false,val===c.target)));

    const rotRow=node("label",form,"四宠轮值排班");
    const rotBox=node("input",rotRow);
    rotBox.type="checkbox";rotBox.checked=!!c.rotate;

    const aiRow=node("label",form,"AI 自主决策"+(cs.ai_ready?"（已接 API 中心）":"（未配模型时回退沙盒脚本）"));
    const aiBox=node("input",aiRow);
    aiBox.type="checkbox";aiBox.checked=c.ai_mode!==false;

    const idleRow=node("label",form,"闲置触发");
    const idleWrap=node("div",idleRow,"","pr-couse-size");
    const idleIn=node("input",idleWrap);
    Object.assign(idleIn,{type:"range",min:3,max:15,value:c.idle_min||5});
    const idleOut=node("output",idleWrap,`${idleIn.value} 分`);
    idleIn.oninput=()=>{idleOut.textContent=`${idleIn.value} 分`;};

    const saveCouse=patch=>guard(async()=>{
      const next=await api("couse/action",{action:"save_cursor",config:patch});
      renderCouse(next);
      notice.textContent="设置已保存";
    })();
    petSel.onchange=()=>saveCouse({pet_id:petSel.value});
    styleSel.onchange=()=>saveCouse({cursor_style:styleSel.value});
    colorIn.onchange=()=>saveCouse({cursor_color:colorIn.value});
    sizeIn.onchange=()=>saveCouse({cursor_size:+sizeIn.value});
    targetSel.onchange=()=>saveCouse({target:targetSel.value});
    rotBox.onchange=()=>saveCouse({rotate:rotBox.checked});
    aiBox.onchange=()=>saveCouse({ai_mode:aiBox.checked});
    idleIn.onchange=()=>saveCouse({idle_min:+idleIn.value});

    const acts=node("div",couse,"","pr-couse-actions");
    const bDemo=button(acts,"演示光标",async()=>{
      const next=await api("couse/action",{action:"demo_overlay"});
      renderCouse(next);
      watchCouse(true);
    });
    bDemo.className="pr-couse-primary";
    bDemo.disabled=cs.running;
    const bSandbox=button(acts,"记事本",async()=>{
      const next=await api("couse/action",{action:"demo_sandbox"});
      renderCouse(next);
      watchCouse(true);
    });
    bSandbox.disabled=cs.running;
    const bEdge=button(acts,"Edge页",async()=>{
      const next=await api("couse/action",{action:"demo_edge"});
      renderCouse(next);
      watchCouse(true);
    });
    bEdge.disabled=cs.running;
    const bPaint=button(acts,"画板涂鸦",async()=>{
      const next=await api("couse/action",{action:"demo_paint"});
      renderCouse(next);
      watchCouse(true);
    });
    bPaint.disabled=cs.running;
    const bMusic=button(acts,"音乐小站",async()=>{
      const next=await api("couse/action",{action:"demo_music"});
      renderCouse(next);
      watchCouse(true);
    });
    bMusic.disabled=cs.running;
    const bWatch=button(acts,"开启闲置守候",async()=>{
      const next=await api("couse/action",{action:"start_watch"});
      renderCouse(next);
      watchCouse(true);
      notice.textContent=`已开启守候（${c.rotate?"四宠轮值":"单宠"}）：离开 ${c.idle_min} 分钟后自动借用`;
    });
    bWatch.disabled=cs.running;
    const bStop=button(acts,"立即收回（Esc）",async()=>{
      const next=await api("couse/action",{action:"stop"});
      renderCouse(next);
      watchCouse(false);
    });
    bStop.className="pr-couse-stop";
    bStop.disabled=!cs.running;

    const dg=cs.digest||{};
    const dgCard=node("div",couse,"","pr-card pr-couse-digest");
    const petCounts=Object.entries(dg.by_pet||{}).map(([k,v])=>`${k} ${v}次`).join(" · ")||"暂无";
    node("small",dgCard,`合租周报（已脱敏）· 累计 ${dg.total_sessions||0} 次 · 下一位轮值：${dg.next_pet_name||"哈基米"}`);
    node("p",dgCard,`参与统计：${petCounts}`);

    node("h4",couse,"沙盒小便条");
    if(!cs.notes?.length)node("p",couse,"主动收工后桌宠会在这里留一张小便条","pr-couse-muted");
    for(const n of cs.notes||[]){
      const card=node("div",couse,"","pr-card pr-couse-note");
      const top=node("div",card,"","pr-couse-note-top");
      node("small",top,`${n.at} · ${n.pet_name}`);
      const del=button(top,"删",async()=>{
        const next=await api("couse/action",{action:"delete_note",note_id:n.id});
        renderCouse(next);
      });
      del.className="pr-couse-del";
      node("p",card,n.summary+(n.discovery?` · ${n.discovery}`:""));
    }

    node("h4",couse,"最近审计（已脱敏）");
    if(!cs.recent?.length)node("p",couse,"还没有试跑记录","pr-couse-muted");
    for(const r of cs.recent||[]){
      const line=node("div",couse,"","pr-card pr-couse-log");
      const label=couseEventMap[r.event]||r.event;
      const petName=cs.pets.find(p=>p.id===r.pet_id)?.name||r.pet_id||"—";
      node("small",line,`${r.ts} · ${petName} · ${label}`+(r.reason?` · ${r.reason}`:""));
    }
  }
  function watchCouse(on){
    if(couseTimer){clearInterval(couseTimer);couseTimer=null;}
    if(!on)return;
    couseTimer=setInterval(async()=>{
      if(couse.hidden||!visible())return;
      try{
        const cs=await api("couse/state");
        renderCouse(cs);
        if(!cs.running&&couseTimer){clearInterval(couseTimer);couseTimer=null;}
      }catch{}
    },1200);
  }
  async function loadCouse(){
    try{
      const cs=await api("couse/state");
      renderCouse(cs);
      watchCouse(cs.running);
    }catch(e){
      couse.replaceChildren();
      node("p",couse,"借电脑原型状态暂不可用 · "+e.message,"pr-couse-warn");
    }
  }
  const dialog=node("dialog",root);
  function button(parent,title,fn){
    const btn=node("button",parent,title);
    btn.type="button";
    if(fn)btn.onclick=guard(fn);
    return btn;
  }
  async function change(action,fields){
    ++generation;
    try {await post(action,fields);}
    finally {saved="";await refresh();}
  }
  const update=config=>change("update_config",{config});
  function check(parent,title,value,fn){
    const label=node("label",parent);
    const box=node("input",label);
    box.type="checkbox";box.checked=value;
    box.onchange=guard(()=>fn(box.checked));
    label.append(title);
    return box;
  }
  function settings({config:c,registry}){
    const open=[...auth.querySelectorAll("details[open]")].map(d=>d.id);
    auth.replaceChildren();
    node("h3",auth,"应用授权");
    check(auth,"收工联动情绪",c.emotion_link,v=>update({emotion_link:v}));
    check(auth,"允许伙伴自主打开投屏",c.auto_peek,v=>update({auto_peek:v}));
    node("small",auth,"开启后，空闲伙伴会在你使用已授权软件满 3 分钟时自己点开投屏看一眼并留一句短话；避开全屏与深夜，不改动你的软件授权。");
    for(const [k,title,min,max] of [["idle_timeout_min","空闲暂停",3,15],["min_receipt_min","收工门槛",5,60]]){
      const label=node("label",auth,title);
      const input=node("input",label);
      Object.assign(input,{type:"range",min,max,value:c[k]});
      const out=node("output",label);
      input.oninput=()=>out.textContent=input.value+" 分";
      input.oninput();
      input.onchange=guard(()=>update({[k]:+input.value}));
    }
    for(const type of ["creative","study","game"]){
      const group=registry.filter(a=>a.category===type);
      const on=group.filter(a=>c.apps[a.app_id]).length;
      check(auth,names[type]+" · 全选",on===group.length,v=>
        update({apps:Object.fromEntries(group.map(a=>[a.app_id,v]))})).indeterminate=on>0&&on<group.length;
      for(const a of group){
        const row=node("div",auth,"","pr-row");
        check(row,a.name,c.apps[a.app_id],v=>update({apps:{[a.app_id]:v}}));
        node("small",row,a.privacy);
        const d=node("details",auth);
        d.id="pr-"+a.app_id;d.open=open.includes(d.id);
        node("summary",d,"能看到 / 看不到");
        const cols=node("div",d,"","pr-cols");
        for(const [name,items] of [["能看到",a.can_see],["看不到",a.cannot_see]]){
          const col=node("div",cols);
          node("strong",col,name);
          items.forEach(t=>node("p",col,t));
        }
      }
    }
  }
  function render(s){
    const active=!!s.presence_live?.active;
    const mode=!s.config.enabled?"disabled":active?"active":s.status==="active"?"idle":s.status;
    cast.classList.toggle("is-active",active);
    cast.dataset.status=mode;
    enabled.checked=s.config.enabled;
    stateText.textContent=status[mode]||status.idle;
    labelText.textContent=(active&&s.manual?"手动报备 · ":"")+
      (active||mode==="paused_idle"?s.current?.label:"主人投屏");
    clock.textContent=formatTime(s.current?.active_sec||0);
    pill.hidden=!active;
    const peek=active && s.current?.peek;
    banner.hidden=!peek;
    banner.textContent=peek ? `👀 ${peek.name} 自己打开了投屏 · ${peek.line}` : "";
    const key=JSON.stringify(s.config);
    if(key!==saved){
      saved=key;
      settings(s);
    }
    const nextManual=JSON.stringify([s.config.enabled,s.manual]);
    if(manualKey!==nextManual){
      manualKey=nextManual;
      manual.replaceChildren();
      node("h3",manual,"手动报备");
      if(s.manual){
        node("p",manual,"到 "+s.manual.expires_at.slice(11,16)+" 自动收工");
        button(manual,"提前收工",()=>change("manual_stop"));
      } else if(s.config.enabled){
        const label=node("input",manual);
        label.placeholder="简短标签（可选，勿填私人内容）";label.maxLength=40;
        const minutes=node("select",manual);
        for(let i=15;i<=120;i+=15)minutes.add(new Option(i+" 分钟",i,false,i===45));
        minutes.setAttribute("aria-label","报备时长");
        label.setAttribute("aria-label","报备标签");
        const choices=node("div",manual,"","pr-choices");
        for(const category of ["creative","study","game","media"])
          button(choices,names[category],()=>change("manual_start",{
            category,label:label.value.trim()||names[category],duration_min:+minutes.value}));
      } else node("p",manual,"开启投屏陪伴后可用，无需授权软件。");
    }
    live.replaceChildren();
    node("h3",live,"今日 · 每格 15 分钟");
    const cells=node("div",live,"","pr-cells");
    s.buckets.forEach((b,i)=>{
      const type=b?.app_id==="manual"?"manual":b?.category||"empty";
      const cell=node("i",cells,"","pr-"+type);
      cell.title=Math.floor(i/4)+":"+["00","15","30","45"][i%4]+" · "+(names[b?.category]||"空闲")+" "+(b?.sec||0)+" 秒";
    });
    node("p",live,"青 · 专注　橙 · 游戏　紫 · 同听　绿 · 手动");
    node("p",live,(s.counts.live?"同听中 · ":"")+"今日听歌 "+s.counts.music+" 次 · 同听反馈 "+s.counts.listening+" 次 · 阅读记录 "+s.counts.reading+" 次");
    history.replaceChildren();
    node("h3",history,"陪伴伙伴");
    for(const pet of s.pets)node("p",history,pet.name+" · "+(pet.free?"空闲":"休息或忙碌")+" · "+pet.count+" 次");
    if(!s.pets.length)node("p",history,"暂无已建档伙伴");
    button(history,"隐私自检",async()=>{
      const {token}=await post("export_audit_request");
      dialog.replaceChildren();
      node("h3",dialog,"查看全部应用陪伴记录？");
      node("p",dialog,"含配置、时间和手动标签。确认有效期 60 秒，仅限一次。");
      button(dialog,"关闭",()=>dialog.close());
      const confirmButton=button(dialog,"确认导出",async()=>{
        confirmButton.disabled=true;
        const data=await post("export_audit_confirm",{token});
        const json=JSON.stringify(data,null,2);
        node("pre",dialog,json);
        const link=node("a",dialog,"保存 JSON");
        link.download="presence.json";
        link.href=URL.createObjectURL(new Blob([json],{type:"application/json"}));
        dialog.onclose=()=>{URL.revokeObjectURL(link.href);dialog.replaceChildren();};
      });
      dialog.showModal();
    });
    const clear=button(history,"长按 0.6 秒清空 7 天记录");
    clear.oncontextmenu=e=>e.preventDefault();
    clear.onpointerdown=e=>{
      if(e.button!==0||timer)return;
      timer=setTimeout(()=>{
        timer=null;
        if(visible() && clear.isConnected && !history.hidden)guard(()=>change("clear_data"))();
      },600);
    };
    clear.onpointerup=clear.onpointercancel=clear.onpointerleave=()=>{clearTimeout(timer);timer=null;};
    node("h3",history,"伙伴自主看投屏");
    if(!s.peeks?.length)node("p",history,s.config.auto_peek
      ?"还没有伙伴来偷看过":"在『软件』中开启『允许伙伴自主打开投屏』后生效");
    for(const p of s.peeks||[]){
      const card=node("div",history,"","pr-card pr-peek-card");
      node("small",card,p.at.slice(5,16).replace("T"," ")+" · "+p.name+" · "+p.label);
      node("p",card,p.line);
    }
    node("h3",history,"近 7 天收工小票");
    if(!s.receipts.length)node("p",history,"还没有收工小票");
    for(const r of s.receipts){
      const card=node("div",history,"","pr-card");
      node("small",card,r.ended_at.slice(5,16).replace("T"," ")+" · "+r.label);
      node("p",card,(s.pets.find(p=>p.cid===r.companion_cid)?.name||"记录")+" · "+r.summary);
    }
  }
  async function refresh(){
    const id=++generation;
    try{
      const s=await api("state");
      if(id===generation&&!timer)render(s);
    }catch(e){notice.textContent=e.message;}
  }
  const visible=()=>!root.classList.contains("bay-away")&&!root.closest("[hidden]")&&!document.hidden;
  window.CityLifePresence={refresh,formatTime};
  setInterval(async()=>{
    if(!visible()||busy||polling||dialog.open||timer||root.matches(":active"))return;
    polling=true;
    try {await refresh();}
    finally {polling=false;}
  },12000);
})();
