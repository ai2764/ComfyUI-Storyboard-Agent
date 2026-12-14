"""Canvas node: persistent storyboard panel and selected-shot workflow export."""
import json
from comfy_execution.graph_utils import ExecutionBlocker
try:
    from .contract import make_shot
    from .storyboard_routes import get_store
except ImportError:
    from contract import make_shot
    from storyboard_routes import get_store

DEFAULT_STATE=json.dumps({'version':1,'project_id':'','shot_id':'','backend':'comfyui','config':{
    'base_url':'http://127.0.0.1:1234/v1','vision_model':'local-vision-model','text_model':'local-vision-model',
    'api_key_env':'','timeout_s':600,'unload_before_generation':False},'tela_url':'http://127.0.0.1:8765','seed':42})


class StoryboardAgentWorkspace:
    @classmethod
    def INPUT_TYPES(cls):return {'required':{'project_json':('STRING',{'multiline':True,'default':DEFAULT_STATE})}}
    RETURN_TYPES=('SHOT','STRING','STORYBOARD_KEYFRAME')
    RETURN_NAMES=('active_shot','project_manifest','keyframe_upscale')
    FUNCTION='capture'
    CATEGORY='Shot Workspace/Storyboard'
    OUTPUT_NODE=True
    DESCRIPTION='Analyze an annotated storyboard with a local vision agent, crop references, review shots and generate through the connected ComfyUI workflow. Explicit continuations can use the previous shot with Motion Context.'

    @classmethod
    def IS_CHANGED(cls,project_json):
        state=json.loads(project_json)
        if not state.get('project_id'):return project_json
        project=get_store().get(state['project_id'])
        return (project['revision'],project['updated_at'],get_store().render_basis(project['id'],state['shot_id'])) if state.get('shot_id') else (project['revision'],project['updated_at'])

    def capture(self,project_json):
        state=json.loads(project_json)
        keyframe_owner={'project_id':state.get('project_id','')}
        if not state.get('project_id') or not state.get('shot_id'):
            return {'ui':{'text':['Import a storyboard and select a written shot.']},
                    'result':(ExecutionBlocker(None),json.dumps(state),keyframe_owner)}
        store=get_store();workspace=store.to_workspace(state['project_id'],state['shot_id'])
        shot=make_shot(json.dumps(workspace,ensure_ascii=False));assets={a['id']:a for a in store.get(state['project_id'])['assets']}
        for reference in shot['references']:reference['content_sha256']=assets[reference['asset_id']]['sha256']
        return {'ui':{'text':[f'{shot["shot_id"]}: current prompt and {len(shot["references"])} Pictures ready.']},
                'result':(shot,json.dumps(store.get(state['project_id']),ensure_ascii=False,indent=2),keyframe_owner)}


STORYBOARD_NODE_CLASS_MAPPINGS={'StoryboardAgentWorkspace':StoryboardAgentWorkspace}
STORYBOARD_NODE_DISPLAY_NAME_MAPPINGS={'StoryboardAgentWorkspace':'Storyboard Agent'}
