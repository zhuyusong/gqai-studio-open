import copy
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from gqai_core.contracts import atomic_write_json, load_json
from gqai_core.scheduler import (
    schedule, observations, compile_schedule, timeline_segments, discover_timeline,
)
from gqai_core.voice_bundle import compile_voice_bundle


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.source = {'schema': 'aperture-reference-analysis-1.0', 'complete': True,
            'events': [{'start_sec': 0, 'end_sec': 5, 'layers': [
                {'type': 'text', 'content': '测试文字', 'bbox_norm': [.1, .2, .6, .3]},
                {'type': 'text', 'content': '第二段', 'bbox_norm': [.1, .2, .6, .3]}]}]}
        self.project = {'width': 720, 'height': 1280, 'fps': 25, 'duration_frames': 125,
                        'frame_contract': 'zero-based half-open [start, end)'}
        self.proposal = {'operations': [
            {'index': 0, 'start_sec': 0, 'end_sec': 2, 'animation': 'slide-up', 'color': '#ffffff'},
            {'index': 1, 'start_sec': 2, 'end_sec': 5, 'animation': 'bounce', 'color': '#ffcc00'}]}

    def compile(self, proposal):
        return compile_schedule(observations(self.source), proposal, self.project,
                                {'uri': 'base.mp4', 'sha256': 'a' * 64})

    def test_preserves_source_text_and_frame_boundaries(self):
        original = copy.deepcopy(self.source)
        table = self.compile(self.proposal)
        self.assertEqual(table['effects'][1]['range'], [50, 125])
        self.assertEqual(table['effects'][0]['params']['text'].replace('\n', ''), '测试文字')
        self.assertEqual(table['effects'][0]['params']['position_norm'], [.35, .25])
        self.assertEqual(self.source, original)

    def test_bbox_uses_min_max_coordinates_from_reference_contract(self):
        self.source['events'][0]['layers'][0]['bbox_norm'] = [.2, .75, .8, .85]
        table = self.compile(self.proposal)
        self.assertEqual(table['effects'][0]['params']['position_norm'], [.5, .8])
        self.source['events'][0]['layers'][0]['bbox_norm'] = [.8, .75, .2, .85]
        with self.assertRaisesRegex(ValueError, 'bbox'):
            self.compile(self.proposal)

    def test_rejects_missing_repeated_outside_or_overlapping_operations(self):
        for change in ('missing', 'repeat', 'outside', 'overlap', 'code', 'nan'):
            with self.subTest(change=change):
                proposal = copy.deepcopy(self.proposal)
                if change == 'missing': proposal['operations'].pop()
                if change == 'repeat': proposal['operations'][1]['index'] = 0
                if change == 'outside': proposal['operations'][1]['end_sec'] = 6
                if change == 'overlap': proposal['operations'][1]['start_sec'] = 1
                if change == 'code': proposal['operations'][0]['animation'] = 'exec(shell)'
                if change == 'nan': proposal['operations'][0]['start_sec'] = float('nan')
                with self.assertRaises(ValueError): self.compile(proposal)

    def test_unsupported_layer_is_not_dropped(self):
        self.source['events'][0]['layers'][0]['type'] = 'mask'
        with self.assertRaises(ValueError): observations(self.source)

    def test_transcript_constrains_each_caption_to_its_spoken_segment(self):
        segments = timeline_segments({'schema': 'gqai-text-roughcut-1.0', 'segments': [
            {'start': 0, 'end': 2.5, 'text': '测试文字', 'included': True},
            {'start': 2.5, 'end': 5, 'text': '第二段', 'included': True},
        ]}, 5)
        proposal = copy.deepcopy(self.proposal)
        proposal['operations'][1]['start_sec'] = 2.5
        proposal['operations'][0]['segment_index'] = 0
        proposal['operations'][1]['segment_index'] = 1
        self.compile_with_segments(proposal, segments)
        proposal['operations'][1]['start_sec'] = 2
        with self.assertRaisesRegex(ValueError, '超出口播片段'):
            self.compile_with_segments(proposal, segments)

    def test_transcript_can_correct_approximate_event_end(self):
        self.source['events'][0]['end_sec'] = 4.8
        segments = timeline_segments({'schema': 'gqai-text-roughcut-1.0', 'segments': [
            {'start': 0, 'end': 2.5, 'text': '测试文字', 'included': True},
            {'start': 2.5, 'end': 5, 'text': '第二段', 'included': True},
        ]}, 5)
        proposal = copy.deepcopy(self.proposal)
        proposal['operations'][0]['segment_index'] = 0
        proposal['operations'][1]['segment_index'] = 1
        proposal['operations'][1]['start_sec'] = 2.5
        self.assertEqual(self.compile_with_segments(proposal, segments)['effects'][-1]['range'], [62, 125])

    def compile_with_segments(self, proposal, segments):
        return compile_schedule(observations(self.source), proposal, self.project,
                                {'uri': 'base.mp4', 'sha256': 'a' * 64}, segments)

    def test_fixed_table_bypasses_model_and_preserves_effects(self):
        table = self.compile(self.proposal)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'fixed.json'
            video = root / 'base.mp4'
            video.write_bytes(b'test')
            atomic_write_json(source, table)
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.scheduler.ask_deepseek') as model, \
                 patch('gqai_core.scheduler.preflight', return_value={'status': 'ready'}) as checked:
                report = schedule(source, video, root / 'out.mp4', backend='auto')
            model.assert_not_called()
            checked.assert_called_once_with(
                Path(report['execution_table']), video, root / 'out.mp4', backend='auto')
            self.assertEqual(load_json(Path(report['execution_table'])), table)
            self.assertEqual(load_json(source), table)
            self.assertTrue(report['fixed_table_immutable'])
            self.assertEqual(report['source_kind'], 'fixed-execution-table')

    def test_captioned_reference_requires_explicit_render_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'base.mp4'
            video.write_bytes(b'captioned-reference')
            source = root / 'analysis.json'
            value = copy.deepcopy(self.source)
            from gqai_core.contracts import sha256
            value['source'] = {'sha256': sha256(video)}
            atomic_write_json(source, value)
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.scheduler.video_clock', return_value=self.project), \
                 patch('gqai_core.scheduler.ask_deepseek', return_value=(self.proposal, 'test')), \
                 patch('gqai_core.scheduler.preflight', return_value={'status': 'ready'}), \
                 patch('gqai_core.scheduler.execute') as rendered:
                with self.assertRaisesRegex(ValueError, '拒绝直接渲染'):
                    schedule(source, video, root / 'out.mp4', render=True)
            rendered.assert_not_called()
            reports = list((root / '.gqai-schedules').glob('*/report.json'))
            self.assertEqual(len(reports), 1)
            report = load_json(reports[0])
            self.assertTrue(report['base_matches_reference'])
            self.assertEqual(report['status'], 'failed')

    def test_captioned_reference_can_render_an_explicit_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'base.mp4'
            video.write_bytes(b'captioned-reference')
            source = root / 'analysis.json'
            value = copy.deepcopy(self.source)
            from gqai_core.contracts import sha256
            value['source'] = {'sha256': sha256(video)}
            atomic_write_json(source, value)
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.scheduler.video_clock', return_value=self.project), \
                 patch('gqai_core.scheduler.ask_deepseek', return_value=(self.proposal, 'test')), \
                 patch('gqai_core.scheduler.preflight', return_value={'status': 'ready'}), \
                 patch('gqai_core.scheduler.execute', return_value={'status': 'succeeded'}) as rendered:
                report = schedule(source, video, root / 'out.mp4', render=True,
                                  allow_captioned_reference=True)
            rendered.assert_called_once()
            self.assertEqual(report['status'], 'rendered')

    def test_timeline_discovery_requires_matching_reference_video_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'runtime'
            source = root / 'downloads' / 'reference-analysis.json'
            video = root / 'jobs' / 'sample' / 'source.mp4'
            video.parent.mkdir(parents=True)
            source.parent.mkdir(parents=True)
            timeline = video.parent / 'text-roughcut.json'
            timeline.write_text('{}', encoding='utf-8')
            analysis = {'source': {'sha256': 'a' * 64}}
            self.assertEqual(discover_timeline(source, video, analysis, 'a' * 64), timeline)
            self.assertIsNone(discover_timeline(source, video, analysis, 'b' * 64))

    def test_final_voice_bundle_keeps_caption_clock_and_reference_style(self):
        bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
            'reference': {'video_sha256': 'b' * 64, 'styles': [
                {'id': 'green', 'bbox_norm': [.2, .6, .8, .7], 'fill': '#00ff00',
                 'font_size_norm': .05, 'stroke': {'color': '#000000', 'width_norm': .003}}]},
            'final': {'video': {'uri': 'roughcut.mp4', 'sha256': 'a' * 64,
                                'fps': 25, 'duration_frames': 125},
                      'frame_contract': 'zero-based half-open [start, end)',
                      'speech': [{'id': 'spoken', 'range': [10, 90], 'text': '最终配音'}],
                      'captions': [{'range': [20, 60], 'text': '最终配音',
                                    'speech_id': 'spoken', 'reference_style_id': 'green'}]}}
        original = copy.deepcopy(bundle)
        table = compile_voice_bundle(bundle, self.project,
                                     {'uri': 'base.mp4', 'sha256': 'a' * 64})
        effect = table['effects'][0]
        self.assertEqual(effect['range'], [20, 60])
        self.assertEqual(effect['params']['text'], '最终配音')
        self.assertEqual(effect['params']['color'], '#00ff00')
        self.assertEqual(effect['params']['position_norm'], [.5, .65])
        self.assertEqual(effect['params']['stroke_color'], '#000000')
        self.assertEqual(effect['params']['animation'], 'static')
        self.assertEqual(bundle, original)
        broken = copy.deepcopy(bundle)
        broken['final']['video']['sha256'] = 'c' * 64
        with self.assertRaisesRegex(ValueError, '不匹配'):
            compile_voice_bundle(broken, self.project, {'uri': 'base.mp4', 'sha256': 'a' * 64})
        broken = copy.deepcopy(bundle)
        broken['final']['captions'][0]['range'] = [9, 60]
        with self.assertRaisesRegex(ValueError, '配音语句'):
            compile_voice_bundle(broken, self.project, {'uri': 'base.mp4', 'sha256': 'a' * 64})

    def test_reviewed_rich_text_stays_distinct_from_mimotype_caption(self):
        bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
            'reference': {'video_sha256': 'b' * 64, 'styles': [
                {'id': 'headline', 'bbox_norm': [.2, .14, .8, .2],
                 'fill': '#ffe08a', 'font_size_norm': .05,
                 'runs': [
                     {'text': '同行的', 'fill': '#ffe08a',
                      'stroke': {'color': '#000000', 'width_norm': .004}},
                     {'text': '爆款链接', 'fill': '#ed2449',
                      'stroke': {'color': '#ffffff', 'width_norm': .004}},
                 ]}]},
            'final': {'video': {'uri': 'roughcut.mp4', 'sha256': 'a' * 64,
                                'fps': 25, 'duration_frames': 125},
                      'frame_contract': 'zero-based half-open [start, end)',
                      'speech': [{'id': 's1', 'range': [10, 70], 'text': '同行的爆款链接'}],
                      'captions': [{'range': [10, 60], 'text': '同行的爆款链接',
                                    'speech_id': 's1', 'reference_style_id': 'headline',
                                    'render': False}],
                      'visual_layers': [{'range': [10, 100], 'text': '同行的爆款链接',
                                         'speech_id': 's1',
                                         'reference_style_id': 'headline'}]}}
        table = compile_voice_bundle(bundle, self.project,
                                     {'uri': 'base.mp4', 'sha256': 'a' * 64})
        self.assertEqual(len(table['effects']), 1)
        effect = table['effects'][0]
        self.assertEqual(effect['effect_id'], 'REFERENCE_TEXT@1')
        self.assertEqual(effect['range'], [10, 100])
        self.assertEqual([run['fill'] for run in effect['params']['runs']],
                         ['#ffe08a', '#ed2449'])

    def test_reference_text_shrinks_to_observed_box_for_long_final_copy(self):
        bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
            'reference': {'video_sha256': 'b' * 64, 'styles': [
                {'id': 'emphasis', 'bbox_norm': [.2, .4, .5, .52],
                 'fill': '#ffffff', 'font_size_norm': .09,
                 'stroke': {'color': '#000000', 'width_norm': .006}}]},
            'final': {'video': {'uri': 'roughcut.mp4', 'sha256': 'a' * 64,
                                'fps': 25, 'duration_frames': 125},
                      'frame_contract': 'zero-based half-open [start, end)',
                      'speech': [{'id': 's1', 'range': [0, 100], 'text': '这是很长的最终强调文案'}],
                      'captions': [{'range': [0, 100], 'text': '这是很长的最终强调文案',
                                    'speech_id': 's1', 'reference_style_id': 'emphasis',
                                    'render': False}],
                      'visual_layers': [{'range': [0, 100], 'text': '这是很长的最终强调文案',
                                         'speech_id': 's1',
                                         'reference_style_id': 'emphasis'}]}}
        table = compile_voice_bundle(bundle, self.project,
                                     {'uri': 'base.mp4', 'sha256': 'a' * 64})
        params = table['effects'][0]['params']
        self.assertLess(params['font_size'], round(.09 * self.project['height']))
        self.assertLess(params['runs'][0]['stroke_width_px'], .006 * self.project['height'])
        self.assertLessEqual(params['runs'][0]['stroke_width_px'], params['font_size'] * .045)

    def test_caption_stroke_cannot_consume_fitted_glyph(self):
        bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
            'reference': {'video_sha256': 'b' * 64, 'styles': [
                {'id': 'caption', 'bbox_norm': [.06, .055, .94, .17],
                 'fill': '#ffffff', 'font_size_norm': .06,
                 'stroke': {'color': '#000000', 'width_norm': .02}}]},
            'final': {'video': {'uri': 'roughcut.mp4', 'sha256': 'a' * 64,
                                'fps': 25, 'duration_frames': 125},
                      'frame_contract': 'zero-based half-open [start, end)',
                      'speech': [{'id': 's1', 'range': [0, 100], 'text': '并且用AI去'}],
                      'captions': [{'range': [0, 100], 'text': '并且用AI去',
                                    'speech_id': 's1', 'reference_style_id': 'caption'}]}}
        table = compile_voice_bundle(bundle, self.project,
                                     {'uri': 'base.mp4', 'sha256': 'a' * 64})
        params = table['effects'][0]['params']
        self.assertLessEqual(params['stroke_width_px'], params['font_size'] * .045)

    def test_final_voice_bundle_routes_without_deepseek(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'roughcut.mp4'
            video.write_bytes(b'final-video')
            from gqai_core.contracts import sha256
            bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
                'reference': {'video_sha256': 'b' * 64, 'styles': [
                    {'id': 'top', 'bbox_norm': [.2, .05, .8, .12],
                     'fill': '#ffffff', 'font_size_norm': .05}]},
                'final': {'video': {'uri': 'roughcut.mp4', 'sha256': sha256(video),
                                    'fps': 25, 'duration_frames': 125},
                          'frame_contract': 'zero-based half-open [start, end)',
                          'speech': [{'id': 's1', 'range': [1, 110], 'text': '测试最终配音'}],
                          'captions': [{'range': [5, 100], 'text': '很长的一段最终配音字幕要留在画面里',
                                        'speech_id': 's1', 'reference_style_id': 'top'}]}}
            source = root / 'bundle.json'
            atomic_write_json(source, bundle)
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.scheduler.video_clock', return_value=self.project), \
                 patch('gqai_core.scheduler.ask_deepseek') as model, \
                 patch('gqai_core.scheduler.preflight', return_value={'status': 'ready'}):
                report = schedule(source, video, root / 'out.mp4')
            model.assert_not_called()
            self.assertEqual(report['source_kind'], 'reference-voice-bundle')
            params = load_json(Path(report['execution_table']))['effects'][0]['params']
            self.assertLess(params['font_size'], 64)
            self.assertGreater(params['position_norm'][1], .05)

    def test_partial_visual_review_refuses_full_render(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'roughcut.mp4'
            video.write_bytes(b'final-video')
            source = root / 'bundle.json'
            atomic_write_json(source, {
                'schema': 'gqai-reference-voice-bundle-1.0',
                'review': {'status': 'partial-not-approved-for-full-render'},
            })
            with patch.dict('os.environ', {'GQAI_WORKSPACE_ROOT': directory}), \
                 patch('gqai_core.scheduler.execute') as rendered:
                with self.assertRaisesRegex(ValueError, '拒绝渲染全片'):
                    schedule(source, video, root / 'output.mp4', render=True)
            rendered.assert_not_called()
