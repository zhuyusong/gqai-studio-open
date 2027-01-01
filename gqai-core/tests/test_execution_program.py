"""Real asset decoding must follow project frames and retain picture geometry."""
import os
import base64
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from queue import Empty

from PIL import Image

from gqai_core.commercial_render import _tool
from gqai_core.contracts import sha256
from gqai_core.execution_program import (PictureProgram, LocalExecutionResourceError,
    REQUEST_TIMEOUT_SECONDS, _VideoAsset, _word_snapshot, check, png, validate)
from gqai_core.errors import CoreError


class ExecutionWordContractTests(unittest.TestCase):
    def fake_runner(self, response=None):
        runner=PictureProgram.__new__(PictureProgram)
        runner.process=Mock()
        runner.process.poll.return_value=None
        runner.responses=Mock()
        if response is not None:
            runner.responses.get.return_value=json.dumps(response)
        return runner

    def test_local_phase_timeout_stops_runner_without_replaying_request(self):
        for phase,deadline in [('prepare',30000),('draw',5000),('capture',30000)]:
            runner=self.fake_runner({'error':'bounded wait','code':'picture_local_timeout',
                'phase':phase,'frame':7,'deadline_ms':deadline})
            with self.subTest(phase=phase):
                with self.assertRaises(LocalExecutionResourceError) as raised:
                    runner.request({'frame':7})
                self.assertEqual(raised.exception.details,dict(code='picture_local_timeout',
                    phase=phase,frame=7,deadline_ms=deadline))
                runner.process.kill.assert_called_once()
                with self.assertRaises(LocalExecutionResourceError):
                    runner.request({'frame':8})
                runner.process.stdin.write.assert_called_once()

    def test_transport_timeout_is_bounded_and_program_exception_stays_value_error(self):
        runner=self.fake_runner()
        runner.responses.get.side_effect=Empty()
        with self.assertRaises(LocalExecutionResourceError) as raised:
            runner.request({'frame':9})
        self.assertEqual(raised.exception.phase,'transport')
        runner.responses.get.assert_called_once_with(timeout=REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(raised.exception.deadline_ms,75000)
        runner=self.fake_runner({'error':'Runtime check frame 9: bad variable',
            'code':'picture_program_error','phase':'draw','frame':9,'deadline_ms':5000})
        with self.assertRaises(ValueError) as raised:
            runner.request({'frame':9})
        self.assertNotIsInstance(raised.exception,LocalExecutionResourceError)

    def test_local_png_transport_preserves_rgb_and_transparent_pixel_bytes(self):
        for mode,channels in [('RGB',3),('RGBA',4)]:
            raw=bytes((pixel*37+channel*83)%256
                for pixel in range(37*29) for channel in range(channels))
            source=Image.frombytes(mode,(37,29),raw)
            if mode=='RGBA':
                source.putpixel((0,0),(211,49,177,0))
                source.putpixel((1,0),(92,172,33,127))
            before=source.tobytes()
            payload=base64.b64decode(png(source),validate=True)
            with self.subTest(mode=mode),Image.open(BytesIO(payload)) as decoded:
                self.assertEqual(decoded.format,'PNG')
                self.assertEqual(decoded.mode,source.mode)
                self.assertEqual(decoded.size,source.size)
                self.assertEqual(decoded.tobytes(),before)
            self.assertEqual(source.tobytes(),before)

    def test_asset_geometry_requires_explicit_natural_value(self):
        legacy = {'schema': 'gqai-picture-program-1.0', 'code': 'return;'}
        self.assertNotIn('asset_geometry', validate(legacy))
        self.assertEqual(validate(dict(legacy, asset_geometry='natural'))['asset_geometry'], 'natural')
        for value in ('legacy', '', None, True, {}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'asset_geometry'):
                validate(dict(legacy, asset_geometry=value))

    def test_snapshot_keeps_canonical_float_clock_and_optional_id(self):
        words = [{'text': '保留', 'start_ms': 250.5, 'end_ms': 700, 'id': 'word-1'}]
        snapshot = _word_snapshot(words)
        self.assertEqual(snapshot, words)
        words[0]['text'] = '改字'
        self.assertEqual(snapshot[0]['text'], '保留')
        self.assertEqual(_word_snapshot(None), [])

    def test_invalid_or_overlapping_clock_is_rejected(self):
        for words in ({}, [{'text':'保留','start_ms':False,'end_ms':100}],
                      [{'text':'保留','start_ms':0,'end_ms':float('nan')}],
                      [{'text':'保留','start_ms':20,'end_ms':20}],
                      [{'text':'甲','start_ms':0,'end_ms':100},
                       {'text':'乙','start_ms':90,'end_ms':200}]):
            with self.subTest(words=words), self.assertRaises(ValueError):
                _word_snapshot(words)


class ExecutionBrowserInputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {'GQAI_WORKSPACE_ROOT': str(self.root)})
        self.environment.start()
        self.words = [{'text':'排除','start_ms':500,'end_ms':700}]
        self.program = {'schema':'gqai-picture-program-1.0',
            'data':{'words':[{'text':'伪造','start_ms':0,'end_ms':1}]},
            'code': """function(ctx,input){
              if(!Object.isFrozen(input.words)||!Object.isFrozen(input.words[0]))throw Error('mutable clock');
              if(input.words[0].text!=='排除'||input.words[0].start_ms!==500)throw Error('wrong clock');
              let blocked=0;try{input.words[0].start_ms=0;}catch(error){blocked++;}
              try{input.words=[];}catch(error){blocked++;}
              if(blocked!==2)throw Error('clock replaced');
              if(!document.fonts.check('500 32px "GQAISans"')||!document.fonts.check('700 32px "GQAISans"'))
                throw Error('unloaded typeface');
              ctx.fillStyle=input.frame>=Math.ceil(input.words[0].start_ms*input.fps/1000)?'#00ff00':'#ff0000';
              ctx.fillRect(0,0,input.width,input.height);
            }"""}

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def test_real_browser_uses_host_clock_and_loaded_fonts_before_after_boundary(self):
        runner = PictureProgram(self.program,64,64,30,words=self.words)
        self.words[0]['start_ms']=0
        try:
            self.assertEqual(runner.initialization['font_families'],['GQAISans','GQAISans'])
            self.assertEqual([(font['family'],font['weight']) for font in runner.font_evidence],
                             [('GQAISans','500'),('GQAISans','700')])
            runner.request({'program':self.program})
            source=Image.new('RGB',(64,64));transparent=Image.new('RGBA',(64,64))
            for frame,color in ((14,(255,0,0)),(15,(0,255,0)),(14,(255,0,0))):
                self.assertEqual(runner.draw(source,source,transparent,None,frame).getpixel((10,10)),color)
            runner.verify_assets()
        finally:
            runner.close()

    def test_check_and_cli_receive_the_same_final_clock(self):
        result=check(self.program,64,64,30,30,words=self.words)
        self.assertEqual(result['checked_frames'],[0,15,29])
        self.assertEqual([font['weight'] for font in result['fonts']],['500','700'])
        plan=self.root/'plan.json'
        plan.write_text(json.dumps({'execution_program':self.program,'width':64,'height':64,
            'fps':30,'frames':30,'asr_words':self.words}),encoding='utf-8')
        completed=subprocess.run([sys.executable,'-m','gqai_core.execution_program','--check',str(plan)],
            check=True,capture_output=True,text=True,encoding='utf-8',
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.assertEqual(json.loads(completed.stdout)['checked_frames'],[0,15,29])

    def test_consecutive_check_catches_failure_between_old_three_samples(self):
        program={'schema':'gqai-picture-program-1.0','code':
            "if(input.frame===7){const y=1;y+=1;}ctx.fillRect(0,0,4,4);"}
        with self.assertRaisesRegex(ValueError,'Runtime check frame 7.*constant'):
            check(program,64,64,30,30,words=self.words,all_frames=True)

    def test_consecutive_check_covers_every_frame_without_claiming_real_visuals(self):
        result=check(self.program,64,64,30,35,words=self.words,all_frames=True)
        self.assertEqual(result['checked_frames'],list(range(35)))
        self.assertEqual(result['program_frames_evaluated'],35)
        self.assertFalse(result['visual_verified'] or result['full_video_rendered'])

    def test_static_image_is_decoded_once_and_not_resent_each_frame(self):
        asset=self.root/'asset.png';Image.new('RGBA',(32,32),(20,80,120,255)).save(asset)
        program={'schema':'gqai-picture-program-1.0','assets':[{'id':'still','kind':'image',
            'uri':str(asset),'sha256':sha256(asset)}],
            'code':"ctx.drawImage(input.assets.still,0,0);"}
        runner=PictureProgram(program,64,64,30)
        try:
            runner.request({'program':program})
            original=Image.new('RGB',(64,64));transparent=Image.new('RGBA',(64,64))
            with patch.object(runner,'request',wraps=runner.request) as request:
                for frame in (0,15,29):
                    self.assertEqual(runner.draw(original,original,transparent,None,frame).getpixel((10,10)),(20,80,120))
                self.assertTrue(all(call.args[0]['assets']=={} for call in request.call_args_list))
            runner.verify_assets()
        finally:
            runner.close()

    def test_uncaptured_real_frames_keep_dynamic_source_subject_clock_and_following_pixels(self):
        program={'schema':'gqai-picture-program-1.0','code':'''(()=>{let next=0;return (ctx,input)=>{
            if(input.frame!==next++)throw Error('skipped real frame');
            if(!Object.isFrozen(input.words))throw Error('mutable words');
            ctx.drawImage(input.source,0,0);
            ctx.drawImage(input.subject,16,0);
            ctx.drawImage(input.captions,24,0);
            ctx.fillStyle=input.frame<Math.ceil(input.words[0].start_ms*input.fps/1000)?'#ff0000':'#00ff00';
            ctx.fillRect(40,0,8,8);
        };})()'''}
        runner=PictureProgram(program,64,64,30,words=self.words)
        try:
            transparent=Image.new('RGBA',(64,64))
            with patch.object(runner,'request',wraps=runner.request) as request:
                for frame in range(17):
                    source=Image.new('RGB',(64,64),(frame,20,40))
                    subject=Image.new('RGBA',(8,8),(50,frame,90,255))
                    transparent=Image.new('RGBA',(8,8),(80,90,frame,255))
                    capture=frame in (0,16)
                    image=runner.draw(source,source,transparent,subject,frame,capture=capture)
                    if capture:
                        self.assertEqual(image.getpixel((0,0)),(frame,20,40))
                        self.assertEqual(image.getpixel((16,0)),(50,frame,90))
                        self.assertEqual(image.getpixel((24,0)),(80,90,frame))
                        self.assertEqual(image.getpixel((40,0)),(255,0,0) if frame==0 else (0,255,0))
                    else:
                        self.assertIsNone(image)
                self.assertEqual([c.args[0]['check_frames'] for c in request.call_args_list
                    if 'check_frames' in c.args[0]],[[frame] for frame in range(1,16)])
            runner.verify_assets()
        finally: runner.close()

    def test_nonreturning_draw_has_five_second_local_deadline_and_cannot_replay(self):
        runner=PictureProgram({'schema':'gqai-picture-program-1.0','code':'while(true){}'},64,64,30)
        try:
            source=Image.new('RGB',(64,64));captions=Image.new('RGBA',(64,64))
            with self.assertRaises(LocalExecutionResourceError) as raised:
                runner.draw(source,source,captions,None,0,capture=False)
            self.assertEqual((raised.exception.phase,raised.exception.frame,raised.exception.deadline_ms),
                ('draw',0,5000))
            with self.assertRaises(LocalExecutionResourceError):
                runner.draw(source,source,captions,None,1)
            self.assertIsNotNone(runner.process.poll())
        finally: runner.close()


class ExecutionVideoAssetTests(unittest.TestCase):
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255),
              (255, 255, 0), (255, 0, 255), (0, 255, 255)]

    @classmethod
    def setUpClass(cls):
        try:
            cls.ffmpeg = _tool('ffmpeg')
            _tool('ffprobe')
        except CoreError as error:
            raise unittest.SkipTest(str(error))

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {'GQAI_WORKSPACE_ROOT': str(self.root)})
        self.environment.start()
        self.video = self.root / 'six-colors.mkv'
        frames = b''.join(Image.new('RGB', (160, 80), color).tobytes() for color in self.colors)
        subprocess.run([self.ffmpeg, '-v', 'error', '-nostdin', '-f', 'rawvideo',
            '-pix_fmt', 'rgb24', '-s', '160x80', '-r', '6', '-i', '-', '-an',
            '-c:v', 'ffv1', str(self.video)], input=frames, check=True, capture_output=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.program = {'schema': 'gqai-picture-program-1.0', 'assets': [
            {'id': 'clip', 'kind': 'video', 'uri': str(self.video), 'sha256': sha256(self.video)}],
            'code': 'ctx.drawImage(input.assets.clip,0,0);'}

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def assert_color(self, image, expected):
        for actual, target in zip(image.getpixel((10, 10)), expected):
            self.assertLessEqual(abs(actual - target), 2)

    def test_skipped_repeated_backward_and_looped_frames_use_project_clock(self):
        asset = _VideoAsset(self.video, 64, 64, 6)
        try:
            self.assertEqual(asset.size, (64, 32))
            for frame in (0, 3, 3, 1, 7):
                with self.subTest(frame=frame):
                    image = asset.frame(frame)
                    self.assertEqual(image.size, (64, 32))
                    self.assert_color(image, self.colors[frame % 6])
            for frame in (-1, 1.5, True):
                with self.subTest(invalid=frame), self.assertRaises(ValueError):
                    asset.frame(frame)
        finally:
            asset.close()

    def test_browser_receives_unstretched_asset_and_correct_sparse_frames(self):
        self.program['asset_geometry'] = 'natural'
        self.program['code'] = (
            "const clip=input.assets.clip;"
            "if(clip.width!==64||clip.height!==32)throw new Error('stretched asset');"
            "ctx.drawImage(clip,0,0);"
        )
        runner = PictureProgram(self.program, 64, 64, 6)
        try:
            source = Image.new('RGB', (64, 64), '#20242a')
            captions = Image.new('RGBA', (64, 64))
            for frame in (0, 3, 3, 1, 7):
                image = runner.draw(source, source, captions, None, frame)
                self.assert_color(image, self.colors[frame % 6])
                self.assertEqual(image.getpixel((10, 50)), (32, 36, 42))
            runner.verify_assets()
        finally:
            runner.close()

    def test_saved_canvas_without_geometry_keeps_output_sized_video_pixels(self):
        # This three-argument drawImage was valid before natural geometry existed.
        runner = PictureProgram(self.program, 64, 64, 6)
        try:
            self.assertEqual(runner.videos['clip'].size, (64, 64))
            source = Image.new('RGB', (64, 64), '#20242a')
            captions = Image.new('RGBA', (64, 64))
            for frame in (0, 3, 3, 1, 7):
                image = runner.draw(source, source, captions, None, frame)
                for actual, expected in zip(image.getpixel((10, 50)), self.colors[frame % 6]):
                    self.assertLessEqual(abs(actual - expected), 2)
            runner.verify_assets()
        finally:
            runner.close()

    def test_host_scenes_keep_natural_video_geometry_without_opt_in(self):
        program = {'schema': 'gqai-picture-program-1.0', 'renderer': 'host-scenes-v1',
            'assets': self.program['assets'], 'data': {'width': 64, 'height': 64,
                'scenes': [{'id': 'footage', 'type': 'footage', 'first_frame': 0,
                    'end_frame': 6, 'asset': 'clip', 'fit': 'contain'}]}}
        runner = PictureProgram(program, 64, 64, 6)
        try:
            self.assertEqual(runner.videos['clip'].size, (64, 32))
            source = Image.new('RGB', (64, 64))
            captions = Image.new('RGBA', (64, 64))
            image = runner.draw(source, source, captions, None, 0)
            for actual, expected in zip(image.getpixel((10, 20)), self.colors[0]):
                self.assertLessEqual(abs(actual - expected), 2)
            self.assertNotEqual(image.getpixel((10, 50)), self.colors[0])
            runner.verify_assets()
        finally:
            runner.close()

    def test_asset_clock_resamples_source_fps_before_selecting_project_frame(self):
        asset = _VideoAsset(self.video, 64, 64, 12)
        try:
            for frame in (0, 1, 6, 7, 13):
                with self.subTest(frame=frame):
                    self.assert_color(asset.frame(frame), self.colors[(frame // 2) % 6])
        finally:
            asset.close()

    def test_representative_check_samples_actual_middle_and_last_asset_frame(self):
        self.program['code'] = (
            "ctx.drawImage(input.assets.clip,0,0);"
            "const colors=[[255,0,0],[0,255,0],[0,0,255],[255,255,0],[255,0,255],[0,255,255]];"
            "const pixel=ctx.getImageData(10,10,1,1).data;"
            "if(colors[input.frame].some((v,i)=>Math.abs(v-pixel[i])>2))"
            "throw new Error('asset frame differs from project frame '+input.frame);"
        )
        result = check(self.program, 64, 64, 6, 6)
        self.assertEqual(result['checked_frames'], [0, 3, 5])
