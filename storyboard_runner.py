"""Independent per-shot tela generation, receipts and exact delivery trimming."""
import json
import math
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

try:
    from .contract import SECTION_KEYS
    from .storyboard_store import file_hash
except ImportError:
    from contract import SECTION_KEYS
    from storyboard_store import file_hash


def media_info(path):
    result=subprocess.run(['ffprobe','-v','error','-count_frames','-show_streams','-show_format','-of','json',str(path)],
                          check=True,capture_output=True,text=True,encoding='utf-8')
    return json.loads(result.stdout)


def deliver_clip(raw,folder,target_frames):
    info=media_info(raw);video=next((s for s in info['streams'] if s['codec_type']=='video'),None)
    if not video or int(video.get('nb_read_frames','0'))<1:
        raise ValueError('Generated clip contains no video frames.')
    output=Path(folder)/'output.mp4';duration=target_frames/24
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(raw),'-vf','fps=24','-frames:v',str(target_frames),
        '-t',f'{duration:.9f}','-c:v','libx264','-preset','fast','-crf','18','-c:a','aac','-ar','32000','-movflags','+faststart',str(output)],check=True,capture_output=True)
    delivered=media_info(output);video=next(s for s in delivered['streams'] if s['codec_type']=='video')
    if int(video['nb_read_frames'])!=target_frames or abs(float(video['duration'])-duration)>.001:
        raise ValueError('Delivered frame count or duration does not match the target.')
    (Path(folder)/'media.json').write_text(json.dumps(delivered,indent=2),encoding='utf-8')
    return {'output':str(output),'raw_output':str(raw),'delivered_frames':target_frames,
            'delivered_duration_s':target_frames/24,'width':video['width'],'height':video['height']}


