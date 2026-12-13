"""Persistent storyboard projects and shot contracts; no ComfyUI or model imports."""
import copy
import hashlib
import json
import math
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from PIL import Image, ImageOps

try:
    from .contract import SECTION_KEYS, make_shot
    from .storyboard_motion import detected_continuation
except ImportError:
    from contract import SECTION_KEYS, make_shot
    from storyboard_motion import detected_continuation


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def normalize_dialogue(value,speakers=()):
    def line(text):
        if not isinstance(text,str):raise ValueError('Dialogue words must be text.')
        text=text.strip()
        if len(text)>1 and (text[0],text[-1]) in {('“','”'),('「','」'),('『','』'),('"','"')}:
            text=text[1:-1].strip()
        return text
    if not value:return ''
    if isinstance(value,str):
        attributed=re.match(r'^([^:\n]{1,60}):\s*(.+)$',value.strip(),re.S)
        names={name.casefold():name for name in speakers if isinstance(name,str)}
        if attributed:
            label=attributed[1].strip()
            marker=re.search(r'\s*\(\s*(?:off[\s-]?screen|o\.?\s*s\.?)\s*\)$',label,re.I)
            speaker=names.get((label[:marker.start()] if marker else label).strip().casefold())
            if speaker:
                dialogue={'speaker':speaker,'text':line(attributed[2])}
                if marker:
                    dialogue['offscreen']=True
                return [dialogue]
        return line(value)
    if not isinstance(value,list) or any(not isinstance(item,dict) or 'text' not in item for item in value):
        raise ValueError('Dialogue must be text or a list of attributed lines.')
    return [{**item,'text':line(item['text'])} for item in value]


def spoken_words(value):
    value=normalize_dialogue(value)
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list):
        raise ValueError('Dialogue must be text or a list of attributed lines.')
    return [str(line['text']).strip() for line in value if str(line.get('text', '')).strip()]


CHARACTER_REFERENCE_FIELDS = ('character_name', 'reference_kind', 'views')


def character_reference(asset):
    """Optional identity grouping; existing unannotated references stay compatible."""
    if not any(asset.get(key) for key in CHARACTER_REFERENCE_FIELDS):return {}
    if asset.get('role') != 'character':raise ValueError('Character view metadata requires a character asset.')
    name=asset.get('character_name','')
    if not isinstance(name,str) or not name.strip():raise ValueError('Character views need one character name.')
    kind=asset.get('reference_kind') or 'single_view';views=asset.get('views',[])
    if kind not in {'single_view','multi_view'}:raise ValueError('Unknown character reference kind.')
    if not isinstance(views,list) or len(views)>8 or any(not isinstance(v,str) or not v.strip() for v in views):
        raise ValueError('Character views must be a list of up to eight nonempty angle names.')
    views=[v.strip() for v in views]
    if len({v.casefold() for v in views})!=len(views):raise ValueError('Character views must be distinct angles.')
    if kind=='multi_view' and len(views)<2:raise ValueError('A multi-view character reference needs at least two angles.')
    if kind=='single_view' and len(views)>1:raise ValueError('Several angles require a multi-view character reference.')
    return {'character_name':name.strip(),'reference_kind':kind,'views':views}


def reference_binding_notes(asset):
    meta=character_reference(asset)
    if not meta:return ''
    views=', '.join(meta['views']) or 'one angle'
    return (f"Reference views ({views}) of ONE character, {meta['character_name']}; not different people or story shots. "
            "Keep the same identity and appearance. The current shot's explicit wardrobe, pose and scene take precedence. "
            "Do not reproduce the reference-sheet layout.")


