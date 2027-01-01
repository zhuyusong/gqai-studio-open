"""Opt-in real encoder/browser smoke; never calls a paid service."""
import os
from pathlib import Path
import subprocess
import unittest
import uuid
from unittest.mock import patch

from gqai_core.contracts import atomic_write_json, sha256
from gqai_core.reproduction import reproduce
from gqai_core.visual_qa import _frames, audio_check


@unittest.skipUnless(os.environ.get('GQAI_RENDER_SMOKE') == '1', 'real browser render opt-in')
class ReproductionRenderTests(unittest.TestCase):
    def test_program_renders_color_preview_and_keeps_full_output_blocked(self):
        root = Path.cwd().resolve()
        directory = root/'runtime'/f'automatic-smoke-{uuid.uuid4().hex[:12]}'
        directory.mkdir(parents=True)
        video = directory/'base.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-n', '-f', 'lavfi',
                        '-i', 'color=c=0x203040:s=360x640:r=30:d=5', '-f', 'lavfi',
                        '-i', 'sine=frequency=440:sample_rate=48000:duration=5',
                        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(video)],
                       check=True, capture_output=True)
        bundle = {'schema': 'gqai-reference-voice-bundle-1.0',
            'reference': {'video_sha256': sha256(video), 'styles': [{
                'id': 'mixed', 'bbox_norm': [.1,.2,.9,.35], 'fill': '#ff0000',
                'font_size_norm': .08, 'glow': {'color': '#ffff00', 'blur_norm': .003},
                'decorations': [{'kind': 'badge', 'bbox_norm': [.1,.5,.3,.65],
                                 'color': '#00ff00', 'label': '01'},
                                {'kind': 'rays', 'bbox_norm': [.55,.5,.9,.7], 'color': '#00ffff'}],
                'animation': {'name': 'pop', 'duration_ms': 300},
                'runs': [{'text': '自动', 'fill': '#ff0000', 'stroke': {'color': '#ffffff', 'width_norm': .003}},
                         {'text': '测试', 'fill': '#ffff00', 'stroke': {'color': '#000000', 'width_norm': .003}}]}]},
            'final': {'video': {'uri': 'roughcut.mp4', 'sha256': sha256(video), 'fps': 30, 'duration_frames': 150},
                      'frame_contract': 'zero-based half-open [start, end)',
                      'speech': [{'id': 's1', 'range': [0,150], 'text': '自动测试'}],
                      'captions': [{'range': [0,150], 'text': '自动测试', 'speech_id': 's1',
                                    'reference_style_id': 'mixed', 'render': False}],
                      'visual_layers': [{'range': [0,150], 'text': '自动测试', 'speech_id': 's1',
                                         'reference_style_id': 'mixed'}]}}
        source = directory/'bundle.json'
        atomic_write_json(source, bundle)
        with patch.dict(os.environ, {'GQAI_WORKSPACE_ROOT': str(root)}):
            report = reproduce(source, video, directory/'full.mp4')
        self.assertEqual(report['status'], 'verification_required')
        self.assertFalse((directory/'full.mp4').exists())
        preview = Path(report['preview'])
        pixels = _frames(preview, {45})[45].crop((36,128,324,224)).getdata()
        self.assertGreater(sum(r > 170 and g < 110 and b < 110 for r,g,b in pixels), 100)
        self.assertGreater(sum(r > 170 and g > 170 and b < 110 for r,g,b in pixels), 100)
        badge = _frames(preview, {45})[45].crop((36,320,108,416)).getdata()
        self.assertGreater(sum(g > 160 and r < 100 and b < 100 for r,g,b in badge), 100)
        self.assertTrue(audio_check(preview.parent/'preview-base.mp4', preview)['passed'])
        print(f'REAL_RENDER_REPORT={report["report_path"]}', flush=True)
