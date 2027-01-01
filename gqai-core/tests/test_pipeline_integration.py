"""Public adapter and picture-program paths must run the shared image graph."""
from copy import deepcopy
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from PIL import Image

from gqai_core.backends.hyperframes.adapter import to_hyperframes_plan
from gqai_core.backends.hyperframes.backend import HyperFramesBackend
from gqai_core.contracts import sha256
from gqai_core.execution_program import PictureProgram, validate
from gqai_core.errors import CoreError


def graph():
    return {'nodes': [
        {'id': 'source', 'op': 'source', 'source': 'base_video'},
        {'id': 'adjust', 'op': 'filter', 'input': 'source', 'filter': 'adjustment',
         'keyframes': {'saturation': [{'frame': 0, 'value': 0}, {'frame': 9, 'value': 1}]}},
    ], 'output': 'adjust'}


def table(video, other):
    return {'schema': 'gqai-execution-table-1.0', 'project': {
        'width': 64, 'height': 48, 'fps': 10, 'duration_frames': 10,
        'frame_contract': 'zero-based half-open [start, end)'},
        'assets': {key: {'uri': path.name, 'sha256': sha256(path)}
                   for key, path in [('base_video', video), ('second', other)]},
        'effects': [], 'subtitles': [], 'audio': {'sfx_events': []}}


class PipelinePublicAdapterTests(unittest.TestCase):
    def test_legacy_interfaces_bind_real_sources_and_parameter_tracks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base, other = root/'base.mp4', root/'other.mp4'
            base.write_bytes(b'base'); other.write_bytes(b'other')
            request = table(base, other)
            request['effects'] = [
                {'effect_id': 'PIXI_FILTER@1', 'range': [0, 10], 'params': {
                    'filter': 'adjustment', 'mask_source': 'second',
                    'keyframes': {'saturation': [{'frame': 0, 'value': 0}, {'frame': 9, 'value': 1}]}}},
                {'effect_id': 'GL_TRANSITION@1', 'range': [0, 10], 'params': {
                    'name': 'fade', 'from_source': 'base_video', 'to_source': 'second'}},
                {'effect_id': 'IMAGE_PIPELINE@1', 'range': [0, 10], 'params': graph()},
            ]
            plan = to_hyperframes_plan(request, base, root, HyperFramesBackend._runtime_root())
            self.assertEqual(request['effects'][0]['params']['filter'], 'adjustment')
            self.assertNotIn('pipeline', request['effects'][0]['params'])
            nodes = plan['effects'][0]['params']['pipeline']['nodes']
            self.assertEqual([node['op'] for node in nodes], ['source', 'filter', 'source', 'mask', 'blend'])
            transition = plan['effects'][1]['params']['pipeline']['nodes']
            self.assertEqual([node.get('source') for node in transition[:2]], ['base_video', 'second'])
            self.assertIn('glsl', transition[-1]['transition'])
            request['effects'][1]['params']['to_source'] = 'missing'
            with self.assertRaises(CoreError):
                to_hyperframes_plan(request, base, root, HyperFramesBackend._runtime_root())

    def test_picture_pipeline_reserves_inputs_and_matches_frame_clock(self):
        program = {'schema': 'gqai-picture-program-1.0', 'renderer': 'image-pipeline-v1',
                   'data': {'pipeline': graph(), 'duration_frames': 10}}
        validate(program, frames=10)
        with self.assertRaises(ValueError): validate(program, frames=11)
        bad = deepcopy(program); bad['data']['pipeline']['nodes'][0]['source_start_frame'] = 2
        with self.assertRaisesRegex(ValueError, '偏移'): validate(bad)
        bad = deepcopy(program); bad['data']['pipeline']['nodes'][0]['source'] = 'subject'
        with self.assertRaisesRegex(ValueError, 'requires_subject'): validate(bad)

    def test_picture_renderer_runs_same_graph_and_can_seek_backwards(self):
        browser = os.environ.get('GQAI_EXECUTION_BROWSER')
        if not browser or not Path(browser).is_file() or not (os.environ.get('GQAI_NODE') or shutil.which('node')):
            self.skipTest('local Node and Chromium required')
        program = {'schema': 'gqai-picture-program-1.0', 'renderer': 'image-pipeline-v1',
                   'data': {'pipeline': graph(), 'duration_frames': 10}}
        source = Image.new('RGB', (64, 48), (220, 30, 20))
        captions = Image.new('RGBA', source.size, (0, 0, 0, 0))
        runner = PictureProgram(program, 64, 48, 10)
        try:
            gray = runner.draw(source, source, captions, None, 0)
            color = runner.draw(source, source, captions, None, 9)
            back = runner.draw(source, source, captions, None, 0)
            r, g, b = gray.getpixel((32, 24))
            self.assertLess(max(r, g, b) - min(r, g, b), 3)
            self.assertGreater(color.getpixel((32, 24))[0] - color.getpixel((32, 24))[1], 150)
            self.assertEqual(gray.tobytes(), back.tobytes())
        finally:
            runner.close()

    def test_picture_pipeline_replaces_original_when_output_has_alpha(self):
        browser = os.environ.get('GQAI_EXECUTION_BROWSER')
        if not browser or not Path(browser).is_file() or not (os.environ.get('GQAI_NODE') or shutil.which('node')):
            self.skipTest('local Node and Chromium required')
        program = {'schema': 'gqai-picture-program-1.0', 'renderer': 'image-pipeline-v1',
                   'data': {'duration_frames': 1, 'pipeline': {'nodes': [
                       {'id': 'out', 'op': 'solid', 'color': [0, 0, 0, 0]}], 'output': 'out'}}}
        source = Image.new('RGB', (64, 48), (220, 30, 20))
        captions = Image.new('RGBA', source.size, (0, 0, 0, 0))
        runner = PictureProgram(program, 64, 48, 10)
        try:
            result = runner.draw(source, source, captions, None, 0)
            self.assertEqual(result.getpixel((32, 24)), (0, 0, 0))
        finally:
            runner.close()


if __name__ == '__main__': unittest.main()
