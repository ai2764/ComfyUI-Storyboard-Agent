"""ComfyUI HTTP adapter for persistent, asynchronous storyboard operations."""
import asyncio
import functools
import json
from pathlib import Path
import time
import uuid
import sys
import os
import urllib.request
from aiohttp import web

try:
    from .storyboard_unload import unload_enabled, unload_llm, UnloadError
    from .storyboard_store import StoryboardStore
    from .storyboard_agent import StoryboardAgent
    from .storyboard_runner import TelaRenderer
    from .storyboard_comfy import ComfyRenderer
    from .storyboard_keyframes import select_keyframe, import_detail_reference
    from .storyboard_keyframe_runtime import KeyframeRenderer, prepare_keyframe
    from .storyboard_gpu import GPUReservation, check_other_engines
except ImportError:
    from storyboard_unload import unload_enabled, unload_llm, UnloadError
    from storyboard_store import StoryboardStore
    from storyboard_agent import StoryboardAgent
    from storyboard_runner import TelaRenderer
    from storyboard_comfy import ComfyRenderer
    from storyboard_keyframes import select_keyframe, import_detail_reference
    from storyboard_keyframe_runtime import KeyframeRenderer, prepare_keyframe
    from storyboard_gpu import GPUReservation, check_other_engines

_store=None
PREFIX='/shot-workspace/storyboards'


class StoryboardFileResponse(web.FileResponse):
    """Keep aiohttp range/ETag support; avoid stalled Windows TransmitFile sends."""
    async def _sendfile(self,request,file,offset,count):
        if sys.platform!='win32':return await super()._sendfile(request,file,offset,count)
        writer=await web.StreamResponse.prepare(self,request)
        await asyncio.to_thread(file.seek,offset)
        while count:
            chunk=await asyncio.to_thread(file.read,min(count,256*1024))
            if not chunk:break
            await self.write(chunk);count-=len(chunk)
        await self.write_eof()
        return writer


def get_store():
    global _store
    if _store is None:
        import folder_paths
        _store=StoryboardStore(Path(folder_paths.get_user_directory())/'shot_workspace'/'storyboards',folder_paths.get_input_directory())
    return _store


def guarded(handler):
    @functools.wraps(handler)
    async def action(request):
        try:return await handler(request)
        except (ValueError,KeyError,TypeError,FileNotFoundError) as error:
            return web.json_response({'error':str(error)},status=400)
    return action


