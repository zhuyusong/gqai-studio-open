import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gqai_core.contracts import atomic_write_json, sha256
from gqai_core.reproduction import preview_interval, crop_table, reproduce, validate_qa, CHECKS


class ReproductionTests(unittest.TestCase):
    def table(self):
        return {'schema': 'gqai-execution-table-1.0', 'project': {
            'width': 720, 'height': 1280, 'fps': 30, 'duration_frames': 300,
            'frame_contract': 'zero-based half-open [start, end)'},
            'assets': {'base_video': {'uri': 'base.mp4', 'sha256': 'a'*64}},
            'effects': [{'effect_id': 'REFERENCE_TEXT@1', 'range': [30, 240],
                'params': {'text': '红黄', 'font_size': 64, 'bbox_norm': [.1,.1,.9,.2],
                    'runs': [{'text': '红', 'fill': '#ff0000', 'stroke_color': '#000000', 'stroke_width_px': 2},
                             {'text': '黄', 'fill': '#ffff00', 'stroke_color': '#000000', 'stroke_width_px': 2}],
                    'animation': 'slide-up', 'duration_ms': 200}}],
            'subtitles': [], 'audio': {'sfx_events': []}}

    def test_preview_is_effect_rich_and_independent(self):
        table = self.table()
        original = copy.deepcopy(table)
        self.assertEqual(preview_interval(table), (30, 180))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'preview.mp4'
            video.write_bytes(b'preview')
            cropped = crop_table(table, 60, 210, video, root)
            self.assertEqual(cropped['effects'][0]['range'], [0, 150])
            self.assertEqual(cropped['effects'][0]['params']['elapsed_offset_ms'], 1000)
            self.assertEqual(table, original)

    def test_preview_never_starts_inside_uncroppable_caption_animation(self):
        table = self.table()
        table['effects'].extend([
            {'effect_id':'MIMOTYPE_TEXT@1','range':[20,100],
             'params':{'text':'caption','animation':'static'}},
            {'effect_id':'REFERENCE_TEXT@1','range':[50,260],
             'params':{'text':'rich','runs':[{'fill':'#ff0000'}], 'animation':'pop'}},
        ])
        start, _ = preview_interval(table)
        self.assertNotEqual(start, 50)
        self.assertFalse(any(effect['effect_id'] == 'MIMOTYPE_TEXT@1'
            and effect['range'][0] < start < effect['range'][1] for effect in table['effects']))

    def test_stale_or_partial_qa_never_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            preview, table = Path(directory)/'v.mp4', Path(directory)/'t.json'
            preview.write_bytes(b'v')
            table.write_bytes(b't')
            qa = {'preview_sha256': sha256(preview), 'table_sha256': sha256(table),
                  'reference_compared': True,
                  'checks': {name: {'passed': True, 'evidence': 'frame comparison'} for name in CHECKS}}
            self.assertEqual(validate_qa(qa, preview, table), [])
            qa['checks']['color']['passed'] = 'true'
            self.assertTrue(validate_qa(qa, preview, table))
            qa['checks']['color']['passed'] = True
            preview.write_bytes(b'different video')
            self.assertTrue(validate_qa(qa, preview, table))

    def test_no_verifier_or_failed_verifier_never_renders_full(self):
        for verifier in (None, lambda context: {'checks': {}}):
            with self.subTest(verifier=verifier), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, video, output = root/'bundle.json', root/'video.mp4', root/'full.mp4'
                video.write_bytes(b'base')
                atomic_write_json(source, {'schema': 'gqai-reference-voice-bundle-1.0', 'reference': {}})
                table_path = root/'table.json'
                atomic_write_json(table_path, self.table())
                def ffmpeg(args, **kwargs):
                    Path(args[-1]).write_bytes(b'clip')
                def renderer(table, base, destination, **kwargs):
                    destination.write_bytes(b'preview')
                    return {'status': 'rendered'}
                with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                     patch('gqai_core.reproduction.schedule', return_value={'execution_table': str(table_path)}), \
                     patch('gqai_core.reproduction.subprocess.run', side_effect=ffmpeg), \
                     patch('gqai_core.reproduction.video_clock', return_value={'duration_frames': 150}), \
                     patch('gqai_core.reproduction.execute', side_effect=renderer) as execute:
                    result = reproduce(source, video, output, verifier=verifier)
                self.assertEqual(execute.call_count, 1)
                self.assertFalse(output.exists())
                self.assertTrue(Path(result['preview']).exists())
                self.assertIn(result['status'], ('verification_required', 'verification_failed'))

    def test_passed_verifier_allows_full_render(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, video, output = root/'bundle.json', root/'video.mp4', root/'full.mp4'
            video.write_bytes(b'base')
            atomic_write_json(source, {'schema': 'gqai-reference-voice-bundle-1.0', 'reference': {}})
            table_path = root/'table.json'
            atomic_write_json(table_path, self.table())
            def ffmpeg(args, **kwargs): Path(args[-1]).write_bytes(b'clip')
            def renderer(table, base, destination, **kwargs):
                destination.write_bytes(b'render')
                return {'status': 'rendered'}
            def verify(context):
                return {'preview_sha256': sha256(Path(context['preview'])),
                        'table_sha256': sha256(Path(context['table'])), 'reference_compared': True,
                        'checks': {name: {'passed': True, 'evidence': 'test fixture'} for name in CHECKS}}
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.reproduction.schedule', return_value={'execution_table': str(table_path)}), \
                 patch('gqai_core.reproduction.subprocess.run', side_effect=ffmpeg), \
                 patch('gqai_core.reproduction.video_clock', return_value={'duration_frames': 150}), \
                 patch('gqai_core.reproduction.execute', side_effect=renderer) as execute:
                result = reproduce(source, video, output, verifier=verify)
            self.assertEqual(execute.call_count, 2)
            self.assertEqual(result['status'], 'rendered')
            self.assertTrue(output.exists())


if __name__ == '__main__':
    unittest.main()
