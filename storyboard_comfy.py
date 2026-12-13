"""Native ComfyUI adapter: frozen SHOT inputs, existing job service, local media import."""
import json
import math
from pathlib import Path
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
try:
    from .generation import select_generation_branch
    from .contract import make_shot
    from .storyboard_motion import connect_previous_video
    from .storyboard_store import digest, file_hash
    from .storyboard_runner import TelaRenderer,deliver_clip
except ImportError:
    from generation import select_generation_branch
    from contract import make_shot
    from storyboard_motion import connect_previous_video
    from storyboard_store import digest, file_hash
    from storyboard_runner import TelaRenderer,deliver_clip

VIDEO_OUTPUTS={'SaveVideo','VHS_VideoCombine','SaveWEBM'}


def local_output(file):
    import folder_paths
    if file.get('type') not in {'output','temp'}:raise ValueError('Native video must be an output or temp file.')
    root=Path(folder_paths.get_temp_directory() if file['type']=='temp' else folder_paths.get_output_directory()).resolve()
    path=(root/file.get('subfolder','')/file['filename']).resolve()
    if not path.is_relative_to(root) or not path.is_file():raise ValueError('ComfyUI video is missing or outside its media library.')
    return path


class ComfyRenderer(TelaRenderer):
    """Reuse on-disk take records/assembly, with entirely separate native job execution."""
    def __init__(self,store,base_url,resolve_output=None,poll_s=1.5):
        super().__init__(store,base_url,poll_s);self.resolve_output=resolve_output or local_output

    def _json(self,path,body=None):
        request=urllib.request.Request(self.base_url+path,data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,
            headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(request,timeout=40) as response:return json.load(response)

    def workflow_branch(self,graph,node_id):
        node_id=str(node_id)
        if not isinstance(graph,dict) or graph.get(node_id,{}).get('class_type')!='StoryboardAgentWorkspace':
            raise ValueError('Capture the Storyboard Agent node in the current ComfyUI workflow.')
        prompt,outputs=select_generation_branch(graph,node_id,VIDEO_OUTPUTS)
        if len(outputs)!=1:raise ValueError('Connect exactly one video output to this Storyboard Agent branch.')
        def check(value):
            if isinstance(value,list):
                if len(value)==2 and str(value[0])==node_id and type(value[1]) is int and value[1]!=0:
                    raise ValueError('Connect the active_shot SHOT port; the project_manifest port is not a generation input.')
                for child in value:check(child)
            elif isinstance(value,dict):
                for child in value.values():check(child)
        for key,value in prompt.items():
            if key!=node_id:check(value.get('inputs',{}))
        return prompt,outputs

    def prepare(self,project_id,shot_id,graph,node_id):
        node_id=str(node_id)
        prompt,outputs=self.workflow_branch(graph,node_id)
        frozen=self.store.to_workspace(project_id,shot_id)
        shot=self.store.find_shot(self.store.get(project_id), shot_id)
        motion = None
        if shot['continuation'].get('mode') == 'previous_shot':
            motion = self._prepare_motion(project_id, shot, prompt, frozen)
        assets={a['id']:a for a in frozen['assets']}
        frozen['_queued_media_hashes']={str(i):assets[ref['asset_id']]['sha256'] for i,ref in enumerate(frozen['shots'][0]['refs'],1)}
        snapshot=json.dumps(frozen,ensure_ascii=False)
        prompt[node_id]={'class_type':'ShotWorkspace','inputs':{'workspace_json':snapshot}}
        frozen=json.loads(snapshot)
        prepared = {'prompt':prompt,'workspace':frozen,'node_id':node_id,'output_node_ids':outputs}
        if motion is not None:
            prepared['motion_context'] = motion
        return prepared

    def _prepare_motion(self, project_id, shot, prompt, frozen):
        previous = self.store.motion_source(project_id, shot['id'])
        if not previous:
            raise ValueError('Generate the previous shot first so Motion Context has a completed take.')
        source = Path(previous['output']).resolve()
        project_dir = self.store.folder(project_id).resolve()
        if not source.is_relative_to(project_dir) or not source.is_file():
            raise ValueError('The previous completed video is missing from this project.')
        if (previous['width'], previous['height']) != (shot['width'], shot['height']):
            raise ValueError('Automatic Motion Context needs the same canvas as the previous shot.')
        previous_frames = previous['delivered_frames']
        if previous_frames < 5:
            raise ValueError('The previous shot needs at least five delivered frames for Motion Context.')
        context_frames = 22 if previous_frames >= 22 else 5
        sampling_frames = math.ceil(shot['duration_s'] * 24) + context_frames
        if sampling_frames > 120 * 24:
            raise ValueError('This shot is too long to add a Motion Context prefix.')
        sha = file_hash(source)
        tail = (Path('storyboard_agent') / project_id / 'motion' /
                f"{sha}-{context_frames}.mp4")
        loader = connect_previous_video(prompt, tail.as_posix(), context_frames)
        target = self.store.input_root / tail
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f'{uuid.uuid4().hex}.mp4')
            try:
                self._encode_motion_tail(source, previous_frames, context_frames, temp)
                if file_hash(source) != sha:
                    raise ValueError('The previous video changed while its motion tail was being prepared.')
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        queued_shot = frozen['shots'][0]
        queued_shot['duration_s'] = math.nextafter(sampling_frames / 24, 0.0)
        queued_shot['continuity'] = {
            'mode': 'external_workflow', 'source_node_id': loader,
            'starting_state': str(shot.get('start_state') or 'Continue the previous shot’s visible action.'),
        }
        queued_shot['prompt_basis'] = make_shot(json.dumps(frozen, ensure_ascii=False))['inputs']
        return {'source_shot_id': previous['shot_id'], 'source_run_id': previous['id'],
                'source_sha256': sha, 'context_frames': context_frames, 'video': tail.as_posix()}

    @staticmethod
    def _encode_motion_tail(source, previous_frames, context_frames, target):
        import subprocess
        try:
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source),
                            '-vf', f'trim=start_frame={previous_frames-context_frames},setpts=PTS-STARTPTS',
                            '-frames:v', str(context_frames), '-an', '-c:v', 'libx264', '-crf', '16',
                            '-pix_fmt', 'yuv420p', str(target)], capture_output=True, check=True)
        except subprocess.CalledProcessError as error:
            raise ValueError('Could not read the previous delivered video for Motion Context.') from error

    def signature(self,project_id,shot_id,graph,node_id):return digest(self.prepare(project_id,shot_id,graph,node_id)['prompt'])

    def validate_automatic_workflow(self, graph, node_id):
        prompt, _ = self.workflow_branch(graph, node_id)
        connect_previous_video(prompt, 'previous-shot-preview.mp4', 22)

    def render(self,project_id,shot_id,graph,node_id,progress=None):
        shot=self.store.require_ready(project_id,shot_id)
        if any(r['status'] in {'submission_unknown','submitting','running','provider_pending'} for r in shot['runs']):
            raise ValueError('Resolve the previous unknown or unresolved provider job before another submission.')
        for command in ('ffmpeg','ffprobe'):
            if not shutil.which(command):raise ValueError(f'{command} is required to verify delivered video.')
        prepared=self.prepare(project_id,shot_id,graph,node_id);signature=digest(prepared['prompt'])
        run_id=uuid.uuid4().hex;folder=self.store.folder(project_id)/'shots'/shot_id/'runs'/run_id;folder.mkdir(parents=True)
        # Keep the user's sampling/model graph. Only the output filename is scoped per take.
        for key in prepared['output_node_ids']:
            name='filename_prefix'
            if name in prepared['prompt'][key].get('inputs',{}):prepared['prompt'][key]['inputs'][name]=f'storyboard_agent/{project_id}/{shot_id}/{run_id}'
        record={'id':run_id,'shot_id':shot_id,'revision':shot['revision'],'basis':self.store.render_basis(project_id,shot_id),
            'provider':'comfyui','base_url':self.base_url,'workflow_signature':signature,'status':'submitting','folder':str(folder),
            'created_at':time.time(),'output_node_ids':prepared['output_node_ids'],
            'target_frames':math.ceil(shot['duration_s']*24),'target_duration_s':math.ceil(shot['duration_s']*24)/24}
        if 'motion_context' in prepared:
            record['motion_context'] = prepared['motion_context']
        (folder/'request.json').write_text(json.dumps(prepared,ensure_ascii=False,indent=2),encoding='utf-8')
        self._update(project_id,shot_id,record)
        try:
            if progress:progress(f'{shot_id}: submitting connected ComfyUI workflow')
            try:receipt=self._json('/shot-workspace/jobs',{k:prepared[k] for k in ('node_id','workspace','prompt')})
            except urllib.error.HTTPError as error:
                detail=error.read(4000).decode(errors='replace');error.close()
                try:proof=json.loads(detail)
                except (ValueError,TypeError):proof={}
                definite=isinstance(proof,dict) and proof.get('submission_outcome')=='not_submitted'
                values={'status':'failed' if definite else 'submission_unknown','error':detail}
                if isinstance(proof,dict) and isinstance(proof.get('prompt_id'),str):values.update(provider_job_id=proof['prompt_id'],status='provider_pending')
                self._update(project_id,shot_id,record,**values)
                raise ValueError(f'ComfyUI HTTP {error.code}: {detail}') from error
            except Exception as error:
                self._update(project_id,shot_id,record,status='submission_unknown',error=str(error));raise
            (folder/'provider-receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
            job_id=receipt.get('prompt_id') if isinstance(receipt,dict) else None
            if not isinstance(job_id,str) or not job_id:
                self._update(project_id,shot_id,record,status='submission_unknown',error='Native job receipt has no prompt ID.')
                raise ValueError('ComfyUI submission outcome is unknown; inspect the queue before retrying.')
            self._update(project_id,shot_id,record,status='running',provider_job_id=job_id)
            return self._finish(project_id,shot_id,record,progress)
        except Exception as error:
            if record['status']=='submitting':self._update(project_id,shot_id,record,status='submission_unknown',error=str(error))
            raise

    def _status(self,record):
        job_id=record['provider_job_id'];suffix=urllib.parse.quote(job_id,safe='')
        try:return self._json('/shot-workspace/jobs/'+suffix)
        except urllib.error.HTTPError as error:
            if error.code!=404:raise
            error.close()
        # A native task can be accepted before the legacy receipt reaches disk.
        history=self._json('/history/'+suffix);entry=history.get(job_id)
        if entry:
            files=[]
            def walk(value):
                if isinstance(value,dict):
                    if str(value.get('filename','')).lower().endswith(('.mp4','.webm','.mov')):
                        files.append({k:value[k] for k in ('filename','subfolder','type') if k in value})
                    else:
                        for child in value.values():walk(child)
                elif isinstance(value,list):
                    for child in value:walk(child)
            owned=record.get('output_node_ids')
            if owned is None:owned=json.loads((Path(record['folder'])/'request.json').read_text(encoding='utf-8'))['output_node_ids']
            walk({key:value for key,value in entry.get('outputs',{}).items() if key in owned})
            error=next((value.get('exception_message','Native workflow failed.') for name,value in entry.get('status',{}).get('messages',[]) if name=='execution_error'),'Native workflow failed.')
            return {'status':'completed' if entry.get('status',{}).get('status_str')=='success' else 'failed','outputs':files,'error':error}
        queue=self._json('/queue')
        for key,status in (('queue_running','running'),('queue_pending','queued')):
            if any(row[1]==job_id for row in queue.get(key,[])):return {'status':status}
        raise ValueError('Recorded ComfyUI prompt has no queue or history entry; inspect it before retrying.')

    def _finish(self,project_id,shot_id,record,progress):
        folder=Path(record['folder'])
        try:
            for _ in range(2400):
                job=self._status(record)
                (folder/'provider-status.json').write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf-8')
                if progress:progress(f'{shot_id}: ComfyUI {job.get("status","pending")}')
                if job.get('status') in {'failed','interrupted'}:
                    self._update(project_id,shot_id,record,status='failed',error=job.get('error','Native workflow failed.'))
                    raise ValueError(job.get('error','Native workflow failed.'))
                if job.get('status')=='completed':break
                time.sleep(self.poll_s)
            else:raise ValueError('Native job is still running; resume its recorded prompt ID later.')
            files=job.get('outputs') or []
            if len(files)!=1:raise ValueError('The connected workflow must produce exactly one video for this shot.')
            source=self.resolve_output(files[0]);raw=folder/'raw.mp4';shutil.copy2(source,raw)
            self._update(project_id,shot_id,record,status='completed',error=None,native_outputs=files,
                **deliver_clip(raw,folder,record['target_frames']),completed_at=time.time())
            return record
        except Exception as error:
            if record['status']!='failed':self._update(project_id,shot_id,record,status='provider_pending',error=str(error))
            raise
