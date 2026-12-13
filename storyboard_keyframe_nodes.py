"""Native image workflow boundary; does not load a model or choose a sampler."""
import json
import numpy as np
from PIL import Image
from comfy_execution.graph_utils import ExecutionBlocker
try:
    from .storyboard_keyframes import verify_sources, import_keyframe
    from .storyboard_routes import get_store
except ImportError:
    from storyboard_keyframes import verify_sources, import_keyframe
    from storyboard_routes import get_store


class StoryboardKeyframeInput:
    @classmethod
    def INPUT_TYPES(cls):
        return {'required':{'keyframe_json':('STRING',{'multiline':True,'default':'{}'})},
                'optional':{'storyboard_agent':('STORYBOARD_KEYFRAME',)}}
    RETURN_TYPES=('IMAGE','IMAGE','IMAGE','STRING','STRING','INT','INT','INT')
    RETURN_NAMES=('composition','detail_1','detail_2','instructions','keyframe_context','width','height','seed')
    FUNCTION='load';CATEGORY='Shot Workspace/Storyboard'
    DESCRIPTION='Connect the Storyboard Agent keyframe_upscale port to this optional image branch. The Component supplies a frozen request when you choose Refine / Upscale.'

    def load(self,keyframe_json,storyboard_agent=None):
        snapshot=json.loads(keyframe_json)
        if storyboard_agent is not None:
            if snapshot=={}:
                return tuple(ExecutionBlocker(None) for _ in self.RETURN_TYPES)
            if snapshot.get('project_id') != storyboard_agent.get('project_id'):
                raise ValueError('The keyframe request belongs to another Storyboard Agent project.')
        import torch
        store=get_store();verify_sources(store,snapshot)
        images=[]
        for i,asset in enumerate(snapshot['sources']):
            with Image.open(store.asset_path(snapshot['project_id'],asset['id'])) as im:
                im=im.convert('RGB')
                if i==0:im=im.resize((snapshot['width'],snapshot['height']),Image.Resampling.LANCZOS)
                images.append(torch.from_numpy(np.array(im).astype(np.float32)/255).unsqueeze(0))
        images.extend([None]*(3-len(images)))
        return (*images,snapshot['instructions'],keyframe_json,snapshot['width'],snapshot['height'],snapshot['seed'])


class StoryboardKeyframeOutput:
    @classmethod
    def INPUT_TYPES(cls):return {'required':{'images':('IMAGE',),'keyframe_context':('STRING',{'forceInput':True})},'hidden':{'unique_id':'UNIQUE_ID'}}
    RETURN_TYPES=('IMAGE',);RETURN_NAMES=('enhanced_keyframe',);FUNCTION='save';CATEGORY='Shot Workspace/Storyboard';OUTPUT_NODE=True
    DESCRIPTION='Save one enhanced keyframe as a derived asset. Original reference selection remains unchanged.'

    @classmethod
    def IS_CHANGED(cls,**kwargs):return float('nan')

    def save(self,images,keyframe_context,unique_id=None):
        if len(images)!=1:raise ValueError('The keyframe workflow must return exactly one image.')
        snapshot=json.loads(keyframe_context)
        image=Image.fromarray(np.clip(images[0].cpu().numpy()*255,0,255).astype(np.uint8))
        asset=import_keyframe(get_store(),snapshot,image)
        from pathlib import PurePosixPath
        path=PurePosixPath(asset['image'])
        return {'ui':{'images':[{'filename':path.name,'subfolder':str(path.parent),'type':'input'}],
                      'text':[f'Ready for review: {asset["width"]} x {asset["height"]}. Select the enhanced reference explicitly.']},'result':(images,)}


KEYFRAME_NODE_CLASS_MAPPINGS={'StoryboardKeyframeInput':StoryboardKeyframeInput,'StoryboardKeyframeOutput':StoryboardKeyframeOutput}
KEYFRAME_NODE_DISPLAY_NAME_MAPPINGS={'StoryboardKeyframeInput':'Keyframe Upscale Input','StoryboardKeyframeOutput':'Keyframe Upscale Output'}
