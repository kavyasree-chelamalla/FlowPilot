"use strict";
const $=s=>document.querySelector(s);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
const state={view:"overview",flows:[],runs:[],credentials:[],status:{counts:{}},draft:null,flowId:null,history:[],runId:null,token:sessionStorage.getItem("flowpilot-token")||"",busy:false};
const names={overview:"Overview",flows:"Workflows",builder:"AI flow builder",runs:"Run history",credentials:"Connections",detail:"Run details"};
const pretty=x=>JSON.stringify(x,null,2);
const stamp=x=>x?new Date(x*1000).toLocaleString():"—";
const label=s=>s==="waiting_input"?"Needs verification":s.replaceAll("_"," ");
const pill=s=>`<span class="pill ${esc(s)}">${esc(label(s))}</span>`;
const bytes=n=>n<1024?n+" B":n<1048576?(n/1024).toFixed(1)+" KB":(n/1048576).toFixed(1)+" MB";
let toastTimer;
function toast(t,error=false){const e=$("#toast");e.textContent=t;e.className="show"+(error?" error":"");clearTimeout(toastTimer);toastTimer=setTimeout(()=>e.className="",4500)}
async function api(path,options={}){
  const response=await fetch("/api/"+path,{...options,headers:{"Content-Type":"application/json",...(state.token?{Authorization:"Bearer "+state.token}:{}),...(options.headers||{})}});
  if(response.status===401){$("#auth").classList.remove("hidden");throw Error("Invalid or missing access token.")}
  if(!response.ok){let d;try{d=await response.json()}catch{}throw Error(typeof d?.detail==="string"?d.detail:"Request failed ("+response.status+")")}
  return response.json();
}
function post(path,body={}){return api(path,{method:"POST",body:JSON.stringify(body)})}
function put(path,body){return api(path,{method:"PUT",body:JSON.stringify(body)})}
const templates={
 demo:{name:"Sample report processing",description:"Create a sample CSV, parse its rows and file it in a report folder. Runs offline.",allowed_hosts:[],output_folder:"reports",steps:[{action:"write_file",file:"incoming/sample.csv",content:"date,account,amount\n2026-12-01,Sales,1500\n2026-12-02,Operations,280\n"},{action:"read_file",file:"incoming/*.csv",output:"parsed/report.json"},{action:"move_file",source:"incoming/*.csv",destination:"archive"}]},
 browser:{name:"Portal file downloader",description:"Sign in, download a file, read it, and archive it. Replace sample URL, selectors and credential name.",allowed_hosts:["portal.example.com"],output_folder:"portal-reports",steps:[{action:"goto",url:"https://portal.example.com/login"},{action:"fill_secret",selector:"label=Email",credential:"Reporting portal",field:"username"},{action:"fill_secret",selector:"label=Password",credential:"Reporting portal",field:"password"},{action:"click",selector:"text=Sign in"},{action:"wait_for",selector:"text=Download report"},{action:"download",selector:"text=Download report",folder:"incoming"},{action:"read_file",file:"last_download",output:"parsed/report.json"},{action:"move_file",source:"last_download",destination:"archive"}]},
 email:{name:"Email attachment collector",description:"Retrieve matching email attachments, preserve the originals and parse CSV documents.",allowed_hosts:[],output_folder:"email-reports",steps:[{action:"email_fetch",credential:"Reports mailbox",folder:"INBOX",subject:"Daily report",max_items:10,include_body:true,output_folder:"incoming"},{action:"read_file",file:"incoming/**/*.csv",output:"parsed/reports.json"},{action:"move_file",source:"incoming/**/*.csv",destination:"archive"}]}
};
function templateButtons(){return `<div class="template-list">${[["demo","▤","Sample report processing","Try file reading and organization without any account."],["browser","◎","Portal download","Sign in to a website and capture reports."],["email","✉","Email attachments","Collect files from a mailbox."]].map(([id,ico,title,desc])=>`<button class="template" data-template="${id}"><span class="ico">${ico}</span><div><b>${title}</b><small>${desc}</small></div><span class="arrow">›</span></button>`).join("")}</div>`}
function heading(title,subtitle,action=""){return `<div class="pageheading"><div><div class="eyebrow">FLOWPILOT</div><h1>${title}</h1><p>${subtitle}</p></div>${action}</div>`}
function empty(title,desc,button=""){return `<div class="empty"><div class="symbol">◇</div><h3>${title}</h3><p>${desc}</p>${button}</div>`}
function runTable(runs){return runs.length?`<div class="table-wrap"><table><thead><tr><th>Workflow</th><th>Status</th><th>Trigger</th><th>Created</th><th></th></tr></thead><tbody>${runs.map(r=>`<tr><td>${esc(r.flow_name)}</td><td>${pill(r.status)}</td><td>${esc(r.trigger)}</td><td>${esc(stamp(r.created))}</td><td><button data-run-detail="${r.id}">Details ›</button></td></tr>`).join("")}</tbody></table></div>`:empty("No runs yet","Launch a saved workflow to see its progress and outputs.")}
function overview(){const c=state.status.counts||{};return heading("Automation at a glance","Create instructions once. Run independently, on demand or on a schedule.")
+`<div class="metrics">${[["Workflows",state.flows.length,"◇"],["Active runs",(c.running||0)+(c.queued||0),"▷"],["Completed runs",c.succeeded||0,"✓"],["Needs verification",c.waiting_input||0,"⚿"]].map(([l,v,i])=>`<div class="card metric"><span class="metric-icon">${i}</span><small>${l}</small><strong>${v}</strong></div>`).join("")}</div>
<div class="split"><section class="card"><div class="section-head"><h2>Recent activity</h2><button data-view="runs">View runs</button></div>${runTable(state.runs.slice(0,6))}</section><div class="stack"><section class="card"><div class="section-head"><h2>Start with a template</h2></div>${templateButtons()}</section><section class="card"><h2>AI assistant</h2><p style="margin:8px 0 13px">Describe what to collect and where to put it. Review a generated workflow before running.</p><div class="notice ${state.status.ai_configured?"":"warning"}">${state.status.ai_configured?"AI provider connected.":"AI provider not configured. Templates and manual workflows are still available."}</div><button class="primary" data-view="builder" style="margin-top:12px">Open flow builder</button></section></div></div>`}
function flowsView(){return heading("Workflows","Manage repeatable processes and individual schedules.",'<button class="primary" data-view="builder">+ Create workflow</button>')+(state.flows.length?`<div class="flow-list">${state.flows.map(f=>`<section class="card flow-card"><div class="flow-top"><h2>${esc(f.name)}</h2>${pill(f.enabled?"enabled":"manual")}</div><p class="description">${esc(f.definition.description||"No description")}</p><div class="muted">${f.definition.steps.length} steps · ${esc(f.definition.output_folder)}<br>${f.enabled?"Next run: "+esc(stamp(f.next_run)):"On demand"}</div><div class="row-actions"><button class="primary" data-launch="${f.id}">▷ Run now</button><button data-edit="${f.id}">Edit / schedule</button><button class="ghost danger" data-delete-flow="${f.id}">Delete</button></div></section>`).join("")}</div>`:empty("Create your first workflow","Use the AI builder or a ready-made starter workflow.",'<button class="primary" data-template="demo">Try sample workflow</button>'))}
function flowFromEditor(){try{return JSON.parse($("#draft-json").value)}catch{throw Error("Workflow JSON is not valid.")}}
function stepsHtml(d){return d?.steps?.length?d.steps.map((s,i)=>`<div class="step"><span class="num">${i+1}</span><div><b>${esc(s.action.replaceAll("_"," "))}</b> <span class="muted">${esc(s.selector||s.url||s.file||s.credential||s.source||s.folder||"")}</span></div></div>`).join(""):'<p class="muted">Your generated steps will appear here.</p>'}
function messageHtml(){return state.history.length?state.history.map(m=>`<div class="message ${m.role==="user"?"user":""}"><small>${m.role==="user"?"YOU":"FLOWPILOT"}</small>${esc(m.content)}</div>`).join(""):`<div class="message"><small>FLOWPILOT</small>Tell me what website or mailbox to access, which data to collect, and what to do with each file. I'll prepare an editable workflow for your review.</div>`}
function builderView(){let f=state.flows.find(x=>x.id===state.flowId);return heading("Build a workflow","Describe the task or edit the generated process directly.")
+`<div class="builder-grid"><section class="card chat"><div class="section-head"><h2>AI assistant</h2><span class="chip">${state.status.ai_configured?"Connected":"Setup required"}</span></div><div id="messages" class="messages">${messageHtml()}</div><div class="prompt-chips"><button data-prompt="Download daily reports from a website and parse CSV files.">Download reports</button><button data-prompt="Collect matching attachments from email and archive them.">Collect emails</button><button data-prompt="Add a human verification step for MFA.">Add MFA</button></div><form id="chat-form"><label>Instructions<textarea id="prompt" placeholder="Go to https://... sign in, download the last report, read it, and move it into reports..." required></textarea></label><button id="send-chat" class="primary" ${state.busy?"disabled":""}>${state.busy?"Generating…":"Generate workflow"}</button></form><p class="muted" style="margin-top:9px">Do not include passwords or MFA codes in instructions. Use stored connections.</p></section>
<section class="card"><div class="section-head"><h2>Workflow preview</h2><span class="chip">${f?"Saved":"Draft"}</span></div><div id="step-preview" class="steps">${stepsHtml(state.draft)}</div><label>Workflow definition<textarea id="draft-json" class="json" spellcheck="false" placeholder="Generate a draft, select a template or enter workflow JSON.">${esc(state.draft?pretty(state.draft):"")}</textarea></label><div class="row-actions"><button id="save-flow" class="primary">Save workflow</button>${f?`<button data-launch="${f.id}">▷ Run saved version</button>`:""}<button id="clear-draft">New draft</button></div>
${f?`<div class="schedule-box" style="margin-top:18px"><h3>Schedule</h3><p class="muted" style="margin:6px 0">Five-field UTC cron. Scheduled runs skip existing active runs of this workflow.</p><form id="schedule-form"><label>Cron expression<input name="cron" value="${esc(f.schedule||"0 13 * * *")}" placeholder="0 13 * * *"></label><label><select name="enabled"><option value="true" ${f.enabled?"selected":""}>Enabled</option><option value="false" ${!f.enabled?"selected":""}>Disabled</option></select></label><button>Save schedule</button></form></div>`:""}
<div style="margin-top:18px"><h3>Starter templates</h3><div style="margin-top:9px">${templateButtons()}</div></div></section></div>`}
function runsView(){return heading("Run history","Monitor executions, review logs and access generated files.")+`<section class="card">${runTable(state.runs)}</section>`}
function credsView(){return heading("Connections","Encrypted credentials for authorized websites and IMAP mailboxes.")+`<div class="credentials-grid"><section class="card"><div class="section-head"><h2>Add connection</h2></div><form id="credential-form"><label>Connection name<input name="name" required placeholder="Reporting portal"></label><label>Connection type<select name="kind"><option value="browser">Website login</option><option value="imap">IMAP mailbox</option></select></label><label>Exact host<input name="host" required placeholder="portal.example.com"></label><label>Username or email<input name="username" required autocomplete="off"></label><label>Password / app password<input name="secret" type="password" required autocomplete="new-password"></label><label>IMAP port (unused for website)<input name="port" type="number" value="993" min="1" max="65535"></label><button class="primary">Save connection</button></form><p class="muted" style="margin-top:12px">Secrets are encrypted and never returned by the API. Use provider-supported app passwords for IMAP.</p></section><section class="card"><div class="section-head"><h2>Saved connections</h2></div>${state.credentials.length?state.credentials.map(c=>`<div class="file-row"><div><b>${esc(c.name)}</b><p class="small">${esc(c.kind)} · ${esc(c.host)}</p></div><button class="danger" data-delete-credential="${c.id}">Remove</button></div>`).join(""):empty("No connections","Add a connection before creating a login workflow.")}</section></div>`}
function detailView(r){return heading(esc(r.flow_name),`Run ${esc(r.id.slice(0,12))} · ${esc(stamp(r.created))}`,'<button data-view="runs">‹ All runs</button>')
+`<div class="split"><div class="stack"><section class="card"><div class="section-head"><h2>Execution status</h2>${pill(r.status)}</div><p class="small">Step ${r.step} of ${r.total} · ${esc(r.trigger)}</p><div class="run-progress"><div style="width:${Math.round((r.step/r.total)*100)}%"></div></div>${r.error?`<div class="notice warning">${esc(r.error)}</div>`:""}${["queued","running","waiting_input"].includes(r.status)?`<button class="danger" data-cancel="${r.id}">Cancel run</button>`:""}</section>${r.challenge?`<section class="card"><div class="section-head"><h2>Verification required</h2>${pill("waiting_input")}</div><p>${esc(r.challenge.message)}</p><form id="verify-form" style="margin-top:12px">${r.challenge.kind==="otp"?'<label>One-time code<input name="value" type="password" required autocomplete="one-time-code" maxlength="32"></label>':""}<button class="primary">${r.challenge.kind==="otp"?"Submit code":"I approved the request"}</button></form></section>`:""}<section class="card"><div class="section-head"><h2>Execution log</h2></div><div class="log-box">${r.logs.length?r.logs.map(l=>`<div class="log-row ${esc(l.level)}">${esc(new Date(l.ts*1000).toLocaleTimeString())} · ${esc(l.message)}</div>`).join(""):'<p class="muted">Waiting for a worker…</p>'}</div></section></div><section class="card"><div class="section-head"><h2>Output files</h2><span class="chip">${r.files.length} files</span></div><p class="muted" style="margin-bottom:10px">${esc(r.output_dir)}</p>${r.files.length?r.files.map(f=>`<div class="file-row"><div><b class="small">${esc(f.path)}</b><div class="muted">${bytes(f.size)}</div></div><button data-file="${esc(f.path)}">Download</button></div>`).join(""):empty("No files yet","Generated files appear here as the workflow executes.")}</section></div>`}
async function refreshData(){const [s,f,r,c]=await Promise.all([api("status"),api("flows"),api("runs"),api("credentials")]);Object.assign(state,{status:s,flows:f,runs:r,credentials:c});$("#system-label").textContent="Connected";$("#system-info").textContent=s.database+" · "+(s.ai_configured?"AI ready":"AI not configured")}
async function render(){ $("#breadcrumb").textContent=" / "+names[state.view];document.querySelectorAll("#nav button").forEach(b=>b.classList.toggle("active",b.dataset.view===state.view||(state.view==="detail"&&b.dataset.view==="runs")));const root=$("#content");if(state.view==="detail"){root.innerHTML=detailView(await api("runs/"+state.runId));return}root.innerHTML=({overview,flows:flowsView,builder:builderView,runs:runsView,credentials:credsView}[state.view])();if(state.view==="builder")$("#messages").scrollTop=$("#messages").scrollHeight}
async function navigate(view){state.view=view;await render()}
function setDraft(d,id=null){state.draft=structuredClone(d);state.flowId=id;state.history=[];return navigate("builder")}
async function reload(){await refreshData();await render()}
async function handleClick(e){const b=e.target.closest("button");if(!b)return;let d=b.dataset;
 if(d.view){await navigate(d.view);return}
 if(d.template){await setDraft(templates[d.template]);return}
 if(d.prompt){$("#prompt").value=d.prompt;$("#prompt").focus();return}
 if(d.edit){let f=state.flows.find(x=>x.id===d.edit);await setDraft(f.definition,f.id);return}
 if(d.launch){let r=await post("flows/"+d.launch+"/run");state.runId=r.id;await refreshData();await navigate("detail");toast("Run queued.");return}
 if(d.runDetail){state.runId=d.runDetail;await navigate("detail");return}
 if(d.cancel){await post("runs/"+d.cancel+"/cancel");await render();toast("Cancellation requested.");return}
 if(d.deleteFlow){if(confirm("Delete this workflow definition? Previous runs and files remain.")){await api("flows/"+d.deleteFlow,{method:"DELETE"});await reload();toast("Workflow deleted.")}return}
 if(d.deleteCredential){if(confirm("Remove this connection? Workflows referencing it may fail.")){await api("credentials/"+d.deleteCredential,{method:"DELETE"});await reload()}return}
 if(d.file){const r=await fetch("/api/runs/"+state.runId+"/files/"+d.file.split("/").map(encodeURIComponent).join("/"),{headers:state.token?{Authorization:"Bearer "+state.token}:{}});if(!r.ok)throw Error("Unable to download file.");const u=URL.createObjectURL(await r.blob());const a=document.createElement("a");a.href=u;a.download=d.file.split("/").pop();a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);return}
 if(b.id==="new-flow"||b.id==="clear-draft"){await setDraft(null);return}
 if(b.id==="refresh"){await reload();return}
 if(b.id==="save-flow"){const definition=flowFromEditor();let f=state.flowId?await put("flows/"+state.flowId,{definition}):await post("flows",{definition});state.draft=f.definition;state.flowId=f.id;await reload();toast("Workflow saved.");return}
}
document.addEventListener("click",e=>{handleClick(e).catch(err=>toast(err.message,true))});
document.addEventListener("input",e=>{if(e.target.id==="draft-json"){try{state.draft=JSON.parse(e.target.value);$("#step-preview").innerHTML=stepsHtml(state.draft)}catch{$("#step-preview").innerHTML='<p class="muted">Finish editing valid JSON to preview steps.</p>'}}});
document.addEventListener("submit",async e=>{
 e.preventDefault();const form=e.target;const data=Object.fromEntries(new FormData(form));
 try{
  if(form.id==="auth-form"){
   state.token=$("#token").value.trim();
   if(!state.token)throw Error("Enter the access token.");
   sessionStorage.setItem("flowpilot-token",state.token);
   try{
    await refreshData();
    $("#auth").classList.add("hidden");
    $("#token").value="";
    await render();
   }catch(err){
    sessionStorage.removeItem("flowpilot-token");
    state.token="";
    throw err;
   }
  }
  if(form.id==="credential-form"){await post("credentials",{...data,port:Number(data.port)});form.reset();await reload();toast("Connection saved.")}
  if(form.id==="schedule-form"){await put("flows/"+state.flowId+"/schedule",{cron:data.cron,enabled:data.enabled==="true"});await reload();toast("Schedule saved.")}
  if(form.id==="verify-form"){await post("runs/"+state.runId+"/verify",{value:data.value||""});form.reset();toast("Verification submitted.");await render()}
  if(form.id==="chat-form"){
    let message=$("#prompt").value.trim();if(!message||state.busy)return;
    let current=null;if($("#draft-json").value.trim())current=flowFromEditor();
    const history=state.history.slice();state.history.push({role:"user",content:message});state.busy=true;$("#prompt").value="";$("#messages").innerHTML=messageHtml();$("#messages").scrollTop=$("#messages").scrollHeight;$("#send-chat").disabled=true;$("#send-chat").textContent="Generating…";
    try{const r=await post("chat",{message,current,history});state.history.push({role:"assistant",content:r.reply});if(r.definition)state.draft=r.definition}
    catch(err){state.history.push({role:"assistant",content:err.message});}
    finally{state.busy=false;if(state.view==="builder")await render()}
  }
 }catch(err){toast(err.message,true)}
});
(async()=>{try{await reload()}catch(e){if(!$("#auth").classList.contains("hidden"))return;toast(e.message,true)}})();
setInterval(async()=>{try{if(state.view==="detail"){if(document.activeElement?.closest("#verify-form"))return;await render()}else if(state.view==="overview"||state.view==="runs"){await refreshData();await render()}}catch{}},4000);
