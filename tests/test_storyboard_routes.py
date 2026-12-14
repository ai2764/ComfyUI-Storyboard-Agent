import importlib
import importlib.util
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image
from aiohttp import web, ClientTimeout
from aiohttp.test_utils import TestClient, TestServer
from storyboard_store import StoryboardStore


class StoryboardRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertIsNotNone(importlib.util.find_spec('storyboard_routes'),'Storyboard node API routes are not implemented.')
        self.mod=importlib.import_module('storyboard_routes')
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);self.store=StoryboardStore(root/'state',root/'input')
        from storyboard_gpu import GPUReservation
        reservation_patch=patch.object(self.mod,'GPUReservation',lambda:GPUReservation(root/'test-gpu.lock'))
        engines_patch=patch.object(self.mod,'check_other_engines',return_value=None)
        reservation_patch.start();engines_patch.start()
        self.addCleanup(reservation_patch.stop);self.addCleanup(engines_patch.stop)
        Image.new('RGB',(320,240),'#447799').save(root/'input'/'board.png')
        app=web.Application();routes=web.RouteTableDef();self.mod.register_storyboard_routes(routes,self.store,comfy_url='http://127.0.0.1:8188')
        app.add_routes(routes);self.client=TestClient(TestServer(app),timeout=ClientTimeout(total=5));await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
    async def test_load_bundled_example(self):
        response = await self.client.post('/shot-workspace/storyboards',
            json={'example':'the-next-stop'}, timeout=ClientTimeout(total=45))
        self.assertEqual(response.status, 200)
        board = await response.json()
        self.assertEqual(board['title'], 'The Next Stop')
        self.assertEqual(board['source']['width'], 6075)
        self.assertEqual(board['shots'], [])
        self.assertEqual(board['assets'], [])

    async def test_import_and_reload_return_source_and_persistent_project(self):
        response=await self.client.post('/shot-workspace/storyboards',json={'image':'board.png'})
        self.assertEqual(response.status,200);project=await response.json()
        again=await (await self.client.get('/shot-workspace/storyboards/'+project['id'])).json()
        self.assertEqual(again['source']['sha256'],project['source']['sha256'])
        image=await self.client.get(again['source']['url']);self.assertEqual(image.status,200)
        self.assertTrue(await image.read())
        response=await self.client.get(again['source']['url'],headers={'Range':'bytes=0-15'})
        self.assertEqual(response.status,206);self.assertEqual(len(await response.read()),16)
    async def test_invalid_import_and_crop_are_rejected_without_altering_project(self):
        response=await self.client.post('/shot-workspace/storyboards',json={'image':'../outside.png'})
        self.assertEqual(response.status,400)
        p=await (await self.client.post('/shot-workspace/storyboards',json={'image':'board.png'})).json()
        response=await self.client.post('/shot-workspace/storyboards/'+p['id']+'/assets',json={'box':[-1,0,100,100],'name':'bad','role':'scene'})
        self.assertEqual(response.status,400);self.assertEqual(self.store.get(p['id'])['assets'],[])
    async def test_missing_prompt_does_not_start_a_render_operation(self):
        p=await (await self.client.post('/shot-workspace/storyboards',json={'image':'board.png'})).json()
        a=self.store.crop(p['id'],[0,0,160,160],'Person','character')
        extraction={'project':{},'shots':[{'number':1,'start_s':0,'end_s':3,'action':'look','camera':'fixed','dialogue':''}]}
        self.store.save_plan(p['id'],extraction,{'1':[a['id']]})
        response=await self.client.post('/shot-workspace/storyboards/'+p['id']+'/shots/SH001/render',json={})
        self.assertEqual(response.status,400);self.assertIsNone(self.store.get(p['id'])['operation'])

    def generation_fixture(self, count=1):
        pid=self.store.create(self.store.input_root/'board.png')['id']
        a=self.store.crop(pid,[0,0,160,160],'Tao','character')
        self.store.mutate(pid,lambda p:p['settings'].update(agent={
            'base_url':'http://127.0.0.1:9999/v1','text_model':'test','vision_model':'test'}))
        self.store.save_plan(pid,{'project':{},'shots':[
            {'number':n,'start_s':(n-1)*3,'end_s':n*3,'action':'Smile','dialogue':''}
            for n in range(1,count+1)]},{str(n):[a['id']] for n in range(1,count+1)})
        graph={'1':{'class_type':'StoryboardAgentWorkspace','inputs':{}},
               '2':{'class_type':'ShotWorkspaceH3Encode','inputs':{'shot':['1',0]}},
               '3':{'class_type':'SaveVideo','inputs':{'video':['2',0]}}}
        return pid,{'workflow':{'prompt':graph,'node_id':'1'}}

    async def wait_for_operation(self,pid):
        for _ in range(100):
            op=self.store.get(pid)['operation']
            if op['status']!='running':
                return op
            await asyncio.sleep(.01)
        self.fail('Operation did not settle.')

    def save_generated_prompt(self,pid,sid,progress):
        from test_storyboard_runtime import StoryboardRuntimeTests
        sections=StoryboardRuntimeTests.sections(None)
        sections['subject_definitions']='<Picture 1> is Tao.'
        self.store.set_prompt(pid,sid,sections,self.store.basis(pid,sid))

    async def test_one_click_writes_missing_and_stale_prompts_and_keeps_current_prompt(self):
        pid,body=self.generation_fixture()
        url=f'/shot-workspace/storyboards/{pid}/shots/SH001/render'
        legacy=await self.client.post(url,json=body)
        self.assertEqual(legacy.status,400)
        with patch.object(self.mod.StoryboardAgent,'write',side_effect=self.save_generated_prompt) as writer, \
             patch.object(self.mod.ComfyRenderer,'render',side_effect=lambda pid,sid,*_:self.store.require_ready(pid,sid)) as renderer:
            for expected_writes in (1,1,2):
                if expected_writes==2:
                    self.store.update_shot(pid,'SH001',{'camera':'Locked camera'})
                response=await self.client.post(url,json={**body,'auto_write':True})
                self.assertEqual(response.status,202,await response.text())
                op=await self.wait_for_operation(pid)
                self.assertEqual(op['status'],'completed',op)
                self.assertEqual(writer.call_count,expected_writes)
            self.assertEqual(renderer.call_count,3)

    async def test_one_click_rejects_invalid_video_branch_before_writing(self):
        pid,body=self.generation_fixture()
        body['workflow']['prompt']['3']['class_type']='PreviewImage'
        with patch.object(self.mod.StoryboardAgent,'write') as writer:
            response=await self.client.post(
                f'/shot-workspace/storyboards/{pid}/shots/SH001/render',json={**body,'auto_write':True})
            self.assertEqual(response.status,400)
            self.assertIn('output', (await response.json())['error'])
            writer.assert_not_called()
            self.assertIsNone(self.store.get(pid)['operation'])

    async def test_unload_after_all_prompts_before_first_render(self):
        pid,body=self.generation_fixture(2)
        self.store.mutate(pid,lambda p:p['settings']['agent'].update(unload_before_generation=True))
        events=[]
        def write(pid,sid,progress):
            events.append('write '+sid)
            self.save_generated_prompt(pid,sid,progress)
        with patch.object(self.mod.StoryboardAgent,'write',side_effect=write), \
             patch.object(self.mod,'unload_llm',side_effect=lambda *_:events.append('unload')), \
             patch.object(self.mod.ComfyRenderer,'render',side_effect=lambda pid,sid,*_:events.append('render '+sid)):
            for suffix,expected in [
                ('/shots/SH001/render',['write SH001','unload','render SH001']),
                ('/render-sequence',['write SH002','unload','render SH001','render SH002'])]:
                events.clear()
                response=await self.client.post(f'/shot-workspace/storyboards/{pid}'+suffix,json={**body,'auto_write':True})
                self.assertEqual(response.status,202,await response.text())
                op=await self.wait_for_operation(pid)
                self.assertEqual(op['status'],'completed',op)
                self.assertEqual(events,expected)

    async def test_failed_unload_stops_batch_and_preserves_prompts(self):
        pid,body=self.generation_fixture(2)
        self.store.mutate(pid,lambda p:p['settings']['agent'].update(unload_before_generation=True))
        with patch.object(self.mod.StoryboardAgent,'write',side_effect=self.save_generated_prompt), \
             patch.object(self.mod,'unload_llm',side_effect=self.mod.UnloadError('failed')) as unload, \
             patch.object(self.mod.ComfyRenderer,'render') as renderer:
            response=await self.client.post(f'/shot-workspace/storyboards/{pid}/render-sequence',json=body)
            self.assertEqual(response.status,202,await response.text())
            op=await self.wait_for_operation(pid)
            self.assertEqual(op['status'],'failed',op)
            unload.assert_called_once()
            renderer.assert_not_called()
            for sid in ('SH001','SH002'):
                self.store.require_ready(pid,sid)

    async def test_run_all_writes_and_renders_in_storyboard_order(self):
        pid,body=self.generation_fixture(2)
        events=[]
        def write(pid,sid,progress):
            events.append(('write',sid))
            self.save_generated_prompt(pid,sid,progress)
        def render(pid,sid,*_):
            self.store.require_ready(pid,sid)
            events.append(('render',sid))
        with patch.object(self.mod.StoryboardAgent,'write',side_effect=write), \
             patch.object(self.mod.ComfyRenderer,'render',side_effect=render):
            response=await self.client.post(f'/shot-workspace/storyboards/{pid}/render-sequence',json=body)
            self.assertEqual(response.status,202,await response.text())
            op=await self.wait_for_operation(pid)
            self.assertEqual(op['status'],'completed',op)
        self.assertEqual(events,[('write','SH001'),('render','SH001'),('write','SH002'),('render','SH002')])

    async def test_default_backend_is_native_and_tela_must_be_selected(self):
        p=await (await self.client.post('/shot-workspace/storyboards',json={'image':'board.png'})).json()
        self.assertEqual(p['settings']['backend'],'comfyui')
        with patch.object(self.mod,'ComfyRenderer') as native,patch.object(self.mod,'TelaRenderer') as tela:
            native.return_value.prepare.return_value={}
            a=self.store.crop(p['id'],[0,0,160,160],'Tao','character')
            self.store.save_plan(p['id'],{'project':{},'shots':[{'number':1,'start_s':0,'end_s':3,'action':'Smile','dialogue':''}]},{'1':[a['id']]})
            from test_storyboard_runtime import StoryboardRuntimeTests
            sections=StoryboardRuntimeTests.sections(None);sections['subject_definitions']='<Picture 1> is Tao.'
            self.store.set_prompt(p['id'],'SH001',sections,self.store.basis(p['id'],'SH001'))
            response=await self.client.post('/shot-workspace/storyboards/'+p['id']+'/shots/SH001/render',json={})
            self.assertEqual(response.status,400,'Native generation requires the connected graph, not a silent tela fallback.')
            self.assertFalse(tela.called)
            response=await self.client.post('/shot-workspace/storyboards/'+p['id']+'/shots/SH001/render',json={'workflow':{'prompt':{'n':{}},'node_id':'n'}})
            self.assertEqual(response.status,202)
            import asyncio
            await asyncio.sleep(.02)
            native.return_value.render.assert_called_once()
            self.assertFalse(tela.called)

    async def test_resume_uses_the_recorded_native_engine_for_preflight(self):
        p=self.store.create(self.store.input_root/'board.png')
        self.store.mutate(p['id'],lambda p:p.update(keyframe_runs=[{'id':'image-run','status':'running','prompt_id':'accepted-image','base_url':'http://127.0.0.1:8192'}]),bump=False)
        with patch.object(self.mod,'KeyframeRenderer') as renderer,patch.object(self.mod,'check_other_engines') as check:
            response=await self.client.post('/shot-workspace/storyboards/'+p['id']+'/keyframes/resume',json={})
            self.assertEqual(response.status,202)
            check.assert_called_once_with('http://127.0.0.1:8192',resuming=True)
            import asyncio
            await asyncio.sleep(.02)

    async def test_sequence_stops_after_unresolved_provider_outcome(self):
        p=self.store.create(self.store.input_root/'board.png');pid=p['id']
        self.store.mutate(pid,lambda p:p['settings'].update(agent={'base_url':'http://127.0.0.1:9999/v1','text_model':'test','vision_model':'test'}))
        a=self.store.crop(pid,[0,0,160,160],'Tao','character')
        self.store.save_plan(pid,{'project':{},'shots':[{'number':n,'start_s':(n-1)*3,'end_s':n*3,'action':'Smile','dialogue':''} for n in (1,2)]},{'1':[a['id']],'2':[a['id']]})
        from test_storyboard_runtime import StoryboardRuntimeTests
        sections=StoryboardRuntimeTests.sections(None);sections['subject_definitions']='<Picture 1> is Tao.'
        for sid in ('SH001','SH002'):self.store.set_prompt(pid,sid,sections,self.store.basis(pid,sid))
        def uncertain(*args):
            self.store.mutate(pid,lambda p:p['shots'][0]['runs'].append({'id':'lost','status':'provider_pending','provider_job_id':'accepted'}),bump=False)
            raise TimeoutError('Polling lost')
        with patch.object(self.mod,'ComfyRenderer') as renderer:
            renderer.return_value.render.side_effect=uncertain
            response=await self.client.post('/shot-workspace/storyboards/'+pid+'/render-sequence',json={'workflow':{'prompt':{'n':{}},'node_id':'n'}})
            self.assertEqual(response.status,202,await response.text())
            import asyncio
            for _ in range(30):
                await asyncio.sleep(.01)
                if self.store.get(pid)['operation']['status']!='running':break
            self.assertEqual(renderer.return_value.render.call_count,1)
            self.assertIn('unresolved',self.store.get(pid)['operation']['error'])


if __name__=='__main__':unittest.main()