class TelaRenderer:
    def __init__(self, store, base_url, poll_s=1.5):
        parsed=urllib.parse.urlparse(base_url)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('Use a tela http(s) root URL without credentials or query parameters.')
        self.store=store;self.base_url=base_url.rstrip('/');self.poll_s=poll_s

    def _json(self, path):
        with urllib.request.urlopen(self.base_url+path,timeout=30) as response:return json.load(response)

    def render(self, project_id, shot_id, progress=None):
        shot=self.store.require_ready(project_id,shot_id)
        if shot['continuation'].get('mode')!='none':
            raise ValueError('Motion Context requires the external ComfyUI workflow; tela does not support this adapter.')
        if any(r['status'] in {'submission_unknown','submitting'} for r in shot['runs']):
            raise ValueError('Previous submission outcome is unknown. Reconcile it in tela before submitting again.')
        if any(r['status'] in {'running','provider_pending'} for r in shot['runs']):
            raise ValueError('Previous provider job is pending. Resume its recorded job instead of submitting again.')
        for executable in ('ffmpeg','ffprobe'):
            if not shutil.which(executable):raise ValueError(f'{executable} is required to verify and trim the delivered clip.')
        basis=self.store.render_basis(project_id,shot_id);context=self.store.shot_context(project_id,shot_id)
        target_frames=math.ceil(shot['duration_s']*24);sample_frames=target_frames+(5-target_frames)%17
        settings=self.store.get(project_id)['settings']
        prompt='\n\n'.join(key+':\n'+shot['prompt']['sections'][key] for key in SECTION_KEYS)
        fields={'prompt':prompt,'size':f'{shot["width"]}x{shot["height"]}','frames':str(sample_frames),
                'seed':str(settings.get('seed',42)),'audio':'generate','sampler':'lcm','steps':'6','cfg':'1.0'}
        run_id=uuid.uuid4().hex;folder=self.store.folder(project_id)/'shots'/shot_id/'runs'/run_id;folder.mkdir(parents=True)
        record={'id':run_id,'shot_id':shot_id,'revision':shot['revision'],'basis':basis,'status':'submitting',
                'provider':'tela','base_url':self.base_url,'created_at':time.time(),'folder':str(folder),
                'sample_frames':sample_frames,'target_frames':target_frames,'target_duration_s':target_frames/24}
        def update(**values):self._update(project_id,shot_id,record,**values)
        boundary='storyboard-'+uuid.uuid4().hex
        body=bytearray()
        for name,value in fields.items():
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for asset in context['references']:
            path=self.store.asset_path(project_id,asset['asset_id']);data=path.read_bytes()
            import hashlib
            if hashlib.sha256(data).hexdigest()!=asset['sha256']:raise ValueError('Reference bytes changed before upload.')
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="ref"; filename="{asset["id"]}.png"\r\nContent-Type: image/png\r\n\r\n'.encode())
            body.extend(data);body.extend(b'\r\n')
        body.extend(f'--{boundary}--\r\n'.encode())
        if len(body)>60*1024*1024:raise ValueError('Reference upload exceeds the 60 MiB preflight limit.')
        (folder/'request.json').write_text(json.dumps({'fields':fields,'references':context['references'],'basis':basis},ensure_ascii=False,indent=2),encoding='utf-8')
        update()
        try:
            if progress:progress(f'{shot_id}: submitting to tela')
            request=urllib.request.Request(self.base_url+'/v1/videos',data=bytes(body),
                headers={'Content-Type':f'multipart/form-data; boundary={boundary}','Content-Length':str(len(body))})
            try:
                with urllib.request.urlopen(request,timeout=35) as response:
                    try:receipt=json.load(response)
                    except (ValueError,TypeError) as error:
                        update(status='submission_unknown',error='Unparseable provider receipt')
                        raise ValueError('Submission receipt is unknown; inspect tela before retrying.') from error
            except urllib.error.HTTPError as error:
                detail=error.read(4000).decode(errors='replace');error.close()
                raise ValueError(f'tela HTTP {error.code}: {detail}') from error
            except (urllib.error.URLError,TimeoutError,OSError) as error:
                update(status='submission_unknown',error=str(error))
                raise ValueError('tela submission outcome is unknown; do not automatically retry.') from error
            (folder/'provider-receipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
            provider_id=receipt.get('id') if isinstance(receipt,dict) else None
            if not isinstance(provider_id,str) or not provider_id:
                update(status='submission_unknown',error='Provider receipt has no job ID')
                raise ValueError('tela returned no job ID; inspect the saved receipt before retrying.')
            update(status='running',provider_job_id=provider_id)
            return self._finish(project_id,shot_id,record,progress)
        except Exception as error:
            if record['status'] not in {'submission_unknown','provider_pending','failed'}:
                update(status='provider_pending' if record.get('provider_job_id') else 'failed',error=str(error))
            raise

    def _update(self,project_id,shot_id,record,**values):
        record.update(values)
        folder=Path(record['folder'])
        (folder/'run.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
        def apply(project):
            runs=self.store.find_shot(project,shot_id)['runs']
            old=next((r for r in runs if r['id']==record['id']),None)
            if old is None:runs.append(dict(record))
            else:old.update(record)
            if record['status']=='completed':self.store.find_shot(project,shot_id)['selected_take_id']=record['id']
        self.store.mutate(project_id,apply,bump=False)

    def resume(self,project_id,shot_id,progress=None):
        shot=self.store.find_shot(self.store.get(project_id),shot_id)
        record=next((r for r in reversed(shot['runs']) if r['status'] in {'running','provider_pending'}),None)
        if not record or not record.get('provider_job_id'):raise ValueError('No recorded provider job can be resumed.')
        if record['base_url']!=self.base_url:raise ValueError('Restore the recorded tela address before resuming its job.')
        return self._finish(project_id,shot_id,record,progress)

    def _finish(self,project_id,shot_id,record,progress):
        folder=Path(record['folder']);provider_id=record['provider_job_id'];target_frames=record['target_frames']
        def update(**values):self._update(project_id,shot_id,record,**values)
        try:
            for _ in range(1800):
                job=self._json('/v1/videos/'+urllib.parse.quote(provider_id,safe=''))
                (folder/'provider-status.json').write_text(json.dumps(job,indent=2),encoding='utf-8')
                if progress:progress(f'{shot_id}: tela {job.get("progress",0)}%')
                if job.get('status') in {'failed','cancelled','canceled'}:
                    error=job.get('error') or {};detail=error.get('message',str(error)) if isinstance(error,dict) else str(error)
                    update(status='failed',error=detail or job['status'],completed_at=time.time())
                    raise ValueError(detail or job['status'])
                if job.get('status')=='completed':break
                time.sleep(self.poll_s)
            else:raise ValueError('tela task is still running; resume the recorded provider job later.')
            raw=folder/'raw.mp4'
            with urllib.request.urlopen(self.base_url+'/v1/videos/'+urllib.parse.quote(provider_id,safe='')+'/content',timeout=120) as response,raw.open('wb') as stream:
                shutil.copyfileobj(response,stream,1024*1024)
            update(status='completed',error=None,**deliver_clip(raw,folder,target_frames),completed_at=time.time())
            return record
        except Exception as error:
            if record['status']!='failed':update(status='provider_pending',error=str(error))
            raise

    def assemble(self, project_id):
        project=self.store.get(project_id);runs=[]
        for shot in project['shots']:
            self.store.require_ready(project_id,shot['id']);run=self.store.current_take(project_id,shot['id'])
            if run is None:raise ValueError('Every shot needs a completed current take before assembly.')
            runs.append(run)
        if not runs:raise ValueError('There are no shots to assemble.')
        if len({(r['width'],r['height']) for r in runs})!=1:raise ValueError('Shot canvas sizes must match for assembly.')
        folder=self.store.folder(project_id)/'assembly'/uuid.uuid4().hex;folder.mkdir(parents=True)
        listing=folder/'clips.txt'
        listing.write_text('\n'.join("file '"+r['output'].replace('\\','/').replace("'","'\\''")+"'" for r in runs),encoding='utf-8')
        output=folder/'film.mp4'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','concat','-safe','0','-i',str(listing),'-c','copy','-movflags','+faststart',str(output)],check=True,capture_output=True)
        result={'output':str(output),'shot_runs':[r['id'] for r in runs],'created_at':time.time(),'media':media_info(output)}
        self.store.mutate(project_id,lambda p:p.update(assembly=result),bump=False)
        return result
