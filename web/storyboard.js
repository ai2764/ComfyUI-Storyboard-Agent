import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { keyframeInputFor, organizeWorkflowIO, styleWorkflowIOGroups } from "./storyboard-layout.js";

const BASE = "/shot-workspace/storyboards";
const DEFAULT = {version:1,project_id:"",shot_id:"",backend:"comfyui",config:{base_url:"http://127.0.0.1:1234/v1",vision_model:"local-vision-model",text_model:"local-vision-model",api_key_env:"",timeout_s:600,unload_before_generation:false},tela_url:"http://127.0.0.1:8765",seed:42,drafts:{}};
const roles = {character:"Character",scene:"Location",prop:"Prop",shot:"Shot"};
function keyframeDefaults(source){
  const instructions=source?.reference_kind==="multi_view"
    ?"Image 1 contains multiple views of ONE character. Preserve all views in their original arrangement, count, crop and identity. Improve natural facial, hair and material detail. Do not merge the views into one photograph, create extra people, change clothing or replace an angle. Keep the reference-sheet layout. No new text, labels or props."
    :"Image 1 is the composition. Preserve its framing, subject positions, poses, clothing, lighting, colors and props. Reconstruct a clean high-resolution photograph with natural facial features and material detail. Additional images define identity details only; do not copy their pose, clothing or background. No text, labels, borders, extra objects or camera movement.";
  return {source_asset_id:source?.id||"",detail_asset_ids:[],width:1024,height:576,seed:42,instructions};
}
function el(tag, cls, text) { const n=document.createElement(tag); if(cls)n.className=cls; if(text!==undefined)n.textContent=text; return n; }
function button(text, fn, disabled=false) { const n=el("button","sba-button",text);n.type="button";n.disabled=disabled;n.onclick=fn;return n; }
function displayText(value){if(Array.isArray(value))return value.map(displayText).join("\n");if(value&&typeof value==="object")return Object.entries(value).map(([key,item])=>`${key.replaceAll("_"," ")}: ${displayText(item)}`).join("\n");return value??"";}
function field(parent,label,value,fn,{type="text",large=false}={}) {
  const wrap=el("label","sba-field");wrap.append(el("span","",label));const n=el(large?"textarea":"input");
  if(!large)n.type=type;n.value=displayText(value);n.setAttribute("aria-label",label);n.oninput=()=>fn(type==="number"?Number(n.value):n.value);wrap.append(n);parent.append(wrap);return n;
}
function select(parent,label,value,options,fn) {
  const wrap=el("label","sba-field");wrap.append(el("span","",label));const n=el("select");n.setAttribute("aria-label",label);
  for(const [v,t] of Object.entries(options)){const o=el("option","",t);o.value=v;n.append(o);}n.value=value;n.onchange=()=>fn(n.value);wrap.append(n);parent.append(wrap);return n;
}
async function request(path,body,method) {
  const r=await api.fetchApi(path,{method:method||(body===undefined?"GET":"POST"),...(body===undefined?{}:{headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data=await r.json();if(!r.ok)throw Error(data.error||`HTTP ${r.status}`);return data;
}

export function mountStoryboard(node,widget) {
  let state;try{state={...structuredClone(DEFAULT),...JSON.parse(widget.value||"{}")};}catch{state=structuredClone(DEFAULT);}
  state.drafts ||= {};let project=null,tab="Import",message="",visionReply="",pending=false,timer=null,disposed=false,settingsOpen=false,importAction="";
  const root=el("div","sba-root");root.setAttribute("aria-label","Storyboard Agent panel");
  for(const name of ["pointerdown","mousedown","wheel","keydown"])root.addEventListener(name,e=>e.stopPropagation());
  const dom=node.addDOMWidget("storyboard_panel","STORYBOARD_AGENT",root,{serialize:false,hideOnZoom:false});
  dom.computeSize=width=>[width,840];
  function persist(){widget.value=JSON.stringify(state);node.graph?.setDirtyCanvas?.(true,true);}
  function path(suffix=""){return `${BASE}/${state.project_id}${suffix}`;}
  function shot(){return project?.shots.find(s=>s.id===state.shot_id);}
  function backend(){return project?.settings.backend||state.backend||"comfyui";}
  function busy(){return pending||project?.operation?.status==="running";}
  async function run(fn,action=""){if(pending)return;pending=true;importAction=action;message="";visionReply="";render();try{await fn();}catch(e){message=e.message;}finally{pending=false;importAction="";if(!disposed){render();schedule();}}}
  function adopt(p){project=p;state.project_id=p.id;state.backend=p.settings.backend||state.backend||"comfyui";if(!p.shots.some(s=>s.id===state.shot_id))state.shot_id=p.shots[0]?.id||"";persist();}
  async function refresh(){adopt(await request(path()));schedule();}
  function schedule(){clearTimeout(timer);if(!disposed&&project?.operation?.status==="running")timer=setTimeout(()=>run(refresh),1200);}
  async function operation(suffix,body={}){project.operation=await request(path(suffix),body);await refresh();}
  async function generate(suffix,autoWrite=false){
    if(Object.keys(state.drafts).length)throw Error("Save shot edits before generating.");
    const saved=project.settings.agent||{};
    const offload=state.config.unload_before_generation===true;
    if(offload!==(saved.unload_before_generation===true) ||
       (offload && ["base_url","text_model","vision_model","api_key_env"].some(k=>(state.config[k]||"")!==(saved[k]||""))))
      throw Error("Save connection in Import → Settings → Model connection before generating.");
    const body={backend:backend()};
    if(autoWrite)body.auto_write=true;
    if(backend()==="comfyui"){
      if(typeof app.graphToPrompt!=="function")throw Error("The ComfyUI graph is unavailable. Refresh the page.");
      const captured=await app.graphToPrompt();body.workflow={node_id:String(node.id),prompt:captured.output};
    }
    await operation(suffix,body);
  }
  async function keyframeWorkflow(){
    const {output:prompt}=await app.graphToPrompt();
    const inputs=Object.entries(prompt).filter(([,n])=>n.class_type==="StoryboardKeyframeInput");
    const selected=inputs.filter(([,n])=>{
      const link=n.inputs.storyboard_agent;
      return link&&String(link[0])===String(node.id)&&link[1]===2;
    });
    const available=selected.length?selected:inputs.filter(([,n])=>!n.inputs.storyboard_agent);
    if(available.length!==1)throw Error("Connect one Keyframe Upscale workflow to this Component in Shots.");
    return {node_id:available[0][0],prompt};
  }
  async function refineImage(asset){
    if(Object.keys(state.drafts).length)throw Error("Save shot edits before refining a reference.");
    const workflow=await keyframeWorkflow();
    const source=asset.provenance?project.assets.find(a=>a.id===asset.parent_id):asset;
    if(!source)throw Error("The original reference is missing.");
    state.keyframes||={};const key=shot()?.id||"assets";let previous=state.keyframes[key]||keyframeDefaults(source);
    if(source.reference_kind==="multi_view"&&previous.source_asset_id!==source.id)previous={...previous,...keyframeDefaults(source),width:previous.width,height:previous.height,seed:previous.seed};
    const area=previous.width*previous.height,ratio=source.width/source.height;
    let width=Math.max(32,Math.round(Math.sqrt(area*ratio)/32)*32),height=Math.max(32,Math.round(Math.sqrt(area/ratio)/32)*32);
    const scale=Math.min(1,2048/Math.max(width,height));width=Math.max(32,Math.round(width*scale/32)*32);height=Math.max(32,Math.round(height*scale/32)*32);
    const config={...previous,source_asset_id:source.id,detail_asset_ids:(previous.detail_asset_ids||[]).filter(id=>id&&id!==source.id),width,height};
    state.keyframes[key]=config;persist();
    await operation("/keyframes/render",{config,workflow});
  }
  function image(asset,cls="sba-thumb"){const n=el("img",cls);n.src=api.apiURL(asset.url);n.alt=asset.name||asset.id;n.loading="lazy";return n;}
  function dirty(){return !!state.drafts[state.shot_id];}
  function edit(key,value){state.drafts[state.shot_id]={...(state.drafts[state.shot_id]||{}),[key]:value};persist();
    root.querySelector(".sba-shot-status").textContent="Unsaved changes";
    for(const n of root.querySelectorAll('[data-needs-saved]'))n.disabled=true;
    const save=root.querySelector('[data-save-shot]');if(save)save.disabled=busy();
  }
  function actions(parent){const bar=el("div","sba-actions");parent.append(bar);return bar;}
  function heading(parent,text,desc){parent.append(el("h3","",text));if(desc)parent.append(el("p","sba-hint",desc));}
  function generationBlocked(){return busy()||Object.keys(state.drafts).length>0;}
  function generateShotButton(s){
    const unsupported=backend()==="tela"&&(s.continuation?.mode||"none")!=="none";
    const control=button("Generate shot",()=>run(()=>generate(`/shots/${s.id}/render`,true)),generationBlocked()||unsupported);
    control.dataset.needsSaved="";
    return control;
  }
  function generateAllButton(){
    const control=button("Run all shots",()=>run(()=>generate("/render-sequence")),generationBlocked()||!project.shots.length);
    control.dataset.needsSaved="";
    return control;
  }
  function renderExecution(parent){
    const execution=el("div","sba-execution");parent.append(execution);
    select(execution,"Generation interface",backend(),{comfyui:"ComfyUI · connected workflow",tela:"tela · optional interface"},value=>run(async()=>{
      if(project)adopt(await request(path(),{revision:project.revision,settings:{backend:value}},"PATCH"));state.backend=value;persist();
    }));
    execution.append(el("p","sba-hint",backend()==="comfyui"?"Models, sampling and video output stay in the connected ComfyUI graph.":"Optional direct generation through tela. Independent shots only."));
  }
  function render(){
    if(disposed)return;root.replaceChildren();
    const header=el("header","sba-header");header.append(el("h2","","Storyboard Agent"));
    if(project?.title)header.append(el("span","sba-project-title",project.title));root.append(header);
    const nav=el("nav","sba-nav");for(const name of ["Import","Assets","Shots","Results"]){const n=button(name,()=>{tab=name;render();root.scrollTop=0;});n.classList.toggle("active",tab===name);nav.append(n);}root.append(nav);
    if(message)root.append(el("p","sba-error",message));
    else if(visionReply){
      const reply=el("p","sba-vision-reply",visionReply);
      reply.setAttribute("role","status");root.append(reply);
    }
    const op=project?.operation;
    if(op&&(tab!=="Import"||["render","sequence"].includes(op.kind)||(op.kind==="analyse"&&op.status==="failed"))){const elapsed=op.started_at?Math.max(0,(op.completed_at||Date.now()/1000)-op.started_at):null;const status=el("p",`sba-operation ${op.status==="failed"?"sba-error":""}`,`${op.status==="running"?"Running · ":op.status==="failed"?"Failed · ":"Completed · "}${op.detail||op.kind}${elapsed===null?"":` · ${elapsed.toFixed(1)}s elapsed`}`);status.setAttribute("role","status");root.append(status);}
    const content=el("main","sba-content");root.append(content);
    if(tab!=="Import")renderExecution(content);
    if(tab==="Import")renderImport(content);else if(!project)content.append(el("p","sba-hint","Import an annotated storyboard image to begin."));
    else if(tab==="Assets")renderAssets(content);else if(tab==="Shots")renderShots(content);else renderResults(content);
    root.append(el("footer","sba-footer",project?`Project ${project.id} · Revision ${project.revision} · ${project.assets.length} assets / ${project.shots.length} shots` : "Project files and generation history are stored locally. Save the workflow to keep its project link."));
    if(busy())for(const input of root.querySelectorAll("input, textarea, select"))input.disabled=true;
  }
  async function importBoard(file){
    if(!file||busy())return;
    await run(async()=>{
      const data=new FormData();data.append("image",file);data.append("type","input");data.append("subfolder","storyboard_agent/imports");
      const response=await api.fetchApi("/upload/image",{method:"POST",body:data});const media=await response.json();
      if(!response.ok)throw Error(media.error||"Upload failed");
      const imported=await request(BASE,{image:[media.subfolder,media.name].filter(Boolean).join("/"),settings:{agent:state.config,backend:state.backend,tela_url:state.tela_url,seed:state.seed,width:1024,height:576}});
      state.drafts={};adopt(imported);
    },"upload");
  }
  async function analyzeBoard(){
    if(busy())return;
    await run(()=>operation("/analyse"),"analyse");
  }
  function renderImport(parent){
    const panel=el("section","sba-import");parent.append(panel);
    const drop=el("div",`sba-drop${project?" has-board":""}`);panel.append(drop);
    const upload=el("input");upload.type="file";upload.accept="image/*";upload.setAttribute("aria-label","Storyboard image");upload.className="sba-file-input";upload.tabIndex=-1;
    upload.onchange=()=>importBoard(upload.files?.[0]);drop.append(upload);
    drop.ondragover=e=>{if(!e.dataTransfer.types.includes("Files"))return;e.preventDefault();e.stopPropagation();e.dataTransfer.dropEffect=busy()?"none":"copy";drop.classList.toggle("drag-over",!busy());};
    drop.ondragleave=e=>{if(!drop.contains(e.relatedTarget))drop.classList.remove("drag-over");};
    drop.ondrop=e=>{if(!e.dataTransfer.types.includes("Files"))return;e.preventDefault();e.stopPropagation();drop.classList.remove("drag-over");importBoard(e.dataTransfer.files[0]);};
    if(project)drop.append(image(project.source,"sba-board"));
    else drop.append(el("h3","","Add a storyboard image"),el("p","sba-hint","Drag one image here or choose a file."));
    drop.append(button(project?"Replace image":"Upload storyboard",()=>upload.click(),busy()));
    if(!project)drop.append(button("Load example · The Next Stop",()=>run(async()=>{
      const imported=await request(BASE,{example:"the-next-stop",settings:{agent:state.config,backend:state.backend,tela_url:state.tela_url,seed:state.seed,width:960,height:544}});
      state.drafts={};adopt(imported);
    },"upload"),busy()));
    const ready=Boolean(project?.shots.length);
    const analyzing=project?.operation?.kind==="analyse"&&project.operation.status==="running";
    const unresolved=project?.shots.some(s=>s.runs.some(r=>["submitting","submission_unknown","running","provider_pending"].includes(r.status)));
    const bar=el("div","sba-import-controls");panel.append(bar);
    const openShots=()=>{tab="Shots";render();root.scrollTop=0;};
    if(ready&&!analyzing){
      bar.classList.add("sba-run-controls");
      const primary=generateAllButton();primary.classList.add("sba-primary");
      bar.append(primary);
      const options=Object.fromEntries(project.shots.map(s=>[s.id,`${s.id} · ${s.title}`]));
      select(bar,"Shot to generate",state.shot_id,options,id=>{state.shot_id=id;persist();render();});
      bar.append(generateShotButton(shot()),button("View shots",openShots,busy()));
      panel.prepend(bar);
    }else{
      const primary=button("Analyze storyboard",analyzeBoard,!project||busy()||unresolved);
      primary.classList.add("sba-primary");bar.append(primary);
    }
    const progress=el("p","sba-import-status",importAction==="upload"?"Uploading image…":importAction==="analyse"||analyzing?"Analyzing storyboard…":ready?`${project.shots.length} shots · ${project.assets.length} assets`:project?"Ready to analyze":"");
    progress.setAttribute("role","status");bar.append(progress);
    const settings=el("details","sba-settings sba-import-settings");settings.open=settingsOpen;
    settings.ontoggle=()=>{if(settings.isConnected)settingsOpen=settings.open;};
    settings.append(el("summary","","Settings"));panel.append(settings);renderExecution(settings);
    if(ready)settings.append(button("Analyze again",analyzeBoard,busy()||unresolved));
    if(unresolved)settings.append(el("p","sba-hint","Resume unresolved jobs in Results before analyzing again."));
    const connection=el("details","sba-settings");connection.append(el("summary","","Model connection"));settings.append(connection);
    field(connection,"LM base URL",state.config.base_url,v=>{state.config.base_url=v;persist();});
    field(connection,"Vision model",state.config.vision_model,v=>{state.config.vision_model=v;persist();});
    field(connection,"Writing model",state.config.text_model,v=>{state.config.text_model=v;persist();});
    field(connection,"API key environment variable",state.config.api_key_env,v=>{state.config.api_key_env=v;persist();});
    field(connection,"Request timeout / seconds",state.config.timeout_s,v=>{state.config.timeout_s=v;persist();},{type:"number"});
    if(backend()==="tela"){field(connection,"tela URL",state.tela_url,v=>{state.tela_url=v;persist();});field(connection,"tela seed",state.seed,v=>{state.seed=v;persist();},{type:"number"});}
    const unloadLabel=el("label","sba-field");
    const unload=el("input");unload.type="checkbox";unload.style.cssText="width:16px;height:16px;flex:none";
    unload.checked=state.config.unload_before_generation===true;
    unload.onchange=()=>{state.config.unload_before_generation=unload.checked;persist();};
    unloadLabel.style.cssText="display:flex;flex-direction:row;align-items:center;gap:8px";
    unloadLabel.title="LM Studio only. Run all shots prepares all prompts before unloading the configured models once.";
    unloadLabel.append(unload,el("span","","Unload LLM before video generation"));
    connection.append(unloadLabel);
    const conn=actions(connection);conn.append(button("Test vision connection",()=>run(async()=>{const r=await request(BASE+"/test-connection",{config:state.config});if(!r.response?.trim())throw Error("The vision model returned an empty response.");visionReply="Vision model replied - "+r.response.trim();}),busy()),button("Save connection",()=>run(async()=>{if(project)adopt(await request(path(),{revision:project.revision,settings:{agent:state.config,tela_url:state.tela_url,seed:state.seed}},"PATCH"));visionReply="Connection saved";}),busy()));
    const restore=el("details","sba-settings");restore.append(el("summary","","Load existing project"));let restoreId=state.project_id;
    field(restore,"Project ID",restoreId,v=>restoreId=v);restore.append(button("Load project",()=>run(async()=>{const p=await request(`${BASE}/${restoreId.trim()}`);state.config=p.settings.agent||state.config;state.tela_url=p.settings.tela_url||state.tela_url;state.seed=p.settings.seed??state.seed;state.drafts={};adopt(p);schedule();}),busy()));settings.append(restore);
  }
  function renderAssets(parent){
    heading(parent,"02 / Reference assets","Separate cast, location, prop and shot pictures. Their selected order defines H3 Picture numbers.");
    const full=el("details","sba-settings");full.append(el("summary","","Upload full-resolution reference"));parent.append(full);let uploadedRole="character";
    select(full,"Uploaded reference role",uploadedRole,roles,v=>uploadedRole=v);
    const upload=el("input");upload.type="file";upload.accept="image/*";upload.setAttribute("aria-label","Full-resolution reference image");upload.disabled=busy();
    upload.onchange=()=>{const file=upload.files?.[0];if(file)run(async()=>{const data=new FormData();data.append("image",file);data.append("type","input");data.append("subfolder","storyboard_agent/references");const r=await api.fetchApi("/upload/image",{method:"POST",body:data});const media=await r.json();if(!r.ok)throw Error(media.error||"Reference upload failed");adopt(await request(path("/references"),{image:[media.subfolder,media.name].filter(Boolean).join("/"),name:file.name,role:uploadedRole}));});};full.append(upload,el("p","sba-hint","Optional identity or detail reference. Uploading preserves its dimensions and does not add it to a shot automatically."));
    const catalog=el("div","sba-assets");parent.append(catalog);
    for(const a of project.assets){const card=el("article","sba-asset");card.append(image(a));let name=a.name,role=a.role,description=a.description;
      field(card,"Asset name",name,v=>name=v);select(card,"Role",role,roles,v=>role=v);field(card,"Asset description",description,v=>description=v,{large:true});
      let characterName=a.character_name||"",referenceKind=a.reference_kind||"single_view",views=(a.views||[]).join(", ");
      if(a.role==="character"){
        const identity=el("details","sba-settings");identity.open=a.reference_kind==="multi_view";
        identity.append(el("summary","",a.reference_kind==="multi_view"?`Multi-view identity / ${a.character_name}`:"Character identity"));
        field(identity,"Character name",characterName,v=>characterName=v);
        select(identity,"Reference type",referenceKind,{single_view:"Single view",multi_view:"Multi-view identity"},v=>referenceKind=v);
        field(identity,"View angles",views,v=>views=v);identity.append(el("p","sba-hint","For example: front, side, back. Several angles can describe one character."));card.append(identity);
      }
      card.append(el("small","sba-hint",`Bounds ${a.box.join(", ")} · ${a.width} × ${a.height}`),button("Save asset",()=>run(async()=>{
        const changes={name,role,description};
        if(role==="character"&&(characterName.trim()||a.character_name))Object.assign(changes,{character_name:characterName.trim(),reference_kind:characterName.trim()?referenceKind:"",views:characterName.trim()?views.split(",").map(v=>v.trim()).filter(Boolean):[]});
        adopt(await request(path(`/assets/${a.id}`),changes,"PATCH"));
      }),busy()));
      if(!a.provenance){const refine=button("Refine / Upscale",()=>run(()=>refineImage(a)),busy());refine.title="Run the connected image workflow for this reference. Preserve the image aspect ratio and keep the original.";card.append(refine);}catalog.append(card);}
    const crop=el("details","sba-settings");crop.append(el("summary","","Add a manual crop"));parent.append(crop);let box="0, 0, 320, 240",name="New reference",role="shot",region="";
    if(project.regions?.length)select(crop,"Detected photo region","",{"":"Use pixel coordinates",...Object.fromEntries(project.regions.map(r=>[r.id,`${r.id} · ${r.box.join(", ")}`]))},v=>region=v);
    field(crop,"Crop bounds / left top right bottom",box,v=>box=v);field(crop,"New asset name",name,v=>name=v);select(crop,"New asset role",role,roles,v=>role=v);
    crop.append(button("Crop and save",()=>run(async()=>adopt(await request(path("/assets"),{name,role,...(region?{region_id:region}:{box:box.split(/[,，\s]+/).filter(Boolean).map(Number)})}))),busy()));
    if(project.extraction?.camera_audit){const audit=el("details","sba-settings");audit.append(el("summary","","Camera interpretation"),el("pre","",JSON.stringify(project.extraction.camera_audit,null,2)));parent.append(audit);}
    if(project.extraction?.project){const settings=el("details","sba-settings");settings.append(el("summary","","Project, cast and location"));for(const [key,title] of Object.entries({project:"Project and constraints",cast:"Character",scene:"Scene",props:"Prop",continuity:"Continuity"})){settings.append(el("h4","",title),el("pre","",JSON.stringify(project.extraction[key]??{},null,2)));}parent.append(settings);}
  }
  function renderShots(parent){
    heading(parent,"03 / Shots");
    const bar=actions(parent);bar.append(generateAllButton(),button("Assemble film",()=>run(()=>operation("/assemble")),generationBlocked()||!project.shots.length));
    for(const control of bar.children)control.dataset.needsSaved="";
    const layout=el("div","sba-shot-layout");parent.append(layout);const list=el("aside","sba-shot-list");layout.append(list);
    for(const s of project.shots){const n=button(`${s.id} · ${s.title}\n${s.duration_s} seconds`,()=>{state.shot_id=s.id;persist();render();});n.classList.toggle("active",s.id===state.shot_id);list.append(n);}
    const s=shot();if(!s){layout.append(el("p","sba-hint","Analyze the storyboard to create the shot list."));return;}
    const form=el("section","sba-shot-editor");layout.append(form);const values={...s,...state.drafts[s.id]};
    form.append(el("h3","",`${s.id} / ${s.title}`));form.append(el("p","sba-shot-status",dirty()?"Unsaved changes":s.prompt_ready?"Prompt ready":"Prompt needed"));
    const grid=el("div","sba-form-grid");form.append(grid);
    field(grid,"Shot title",values.title,v=>edit("title",v));field(grid,"Duration / seconds",values.duration_s,v=>edit("duration_s",v),{type:"number"});
    field(grid,"Width",values.width,v=>edit("width",v),{type:"number"});field(grid,"Height",values.height,v=>edit("height",v),{type:"number"});
    field(grid,"Framing",values.framing,v=>edit("framing",v));field(form,"Camera",values.camera,v=>edit("camera",v),{large:true});
    field(form,"Action",values.action,v=>edit("action",v),{large:true});
    field(form,"Dialogue / exact words",typeof values.dialogue==="string"?values.dialogue:JSON.stringify(values.dialogue),v=>{let parsed=v;if(v.trim().startsWith("[")){try{parsed=JSON.parse(v);}catch{}}edit("dialogue",parsed);},{large:true});
    field(form,"Sound",values.sound,v=>edit("sound",v));field(form,"Starting state",values.start_state,v=>edit("start_state",v));field(form,"Ending state",values.end_state,v=>edit("end_state",v));
    const previous=project.shots[project.shots.findIndex(row=>row.id===s.id)-1];
    const continuation={none:"Independent shot",external_workflow:"Motion Context / external ComfyUI graph"};
    if(previous)continuation.previous_shot="Motion Context / previous shot";
    select(form,"Continuation",values.continuation?.mode||"none",continuation,v=>edit("continuation",{mode:v}));
    if(previous&&values.continuation?.mode==="previous_shot")
      form.append(el("p","sba-hint",`Continues ${previous.id}${values.continuation.evidence ? " · "+values.continuation.evidence : ""}`));
    const refs=el("div","sba-references");form.append(refs);refs.append(el("h4","","References / Picture order"));
    (values.reference_asset_ids||[]).forEach((id,i)=>{const a=project.assets.find(a=>a.id===id);if(!a)return;const item=el("div","sba-ref");item.append(image(a),el("span","",`Picture ${i+1} · ${a.name}`));
      for(const [title,delta] of [["↑",-1],["↓",1]])item.append(button(title,()=>{const ids=[...values.reference_asset_ids],j=i+delta;[ids[i],ids[j]]=[ids[j],ids[i]];edit("reference_asset_ids",ids);render();},busy()||i+delta<0||i+delta>=values.reference_asset_ids.length));
      item.append(button("Refine / Upscale",()=>run(()=>refineImage(a)),busy()||dirty()));
      item.append(button("Remove",()=>{edit("reference_asset_ids",values.reference_asset_ids.filter(v=>v!==id));render();},busy()));refs.append(item);});
    const options=Object.fromEntries(project.assets.filter(a=>!values.reference_asset_ids.includes(a.id)).map(a=>[a.id,`${roles[a.role]} · ${a.name}`]));
    select(refs,"Add reference","",{"":"Choose an asset",...options},id=>{if(id){edit("reference_asset_ids",[...values.reference_asset_ids,id]);render();}});
    const controls=actions(form);const save=button("Save shot",()=>run(async()=>{adopt(await request(path(`/shots/${s.id}`),{revision:project.revision,changes:state.drafts[s.id]},"PATCH"));delete state.drafts[s.id];persist();}),busy()||!dirty());save.dataset.saveShot="";controls.append(save);
    const write=button("Write prompt",()=>run(()=>operation(`/shots/${s.id}/write`)),busy()||dirty());write.dataset.needsSaved="";controls.append(write);
    controls.append(generateShotButton(s));
    const connect=button("Workflow interface",()=>{const graph=node.graph;const links=(node.outputs?.[0]?.links||[]).map(id=>graph.links.get?.(id)||graph.links[id]);let target=links.map(link=>graph.getNodeById?.(link.target_id)).find(n=>n?.type==="ShotWorkspaceInterface");
      if(!target){target=globalThis.LiteGraph?.createNode("ShotWorkspaceInterface");if(!target){message="Workflow Interface is unavailable. Refresh ComfyUI.";render();return;}target.pos=[node.pos[0]+node.size[0]+60,node.pos[1]];graph.add(target);node.connect(0,target,0);}graph.setDirtyCanvas(true,true);},busy()||dirty()||!s.prompt_ready);connect.dataset.needsSaved="";controls.append(connect);
    if(s.prompt){const details=el("details","sba-settings");details.append(el("summary","","Six-section H3 prompt"));for(const key of Object.keys(s.prompt.sections)){details.append(el("h4","",key),el("pre","",s.prompt.sections[key]));}form.append(details);}
    renderKeyframes(form,s);
  }
  function renderKeyframes(parent,s){
    const section=el("section","sba-settings");parent.append(section);
    heading(section,"Keyframe Upscale / optional","Connect an optional image branch to this Component. Its enhanced keyframe comes back to your assets for selection before H3.");
    const io=el("div","sba-workflow-io");section.append(io);
    io.append(el("h4","","Workflow I/O"));
    const input=el("div","sba-io-input");input.append(el("strong","","INPUT / To image workflow"),el("p","sba-hint","Composition image · Optional detail references · Instructions · Target size · Seed"));
    const output=el("div","sba-io-output");output.append(el("strong","","OUTPUT / Back to review"),el("p","sba-hint","Enhanced keyframe → Before / After → Use as H3 reference"));io.append(input,output);
    state.keyframes||={};
    const current=project.assets.find(a=>s.reference_asset_ids.includes(a.id)&&a.role==="shot");
    const source=(current?.provenance?project.assets.find(a=>a.id===current.parent_id):current)||project.assets.find(a=>a.role==="shot"&&!a.provenance);
    const cfg=state.keyframes[s.id]||=keyframeDefaults(source);
    const update=(key,value)=>{cfg[key]=value;persist();};
    select(section,"Composition source",cfg.source_asset_id,Object.fromEntries(project.assets.filter(a=>!a.provenance).map(a=>[a.id,`${a.name} · ${a.width} × ${a.height}`])),v=>{update("source_asset_id",v);render();});
    for(let i=0;i<2;i++)select(section,`Detail reference ${i+1}`,cfg.detail_asset_ids[i]||"",{"":"None",...Object.fromEntries(project.assets.filter(a=>a.id!==cfg.source_asset_id&&!a.provenance).map(a=>[a.id,`${a.name} · ${a.width} × ${a.height}`]))},v=>{cfg.detail_asset_ids[i]=v;persist();});
    const dims=el("div","sba-form-grid");section.append(dims);
    field(dims,"Keyframe width",cfg.width,v=>update("width",v),{type:"number"});field(dims,"Keyframe height",cfg.height,v=>update("height",v),{type:"number"});
    field(dims,"Keyframe seed",cfg.seed,v=>update("seed",v),{type:"number"});field(section,"Enhancement instructions",cfg.instructions,v=>update("instructions",v),{large:true});
    const bar=actions(section);
    bar.append(button("Connect Keyframe Workflow",()=>run(async()=>{
      const port=node.outputs?.findIndex(p=>p.name==="keyframe_upscale");
      if(!(port>=0))throw Error("Restart ComfyUI to load the Component's keyframe_upscale output.");
      let inlet=keyframeInputFor(node);
      if(!inlet){
        const template=await request(BASE+"/keyframes/template");const remap={};
        for(const [id,spec] of Object.entries(template.prompt)){
          const n=globalThis.LiteGraph.createNode(spec.class_type);if(!n)throw Error(`Missing node: ${spec.class_type}. Restart ComfyUI after installing the Component.`);
          n.pos=[node.pos[0]+node.size[0]+120+spec._position[0],node.pos[1]+spec._position[1]];node.graph.add(n);remap[id]=n;
          if(spec.class_type==="StoryboardKeyframeInput")inlet=n;
          for(const [key,value] of Object.entries(spec.inputs))if(!Array.isArray(value)){const w=n.widgets?.find(w=>w.name===key);if(w)w.value=value;}
        }
        for(const [id,spec] of Object.entries(template.prompt))for(const [key,value] of Object.entries(spec.inputs))if(Array.isArray(value)){
          const target=remap[id];let slot=target.inputs?.findIndex(x=>x.name===key);
          if(slot<0){target.addInput(key,remap[value[0]].outputs[value[1]].type);slot=target.inputs.length-1;}
          remap[value[0]].connect(value[1],target,slot);
        }
      }
      const slot=inlet?.inputs?.findIndex(p=>p.name==="storyboard_agent");
      if(!(slot>=0))throw Error("Restart ComfyUI to load the Keyframe Upscale Input port.");
      if(inlet.inputs[slot].link==null)node.connect(port,inlet,slot);
      if(inlet.inputs[slot].link==null)throw Error("Could not connect the optional keyframe branch.");
      organizeWorkflowIO(node);
      message="Optional keyframe branch connected to this Component.";node.graph.setDirtyCanvas(true,true);
    }),busy()));
    bar.append(button("Show Workflow I/O",()=>run(async()=>{organizeWorkflowIO(node);message="Input, image processing and output are grouped on the canvas.";}),busy()));
    bar.append(button("Run Keyframe Upscale",()=>run(async()=>{
      if(dirty())throw Error("Save shot edits before enhancement.");
      await operation("/keyframes/render",{config:{...cfg,detail_asset_ids:cfg.detail_asset_ids.filter(Boolean)},workflow:await keyframeWorkflow()});
    }),busy()||dirty()));
    for(const r of (project.keyframe_runs||[]).filter(r=>r.snapshot?.sources?.[0]?.id===cfg.source_asset_id)){
      section.append(el("p","sba-hint",`${r.status} · ${r.prompt_id||r.id}`));
      if(r.status==="running")section.append(button("Resume Keyframe Job",()=>run(()=>operation("/keyframes/resume")),busy()));
      if(r.error)section.append(el("p","sba-error",r.error));
    }
    const original=project.assets.find(a=>a.id===cfg.source_asset_id);if(!original)return;
    const cards=el("div","sba-assets");section.append(cards);
    for(const a of [original,...project.assets.filter(a=>a.parent_id===original.id&&a.provenance)]){
      const card=el("article","sba-asset");card.append(image(a),el("p","sba-hint",`${a.id===original.id?"Original crop":"Enhanced keyframe"} · ${a.width} × ${a.height}`));
      const selected=s.reference_asset_ids.includes(a.id);
      card.append(button(selected?"Selected reference":a.id===original.id?"Use Original Reference":"Use Enhanced Reference",()=>run(async()=>adopt(await request(path(`/shots/${s.id}/keyframe`),{revision:project.revision,source_asset_id:original.id,selected_asset_id:a.id}))),busy()||dirty()||selected));cards.append(card);
    }
  }
  function renderResults(parent){
    heading(parent,"04 / Results","Every submission and failure is preserved. Generate current takes before assembling an edited film.");
    const bar=actions(parent);bar.append(button("Refresh results",()=>run(refresh),pending),button("Assemble film",()=>run(()=>operation("/assemble")),busy()||!project.shots.length||Object.keys(state.drafts).length>0));
    if(project.assembly){const a=project.assembly;parent.append(el("h3","",a.current===false?"Assembled film / previous version":"Assembled film"));const v=el("video","sba-film");v.src=api.apiURL(a.url);v.controls=true;v.preload="metadata";parent.append(v);}
    for(const s of project.shots){const section=el("section","sba-result");section.append(el("h3","",`${s.id} / ${s.title}`));if(!s.runs.length)section.append(el("p","sba-hint","No take yet"));
      for(const r of [...s.runs].reverse()){section.append(el("p","sba-hint",`${r.provider==="comfyui"?"ComfyUI":"tela"} · ${r.status} · ${r.provider_job_id||r.id}${r.delivered_frames?` · ${r.delivered_frames} frames / ${r.delivered_duration_s} seconds`:""}`));if(r.error)section.append(el("p","sba-error",r.error));if(["running","provider_pending"].includes(r.status))section.append(button("Resume job",()=>run(()=>operation(`/shots/${s.id}/resume`)),busy()));if(r.url){const v=el("video","sba-film");v.src=api.apiURL(r.url);v.controls=true;v.preload="metadata";section.append(v);}}parent.append(section);}
  }
  persist();render();if(state.project_id)run(refresh);
  return {reload(){try{state={...structuredClone(DEFAULT),...JSON.parse(widget.value)};state.drafts||={};}catch{}project=null;if(state.project_id)run(refresh);else render();},dispose(){disposed=true;clearTimeout(timer);root.remove();},root};
}

app.registerExtension({name:"ShotWorkspace.StoryboardAgent",afterConfigureGraph(){styleWorkflowIOGroups(app.graph);},async beforeRegisterNodeDef(Node,data){
  if(data.name!=="StoryboardAgentWorkspace")return;
  if(!document.querySelector('link[data-storyboard-style]')){const link=document.createElement("link");link.rel="stylesheet";link.href=new URL("./storyboard.css",import.meta.url).href;link.dataset.storyboardStyle="";document.head.append(link);}
  const created=Node.prototype.onNodeCreated;Node.prototype.onNodeCreated=function(){const result=created?.apply(this,arguments);const widget=this.widgets?.find(w=>w.name==="project_json");if(widget){widget.hidden=true;widget.computeSize=()=>[0,-4];this.__storyboardPanel=mountStoryboard(this,widget);this.setSize?.([1080,940]);}return result;};
  const configure=Node.prototype.onConfigure;Node.prototype.onConfigure=function(){const r=configure?.apply(this,arguments);this.__storyboardPanel?.reload();return r;};
  const removed=Node.prototype.onRemoved;Node.prototype.onRemoved=function(){this.__storyboardPanel?.dispose();return removed?.apply(this,arguments);};
}});
