import importlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class StoryboardStoreTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('storyboard_store'), 'Storyboard project storage is not implemented.')
        self.mod = importlib.import_module('storyboard_store')
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'uploaded.png'; Image.new('RGB', (320, 240), '#376498').save(self.source)
        self.store = self.mod.StoryboardStore(self.root / 'state', self.root / 'input')
        self.project = self.store.create(self.source)
        self.pid = self.project['id']

    def plan(self, dialogue=''):
        return {'project': {'title': 'A simple scene'}, 'cast': [{'name': 'Person'}], 'scene': {'name': 'Room'},
                'props': [], 'camera_audit': {'1': 'Camera stays fixed.'}, 'continuity': {}, 'shots': [
                    {'number': 1, 'start_s': 0, 'end_s': 3, 'framing': 'medium', 'camera': 'fixed',
                     'action': 'Person looks up.', 'dialogue': dialogue, 'sound': 'Room tone.'},
                    {'number': 2, 'start_s': 3, 'end_s': 7, 'framing': 'close', 'camera': 'push in',
                     'action': 'Person smiles.', 'dialogue': '', 'sound': 'Room tone.'}]}

    def prepared(self, dialogue=''):
        asset = self.store.crop(self.pid, [10, 10, 200, 180], '人物参考 A', 'character')
        self.store.save_plan(self.pid, self.plan(dialogue), {'1': [asset['id']], '2': [asset['id']]})
        return asset

    def sections(self, speech=''):
        return {'subject_definitions': '<Picture 1> defines the person.', 'summary': 'A quiet room.',
                'retention_analysis': 'Preserve the face from <Picture 1>.',
                'detailed_description': '[Shot 1: 0-3 seconds] The camera is fixed; the person looks up. ' + speech,
                'overall_soundscape': 'No dialogue. Quiet room tone.', 'non_diegetic_music': 'N/A'}

    def test_original_crop_provenance_and_human_names(self):
        asset = self.prepared()
        self.assertEqual(asset['box'], [10, 10, 200, 180])
        self.assertEqual(asset['name'], '人物参考 A')
        with Image.open(self.store.asset_path(self.pid, asset['id'])) as image:
            self.assertEqual(image.size, (190, 170))
        self.assertTrue(asset['sha256']); self.assertEqual(asset['parent_id'], self.project['source']['id'])

    def test_render_signature_changes_when_prompt_is_rewritten_or_seed_changes(self):
        self.prepared();basis=self.store.basis(self.pid,'SH001')
        self.store.set_prompt(self.pid,'SH001',self.sections(),basis)
        previous=self.store.render_basis(self.pid,'SH001')
        rewritten=self.sections();rewritten['summary']='A rewritten cinematic view.'
        self.store.set_prompt(self.pid,'SH001',rewritten,basis)
        self.assertNotEqual(previous,self.store.render_basis(self.pid,'SH001'))
        previous=self.store.render_basis(self.pid,'SH001')
        self.store.mutate(self.pid,lambda p:p['settings'].update(seed=99))
        self.assertNotEqual(previous,self.store.render_basis(self.pid,'SH001'))
        self.assertEqual(self.store.basis(self.pid,'SH001'),basis)

    def test_reanalysis_cannot_hide_unresolved_provider_jobs(self):
        asset=self.prepared()
        self.store.mutate(self.pid,lambda p:p['shots'][0]['runs'].append({'id':'pending','status':'provider_pending'}),bump=False)
        with self.assertRaisesRegex(ValueError,'unresolved|pending'):
            self.store.save_plan(self.pid,self.plan(),{'1':[asset['id']],'2':[asset['id']]})
        self.assertEqual(self.store.get(self.pid)['shots'][0]['runs'][0]['id'],'pending')

    def test_dialogue_wrapper_quotes_are_not_spoken_and_inner_quotes_survive(self):
        self.prepared('「明天还你。」')
        self.assertEqual(self.store.get(self.pid)['shots'][0]['dialogue'],'明天还你。')
        self.store.set_prompt(self.pid,'SH001',self.sections('<d>[Chinese] 明天还你。</d>'),self.store.basis(self.pid,'SH001'))
        self.store.update_shot(self.pid,'SH001',{'dialogue':[{'speaker':'A','text':'“他说「谢谢」。 ”'}]})
        self.assertEqual(self.store.get(self.pid)['shots'][0]['dialogue'],[{'speaker':'A','text':'他说「谢谢」。'}])

    def test_assembly_selection_follows_the_explicit_reused_take(self):
        self.prepared();self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
        basis=self.store.render_basis(self.pid,'SH001')
        def apply(p):
            p['shots'][0].update(runs=[{'id':'workflow-A','basis':basis,'provider':'comfyui','status':'completed'},
                {'id':'workflow-B','basis':basis,'provider':'comfyui','status':'completed'}],selected_take_id='workflow-A')
        self.store.mutate(self.pid,apply,bump=False)
        self.assertEqual(self.store.current_take(self.pid,'SH001')['id'],'workflow-A')
        self.store.mutate(self.pid,lambda p:p['shots'][0].update(selected_take_id=None),bump=False)
        self.assertIsNone(self.store.current_take(self.pid,'SH001'))

    def test_named_speaker_prefix_becomes_attribution_not_spoken_words(self):
        asset=self.store.crop(self.pid,[10,10,200,180],'Mia','character');plan=self.plan('Mia: "For you?"');plan['cast']=[{'name':'Mia'}]
        self.store.save_plan(self.pid,plan,{'1':[asset['id']],'2':[asset['id']]})
        self.assertEqual(self.store.get(self.pid)['shots'][0]['dialogue'],[{'speaker':'Mia','text':'For you?'}])
        self.store.set_prompt(self.pid,'SH001',self.sections('Mia asks: <d>[English] For you?</d>'),self.store.basis(self.pid,'SH001'))

    def test_offscreen_prefix_is_metadata_for_fresh_and_existing_plans(self):
        raw='Person (OFFSCREEN): "Ready?"'
        self.prepared(raw)
        expected=[{'speaker':'Person','text':'Ready?','offscreen':True}]
        self.assertEqual(self.store.get(self.pid)['shots'][0]['dialogue'],expected)
        self.store.mutate(self.pid,lambda p:p['shots'][0].update(dialogue=raw),bump=False)
        self.assertEqual(self.store.shot_context(self.pid,'SH001')['shot']['dialogue'],expected)
        self.store.set_prompt(self.pid,'SH001',self.sections('Off-screen, Person asks: <d>[English] Ready?</d>'),
                              self.store.basis(self.pid,'SH001'))
        self.store.require_ready(self.pid,'SH001')

    def test_offscreen_prefix_only_interprets_known_speakers(self):
        raw='Someone (O.S.): "Ready?"'
        self.prepared(raw)
        self.assertEqual(self.store.get(self.pid)['shots'][0]['dialogue'],raw)

    def test_typographic_apostrophes_do_not_change_the_spoken_line(self):
        self.prepared('Let’s go.')
        self.store.set_prompt(self.pid,'SH001',self.sections("Tao says: <d>[English] Let's go.</d>"),self.store.basis(self.pid,'SH001'))

    def test_bad_boxes_and_project_traversal_are_rejected(self):
        for box in [[-1,0,80,80], [20,20,10,100], [0,0,500,80]]:
            with self.assertRaises(ValueError): self.store.crop(self.pid, box, 'bad', 'scene')
        with self.assertRaises(ValueError): self.store.get('../escape')

    def test_per_shot_context_uses_local_clock_and_selected_reference_order(self):
        asset = self.prepared()
        self.store.mutate(self.pid,lambda p:p['extraction'].update(props=[{'name':'blue umbrella'}],continuity={'rule':'One handover only.'}))
        ctx = self.store.shot_context(self.pid, 'SH002')
        self.assertEqual(ctx['shot']['duration_s'], 4)
        self.assertEqual(ctx['shot']['local_range_s'], [0,4])
        self.assertEqual(ctx['shot']['global_range_s'], [3,7])
        self.assertEqual(ctx['references'][0]['picture_tag'], '<Picture 1>')
        self.assertEqual(ctx['references'][0]['asset_id'], asset['id'])
        self.assertEqual(ctx['props'],[{'name':'blue umbrella'}])
        self.assertEqual(ctx['continuity'],{'rule':'One handover only.'})

    def test_stale_prompt_and_tampered_media_block_render(self):
        asset = self.prepared(); basis = self.store.basis(self.pid, 'SH001')
        self.store.set_prompt(self.pid, 'SH001', self.sections(), basis)
        self.store.require_ready(self.pid, 'SH001')
        self.store.update_shot(self.pid, 'SH001', {'action': 'Person turns away.'})
        with self.assertRaisesRegex(ValueError, 'stale|current'): self.store.require_ready(self.pid, 'SH001')
        self.store.set_prompt(self.pid, 'SH001', self.sections(), self.store.basis(self.pid,'SH001'))
        Image.new('RGB',(190,170),'red').save(self.store.asset_path(self.pid,asset['id']))
        with self.assertRaisesRegex(ValueError, 'changed|hash'): self.store.require_ready(self.pid, 'SH001')

    def test_wrong_dialogue_and_missing_language_brackets_are_rejected(self):
        self.prepared('Your usual.')
        for speech in ['<d>English Your usual.</d>', '<d>[English] Something else.</d>', '']:
            with self.assertRaises(ValueError):
                self.store.set_prompt(self.pid, 'SH001', self.sections(speech), self.store.basis(self.pid,'SH001'))
        sections = self.sections('<d>[English] Your usual.</d>'); sections['overall_soundscape'] = 'Room tone and one voice.'
        self.store.set_prompt(self.pid, 'SH001', sections, self.store.basis(self.pid,'SH001'))
        self.assertEqual(self.store.require_ready(self.pid,'SH001')['prompt']['sections'], sections)

    def test_shot_export_is_compatible_with_existing_workflow_interface(self):
        from contract import make_shot
        self.prepared(); self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))
        shot=make_shot(json.dumps(self.store.to_workspace(self.pid,'SH001')))
        self.assertTrue(shot['prompt_ready']); self.assertEqual(shot['length'],73)
        self.assertEqual(shot['references'][0]['picture_index'],1)

    def test_revision_conflict_preserves_current_edit(self):
        self.prepared(); revision=self.store.get(self.pid)['revision']
        self.store.update_shot(self.pid,'SH001',{'action':'First edit'},revision)
        with self.assertRaisesRegex(ValueError,'revision|changed'):
            self.store.update_shot(self.pid,'SH001',{'action':'Old browser edit'},revision)
        self.assertEqual(self.store.shot_context(self.pid,'SH001')['shot']['action'],'First edit')


if __name__ == '__main__': unittest.main()