class StoryboardService:
    def __init__(self,store):
        self.store=store;self.tasks={};self.base_url='http://127.0.0.1:8188';self.owner_id=uuid.uuid4().hex

    @staticmethod
    def owner_alive(op):
        pid=op.get('owner_pid')
        if not isinstance(pid,int) or pid<=0:return False
        try:
            import psutil
            process=psutil.Process(pid)
            return not op.get('owner_started_at') or abs(process.create_time()-op['owner_started_at'])<1
        except ImportError:return True
        except Exception:return False

    def gpu_idle(self,project_id,kind=None):
        for path in self.store.root.glob('*/project.json'):
            p=json.loads(path.read_text(encoding='utf-8'));op=p.get('operation')
            if p['id']!=project_id and op and op['status']=='running' and (op['id'] in self.tasks or self.owner_alive(op)):
                raise ValueError('Another project has a GPU/agent operation running. Wait for it to finish.')
            if kind in {'keyframe','render','sequence'}:
                images=[r for r in p.get('keyframe_runs',[]) if r['status'] in {'submitting','submission_unknown','running'}]
                videos=[r for s in p['shots'] for r in s.get('runs',[]) if r['status'] in {'submitting','submission_unknown','running','provider_pending'}]
                can_resume_image=p['id']==project_id and kind=='keyframe-resume' and len(images)==1 and images[0].get('prompt_id') and not videos
                can_resume_video=p['id']==project_id and kind=='resume' and len(videos)==1 and videos[0].get('provider_job_id') and not images
                if (images or videos) and not (can_resume_image or can_resume_video):
                    raise ValueError('An unresolved provider job still owns GPU work. Resume or inspect its receipt before new submissions.')

    def keyframe_idle(self,project_id):
        if any(r['status'] in {'submitting','submission_unknown','running'} for r in self.store.get(project_id).get('keyframe_runs',[])):
            raise ValueError('Resume or inspect the unresolved keyframe job before submitting new work.')

    def idle(self,project_id):
        op=self.store.get(project_id).get('operation')
        if op and op['status']=='running':
            if op['id'] in self.tasks:raise ValueError('This project already has an operation running.')
            if self.owner_alive(op):raise ValueError('This project has an operation running in another process.')
            self.store.mutate(project_id,lambda p:p['operation'].update(status='failed',error='Service restarted; operation interrupted. Check recorded provider jobs before retrying.'),bump=False)

    def launch(self,project_id,kind,work):
        self.gpu_idle(project_id,kind)
        self.idle(project_id);op_id=uuid.uuid4().hex
        reservation=None
        if kind in {'keyframe','keyframe-resume','render','sequence','resume'}:
            reservation=GPUReservation().acquire()
            try:check_other_engines(self.base_url,resuming=kind in {'resume','keyframe-resume'})
            except Exception:reservation.release();raise
        operation={'id':op_id,'kind':kind,'status':'running','detail':'Started','started_at':time.time(),'owner_pid':os.getpid(),'owner_id':self.owner_id}
        try:
            import psutil
            operation['owner_started_at']=psutil.Process().create_time()
        except ImportError:pass
        try:self.store.mutate(project_id,lambda p:p.update(operation=operation),bump=False)
        except Exception:
            if reservation:reservation.release()
            raise
        def progress(detail):
            self.store.mutate(project_id,lambda p:p['operation'].update(detail=str(detail)),bump=False)
        async def run():
            try:
                result=await asyncio.to_thread(work,progress)
                self.store.mutate(project_id,lambda p:p['operation'].update(status='completed',detail='Completed',completed_at=time.time()),bump=False)
                return result
            except Exception as error:
                self.store.mutate(project_id,lambda p:p['operation'].update(status='failed',error=str(error),detail=str(error),completed_at=time.time()),bump=False)
            finally:
                self.tasks.pop(op_id,None)
                if reservation:reservation.release()
        self.tasks[op_id]=asyncio.create_task(run())
        return operation

    def present(self,project_id):
        project=self.store.get(project_id)
        op=project.get('operation')
        if op and op['status']=='running' and op['id'] not in self.tasks and not self.owner_alive(op):
            self.idle(project_id);project=self.store.get(project_id)
        for asset in [project['source'],*project['assets']]:asset['url']=f'{PREFIX}/{project_id}/media/{asset["id"]}'
        for shot in project['shots']:
            shot['prompt_ready']=bool(shot.get('prompt') and shot['prompt']['basis']==self.store.basis(project_id,shot['id']))
            for run in shot['runs']:
                if run.get('output'):run['url']=f'{PREFIX}/{project_id}/shots/{shot["id"]}/runs/{run["id"]}/video'
        if project.get('assembly'):
            project['assembly']['url']=f'{PREFIX}/{project_id}/film'
            latest=[(self.store.current_take(project_id,s['id']) or {}).get('id') for s in project['shots']]
            project['assembly']['current']=latest==project['assembly']['shot_runs']
        return project


