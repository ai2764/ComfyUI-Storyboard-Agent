import copy
import importlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from storyboard_store import StoryboardStore


class KeyframeTests(unittest.TestCase):
    def setUp(self):
        self.k = importlib.import_module('storyboard_keyframes')
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        source = root/'board.png'; Image.new('RGB', (640, 480), 'navy').save(source)
        self.store = StoryboardStore(root/'state', root/'input')
        self.pid = self.store.create(source)['id']
        self.a = self.store.crop(self.pid, [0, 0, 320, 180], 'Composition', 'shot')
        self.b = self.store.crop(self.pid, [330, 0, 500, 200], 'Identity', 'character')
        self.store.mutate(self.pid, lambda p:p['shots'].append({'id':'SH001', 'reference_asset_ids':[self.b['id'],self.a['id']], 'revision':1}))

    def freeze(self):
        return self.k.freeze_keyframe(self.store,self.pid,self.a['id'],[self.b['id']], 'Preserve composition.',1024,576,42)

    def test_import_preserves_original_and_selection_order_and_reverts(self):
        original = self.store.asset_path(self.pid,self.a['id']).read_bytes()
        snap = self.freeze()
        enhanced = self.k.import_keyframe(self.store,snap,Image.new('RGB',(1024,576),'blue'))
        self.assertEqual(self.store.get(self.pid)['shots'][0]['reference_asset_ids'],[self.b['id'],self.a['id']])
        self.assertEqual(enhanced['width'],1024)
        self.assertEqual(enhanced['provenance']['sources'][0]['sha256'],self.a['sha256'])
        self.assertEqual(original,self.store.asset_path(self.pid,self.a['id']).read_bytes())
        self.k.select_keyframe(self.store,self.pid,'SH001',self.a['id'],enhanced['id'])
        self.assertEqual(self.store.get(self.pid)['shots'][0]['reference_asset_ids'],[self.b['id'],enhanced['id']])
        self.k.select_keyframe(self.store,self.pid,'SH001',self.a['id'],self.a['id'])
        self.assertEqual(self.store.get(self.pid)['shots'][0]['reference_asset_ids'],[self.b['id'],self.a['id']])

    def test_changed_reference_bytes_and_wrong_output_dimensions_are_rejected(self):
        snap = self.freeze()
        with self.assertRaisesRegex(ValueError,'dimensions'):
            self.k.import_keyframe(self.store,snap,Image.new('RGB',(512,512)))
        Image.new('RGB',(170,200),'red').save(self.store.asset_path(self.pid,self.b['id']))
        with self.assertRaisesRegex(ValueError,'changed'):
            self.k.import_keyframe(self.store,snap,Image.new('RGB',(1024,576)))

    def test_repeated_save_is_idempotent_and_unrelated_asset_cannot_replace_source(self):
        snap = self.freeze(); image=Image.new('RGB',(1024,576))
        one=self.k.import_keyframe(self.store,snap,image)
        two=self.k.import_keyframe(self.store,snap,image)
        self.assertEqual(one['id'],two['id'])
        with self.assertRaisesRegex(ValueError,'derived|source'):
            self.k.select_keyframe(self.store,self.pid,'SH001',self.a['id'],self.b['id'])

    def test_prepare_isolates_image_branch_and_freezes_live_settings(self):
        runtime=importlib.import_module('storyboard_keyframe_runtime')
        graph={'1':{'class_type':'StoryboardKeyframeInput','inputs':{'keyframe_json':'{}'}},
               '2':{'class_type':'ImageProcessor','inputs':{'image':['1',0]}},
               '3':{'class_type':'StoryboardKeyframeOutput','inputs':{'images':['2',0],'keyframe_context':['1',4]}},
               '4':{'class_type':'SaveVideo','inputs':{'video':['1',0]}}}
        saved=copy.deepcopy(graph)
        result=runtime.prepare_keyframe(self.store,self.pid,graph,'1',{'source_asset_id':self.a['id'],'detail_asset_ids':[self.b['id']],'instructions':'Preserve composition.','width':1024,'height':576,'seed':42})
        self.assertEqual(set(result['prompt']),{'1','2','3'})
        self.assertEqual(graph,saved)
        self.assertEqual(result['snapshot']['sources'][0]['id'],self.a['id'])
        graph['5']=copy.deepcopy(graph['3'])
        with self.assertRaisesRegex(ValueError,'exactly one'):
            runtime.prepare_keyframe(self.store,self.pid,graph,'1',{'source_asset_id':self.a['id'],'width':1024,'height':576})

    def test_attached_image_branch_uses_its_component_and_queues_separately(self):
        from storyboard_comfy import ComfyRenderer
        from storyboard_keyframe_runtime import prepare_keyframe
        graph = {
            '1': {'class_type': 'StoryboardAgentWorkspace',
                  'inputs': {'project_json': json.dumps({'project_id': self.pid})}},
            '2': {'class_type': 'StoryboardKeyframeInput',
                  'inputs': {'keyframe_json': '{}', 'storyboard_agent': ['1', 2]}},
            '3': {'class_type': 'StoryboardKeyframeOutput',
                  'inputs': {'images': ['2', 0], 'keyframe_context': ['2', 4]}},
            '4': {'class_type': 'ShotWorkspaceH3Encode', 'inputs': {'shot': ['1', 0]}},
            '5': {'class_type': 'SaveVideo', 'inputs': {'video': ['4', 0]}},
        }
        config = {'source_asset_id': self.a['id'], 'detail_asset_ids': [self.b['id']]}
        saved = copy.deepcopy(graph)
        prepared = prepare_keyframe(self.store, self.pid, graph, '2', config)
        self.assertEqual(set(prepared['prompt']), {'2', '3'})
        video, outputs = ComfyRenderer(self.store, 'http://127.0.0.1:8188').workflow_branch(graph, '1')
        self.assertEqual(set(video), {'1', '4', '5'})
        self.assertEqual(outputs, ['5'])
        self.assertEqual(prepared['snapshot']['sources'][0]['id'], self.a['id'])
        self.assertEqual(graph, saved)
        graph['2']['inputs']['storyboard_agent'] = ['1', 0]
        with self.assertRaisesRegex(ValueError, 'keyframe_upscale'):
            prepare_keyframe(self.store, self.pid, graph, '2', config)
        graph['2']['inputs']['storyboard_agent'] = ['1', 2]
        graph['1']['inputs']['project_json'] = json.dumps({'project_id': 'another-project'})
        with self.assertRaisesRegex(ValueError, 'another Storyboard Agent'):
            prepare_keyframe(self.store, self.pid, graph, '2', config)

    def test_cross_project_generation_and_unresolved_keyframe_block_new_work(self):
        routes=importlib.import_module('storyboard_routes')
        service=routes.StoryboardService(self.store)
        other=self.store.create(self.store.asset_path(self.pid,'source'))['id']
        self.store.mutate(other,lambda p:p.update(operation={'id':'gpu-task','kind':'render','status':'running'}),bump=False)
        service.tasks['gpu-task']=object()
        with self.assertRaisesRegex(ValueError,'GPU|another project'):
            service.gpu_idle(self.pid)
        service.tasks.clear()
        self.store.mutate(self.pid,lambda p:p.update(keyframe_runs=[{'status':'submission_unknown'}]),bump=False)
        with self.assertRaisesRegex(ValueError,'unresolved|keyframe'):
            service.keyframe_idle(self.pid)

    def test_gpu_reservation_cannot_be_acquired_twice_and_releases(self):
        from storyboard_gpu import GPUReservation
        path=self.root/'gpu.lock' if hasattr(self,'root') else Path(self.tmp.name)/'gpu.lock'
        one=GPUReservation(path).acquire()
        try:
            with self.assertRaisesRegex(ValueError,'GPU'):GPUReservation(path).acquire()
        finally:one.release()
        two=GPUReservation(path).acquire();two.release()

    def test_import_full_resolution_reference_preserves_source_and_does_not_select_it(self):
        path=Path(self.tmp.name)/'input'/'portrait.png';Image.new('RGB',(1280,960),'tan').save(path)
        before=self.store.get(self.pid)
        asset=self.k.import_detail_reference(self.store,self.pid,path,'Original identity','character')
        after=self.store.get(self.pid)
        self.assertEqual((asset['width'],asset['height']),(1280,960))
        self.assertEqual(before['shots'],after['shots'])
        self.assertEqual(before['source'],after['source'])
        with self.assertRaisesRegex(ValueError,'library'):
            self.k.import_detail_reference(self.store,self.pid,Path(self.tmp.name)/'board.png','Outside','character')

    def test_unresolved_image_job_blocks_video_and_other_project_work(self):
        from storyboard_routes import StoryboardService
        service=StoryboardService(self.store)
        self.store.mutate(self.pid,lambda p:p.update(keyframe_runs=[{'status':'running','prompt_id':'accepted-image'}]),bump=False)
        with self.assertRaisesRegex(ValueError,'unresolved'):
            service.gpu_idle(self.pid,'render')
        other=self.store.create(self.store.asset_path(self.pid,'source'))['id']
        with self.assertRaisesRegex(ValueError,'unresolved'):
            service.gpu_idle(other,'keyframe')
        service.gpu_idle(self.pid,'keyframe-resume')

    def test_foreign_live_operation_is_not_marked_interrupted(self):
        import os
        from storyboard_routes import StoryboardService
        service=StoryboardService(self.store)
        self.store.mutate(self.pid,lambda p:p.update(operation={'id':'foreign','status':'running','owner_pid':os.getpid(),'owner_id':'another-service'}),bump=False)
        with self.assertRaisesRegex(ValueError,'another process|running'):
            service.idle(self.pid)
        self.assertEqual(self.store.get(self.pid)['operation']['status'],'running')

    def test_existing_multiple_receipts_can_be_resumed_but_not_regenerated(self):
        from storyboard_routes import StoryboardService
        self.store.mutate(self.pid,lambda p:p['shots'][0].update(runs=[{'status':'provider_pending','provider_job_id':'one'},{'status':'provider_pending','provider_job_id':'two'}]))
        service=StoryboardService(self.store)
        service.gpu_idle(self.pid,'resume')
        with self.assertRaisesRegex(ValueError,'unresolved'):service.gpu_idle(self.pid,'sequence')

    def test_tela_resume_excludes_only_its_own_engine(self):
        import io
        from unittest.mock import patch
        from storyboard_gpu import check_other_engines
        urls=[]
        def response(url,**kwargs):
            urls.append(url)
            return io.BytesIO(json.dumps({'jobs_in_progress':1} if url.endswith('/health') else {'queue_running':[],'queue_pending':[]}).encode())
        with patch('storyboard_gpu.urllib.request.urlopen',side_effect=response):
            check_other_engines('http://127.0.0.1:8765',resuming=True)
            self.assertTrue(any('/queue' in url for url in urls));self.assertFalse(any('/health' in url for url in urls))
            with self.assertRaisesRegex(ValueError,'Another local engine'):check_other_engines('')


if __name__=='__main__':unittest.main()
