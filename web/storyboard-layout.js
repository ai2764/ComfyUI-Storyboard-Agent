// Presentation only: class types, sockets, widget values and links stay intact.
const VIDEO_OUTPUTS=new Set(["SaveVideo","VHS_VideoCombine","SaveWEBM"]);
export function styleWorkflowIOGroups(graph){
  for(const g of graph?._groups||[]){if(!g.flags?.storyboard_io_owner||g.__storyboardIODraw)continue;g.__storyboardIODraw=true;
    g.draw=function(canvas,ctx){const [x,y]=this.pos,[w,h]=this.size,alpha=canvas.editor_alpha??1;ctx.save();ctx.fillStyle=this.color;ctx.strokeStyle=this.color;ctx.globalAlpha=.17*alpha;ctx.fillRect(x,y,w,h);ctx.globalAlpha=.6*alpha;ctx.lineWidth=3;ctx.strokeRect(x,y,w,h);ctx.globalAlpha=.4*alpha;ctx.fillRect(x,y,w,112);ctx.globalAlpha=alpha;ctx.font="bold 68px system-ui";ctx.textBaseline="middle";ctx.fillStyle="#f4eee5";ctx.fillText(this.title,x+26,y+58);ctx.restore();};
  }
  for(const n of graph?._nodes||[]){const role=n.properties?.storyboard_workflow_io;if(!role||n.__storyboardIODraw)continue;n.__storyboardIODraw=true;
    const prior=n.onDrawForeground;n.onDrawForeground=function(ctx){prior?.call(this,ctx);if(role==="output"&&this.imgs?.length)return;ctx.save();ctx.fillStyle=role==="input"?"#b7e5ce":"#f0cd98";ctx.font="bold 30px system-ui";ctx.fillText(role.toUpperCase(),20,role==="input"?44:86);ctx.font="18px system-ui";ctx.fillStyle="#eee9df";
      if(role==="input"){ctx.fillText("Composition image",20,87);ctx.fillText("+ Detail references",20,114);ctx.fillText("+ Edit instructions",20,141);}else ctx.fillText("Enhanced keyframe",20,117);ctx.restore();};
  }
}
function linked(graph,id){return graph.links.get?.(id)||graph.links[id];}
export function keyframeInputFor(agent){
  const graph=agent.graph;
  const inputs=graph._nodes.filter(n=>n.type==="StoryboardKeyframeInput");
  const selected=[],unbound=[];
  for(const n of inputs){
    const port=n.inputs?.find(p=>p.name==="storyboard_agent");
    const edge=port?.link==null?null:linked(graph,port.link);
    if(!edge)unbound.push(n);
    else if(String(edge.origin_id)===String(agent.id))selected.push(n);
  }
  if(selected.length>1||(!selected.length&&unbound.length>1))
    throw Error("Connect exactly one Keyframe Upscale Input to this Component.");
  return selected[0]||unbound[0];
}
function upstream(graph,node,result=new Set()){
  if(!node||result.has(node))return result;result.add(node);
  for(const input of node.inputs||[]){const edge=input.link==null?null:linked(graph,input.link);if(edge)upstream(graph,graph.getNodeById(edge.origin_id),result);}
  return result;
}
function downstream(graph,node,result=new Set()){
  if(!node||result.has(node))return result;result.add(node);
  for(const output of node.outputs||[])for(const id of output.links||[]){const edge=linked(graph,id);if(edge)downstream(graph,graph.getNodeById(edge.target_id),result);}
  return result;
}
function group(graph,owner,title,nodes,color){
  if(!nodes.length)return;
  const x=Math.min(...nodes.map(n=>n.pos[0]))-70,y=Math.min(...nodes.map(n=>n.pos[1]))-150;
  const right=Math.max(...nodes.map(n=>n.pos[0]+n.size[0]))+70,bottom=Math.max(...nodes.map(n=>n.pos[1]+n.size[1]))+70;
  const g=new globalThis.LiteGraph.LGraphGroup(title);g.pos=[x,y];g.size=[right-x,bottom-y];g.color=color;g.font_size=76;g.flags||={};g.flags.storyboard_io_owner=String(owner);graph.add(g);
}
export function organizeWorkflowIO(agent){
  const graph=agent.graph;if(!graph)return;
  const input=keyframeInputFor(agent);
  if(!input)throw Error("Connect the Keyframe Upscale workflow first.");
  const reachable=downstream(graph,input);const outputs=[...reachable].filter(n=>n.type==="StoryboardKeyframeOutput");
  if(outputs.length!==1)throw Error("Connect one Keyframe Upscale Output to the image branch.");
  const images=upstream(graph,outputs[0]);
  images.delete(agent);
  const x=agent.pos[0]+agent.size[0]+160,y=agent.pos[1]+agent.size[1]+360;
  const positions={StoryboardKeyframeInput:[0,0],TextEncodeQwenImage21:[460,0],KSampler:[960,0],VAEDecode:[1320,20],StoryboardKeyframeOutput:[1600,20],UNETLoader:[0,480],CLIPLoader:[390,480],VAELoader:[790,480]};
  const titles={StoryboardKeyframeInput:"01 / INPUT - References + Instructions",TextEncodeQwenImage21:"Image 2.1 - Reference Conditioning",KSampler:"02 / PROCESS - Image 2.1",StoryboardKeyframeOutput:"03 / OUTPUT - Enhanced Keyframe",UNETLoader:"Image 2.1 Model",CLIPLoader:"Image 2.1 Encoder",VAELoader:"Image 2.1 VAE",VAEDecode:"Decode Keyframe"};
  for(const n of images){const pos=positions[n.type];if(pos)n.pos=[x+pos[0],y+pos[1]];if(titles[n.type])n.title=titles[n.type];
    if(n.type==="StoryboardKeyframeInput"){n.color="#387665";n.bgcolor="#213c34";n.size=[400,n.size[1]];n.properties||={};n.properties.storyboard_workflow_io="input";}
    if(n.type==="StoryboardKeyframeOutput"){n.color="#a0713e";n.bgcolor="#403121";n.size=[390,Math.max(150,n.size[1])];n.properties||={};n.properties.storyboard_workflow_io="output";}
  }
  for(const g of [...(graph._groups||[])])if(g.flags?.storyboard_io_owner===String(agent.id))graph.remove(g);
  group(graph,agent.id,"Storyboard Agent Component",[agent],"#54636e");
  const videoOutputs=[...downstream(graph,agent)].filter(n=>VIDEO_OUTPUTS.has(n.type));const video=new Set();
  for(const output of videoOutputs)for(const n of upstream(graph,output))if(n!==agent)video.add(n);
  group(graph,agent.id,"H3 Video Workflow",[...video],"#3e738b");
  group(graph,agent.id,"Keyframe Upscale Workflow / Optional",[...images],"#ae7d3e");
  styleWorkflowIOGroups(graph);
  graph.setDirtyCanvas(true,true);
  return {image_nodes:images.size,video_nodes:video.size};
}
