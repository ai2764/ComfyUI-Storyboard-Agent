"""Queue an isolated image workflow; retain ambiguous submission receipts."""
import copy
import json
import time
import urllib.error
import urllib.request
try:
    from .storyboard_keyframes import freeze_keyframe, verify_sources
    from .storyboard_store import digest
except ImportError:
    from storyboard_keyframes import freeze_keyframe, verify_sources
    from storyboard_store import digest


def prepare_keyframe(store,pid,graph,node_id,config):
    node_id=str(node_id)
    if graph.get(node_id,{}).get('class_type')!='StoryboardKeyframeInput':raise ValueError('Connect a Keyframe Upscale Input node.')
    binding = graph[node_id]['inputs'].get('storyboard_agent')
    if binding is not None:
        if not isinstance(binding, list) or len(binding) != 2 or binding[1] != 2:
            raise ValueError('Connect the Storyboard Agent keyframe_upscale output to the image branch.')
        owner = graph.get(str(binding[0]), {})
        if owner.get('class_type') != 'StoryboardAgentWorkspace':
            raise ValueError('The image branch must connect to a Storyboard Agent Component.')
        state = json.loads(owner.get('inputs', {}).get('project_json', '{}'))
        if not isinstance(state, dict) or state.get('project_id') != pid:
            raise ValueError('The image branch belongs to another Storyboard Agent project.')
        # The cable selects the owning Component. Queue only the image workflow
        # with frozen inputs, so it never evaluates the live Component/video branch.
        graph = dict(graph)
        graph[node_id] = copy.deepcopy(graph[node_id])
        del graph[node_id]['inputs']['storyboard_agent']
    def ancestors(key,seen=None):
        seen=set() if seen is None else seen
        if key in seen:return seen
        if key not in graph:raise ValueError('Image workflow contains a missing node.')
        seen.add(key)
        for value in graph[key].get('inputs',{}).values():
            if isinstance(value,list) and len(value)==2 and isinstance(value[0],str) and type(value[1]) is int:ancestors(value[0],seen)
        return seen
    outputs=[key for key,n in graph.items() if n.get('class_type')=='StoryboardKeyframeOutput' and node_id in ancestors(key)]
    if len(outputs)!=1:raise ValueError('Connect exactly one Keyframe Upscale Output to the image branch.')
    keys=ancestors(outputs[0]);prompt={k:copy.deepcopy(graph[k]) for k in keys}
    if any(n.get('class_type') in {'StoryboardAgentWorkspace','StoryboardKeyframeInput'} for k,n in prompt.items() if k!=node_id):
        raise ValueError('Keyframe branch must use one input and no live Storyboard Agent output.')
    snapshot=freeze_keyframe(store,pid,config['source_asset_id'],config.get('detail_asset_ids',[]),config.get('instructions','Preserve the original composition and improve natural detail.'),config.get('width',1024),config.get('height',576),config.get('seed',42))
    snapshot['workflow_signature']=digest(prompt)
    prompt[node_id]['inputs']={'keyframe_json':json.dumps(snapshot,ensure_ascii=False)}
    return {'prompt':prompt,'snapshot':snapshot,'output_node_id':outputs[0]}


class KeyframeRenderer:
    def __init__(self,store,base_url):self.store=store;self.base_url=base_url.rstrip('/')

    def api(self,path,body=None):
        data=None if body is None else json.dumps(body,ensure_ascii=False).encode()
        req=urllib.request.Request(self.base_url+path,data=data,headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=40) as r:return json.load(r)

    def save(self,pid,record):
        def apply(p):
            rows=p.setdefault('keyframe_runs',[])
            found=next((r for r in rows if r['id']==record['id']),None)
            if found is None:rows.append(copy.deepcopy(record))
            else:found.update(copy.deepcopy(record))
        self.store.mutate(pid,apply,bump=False)

    def render(self,pid,prepared,progress):
        project=self.store.get(pid)
        if any(r['status'] in {'submitting','submission_unknown','running'} for r in project.get('keyframe_runs',[])):
            raise ValueError('Resume or inspect the unresolved keyframe job before submitting again.')
        verify_sources(self.store,prepared['snapshot'])
        record={'id':prepared['snapshot']['run_id'],'status':'submitting','created_at':time.time(),'snapshot':prepared['snapshot'], 'base_url':self.base_url}
        folder=self.store.folder(pid)/'keyframes'/record['id'];folder.mkdir(parents=True)
        (folder/'request.json').write_text(json.dumps(prepared,ensure_ascii=False,indent=2),encoding='utf-8')
        self.save(pid,record)
        try:
            receipt=self.api('/prompt',{'prompt':prepared['prompt'],'client_id':'storyboard-keyframe'})
            record['prompt_id']=receipt['prompt_id'];record['status']='running';self.save(pid,record)
            (folder/'receipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
        except urllib.error.HTTPError as error:
            record.update(status='failed' if error.code==400 else 'submission_unknown',error=error.read(4000).decode(errors='replace'));self.save(pid,record);raise
        except Exception as error:
            record.update(status='submission_unknown',error=str(error));self.save(pid,record);raise
        return self.resume(pid,record,progress)

    def resume(self,pid,record,progress):
        if not record.get('prompt_id'):raise ValueError('Submission has no prompt ID. Inspect native queue/history before retrying.')
        for _ in range(2400):
            history=self.api('/history/'+record['prompt_id']);entry=history.get(record['prompt_id'])
            if entry:
                folder=self.store.folder(pid)/'keyframes'/record['id'];(folder/'history.json').write_text(json.dumps(entry,indent=2),encoding='utf-8')
                record['status']='completed' if entry.get('status',{}).get('status_str')=='success' else 'failed'
                asset=next((a for a in self.store.get(pid)['assets'] if a.get('provenance',{}).get('run_id')==record['id']),None)
                if record['status']=='completed' and asset is None:record.update(status='failed',error='Workflow completed without importing an enhanced keyframe.')
                if asset:record['asset_id']=asset['id']
                record['completed_at']=time.time();self.save(pid,record)
                if record['status']=='failed':raise ValueError(record.get('error') or str(entry.get('status')))
                return record
            queue=self.api('/queue')
            if not any(row[1]==record['prompt_id'] for key in ('queue_running','queue_pending') for row in queue.get(key,[])):
                raise ValueError('Recorded keyframe job is absent from queue/history. Inspect it before resubmitting.')
            progress('Keyframe Upscale: waiting for the connected image workflow');time.sleep(2)
        raise ValueError('Keyframe job is still pending; resume the recorded prompt ID.')