def register_storyboard_routes(routes=None,store=None,comfy_url=None):
    if routes is None:
        from server import PromptServer
        if not getattr(PromptServer,'instance',None):return
        routes=PromptServer.instance.routes
    store=store or get_store();service=StoryboardService(store)

    def renderer_for(project,body):
        backend=body.get('backend') or project['settings'].get('backend','comfyui')
        if backend=='tela':
            service.base_url=''
            return TelaRenderer(store,project['settings'].get('tela_url','http://127.0.0.1:8765')),backend,None
        if backend!='comfyui':raise ValueError('Choose ComfyUI or the optional tela interface.')
        workflow=body.get('workflow')
        if not isinstance(workflow,dict) or not isinstance(workflow.get('prompt'),dict) or 'node_id' not in workflow:
            raise ValueError('Connect the Storyboard Agent to a ComfyUI video workflow before generating.')
        if comfy_url:url=comfy_url
        else:
            from server import PromptServer
            url=f'http://127.0.0.1:{PromptServer.instance.port}'
        service.base_url=url
        return ComfyRenderer(store,url),backend,workflow

    def native_url():
        if comfy_url:return comfy_url
        from server import PromptServer
        return f'http://127.0.0.1:{PromptServer.instance.port}'

    def ensure_prompt(pid,sid,settings,progress):
        shot=store.find_shot(store.get(pid),sid)
        prompt=shot.get('prompt')
        if not prompt or prompt['basis']!=store.basis(pid,sid):
            StoryboardAgent(store,settings.get('agent',{})).write(pid,sid,progress)
        return store.require_ready(pid,sid)

    def check_continuation(shot,backend):
        if backend=='tela' and shot['continuation'].get('mode')!='none':
            raise ValueError('Motion Context requires a ComfyUI workflow; tela supports independent shots only.')

    @routes.get(PREFIX+'/keyframes/template')
    @guarded
    async def keyframe_template(request):
        return web.json_response(json.loads((Path(__file__).parent/'examples'/'storyboard-keyframe-image21-api.json').read_text(encoding='utf-8')))

    @routes.post(PREFIX+'/{project_id}/references')
    @guarded
    async def import_reference(request):
        pid=request.match_info['project_id'];service.idle(pid);body=await request.json()
        import_detail_reference(store,pid,store.input_root/body['image'],body.get('name',''),body.get('role','character'))
        return web.json_response(service.present(pid))

    @routes.post(PREFIX+'/{project_id}/keyframes/render')
    @guarded
    async def render_keyframe(request):
        pid=request.match_info['project_id'];service.idle(pid);service.keyframe_idle(pid)
        body=await request.json();workflow=body['workflow']
        prepared=prepare_keyframe(store,pid,workflow['prompt'],workflow['node_id'],body['config'])
        renderer=KeyframeRenderer(store,native_url())
        service.base_url=native_url()
        return web.json_response(service.launch(pid,'keyframe',lambda progress:renderer.render(pid,prepared,progress)),status=202)

    @routes.post(PREFIX+'/{project_id}/keyframes/resume')
    @guarded
    async def resume_keyframe(request):
        pid=request.match_info['project_id'];records=store.get(pid).get('keyframe_runs',[])
        record=next((r for r in reversed(records) if r['status']=='running' and r.get('prompt_id')),None)
        if record is None:raise ValueError('No recorded keyframe prompt ID can be resumed.')
        renderer=KeyframeRenderer(store,record['base_url'])
        service.base_url=record['base_url']
        return web.json_response(service.launch(pid,'keyframe-resume',lambda progress:renderer.resume(pid,record,progress)),status=202)

    @routes.post(PREFIX+'/{project_id}/shots/{shot_id}/keyframe')
    @guarded
    async def choose_keyframe(request):
        pid=request.match_info['project_id'];service.idle(pid);body=await request.json()
        select_keyframe(store,pid,request.match_info['shot_id'],body['source_asset_id'],body['selected_asset_id'],body.get('revision'))
        return web.json_response(service.present(pid))

    @routes.get(PREFIX)
    @guarded
    async def projects(request):
        result=[]
        for path in store.root.glob('*/project.json'):
            try:
                p=json.loads(path.read_text(encoding='utf-8'));result.append({k:p[k] for k in ('id','title','updated_at')})
            except (ValueError,KeyError):continue
        return web.json_response(sorted(result,key=lambda p:p['updated_at'],reverse=True))

    @routes.post(PREFIX)
    @guarded
    async def create(request):
        body=await request.json()
        if body.get("example") == "the-next-stop":
            path=Path(__file__).resolve().parent / "examples" / "the-next-stop.png"
            body["title"]="The Next Stop"
        else:
            path=(store.input_root/body["image"]).resolve()
            if not path.is_relative_to(store.input_root) or not path.is_file():
                raise ValueError("Upload the storyboard into the ComfyUI input library first.")
        settings={'backend':'comfyui',**body.get('settings',{})}
        if settings['backend'] not in {'comfyui','tela'}:raise ValueError('Unknown generation interface.')
        project=await asyncio.to_thread(store.create,path,body.get('title',''),settings)
        return web.json_response(service.present(project['id']))

    @routes.post(PREFIX+'/test-connection')
    @guarded
    async def test_connection(request):
        body=await request.json();agent=StoryboardAgent(store,body['config'])
        return web.json_response(await asyncio.to_thread(agent.probe))

    @routes.get(PREFIX+'/{project_id}')
    @guarded
    async def get(request):return web.json_response(service.present(request.match_info['project_id']))

    @routes.patch(PREFIX+'/{project_id}')
    @guarded
    async def settings(request):
        pid=request.match_info['project_id'];service.idle(pid);body=await request.json()
        allowed={'agent','tela_url','seed','width','height','backend'}
        values=body.get('settings',{})
        if set(values)-allowed:raise ValueError('Unknown connection setting.')
        if 'agent' in values:StoryboardAgent(store,values['agent'])
        if 'tela_url' in values:TelaRenderer(store,values['tela_url'])
        if 'seed' in values and (type(values['seed']) is not int or values['seed'] < -1):raise ValueError('Seed must be an integer >= -1.')
        if 'backend' in values and values['backend'] not in {'comfyui','tela'}:raise ValueError('Unknown generation interface.')
        def apply(project):project['settings'].update(values)
        store.mutate(pid,apply,body.get('revision'))
        return web.json_response(service.present(pid))

    @routes.get(PREFIX+'/{project_id}/media/{asset_id}')
    @guarded
    async def asset_media(request):return StoryboardFileResponse(store.asset_path(request.match_info['project_id'],request.match_info['asset_id']))

    @routes.post(PREFIX+'/{project_id}/assets')
    @guarded
    async def crop(request):
        pid=request.match_info['project_id'];service.idle(pid);body=await request.json();box=body.get('box')
        if body.get('region_id'):
            region=next((r for r in store.get(pid)['regions'] if r['id']==body['region_id']),None)
            if region is None:raise ValueError('Unknown photo region.')
            box=region['box']
        asset=store.crop(pid,box,body.get('name','Reference'),body['role'],body.get('region_id'))
        if body.get('description'):store.update_asset(pid,asset['id'],{'description':body['description']})
        return web.json_response(service.present(pid))

    @routes.patch(PREFIX+'/{project_id}/assets/{asset_id}')
    @guarded
    async def edit_asset(request):
        pid=request.match_info['project_id'];service.idle(pid)
        store.update_asset(pid,request.match_info['asset_id'],await request.json())
        return web.json_response(service.present(pid))

    @routes.post(PREFIX+'/{project_id}/analyse')
    @guarded
    async def analyse(request):
        pid=request.match_info['project_id'];body=await request.json()
        config=body.get('config') or store.get(pid)['settings'].get('agent',{})
        agent=StoryboardAgent(store,config)
        op=service.launch(pid,'analyse',lambda progress:agent.analyse(pid,progress))
        return web.json_response(op,status=202)

    @routes.patch(PREFIX+'/{project_id}/shots/{shot_id}')
    @guarded
    async def edit_shot(request):
        pid=request.match_info['project_id'];service.idle(pid);body=await request.json()
        store.update_shot(pid,request.match_info['shot_id'],body['changes'],body.get('revision'))
        return web.json_response(service.present(pid))

    @routes.post(PREFIX+'/{project_id}/shots/{shot_id}/write')
    @guarded
    async def write(request):
        pid=request.match_info['project_id'];sid=request.match_info['shot_id'];body=await request.json()
        agent=StoryboardAgent(store,body.get('config') or store.get(pid)['settings'].get('agent',{}))
        op=service.launch(pid,'write',lambda progress:agent.write(pid,sid,progress))
        return web.json_response(op,status=202)

    @routes.post(PREFIX+'/{project_id}/shots/{shot_id}/render')
    @guarded
    async def render(request):
        pid=request.match_info['project_id'];sid=request.match_info['shot_id']
        body=await request.json();project=store.get(pid);shot=store.find_shot(project,sid)
        auto_write=body.get('auto_write') is True
        if not auto_write:
            store.require_ready(pid,sid)
        renderer,backend,workflow=renderer_for(project,body)
        check_continuation(shot,backend)
        if backend=='comfyui' and auto_write:
            if shot['continuation'].get('mode') == 'previous_shot':
                renderer.validate_automatic_workflow(workflow['prompt'],workflow['node_id'])
                if store.motion_source(pid,sid) is None:
                    raise ValueError('Generate the previous shot first or use Run All Shots.')
            else:
                renderer.workflow_branch(workflow['prompt'],workflow['node_id'])
        elif backend=='comfyui':
            renderer.prepare(pid,sid,workflow['prompt'],workflow['node_id'])
        def work(progress):
            if auto_write:
                ensure_prompt(pid,sid,project['settings'],progress)
            config=project['settings'].get('agent',{})
            if unload_enabled(config):
                unload_llm(config,progress)
            if backend=='comfyui':
                return renderer.render(pid,sid,workflow['prompt'],workflow['node_id'],progress)
            return renderer.render(pid,sid,progress)
        op=service.launch(pid,'render',work)
        return web.json_response(op,status=202)

    @routes.post(PREFIX+'/{project_id}/render-sequence')
    @guarded
    async def sequence(request):
        pid=request.match_info['project_id'];project=store.get(pid);body=await request.json()
        if not project['shots']:raise ValueError('Analyse the storyboard before generating its shots.')
        renderer,backend,workflow=renderer_for(project,body)
        for shot in project['shots']:
            check_continuation(shot,backend)
        if backend=='comfyui':
            if any(shot['continuation'].get('mode') == 'previous_shot' for shot in project['shots']):
                renderer.validate_automatic_workflow(workflow['prompt'],workflow['node_id'])
            else:
                renderer.workflow_branch(workflow['prompt'],workflow['node_id'])
        frozen_revision=project['revision'];ids=[s['id'] for s in project['shots']]
        def work(progress):
            failures=[]
            config=project['settings'].get('agent',{})
            prewrite=unload_enabled(config)
            unload_pending=prewrite
            if prewrite:
                for index,sid in enumerate(ids,1):
                    if store.get(pid)['revision']!=frozen_revision:
                        raise ValueError('Project changed while preparing prompts.')
                    ensure_prompt(pid,sid,project['settings'],lambda detail:progress(f'{index}/{len(ids)} · {detail}'))
            for index,sid in enumerate(ids,1):
                current=store.get(pid)
                if current['revision']!=frozen_revision:raise ValueError('Project changed during sequence generation. Remaining shots stopped.')
                def shot_progress(detail):
                    progress(f'{index}/{len(ids)} · {detail}')
                try:
                    check_continuation(store.find_shot(current,sid),backend)
                    shot=store.require_ready(pid,sid) if prewrite else ensure_prompt(pid,sid,project['settings'],shot_progress)
                    basis=store.render_basis(pid,sid)
                    signature=renderer.signature(pid,sid,workflow['prompt'],workflow['node_id']) if backend=='comfyui' else None
                    matching=next((r for r in reversed(shot['runs']) if r['status']=='completed' and r['basis']==basis and r.get('provider')==backend and (backend!='comfyui' or r.get('workflow_signature')==signature)),None)
                    store.mutate(pid,lambda p:store.find_shot(p,sid).update(selected_take_id=matching['id'] if matching else None),bump=False)
                    if matching:
                        shot_progress(f'{sid}: using the matching completed take')
                        continue
                    if unload_pending:
                        unload_llm(config,shot_progress)
                        unload_pending=False
                    if backend=='comfyui':renderer.render(pid,sid,workflow['prompt'],workflow['node_id'],shot_progress)
                    else:renderer.render(pid,sid,shot_progress)
                except UnloadError:
                    raise
                except Exception as error:
                    failures.append(f'{sid}: {error}')
                    # Never submit another shot after a timeout/unknown provider outcome.
                    current=store.get(pid)
                    unresolved=[r for s in current['shots'] for r in s['runs'] if r['status'] in {'submitting','submission_unknown','running','provider_pending'}]
                    if unresolved:raise ValueError('Sequence stopped with an unresolved provider job. Resume or inspect it before new work: '+str(error)) from error
            if failures:raise ValueError('Some shots failed; completed takes were preserved: '+'; '.join(failures))
        return web.json_response(service.launch(pid,'sequence',work),status=202)

    @routes.post(PREFIX+'/{project_id}/shots/{shot_id}/resume')
    @guarded
    async def resume(request):
        pid=request.match_info['project_id'];sid=request.match_info['shot_id']
        shot=store.find_shot(store.get(pid),sid)
        run=next((r for r in reversed(shot['runs']) if r['status'] in {'running','provider_pending'}),None)
        if run is None:raise ValueError('No recorded provider job can be resumed.')
        renderer=(ComfyRenderer if run.get('provider')=='comfyui' else TelaRenderer)(store,run['base_url'])
        service.base_url=run['base_url']
        return web.json_response(service.launch(pid,'resume',lambda progress:renderer.resume(pid,sid,progress)),status=202)

    @routes.post(PREFIX+'/{project_id}/assemble')
    @guarded
    async def assemble(request):
        pid=request.match_info['project_id'];renderer=TelaRenderer(store,store.get(pid)['settings'].get('tela_url','http://127.0.0.1:8765'))
        return web.json_response(service.launch(pid,'assemble',lambda progress:renderer.assemble(pid)),status=202)

    def owned_output(pid,path):
        path=Path(path).resolve()
        if not path.is_relative_to(store.folder(pid)) or not path.is_file():raise ValueError('Output media is missing or outside this project.')
        return path

    @routes.get(PREFIX+'/{project_id}/shots/{shot_id}/runs/{run_id}/video')
    @guarded
    async def video(request):
        pid=request.match_info['project_id'];shot=store.find_shot(store.get(pid),request.match_info['shot_id'])
        run=next((r for r in shot['runs'] if r['id']==request.match_info['run_id'] and r['status']=='completed'),None)
        if run is None:raise ValueError('Completed shot output is missing.')
        return StoryboardFileResponse(owned_output(pid,run['output']))

    @routes.get(PREFIX+'/{project_id}/film')
    @guarded
    async def film(request):
        pid=request.match_info['project_id'];assembly=store.get(pid).get('assembly')
        if not assembly:raise ValueError('No assembled film exists yet.')
        return StoryboardFileResponse(owned_output(pid,assembly['output']))

    return service
