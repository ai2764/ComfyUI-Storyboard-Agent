"""Immutable keyframe inputs and explicitly selected derived reference assets."""
import copy
import json
import time
import uuid
from pathlib import Path
from PIL import Image, ImageOps
try:
    from .storyboard_store import digest, file_hash, CHARACTER_REFERENCE_FIELDS
except ImportError:
    from storyboard_store import digest, file_hash, CHARACTER_REFERENCE_FIELDS


def import_detail_reference(store,project_id,path,name,role):
    path=Path(path).resolve()
    if not path.is_relative_to(store.input_root) or not path.is_file():raise ValueError('Upload the reference into the input library first.')
    if role not in {'character','scene','prop','shot'}:raise ValueError('Choose a valid reference role.')
    with store.lock:
        store.get(project_id);aid=uuid.uuid4().hex
        output=store.input_root/'storyboard_agent'/project_id/(aid+'.png')
        with Image.open(path) as image:
            if image.width*image.height>40_000_000:raise ValueError('Reference exceeds the 40-megapixel limit.')
            image=ImageOps.exif_transpose(image).convert('RGB');image.save(output)
            asset={'id':aid,'name':str(name or path.stem),'role':role,'description':'','parent_id':'external_reference',
                   'box':[0,0,image.width,image.height],'width':image.width,'height':image.height,
                   'image':output.relative_to(store.input_root).as_posix(),'sha256':file_hash(output),
                   'origin':{'mode':'uploaded reference','original_sha256':file_hash(path)}}
        store.mutate(project_id,lambda p:p['assets'].append(asset))
        return asset


def freeze_keyframe(store, project_id, source_asset_id, detail_asset_ids=(), instructions='', width=1024, height=576, seed=42):
    store._dimensions(width,height)
    if max(width,height)>2048:raise ValueError('Keyframe dimensions must not exceed 2048 pixels per side.')
    if not isinstance(instructions,str) or not instructions.strip():raise ValueError('Describe what the enhancement must preserve.')
    ids=[source_asset_id,*detail_asset_ids]
    if len(ids)>3 or len(set(ids))!=len(ids):raise ValueError('Choose one composition and at most two distinct detail references.')
    project=store.get(project_id);assets={a['id']:a for a in project['assets']}
    sources=[]
    for aid in ids:
        if aid not in assets:raise ValueError('Keyframe source asset is missing.')
        asset=copy.deepcopy(assets[aid])
        if file_hash(store.asset_path(project_id,aid))!=asset['sha256']:raise ValueError('Source reference bytes changed. Import a new asset.')
        sources.append(asset)
    return {'schema':'storyboard-keyframe/1','project_id':project_id,'run_id':uuid.uuid4().hex,
            'sources':sources,'instructions':instructions.strip(),'width':width,'height':height,'seed':int(seed),
            'created_at':time.time(),'mode':'reference-guided reconstruction'}


def verify_sources(store,snapshot):
    if snapshot.get('schema')!='storyboard-keyframe/1':raise ValueError('Unsupported keyframe context.')
    for asset in snapshot['sources']:
        if file_hash(store.asset_path(snapshot['project_id'],asset['id']))!=asset['sha256']:
            raise ValueError('Source reference bytes changed during enhancement.')


def import_keyframe(store,snapshot,image):
    with store.lock:
        verify_sources(store,snapshot)
        pid=snapshot['project_id'];project=store.get(pid)
        existing=next((a for a in project['assets'] if a.get('provenance',{}).get('run_id')==snapshot['run_id']),None)
        if existing:return existing
        if image.size!=(snapshot['width'],snapshot['height']):raise ValueError('Enhanced image dimensions do not match the requested canvas.')
        source=snapshot['sources'][0];aid=uuid.uuid4().hex
        path=store.input_root/'storyboard_agent'/pid/(aid+'.png');path.parent.mkdir(parents=True,exist_ok=True)
        image.convert('RGB').save(path)
        asset={'id':aid,'name':source['name']+' / enhanced','role':source['role'],'description':source.get('description',''),
               'parent_id':source['id'],'box':source.get('box',[]),'width':image.width,'height':image.height,
               'image':path.relative_to(store.input_root).as_posix(),'sha256':file_hash(path),
               'provenance':copy.deepcopy(snapshot),'review_status':'needs_review'}
        asset.update({key:copy.deepcopy(source[key]) for key in CHARACTER_REFERENCE_FIELDS if key in source})
        store.mutate(pid,lambda p:p['assets'].append(asset))
        return asset


def select_keyframe(store,project_id,shot_id,source_asset_id,selected_asset_id,expected_revision=None):
    def apply(project):
        assets={a['id']:a for a in project['assets']}
        if source_asset_id not in assets or selected_asset_id not in assets:raise ValueError('Reference source is missing.')
        selected=assets[selected_asset_id]
        if selected_asset_id!=source_asset_id and (selected.get('parent_id')!=source_asset_id or not selected.get('provenance')):
            raise ValueError('Select the original source or an image derived from this source.')
        if file_hash(store.asset_path(project_id,selected_asset_id))!=selected['sha256']:raise ValueError('Selected reference bytes changed.')
        shot=store.find_shot(project,shot_id)
        positions=[i for i,aid in enumerate(shot['reference_asset_ids']) if aid==source_asset_id or (assets[aid].get('parent_id')==source_asset_id and assets[aid].get('provenance'))]
        if len(positions)!=1:raise ValueError('The shot must contain exactly one reference for this source.')
        shot['reference_asset_ids'][positions[0]]=selected_asset_id;shot['revision']+=1
        if selected_asset_id!=source_asset_id:selected['review_status']='selected'
    return store.mutate(project_id,apply,expected_revision)