class StoryboardStore:
    def __init__(self, root, input_root):
        self.root = Path(root).resolve(); self.input_root = Path(input_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True); self.input_root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def folder(self, project_id):
        if not isinstance(project_id, str) or not re.fullmatch(r'[0-9a-f]{32}', project_id):
            raise ValueError('Invalid storyboard project ID.')
        return self.root / project_id

    def get(self, project_id):
        with self.lock:
            path = self.folder(project_id) / 'project.json'
            if not path.is_file():
                raise ValueError('Storyboard project is missing. Import or restore its project files.')
            return json.loads(path.read_text(encoding='utf-8'))

    def mutate(self, project_id, change, expected_revision=None, bump=True):
        with self.lock:
            project = self.get(project_id)
            if expected_revision is not None and project['revision'] != expected_revision:
                raise ValueError('Project revision changed. Reload before saving this edit.')
            change(project)
            if bump: project['revision'] += 1
            project['updated_at'] = time.time()
            self._save(project)
            return copy.deepcopy(project)

    def _save(self, project):
        folder = self.folder(project['id']); folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / 'project.tmp'
        temporary.write_text(json.dumps(project, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        temporary.replace(folder / 'project.json')

    def create(self, source_path, title='', settings=None):
        project_id = uuid.uuid4().hex; folder = self.folder(project_id); folder.mkdir()
        media = self.input_root / 'storyboard_agent' / project_id; media.mkdir(parents=True)
        source_path = Path(source_path)
        with Image.open(source_path) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError('Storyboard exceeds the 40-megapixel import limit.')
            canonical = ImageOps.exif_transpose(image).convert('RGB')
            canonical.save(media / 'source.png')
        original = folder / ('original' + source_path.suffix.lower())
        shutil.copy2(source_path, original)
        source = {'id': 'source', 'name': source_path.name, 'role': 'storyboard',
                  'image': (media / 'source.png').relative_to(self.input_root).as_posix(),
                  'sha256': file_hash(media / 'source.png'), 'original_sha256': file_hash(original),
                  'width': canonical.width, 'height': canonical.height}
        project = {'id': project_id, 'version': 1, 'revision': 1, 'title': title or source_path.stem,
                   'source': source, 'regions': [], 'assets': [], 'shots': [], 'extraction': {},
                   'settings': settings or {}, 'operation': None, 'created_at': time.time(), 'updated_at': time.time()}
        with self.lock: self._save(project)
        return project

    def asset_path(self, project_id, asset_id):
        project = self.get(project_id)
        asset = next((a for a in [project['source'], *project['assets']] if a['id'] == asset_id), None)
        if asset is None: raise ValueError('Reference asset is missing.')
        path = (self.input_root / asset['image']).resolve()
        if not path.is_relative_to(self.input_root) or not path.is_file():
            raise ValueError('Reference image is missing or outside the image library.')
        return path

    def set_regions(self, project_id, regions):
        def apply(project): project['regions'] = copy.deepcopy(regions)
        return self.mutate(project_id, apply)

    def crop(self, project_id, box, name, role, region_id=None):
        if role not in {'character', 'scene', 'prop', 'shot'}:
            raise ValueError('Unknown asset role.')
        if not isinstance(box, list) or len(box) != 4 or any(type(v) is not int for v in box):
            raise ValueError('Crop box must contain four source-pixel integers.')
        source = self.asset_path(project_id, 'source')
        with Image.open(source) as image:
            left, top, right, bottom = box
            if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
                raise ValueError('Crop box is outside the original image or has reversed boundaries.')
            if right-left < 24 or bottom-top < 24: raise ValueError('Crop is too small to be a reference.')
            asset_id = uuid.uuid4().hex
            path = self.input_root / 'storyboard_agent' / project_id / (asset_id + '.png')
            image.crop(box).save(path)
        asset = {'id': asset_id, 'name': str(name), 'role': role, 'description': '', 'parent_id': 'source',
                 'region_id': region_id, 'box': list(box), 'width': right-left, 'height': bottom-top,
                 'image': path.relative_to(self.input_root).as_posix(), 'sha256': file_hash(path)}
        self.mutate(project_id, lambda project: project['assets'].append(asset))
        return asset

    def update_asset(self, project_id, asset_id, changes, allow_new_character=False):
        if set(changes) - {'name', 'role', 'description', *CHARACTER_REFERENCE_FIELDS}: raise ValueError('Unknown asset edit field.')
        def apply(project):
            asset = next((a for a in project['assets'] if a['id'] == asset_id), None)
            if asset is None: raise ValueError('Asset is missing.')
            if 'role' in changes and changes['role'] not in {'character','scene','prop','shot'}:
                raise ValueError('Unknown asset role.')
            candidate={**asset,**copy.deepcopy(changes)}
            if changes.get('role',asset['role'])!='character' and not any(k in changes for k in CHARACTER_REFERENCE_FIELDS):
                for key in CHARACTER_REFERENCE_FIELDS:candidate.pop(key,None)
            meta=character_reference(candidate)
            cast=project.get('extraction',{}).get('cast',[])
            if meta and cast and not allow_new_character and meta['character_name'].casefold() not in {
                str(c.get('name','')).strip().casefold() for c in cast if isinstance(c,dict)}:
                raise ValueError('Character reference owner is missing from the saved cast: '+meta['character_name'])
            for key in CHARACTER_REFERENCE_FIELDS:candidate.pop(key,None)
            candidate.update(meta);asset.clear();asset.update(candidate)
        return self.mutate(project_id, apply)

    @staticmethod
    def find_shot(project, shot_id):
        shot = next((s for s in project['shots'] if s['id'] == shot_id), None)
        if shot is None: raise ValueError('Selected storyboard shot is missing.')
        return shot

    @staticmethod
    def _dimensions(width, height):
        if any(type(v) is not int or v < 32 or v > 4096 or v % 32 for v in (width, height)):
            raise ValueError('Canvas dimensions must be multiples of 32, between 32 and 4096.')

    def require_no_pending(self,project_id):
        project=self.get(project_id)
        if any(r['status'] in {'submitting','submission_unknown','running','provider_pending'} for s in project['shots'] for r in s['runs']):
            raise ValueError('Resolve unresolved provider jobs before reanalysing this project.')

    def save_plan(self, project_id, extraction, bindings):
        raw_shots = extraction.get('shots')
        if not isinstance(raw_shots, list) or not 1 <= len(raw_shots) <= 40:
            raise ValueError('Extract a list of 1–40 shots.')
        continuity = extraction.get('continuity', {})
        global_notes = continuity.get('notes', '') if isinstance(continuity, dict) else continuity
        def apply(project):
            self.require_no_pending(project_id)
            assets = {a['id']: a for a in project['assets']}
            cast_names={str(c.get('name','')).strip().casefold() for c in extraction.get('cast',[]) if isinstance(c,dict)}
            shots = []; previous = 0.0
            width = project['settings'].get('width', 1024); height = project['settings'].get('height', 576)
            self._dimensions(width, height)
            for i, raw in enumerate(raw_shots, 1):
                start = float(raw['start_s']); end = float(raw['end_s'])
                if not all(math.isfinite(v) for v in (start,end)) or abs(start-previous) > .02 or not 0 < end-start <= 120:
                    raise ValueError('Shot times must be finite, contiguous from zero and have positive duration.')
                refs = bindings.get(str(i), [])
                if not 1 <= len(refs) <= 9 or len(set(refs)) != len(refs) or any(r not in assets for r in refs):
                    raise ValueError('Every shot needs 1–9 distinct, existing reference assets in Picture order.')
                for ref in refs:
                    meta=character_reference(assets[ref])
                    if meta and meta['character_name'].casefold() not in cast_names:
                        raise ValueError('Character reference owner is missing from the extracted cast: '+meta['character_name'])
                shots.append({'id': f'SH{i:03d}', 'title': raw.get('title') or f'Shot {i:02d}', 'revision': 1,
                    'global_range_s': [start,end], 'duration_s': end-start, 'width': width, 'height': height,
                    **{key: copy.deepcopy(raw.get(key,'')) for key in ('framing','camera','action','dialogue','sound','start_state','end_state')},
                    'reference_asset_ids': list(refs), 'continuation': detected_continuation(raw, i, global_notes, raw_shots[i-2] if i>1 else None), 'prompt': None, 'runs': []})
                shots[-1]['dialogue']=normalize_dialogue(raw.get('dialogue',''),[c.get('name','') for c in extraction.get('cast',[])])
                previous = end
            if project['shots']:
                versions = self.folder(project_id)/'versions'; versions.mkdir(exist_ok=True)
                (versions/f'plan-{project["revision"]}.json').write_text(json.dumps(project,ensure_ascii=False,indent=2),encoding='utf-8')
            project['extraction'] = copy.deepcopy(extraction); project['shots'] = shots
            project['title'] = extraction.get('project',{}).get('title',project['title'])
        return self.mutate(project_id, apply)

    def update_shot(self, project_id, shot_id, changes, expected_revision=None):
        allowed = {'title','duration_s','width','height','framing','camera','action','dialogue','sound',
                   'start_state','end_state','reference_asset_ids','continuation'}
        if set(changes) - allowed: raise ValueError('Unknown shot edit field.')
        def apply(project):
            shot = self.find_shot(project,shot_id); shot.update(copy.deepcopy(changes))
            duration = float(shot['duration_s'])
            if not math.isfinite(duration) or not 0 < duration <= 120: raise ValueError('Invalid shot duration.')
            shot['duration_s'] = duration; self._dimensions(shot['width'],shot['height'])
            refs = shot['reference_asset_ids']; ids = {a['id'] for a in project['assets']}
            if not 1 <= len(refs) <= 9 or len(set(refs)) != len(refs) or any(r not in ids for r in refs):
                raise ValueError('Select 1–9 distinct existing reference assets.')
            shot['dialogue']=normalize_dialogue(shot.get('dialogue'),[c.get('name','') for c in project['extraction'].get('cast',[])])
            if shot['continuation'].get('mode') not in {'none','external_workflow','previous_shot'}:
                raise ValueError('Select a supported continuation mode.')
            if shot['continuation'].get('mode') == 'previous_shot' and shot is project['shots'][0]:
                raise ValueError('The first shot has no previous shot to continue.')
            shot['revision'] += 1
            clock = 0
            for current in project['shots']:
                current['global_range_s'] = [clock,clock+current['duration_s']]; clock += current['duration_s']
        return self.mutate(project_id, apply, expected_revision)

    def shot_context(self, project_id, shot_id):
        project = self.get(project_id); shot = self.find_shot(project,shot_id)
        assets = {a['id']: a for a in project['assets']}
        references = [{'asset_id': aid, 'picture_tag':f'<Picture {i}>', **copy.deepcopy(assets[aid]),
                       'binding_notes':reference_binding_notes(assets[aid])}
                      for i,aid in enumerate(shot['reference_asset_ids'],1)]
        definition = {k: copy.deepcopy(v) for k,v in shot.items() if k not in {'prompt','runs','selected_take_id'}}
        cast=project['extraction'].get('cast',[])
        definition['dialogue']=normalize_dialogue(shot.get('dialogue'),[item.get('name','') for item in cast if isinstance(item,dict)])
        definition['local_range_s'] = [0,shot['duration_s']]
        previous = project['shots'].index(shot)-1
        return {'project':copy.deepcopy(project['extraction'].get('project',{})),
                'scene':copy.deepcopy(project['extraction'].get('scene',{})),
                'props':copy.deepcopy(project['extraction'].get('props',[])),
                'continuity':copy.deepcopy(project['extraction'].get('continuity',{})),
                'cast':copy.deepcopy(cast), 'shot': definition,
                'references':references, 'camera_audit':copy.deepcopy(project['extraction'].get('camera_audit',{})),
                'previous_end_state':copy.deepcopy(project['shots'][previous].get('end_state','')) if previous>=0 else None}

    def basis(self, project_id, shot_id):
        context = self.shot_context(project_id,shot_id)
        return digest(context)

    def render_basis(self, project_id, shot_id):
        project=self.get(project_id);shot=self.find_shot(project,shot_id)
        value = {'input_basis': self.basis(project_id,shot_id),
                 'sections': (shot.get('prompt') or {}).get('sections'),
                 'seed': project['settings'].get('seed',42)}
        if shot['continuation'].get('mode') == 'previous_shot':
            source = self.motion_source(project_id, shot_id)
            value['source_run_id'] = source['id'] if source else None
        return digest(value)

    def motion_source(self, project_id, shot_id):
        project = self.get(project_id)
        index = project['shots'].index(self.find_shot(project, shot_id))
        if index:
            return self.current_take(project_id, project['shots'][index - 1]['id'])
        return None

    def current_take(self,project_id,shot_id):
        shot=self.find_shot(self.get(project_id),shot_id);basis=self.render_basis(project_id,shot_id)
        if 'selected_take_id' in shot:
            return next((r for r in shot['runs'] if r['id']==shot['selected_take_id'] and r['status']=='completed' and r['basis']==basis),None)
        return next((r for r in reversed(shot['runs']) if r['status']=='completed' and r['basis']==basis),None)

    def validate_prompt(self, project_id, shot_id, sections):
        if not isinstance(sections,dict) or set(sections)!=set(SECTION_KEYS) or any(not isinstance(v,str) or not v.strip() for v in sections.values()):
            raise ValueError('Return exactly six nonempty H3 prompt sections.')
        context=self.shot_context(project_id,shot_id); shot=context['shot']
        text='\n'.join(sections.values())
        tags={int(n) for n in re.findall(r'<Picture\s+(\d+)>',text)}
        if tags!=set(range(1,len(context['references'])+1)) or re.search(r'<(?:Audio|Video)\s+\d+>',text):
            raise ValueError('Bind exactly the selected Picture references; no unconnected media tags.')
        detail=sections['detailed_description']
        marker=f'[Shot 1: 0-{shot["duration_s"]:g} seconds]'
        if marker not in detail: raise ValueError('Use shot-local time with the exact marker '+marker)
        if sum(sections[k].count('<d>') for k in sections)!=detail.count('<d>'):
            raise ValueError('Spoken words belong only in detailed_description.')
        blocks=re.findall(r'<d>\[([^\]]+)\]\s*(.*?)</d>',detail,re.S)
        if detail.count('<d>')!=len(blocks) or detail.count('</d>')!=len(blocks):
            raise ValueError('Dialogue requires <d>[Language] exact words</d>.')
        def speech_key(words):return re.sub(r"(?<=\w)[’‘](?=\w)","'",words.strip())
        if [speech_key(words) for _,words in blocks]!=[speech_key(words) for words in spoken_words(shot.get('dialogue'))]:
            raise ValueError('Preserve exact authored dialogue once, without added or omitted speech.')
        if not blocks and not re.search(r'no (?:dialogue|speech|voices|spoken)',text,re.I):
            raise ValueError('Explicitly state No dialogue for this silent shot.')
        sections={key:sections[key] for key in SECTION_KEYS}
        bindings=[]
        for ref in context['references']:
            if ref['binding_notes']:
                binding=ref['picture_tag']+': '+ref['binding_notes']
                if binding not in sections['subject_definitions']:bindings.append(binding)
        if bindings:sections['subject_definitions']='\n'.join(bindings)+'\n'+sections['subject_definitions']
        return sections

    def set_prompt(self, project_id, shot_id, sections, expected_basis):
        sections=self.validate_prompt(project_id,shot_id,sections)
        def apply(project):
            if self.basis(project_id,shot_id)!=expected_basis: raise ValueError('Shot changed while writing. Rewrite for the current inputs.')
            self.find_shot(project,shot_id)['prompt']={'sections':copy.deepcopy(sections),'basis':expected_basis,'created_at':time.time()}
        return self.mutate(project_id,apply,bump=False)

    def require_ready(self, project_id, shot_id):
        project=self.get(project_id);shot=self.find_shot(project,shot_id)
        if not shot.get('prompt') or shot['prompt']['basis']!=self.basis(project_id,shot_id):
            raise ValueError('Prompt is missing or stale. Write a current prompt before generation.')
        self.validate_prompt(project_id,shot_id,shot['prompt']['sections'])
        assets={a['id']:a for a in project['assets']}
        for asset_id in shot['reference_asset_ids']:
            if file_hash(self.asset_path(project_id,asset_id))!=assets[asset_id]['sha256']:
                raise ValueError('Reference bytes changed after their recorded hash. Import a new asset.')
        return copy.deepcopy(shot)

    def to_workspace(self, project_id, shot_id):
        shot=self.require_ready(project_id,shot_id);project=self.get(project_id)
        refs=[{'asset_id':aid,'role':next(a['role'] for a in project['assets'] if a['id']==aid),
               'notes':reference_binding_notes(next(a for a in project['assets'] if a['id']==aid))}
              for aid in shot['reference_asset_ids']]
        source={'id':shot_id,'title':shot['title'],'brief':f'{shot["framing"]}; {shot["camera"]}; {shot["action"]}',
                'duration_s':shot['duration_s'],'width':shot['width'],'height':shot['height'],'refs':refs,
                'continuity':{'mode':'external_workflow' if shot['continuation'].get('mode')=='external_workflow' else 'off'},
                'action_plan_required':False}
        workspace={'version':1,'assets':copy.deepcopy(project['assets']),'shots':[source],'active_shot_id':shot_id}
        source['prompt_basis']=make_shot(json.dumps(workspace,ensure_ascii=False))['inputs']
        source['prompt_sections']=copy.deepcopy(shot['prompt']['sections']);source['prompt_origin']='storyboard_agent'
        return workspace
