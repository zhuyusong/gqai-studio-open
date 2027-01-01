from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from gqai_roughcut import feed_mix as mix, feed_mix_api, material_library, webapp
from gqai_roughcut.media import atomic_json, probe


class FeedMixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pool = []
        for index, color in enumerate(['red', 'blue', 'green', 'yellow']):
            source = self.root / f'{index}.mp4'
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                            '-i', f'color=c={color}:s=160x240:d=5:r=30',
                            '-f', 'lavfi', '-i', f'sine=frequency={300+index*200}:duration=5',
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source)],
                           check=True, capture_output=True)
            self.pool.append(material_library.add(self.root, source, f'素材{index}.mp4', media=probe(source)))
        self.settings = feed_mix_api.PlanInput(material_ids=[a['id'] for a in self.pool],
            duration=4, clip_duration=1, count=2, seed=42, max_source_ratio=.5,
            titles=['测试标题甲', '测试标题乙'], captions=['第一句字幕', '第二句字幕']).model_dump()

    def test_groups_determinism_limits_and_historical_interval_reuse(self):
        mix.set_group(self.root, self.pool[0]['id'], 'hook')
        mix.set_group(self.root, self.pool[3]['id'], 'cta')
        before = {p['id']: p['path'].read_bytes() for p in self.pool}
        first = mix.create_plan(self.root, self.settings)
        second = mix.create_plan(self.root, self.settings)
        self.assertEqual([i['clips'] for i in first['items']], [i['clips'] for i in second['items']])
        for item in first['items']:
            self.assertEqual(item['clips'][0]['group'], 'hook')
            self.assertEqual(item['clips'][-1]['group'], 'cta')
            self.assertAlmostEqual(sum(c['duration'] for c in item['clips']), 4)
            self.assertLess(item['source_overlap'], .85)
        item = first['items'][0]
        self.assertAlmostEqual(mix.timeline_similarity(item, {'clips':list(reversed(item['clips']))}), 1)
        first['items'][0]['status'] = 'ready'
        atomic_json(mix.batch_path(self.root, first['id']), first)
        third = mix.create_plan(self.root, self.settings)
        self.assertLess(mix.timeline_similarity(third['items'][0], item), .85)
        self.assertEqual(before, {p['id']: p['path'].read_bytes() for p in self.pool})
        with self.assertRaises(mix.MixError):
            mix.create_plan(self.root, {**self.settings, 'material_ids':[self.pool[0]['id']]})
        with self.assertRaises(mix.MixError):
            mix.batch_path(self.root, '../escape')

    def test_real_render_chinese_captions_bgm_visual_dedup_and_resume(self):
        audio = self.root / 'bgm.wav'
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                        '-i', 'sine=frequency=660:duration=2', str(audio)], check=True, capture_output=True)
        bgm = material_library.add(self.root, audio, '音乐.wav', media=probe(audio))
        value = mix.create_plan(self.root, {**self.settings, 'bgm_id':bgm['id'], 'keep_audio':True})
        cancel = threading.Event()
        mix.render_batch(self.root, value['id'], cancel)
        result = mix.load(mix.batch_path(self.root, value['id']))
        self.assertEqual(result['status'], 'completed', result)
        for item in result['items']:
            info = probe(mix.batch_path(self.root, value['id']).parent / item['file'])
            self.assertEqual((info['width'],info['height']), (720,1280))
            self.assertAlmostEqual(info['duration_seconds'],4,delta=.15)
            self.assertTrue(info['has_audio'])
            self.assertEqual(mix.visual_similarity(item['visual_signature'],item['visual_signature']),1)
        self.assertNotIn('visual_signature', mix.public_batch(result)['items'][0])
        first_bytes = (mix.batch_path(self.root, value['id']).parent / result['items'][0]['file']).read_bytes()
        with patch.object(mix,'render_item') as renderer:
            mix.render_batch(self.root, value['id'], cancel)
            renderer.assert_not_called()
        self.assertEqual((mix.batch_path(self.root, value['id']).parent / result['items'][0]['file']).read_bytes(),first_bytes)
        duplicate = mix.create_plan(self.root, {**self.settings,'count':1})
        original = result['items'][0]
        def repeated(root, folder, item, settings, cancel, progress):
            path = folder / (item['id'] + '.mp4')
            path.write_bytes(first_bytes)
            return path, original['visual_signature']
        with patch.object(mix,'render_item',side_effect=repeated):
            mix.render_batch(self.root,duplicate['id'],cancel)
        failed = mix.load(mix.batch_path(self.root,duplicate['id']))
        self.assertEqual(failed['status'],'partial')
        self.assertEqual(failed['items'][0]['status'],'failed')
        self.assertIn('过于相似',failed['items'][0]['error'])

    def test_api_origin_validation_interruption_and_cancellation(self):
        with patch.object(webapp,'RUNTIME_ROOT',self.root):
            client = TestClient(webapp.app,base_url='http://127.0.0.1')
            headers = {'Origin':'http://127.0.0.1'}
            self.assertEqual(client.post('/api/feed-mix/plans',json=self.settings).status_code,403)
            response = client.post('/api/feed-mix/plans',json=self.settings,headers=headers)
            self.assertEqual(response.status_code,200,response.text)
            identity = response.json()['id']
            path = mix.batch_path(self.root,identity)
            value = mix.load(path); value['status']='rendering'; atomic_json(path,value)
            self.assertEqual(client.get('/api/feed-mix/batches/' + identity).json()['status'],'interrupted')
            self.assertEqual(client.get(f'/api/feed-mix/batches/{identity}/videos/not-ready').status_code,404)
            event = threading.Event()
            with patch.dict(mix.ACTIVE,{str(self.root.resolve()):(identity,event)}):
                self.assertEqual(client.post(f'/api/feed-mix/batches/{identity}/cancel',headers=headers).status_code,200)
                self.assertTrue(event.is_set())
                self.assertEqual(client.post(f'/api/feed-mix/batches/{identity}/render',headers=headers).status_code,409)
            cancel = threading.Event(); cancel.set()
            mix.render_batch(self.root,identity,cancel)
            self.assertEqual(mix.load(path)['status'],'cancelled')
            invalid = {**self.settings,'duration':float('inf')}
            with self.assertRaises(ValueError):
                feed_mix_api.PlanInput(**invalid)


if __name__ == '__main__':
    unittest.main()
