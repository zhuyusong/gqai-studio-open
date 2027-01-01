from pathlib import Path
from unittest.mock import patch
import unittest
from PIL import Image
from gqai_core.color_guard import compare


class ColorGuardTests(unittest.TestCase):
    def test_missing_red_fails_and_matching_color_does_not(self):
        table={'project':{'fps':25},'effects':[{'effect_id':'REFERENCE_TEXT@1','range':[0,1],
            'params':{'bbox_norm':[0,0,1,1]}}]}
        red=Image.new('RGB',(360,640),'red')
        yellow=Image.new('RGB',(360,640),'yellow')
        with patch('gqai_core.color_guard._frames',side_effect=[{0:red},{0:yellow}]):
            value=compare(Path('ref'),Path('result'),table)
            self.assertFalse(value['passed'])
            self.assertEqual(value['failures'][0]['color'],'red')
        with patch('gqai_core.color_guard._frames',side_effect=[{0:red},{0:red}]):
            self.assertTrue(compare(Path('ref'),Path('result'),table)['passed'])
