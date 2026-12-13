import json
from pathlib import Path
import sys,tempfile,unittest
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from storyboard_store import StoryboardStore
from contract import make_shot


class MultiViewReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);source=root/'sheet.png'
        Image.new('RGB',(600,300),'#667788').save(source)
        self.store=StoryboardStore(root/'state',root/'input')
        self.pid=self.store.create(source)['id']
        self.asset=self.store.crop(self.pid,[0,0,600,300],'Tao views','character')
        self.metadata={'character_name':'Tao','reference_kind':'multi_view','views':['front','side','back']}

    def plan(self):
        return {'project':{'title':'Reference test'},'cast':[{'name':'Tao'}],'scene':{},'props':[],
                'camera_audit':{},'continuity':{},'shots':[{'number':1,'start_s':0,'end_s':3,
                'framing':'wide','camera':'locked','action':'Tao waits in his charcoal coat.','dialogue':'','sound':'room tone'}]}

    def sections(self):
        return {'subject_definitions':'<Picture 1> defines Tao.','summary':'Tao waits.',
                'retention_analysis':'Keep the charcoal coat from the shot plan.',
                'detailed_description':'[Shot 1: 0-3 seconds] Tao waits. No dialogue.',
                'overall_soundscape':'No dialogue. Quiet room tone.','non_diegetic_music':'N/A'}

    def prepared(self):
        self.store.update_asset(self.pid,self.asset['id'],self.metadata)
        self.store.save_plan(self.pid,self.plan(),{'1':[self.asset['id']]})
        self.store.set_prompt(self.pid,'SH001',self.sections(),self.store.basis(self.pid,'SH001'))

    def test_three_views_remain_one_character_asset_in_h3_snapshot(self):
        self.prepared()
        project=self.store.get(self.pid)
        self.assertEqual(len(project['extraction']['cast']),1)
        self.assertEqual(len(project['assets']),1)
        self.assertEqual(project['assets'][0]['views'],['front','side','back'])
        context=self.store.shot_context(self.pid,'SH001')
        self.assertEqual(context['references'][0]['character_name'],'Tao')
        self.assertIn('ONE character',context['references'][0]['binding_notes'])
        frozen=self.store.to_workspace(self.pid,'SH001')
        encoded=make_shot(json.dumps(frozen))
        self.assertEqual(len(encoded['references']),1)
        self.assertEqual(encoded['references'][0]['image'],project['assets'][0]['image'])
        self.assertIn('ONE character',encoded['references'][0]['binding_notes'])
        self.assertIn('explicit wardrobe',frozen['shots'][0]['prompt_sections']['subject_definitions'])

    def test_unknown_character_binding_is_rejected_before_plan_is_saved(self):
        self.store.update_asset(self.pid,self.asset['id'],{**self.metadata,'character_name':'Unknown actor'})
        with self.assertRaisesRegex(ValueError,'cast|character'):
            self.store.save_plan(self.pid,self.plan(),{'1':[self.asset['id']]})
        self.assertEqual(self.store.get(self.pid)['shots'],[])

    def test_view_metadata_requires_distinct_angles_and_a_character_owner(self):
        for bad in [dict(self.metadata,views=['front']),dict(self.metadata,views=['front','front']),
                    dict(self.metadata,character_name='')]:
            with self.subTest(metadata=bad):
                with self.assertRaisesRegex(ValueError,'view|character|Character'):
                    self.store.update_asset(self.pid,self.asset['id'],bad)

    def test_changing_view_binding_invalidates_the_written_prompt(self):
        self.prepared()
        self.store.update_asset(self.pid,self.asset['id'],{'views':['front','back']})
        with self.assertRaisesRegex(ValueError,'stale'):
            self.store.require_ready(self.pid,'SH001')

    def test_enhanced_reference_keeps_the_same_character_group(self):
        from storyboard_keyframes import freeze_keyframe,import_keyframe,select_keyframe
        self.prepared()
        snapshot=freeze_keyframe(self.store,self.pid,self.asset['id'],instructions='Preserve all three views.',width=640,height=320)
        enhanced=import_keyframe(self.store,snapshot,Image.new('RGB',(640,320),'#667788'))
        self.assertEqual(enhanced['character_name'],'Tao')
        self.assertEqual(enhanced['reference_kind'],'multi_view')
        self.assertEqual(enhanced['views'],['front','side','back'])
        select_keyframe(self.store,self.pid,'SH001',self.asset['id'],enhanced['id'])
        self.assertIn('ONE character',self.store.shot_context(self.pid,'SH001')['references'][0]['binding_notes'])

    def test_manual_owner_typo_is_rejected_without_breaking_the_saved_project(self):
        self.prepared()
        with self.assertRaisesRegex(ValueError,'cast|character'):
            self.store.update_asset(self.pid,self.asset['id'],{'character_name':'Unknown actor'})
        self.assertEqual(self.store.get(self.pid)['assets'][0]['character_name'],'Tao')
        self.store.require_ready(self.pid,'SH001')

if __name__=='__main__':unittest.main()
