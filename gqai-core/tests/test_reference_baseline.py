import unittest
from copy import deepcopy
from gqai_core.reference_baseline import compile_reference


class ReferenceBaselineTests(unittest.TestCase):
    def test_standalone_graphic_has_no_spoken_text(self):
        reference,project,asset=self.fixture()
        reference['events'][0]['layers']=[{'type':'decoration','decorations':[
            {'kind':'flame','bbox_norm':[.4,.2,.6,.4],'color':'#FF4400'}]}]
        effect=compile_reference(reference,project,asset)['effects'][0]
        self.assertEqual(effect['effect_id'],'REFERENCE_DECORATION@1')
        self.assertNotIn('text',effect['params'])
    def fixture(self):
        reference = {'complete':True,'events':[{'start_sec':1,'end_sec':2,'layers':[
            {'type':'text','content':'红黄原文','bbox_norm':[.1,.2,.9,.3],
             'style':{'fill':'#ff0000','font_size_norm':.05,'stroke':{'color':'#000000','width_norm':.002},
                 'runs':[{'text':'红','fill':'#ff0000'},{'text':'黄原文','fill':'#ffff00'}]}}]}]}
        project = {'width':360,'height':640,'fps':25,'duration_frames':125,
                   'frame_contract':'zero-based half-open [start, end)'}
        asset = {'uri':'test.mp4','sha256':'a'*64}
        return reference,project,asset

    def test_original_clock_and_colors_no_speech_needed(self):
        reference, project, asset = self.fixture()
        table = compile_reference(reference,project,asset)
        effect = table['effects'][0]
        self.assertEqual(effect['range'],[25,50])
        self.assertEqual(effect['params']['text'],'红黄原文')
        self.assertEqual([r['fill'] for r in effect['params']['runs']],['#ff0000','#ffff00'])
        self.assertEqual(table['subtitles'],[])

    def test_nontext_and_invalid_coordinates_never_silently_disappear(self):
        reference,project,asset = self.fixture()
        for change in ({'type':'graphic'},{'bbox_norm':[.9,0,.1,1]}, {'content':''}):
            changed = deepcopy(reference)
            changed['events'][0]['layers'][0].update(change)
            with self.assertRaises(ValueError):
                compile_reference(changed,project,asset)

    def test_adjacent_same_state_does_not_restart_animation(self):
        reference,project,asset = self.fixture()
        second = deepcopy(reference['events'][0])
        second.update(start_sec=2,end_sec=3)
        reference['events'].append(second)
        table = compile_reference(reference,project,asset)
        self.assertEqual(len(table['effects']),1)
        self.assertEqual(table['effects'][0]['range'],[25,75])
