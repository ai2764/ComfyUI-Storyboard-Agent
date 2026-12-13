import copy
import ast
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
import io
import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from aiohttp import web
from PIL import Image
from storyboard_store import StoryboardStore


class StoryboardComfyTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('storyboard_comfy'),'Native ComfyUI storyboard adapter is missing.')
        self.mod=importlib.import_module('storyboard_comfy')
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        image=self.root/'board.png';Image.new('RGB',(320,240),'#68583b').save(image)
        self.store=StoryboardStore(self.root/'state',self.root/'input');self.pid=self.store.create(image)['id']
        a=self.store.crop(self.pid,[0,0,160,160],'Tao','character')
        self.store.save_plan(self.pid,{'project':{},'shots':[{'number':1,'start_s':0,'end_s':3,'action':'Smile','dialogue':''}]},{'1':[a['id']]})
        self.sections={'subject_definitions':'<Picture 1> is Tao.','summary':'Tao smiles.','retention_analysis':'Preserve the face.',
            'detailed_description':'[Shot 1: 0-3 seconds] Fixed camera. Tao smiles. No dialogue.',
            'overall_soundscape':'No dialogue. Quiet room.','non_diegetic_music':'N/A'}
        self.store.set_prompt(self.pid,'SH001',self.sections,self.store.basis(self.pid,'SH001'))
        self.graph={'10':{'class_type':'StoryboardAgentWorkspace','inputs':{'project_json':'live mutable pointer'}},
            '11':{'class_type':'ShotWorkspaceH3Encode','inputs':{'shot':['10',0]}},
            '12':{'class_type':'SaveVideo','inputs':{'video':['11',0],'filename_prefix':'demo'}},
            '99':{'class_type':'SaveVideo','inputs':{'video':['98',0]}},'98':{'class_type':'Unrelated','inputs':{}}}
        self.renderer=self.mod.ComfyRenderer(self.store,'http://127.0.0.1:8188',resolve_output=lambda _:self.root/'raw.mp4',poll_s=0)

    def test_prepare_freezes_shot_and_excludes_other_graph_outputs(self):
        original=copy.deepcopy(self.graph)
        prepared=self.renderer.prepare(self.pid,'SH001',self.graph,'10')
        self.assertEqual(set(prepared['prompt']),{'10','11','12'})
        self.assertEqual(prepared['prompt']['10']['class_type'],'ShotWorkspace')
        frozen=json.loads(prepared['prompt']['10']['inputs']['workspace_json'])
        self.assertEqual(frozen['active_shot_id'],'SH001')
        self.assertEqual(frozen['shots'][0]['prompt_sections'],self.sections)
        self.assertEqual(len(frozen['_queued_media_hashes']),1)
        self.assertEqual(self.graph,original)
        self.store.update_shot(self.pid,'SH001',{'action':'Turn away'})
        self.assertIn('Smile',frozen['shots'][0]['brief'])

    def test_prepare_requires_video_output_and_does_not_reinterpret_manifest_port(self):
        preview=copy.deepcopy(self.graph);preview['12']['class_type']='PreviewImage'
        with self.assertRaisesRegex(ValueError,'video|output|connected'):self.renderer.prepare(self.pid,'SH001',preview,'10')
        manifest=copy.deepcopy(self.graph);manifest['11']['inputs']['shot']=['10',1]
        with self.assertRaisesRegex(ValueError,'SHOT|manifest|port'):self.renderer.prepare(self.pid,'SH001',manifest,'10')

    def test_explicit_no_cut_uses_only_the_selected_previous_take(self):
        asset = self.store.get(self.pid)['assets'][0]['id']
        shots = [{'number': n, 'start_s': (n - 1) * 3, 'end_s': n * 3, 'action': 'Smile'}
                 for n in (1, 2, 3)]
        shots[1]['incoming_continuation'] = {'from_shot': 1, 'evidence': 'CONTINUE INTO 02 · NO CUT'}
        shots[2]['incoming_continuation'] = {'from_shot': 2, 'evidence': 'HARD CUT ON QUESTION'}
        self.store.save_plan(self.pid, {'project': {}, 'shots': shots},
                             {str(n): [asset] for n in (1, 2, 3)})
        for shot_id in ('SH001', 'SH002', 'SH003'):
            self.store.set_prompt(self.pid, shot_id, self.sections, self.store.basis(self.pid, shot_id))
        graph = {
            '1': {'class_type': 'StoryboardAgentWorkspace', 'inputs': {}},
            '2': {'class_type': 'ShotWorkspaceH3Encode', 'inputs': {'shot': ['1', 0], 'vae': ['3', 0]}},
            '3': {'class_type': 'VAELoader', 'inputs': {}},
            '4': {'class_type': 'BasicGuider', 'inputs': {'conditioning': ['2', 0]}},
            '5': {'class_type': 'CreateVideo', 'inputs': {'images': ['4', 0], 'audio': ['4', 1], 'fps': 24}},
            '6': {'class_type': 'SaveVideo', 'inputs': {'video': ['5', 0]}},
        }
        with self.assertRaisesRegex(ValueError, 'previous shot first'):
            self.renderer.prepare(self.pid, 'SH002', graph, '1')
        video = self.store.folder(self.pid) / 'previous.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=s=128x96:r=24',
                        '-frames:v', '72', '-c:v', 'libx264', str(video)], check=True)
        take = {'id': 'previous-take', 'shot_id': 'SH001', 'status': 'completed', 'output': str(video),
                'basis': self.store.render_basis(self.pid, 'SH001'), 'width': 1024, 'height': 576,
                'delivered_frames': 72}
        self.store.mutate(self.pid, lambda p: p['shots'][0]['runs'].append(take), bump=False)
        basis = self.store.render_basis(self.pid, 'SH002')
        prepared = self.renderer.prepare(self.pid, 'SH002', graph, '1')
        self.assertEqual(prepared['motion_context']['source_run_id'], take['id'])
        self.assertEqual(prepared['motion_context']['context_frames'], 22)
        self.assertEqual(prepared['workspace']['shots'][0]['prompt_sections'], self.sections)
        self.assertEqual(self.store.get(self.pid)['shots'][1]['duration_s'], 3)
        from contract import make_shot
        frozen = make_shot(json.dumps(prepared['workspace']))
        self.assertTrue(frozen['prompt_ready'])
        self.assertGreaterEqual(frozen['length'] - 22, 72)
        graph_types = {n['class_type'] for n in prepared['prompt'].values()}
        self.assertIn('MiniMaxH3MotionContext', graph_types)
        self.assertIn('MiniMaxH3MotionContextTrim', graph_types)
        independent = self.renderer.prepare(self.pid, 'SH003', graph, '1')
        self.assertNotIn('motion_context', independent)
        self.assertEqual(independent['workspace']['shots'][0]['continuity']['mode'], 'off')
        self.store.mutate(self.pid, lambda p: p['shots'][0]['runs'][0].update(id='another-take'), bump=False)
        self.assertNotEqual(self.store.render_basis(self.pid, 'SH002'), basis)

    def test_global_motion_note_applies_to_the_named_pair_only(self):
        from storyboard_motion import detected_continuation
        notes = ('SH05–06: ONE CONTINUOUS WIDE. WHEELS STAY DOWN UNTIL WINGS LOCK. '
                 'IF SPLIT: MOTION CONTEXT FROM SH05 TAIL.')
        self.assertEqual(detected_continuation({}, 6, notes),
                         {'mode': 'previous_shot', 'evidence': 'MOTION CONTEXT FROM SH05 TAIL'})
        for wrong in (1, 2, 5, 7):
            self.assertEqual(detected_continuation({}, wrong, notes), {'mode': 'none'})
        raw = {'incoming_continuation': {'from_shot': 5, 'evidence': 'CONTINUE INTO 07 · NO CUT'}}
        self.assertEqual(detected_continuation(raw, 6), {'mode': 'none'})

    def test_render_imports_native_receipt_and_exact_delivery_without_tela(self):
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','color=c=blue:s=128x96:r=24','-t','3.1','-c:v','libx264',str(self.root/'raw.mp4')],check=True)
        calls=[]
        def api(path,body=None):
            calls.append((path,body))
            if path.endswith('/jobs'):return {'prompt_id':'native-id','status':'queued'}
            return {'prompt_id':'native-id','status':'completed','outputs':[{'filename':'native.mp4','subfolder':'demo','type':'output'}]}
        self.renderer._json=api
        take=self.renderer.render(self.pid,'SH001',self.graph,'10')
        self.assertEqual(take['provider'],'comfyui');self.assertEqual(take['status'],'completed')
        self.assertEqual(take['delivered_frames'],72);self.assertTrue(Path(take['output']).is_file())
        self.assertEqual(calls[0][0],'/shot-workspace/jobs');self.assertEqual(calls[1][0],'/shot-workspace/jobs/native-id')
        self.assertNotIn('/v1/videos',json.dumps(calls))
        signature=self.renderer.signature(self.pid,'SH001',self.graph,'10')
        altered=copy.deepcopy(self.graph);altered['11']['inputs']['steps']=12
        self.assertNotEqual(signature,self.renderer.signature(self.pid,'SH001',altered,'10'))
        self.assertEqual(take['workflow_signature'],signature)

    def test_submission_timeout_blocks_another(self):
        self.renderer._json=lambda *args: (_ for _ in ()).throw(TimeoutError('lost response'))
        with self.assertRaises(TimeoutError):self.renderer.render(self.pid,'SH001',self.graph,'10')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'submission_unknown')
        with self.assertRaisesRegex(ValueError,'unknown|unresolved'):self.renderer.render(self.pid,'SH001',self.graph,'10')

    def test_accepted_job_with_missing_receipt_resumes_from_native_history(self):
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','color=c=blue:s=128x96:r=24','-t','3.1','-c:v','libx264',str(self.root/'raw.mp4')],check=True)
        posts=[]
        def api(path,body=None):
            if body is not None:
                posts.append(body)
                raise urllib.error.HTTPError('native',400,'receipt failure',{},io.BytesIO(b'{"error":"receipt failed","submission_outcome":"queued","prompt_id":"native-recover"}'))
            if '/jobs/' in path:raise urllib.error.HTTPError('native',404,'missing',{},io.BytesIO(b''))
            return {'native-recover':{'status':{'status_str':'success'},'outputs':{'12':{'videos':[{'filename':'native.mp4','subfolder':'demo','type':'output'}]}}}}
        self.renderer._json=api
        with self.assertRaises(ValueError):self.renderer.render(self.pid,'SH001',self.graph,'10')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'provider_pending')
        take=self.renderer.resume(self.pid,'SH001')
        self.assertEqual(take['status'],'completed');self.assertEqual(len(posts),1)

    def test_legacy_400_without_submission_proof_remains_unknown(self):
        def api(*args):raise urllib.error.HTTPError('native',400,'lost receipt',{},io.BytesIO(b'{"error":"write receipt failed"}'))
        self.renderer._json=api
        with self.assertRaises(ValueError):self.renderer.render(self.pid,'SH001',self.graph,'10')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'submission_unknown')

    def test_changed_reference_is_rejected_by_the_actual_frozen_capture_class(self):
        from contract import make_shot,compose_prompt
        source=Path(__file__).resolve().parents[1]/'nodes.py'
        cls=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body if isinstance(n,ast.ClassDef) and n.name=='ShotWorkspace')
        namespace={'make_shot':make_shot,'json':json,'hashlib':hashlib,'compose_prompt':compose_prompt,'ExecutionBlocker':lambda value:value,
                   'image_path':lambda name:self.store.input_root/name}
        exec(compile(ast.Module(body=[cls],type_ignores=[]),str(source),'exec'),namespace)
        frozen=self.renderer.prepare(self.pid,'SH001',self.graph,'10')['workspace']
        asset=self.store.get(self.pid)['assets'][0];Image.new('RGB',(160,160),'red').save(self.store.asset_path(self.pid,asset['id']))
        with self.assertRaisesRegex(ValueError,'bytes changed'):namespace['ShotWorkspace']().capture(json.dumps(frozen))

    def test_native_queue_validation_rejection_is_distinct_from_transport_loss(self):
        tree=ast.parse((Path(__file__).resolve().parents[1]/'routes.py').read_text(encoding='utf-8'))
        handler=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='generate');handler.decorator_list=[]
        for status,expected in ((400,'not_submitted'),(None,'unknown')):
            error=ValueError('rejected input' if status else 'response timeout');error.native_http_status=status
            def api(path,body=None):
                if path=='/queue':return {'queue_running':[],'queue_pending':[]}
                raise error
            snapshot={'shot_id':'SH001','revision':'rev','prompt_ready':True,'continuity':{},'references':[]}
            namespace={'json':json,'asyncio':asyncio,'web':web,'comfy_nodes':SimpleNamespace(NODE_CLASS_MAPPINGS={}),
                'select_generation_branch':lambda p,*a:(p,['out']),'ShotWorkspace':lambda:SimpleNamespace(capture=lambda x:(snapshot,)),
                'validate_context_source':lambda *a:None,'release_model':lambda *a:None,'local_api':api,'_operation_lock':asyncio.Lock()}
            exec(compile(ast.Module(body=[handler],type_ignores=[]),'routes.py','exec'),namespace)
            class Request:
                async def json(self):return {'node_id':'n','prompt':{'n':{'class_type':'ShotWorkspace','inputs':{}}},'workspace':{}}
            response=asyncio.run(namespace['generate'](Request()))
            self.assertEqual(json.loads(response.body)['submission_outcome'],expected)

    def test_local_api_preserves_definite_http_status_for_queue_error_classification(self):
        tree=ast.parse((Path(__file__).resolve().parents[1]/'routes.py').read_text(encoding='utf-8'))
        function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='local_api')
        namespace={'json':json,'urllib':__import__('urllib'),'PromptServer':SimpleNamespace(instance=SimpleNamespace(port=8188))}
        exec(compile(ast.Module(body=[function],type_ignores=[]),'routes.py','exec'),namespace)
        failure=urllib.error.HTTPError('native',400,'invalid graph',{},io.BytesIO(b'{"error":"missing input"}'))
        with patch('urllib.request.urlopen',side_effect=failure):
            with self.assertRaises(ValueError) as caught:namespace['local_api']('/prompt',{})
        self.assertEqual(getattr(caught.exception,'native_http_status',None),400)


if __name__=='__main__':unittest.main()
