import importlib
import importlib.util
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import subprocess
import unittest
from unittest.mock import patch
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from storyboard_store import StoryboardStore


class API(BaseHTTPRequestHandler):
    responses=[]; requests=[]
    def do_POST(self):
        raw=self.rfile.read(int(self.headers['Content-Length']))
        self.requests.append({'path':self.path,'body':raw,'type':self.headers.get('Content-Type')})
        value=self.responses.pop(0)
        encoded=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(encoded)
    def do_GET(self):
        self.requests.append({'path':self.path})
        value=self.responses.pop(0)
        if isinstance(value,bytes):
            self.send_response(200);self.end_headers();self.wfile.write(value);return
        encoded=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(encoded)
    def log_message(self,*args):pass


def chat(message):return {'choices':[{'message':message,'finish_reason':'tool_calls' if message.get('tool_calls') else 'stop'}],'usage':{'total_tokens':500}}
def call(name,args,number):return {'role':'assistant','content':'','tool_calls':[{'id':f'call-{number}','type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}


class StoryboardRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),API)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}'
    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close()
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('storyboard_agent'),'Tool-driven storyboard agent is not implemented.')
        self.assertIsNotNone(importlib.util.find_spec('storyboard_runner'),'Per-shot tela renderer is not implemented.')
        self.agent_mod=importlib.import_module('storyboard_agent');self.runner_mod=importlib.import_module('storyboard_runner')
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        source=self.root/'board.png';Image.new('RGB',(320,240),'#57799a').save(source)
        self.store=StoryboardStore(self.root/'state',self.root/'input');self.pid=self.store.create(source)['id']
        self.config={'base_url':self.url+'/v1','vision_model':'local-vl','text_model':'local-text','timeout_s':10,'api_key_env':''}
        API.responses=[];API.requests=[]
    def extraction(self):
        return {'project':{'title':'Test'},'cast':[{'name':'Person'}],'scene':{'name':'Room'},'props':[],
                'camera_audit':{'1':'Fixed camera'},'continuity':{},'shots':[
                    {'number':1,'start_s':0,'end_s':3,'framing':'medium','camera':'fixed','action':'Look up','dialogue':'','sound':'room tone'}]}
    def prepared(self):
        a=self.store.crop(self.pid,[0,0,160,160],'Person','character')
        b=self.store.crop(self.pid,[160,0,320,160],'Room','scene')
        self.store.save_plan(self.pid,self.extraction(),{'1':[b['id'],a['id']]})
        return a,b
    def sections(self):
        return {'subject_definitions':'<Picture 1> is the room; <Picture 2> defines the person.','summary':'A quiet room.',
                'retention_analysis':'Preserve the room and face.','detailed_description':'[Shot 1: 0-3 seconds] Fixed medium shot; the person looks up. No dialogue.',
                'overall_soundscape':'No dialogue. Room tone.','non_diegetic_music':'N/A'}
    def test_agent_sends_pixels_executes_crop_and_saves_independent_shots(self):
        API.responses=[chat(call('crop_box',{'box':[0,0,160,160],'name':'人物 A','role':'character','description':'Person'},1)),
            chat(call('crop_box',{'box':[160,0,320,160],'name':'Room','role':'scene','description':'Room'},2)),
            chat(call('save_plan',{'extraction':self.extraction(),'bindings':{'1':['Room','人物 A']}},3))]
        self.agent_mod.StoryboardAgent(self.store,self.config).analyse(self.pid)
        project=self.store.get(self.pid);self.assertEqual(len(project['shots']),1);self.assertEqual(len(project['assets']),2)
        first=json.loads(API.requests[0]['body']);self.assertEqual(first['model'],'local-vl')
        self.assertIn('image_url',json.dumps(first));self.assertTrue(first['tools'])
        last=json.loads(API.requests[-1]['body']);self.assertTrue(any(m['role']=='tool' for m in last['messages']))
        self.assertEqual(project['shots'][0]['reference_asset_ids'][0],project['assets'][1]['id'])
    def test_write_receives_local_clock_and_rejects_extra_dialogue_before_applying(self):
        self.prepared();candidate=self.sections();candidate['retention_analysis']=['Preserve the room.','Preserve the face.']
        API.responses=[chat({'role':'assistant','content':json.dumps(candidate)})]*2
        self.agent_mod.StoryboardAgent(self.store,self.config).write(self.pid,'SH001')
        self.store.require_ready(self.pid,'SH001')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['prompt']['sections']['retention_analysis'],'Preserve the room.\nPreserve the face.')
        body=json.loads(API.requests[0]['body']);self.assertEqual(body['model'],'local-text')
        payload=json.loads(body['messages'][1]['content'])
        self.assertEqual(payload['shot']['local_range_s'],[0,3]);self.assertNotIn('image_url',json.dumps(body))

    def test_analysis_reserves_final_rounds_for_saving_instead_of_endless_crops(self):
        API.responses=[chat(call('crop_box',{'box':[0,0,160,160],'name':f'Ref {i}',
            'role':'character','description':'Person'},i)) for i in range(1,6)]
        API.responses.append(chat(call('save_plan',{'extraction':self.extraction(),
            'bindings':{'1':['Ref 1']}},6)))
        self.agent_mod.StoryboardAgent(self.store,self.config).analyse(self.pid)
        final=json.loads(API.requests[-1]['body'])
        self.assertEqual([t['function']['name'] for t in final['tools']],['save_plan'])
        self.assertEqual(final['tool_choice'],{'type':'function','function':{'name':'save_plan'}})
        self.assertEqual(len(self.store.get(self.pid)['shots']),1)

    def test_multiview_tool_arguments_survive_as_one_owned_reference(self):
        crop={'box':[0,0,300,180],'name':'Person views','role':'character','description':'Three angles.',
              'character_name':'Person','reference_kind':'multi_view','views':['front','side','back']}
        API.responses=[chat(call('crop_box',crop,1)),chat(call('save_plan',{
            'extraction':self.extraction(),'bindings':{'1':['Person views']}},2))]
        self.agent_mod.StoryboardAgent(self.store,self.config).analyse(self.pid)
        asset=self.store.get(self.pid)['assets'][0]
        self.assertEqual(asset['character_name'],'Person')
        self.assertEqual(asset['reference_kind'],'multi_view')
        self.assertEqual(asset['views'],['front','side','back'])

    def test_delivery_normalizes_native_workflow_frame_rates(self):
        for rate in (15,30):
            raw=self.root/f'raw-{rate}.mp4';folder=self.root/f'delivered-{rate}';folder.mkdir()
            subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',f'color=c=blue:s=128x96:r={rate}','-t','3.15','-c:v','libx264',str(raw)],check=True)
            result=self.runner_mod.deliver_clip(raw,folder,72)
            video=next(s for s in self.runner_mod.media_info(result['output'])['streams'] if s['codec_type']=='video')
            self.assertEqual(video['avg_frame_rate'],'24/1');self.assertAlmostEqual(float(video['duration']),3,places=3)
    def test_renderer_uploads_selected_order_and_records_provider_failed_status(self):
        a,b=self.prepared();self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
        API.responses=[{'id':'vid-test','status':'queued'}, {'id':'vid-test','status':'failed','error':{'message':'fixture failure'}}]
        with self.assertRaisesRegex(ValueError,'fixture failure'):
            self.runner_mod.TelaRenderer(self.store,self.url,poll_s=0).render(self.pid,'SH001')
        request=API.requests[0];self.assertEqual(request['path'],'/v1/videos')
        self.assertLess(request['body'].find(b['id'].encode()),request['body'].find(a['id'].encode()))
        self.assertIn(b'73',request['body']);self.assertIn(b'generate',request['body'])
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'failed')
    def test_renderer_rejects_stale_prompt_and_motion_context_without_network(self):
        self.prepared()
        with self.assertRaises(ValueError):self.runner_mod.TelaRenderer(self.store,self.url).render(self.pid,'SH001')
        self.assertEqual(API.requests,[])
        self.store.update_shot(self.pid,'SH001',{'continuation':{'mode':'external_workflow'}})
        self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
        with self.assertRaisesRegex(ValueError,'Motion Context|external'):
            self.runner_mod.TelaRenderer(self.store,self.url).render(self.pid,'SH001')
        self.assertEqual(API.requests,[])

    def test_ambiguous_receipt_does_not_allow_duplicate_submission(self):
        for receipt in ({'status':'queued'},[],None):
            with self.subTest(receipt=receipt):
                self.pid=self.store.create(self.root/'board.png')['id']
                self.prepared();self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
                API.responses=[receipt];API.requests=[]
                renderer=self.runner_mod.TelaRenderer(self.store,self.url,poll_s=0)
                with self.assertRaises(ValueError):renderer.render(self.pid,'SH001')
                self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'submission_unknown')
                with self.assertRaisesRegex(ValueError,'unknown'):renderer.render(self.pid,'SH001')
                self.assertEqual(len(API.requests),1)

    def test_poll_failure_is_resumable_without_another_post_and_delivery_is_exact(self):
        self.prepared();self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
        API.responses=[{'id':'vid-test','status':'queued'}]
        renderer=self.runner_mod.TelaRenderer(self.store,self.url,poll_s=0)
        with patch.object(renderer,'_json',side_effect=urllib.error.URLError('connection interrupted')):
            with self.assertRaises(urllib.error.URLError):renderer.render(self.pid,'SH001')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][-1]['status'],'provider_pending')
        with self.assertRaisesRegex(ValueError,'pending|resume'):renderer.render(self.pid,'SH001')
        raw=self.root/'fixture.mp4'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','lavfi','-i','color=c=blue:s=128x96:r=24',
                        '-f','lavfi','-i','sine=frequency=440:sample_rate=32000','-t','3.05','-c:v','libx264','-c:a','aac',str(raw)],check=True)
        API.responses=[{'id':'vid-test','status':'completed'},raw.read_bytes()]
        result=renderer.resume(self.pid,'SH001')
        self.assertEqual(result['status'],'completed');self.assertEqual(result['delivered_frames'],72)
        self.assertEqual(sum(r['path']=='/v1/videos' for r in API.requests),1)
        original=self.store.get(self.pid)['shots'][0]
        for i in (2,3):
            sid=f'SH{i:03d}';extra=copy.deepcopy(original);extra.update(id=sid,runs=[],prompt=None,global_range_s=[(i-1)*3,i*3])
            self.store.mutate(self.pid,lambda p:p['shots'].append(extra))
            self.store.set_prompt(self.pid,sid,self.sections(),self.store.basis(self.pid,sid))
            take={**result,'id':f'fixture-{i}','shot_id':sid,'basis':self.store.render_basis(self.pid,sid)}
            def apply(p):
                target=self.store.find_shot(p,sid);target['runs'].append(take);target['selected_take_id']=take['id']
            self.store.mutate(self.pid,apply,bump=False)
        film=renderer.assemble(self.pid)
        video=next(s for s in film['media']['streams'] if s['codec_type']=='video')
        self.assertEqual(video['nb_read_frames'],'216')
        self.assertAlmostEqual(float(video['duration']),9,places=3)
        self.assertAlmostEqual(float(film['media']['format']['duration']),9,delta=1/24)


if __name__=='__main__':unittest.main()
