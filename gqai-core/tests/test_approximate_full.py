from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from gqai_core import approximate_full as full
from gqai_core.contracts import atomic_write_json, sha256


class ApproximateFullTests(unittest.TestCase):
    def test_full_uses_target_clock_and_does_not_crop_or_require_qa(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            source,target,analysis=root/'ref.mp4',root/'target.mp4',root/'analysis.json'
            source.write_bytes(b'reference')
            target.write_bytes(b'target')
            atomic_write_json(analysis,{'complete':True,'source':{'sha256':sha256(source)},
                'timing_origin':'final_asr','target_video_sha256':sha256(target)})
            project={'width':1080,'height':1920,'fps':30,'duration_frames':984}
            def render(table,video,output,**kwargs):
                self.assertEqual(video,target)
                output.write_bytes(b'rendered')
            with patch.object(full,'workspace_root',return_value=root), \
                 patch.object(full,'resolve_in_workspace',side_effect=lambda p,**kwargs:Path(p)), \
                 patch.object(full,'video_clock',return_value=project), \
                 patch.object(full,'compile_reference',return_value={'effects':[{}]}) as compile, \
                 patch.object(full,'execute',side_effect=render) as execute:
                result=full.run(analysis,source,target,root/'result')
                self.assertEqual(result['status'],'draft_ready')
                self.assertEqual(result['duration_frames'],984)
                self.assertEqual(compile.call_args.args[1],project)
                self.assertFalse(result['accepted'])
                execute.assert_called_once()
                atomic_write_json(analysis,{'complete':True,'scope':'preview-only','source':{'sha256':sha256(source)}})
                rejected=full.run(analysis,source,target,root/'rejected')
                self.assertEqual(rejected['status'],'failed')
                execute.assert_called_once()
