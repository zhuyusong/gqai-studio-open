"""Commercial Core contracts and small real media render verification."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image
from gqai_core import commercial_render as commercial
from gqai_core import commercial_typography as typography
from gqai_core.commercial_motion import motion_state
from gqai_core.contracts import atomic_write_json, sha256
from gqai_core.errors import AssetMismatchError, ContractError, CoreError, OutputExistsError, RenderFailedError
from gqai_core.workspace import resolve_in_workspace


def plan_fixture(source_hash='1' * 64, *, width=320, height=480, fps=24, frames=24):
    words = [{'text': 'Hello？', 'start_ms': 0, 'end_ms': 600}]
    return {'schema': commercial.SCHEMA, 'source_sha256': source_hash,
        'words_sha256': commercial.canonical_hash(words), 'asr_words': words,
        'timing_origin': 'final_asr', 'original_text': 'Hello？', 'width': width, 'height': height,
        'fps': fps, 'frames': frames, 'events': [{'id': 'main', 'text': 'Hello？', 'source_quote': 'Hello？',
            'source_char_range': [0, 6], 'start_frame': 0, 'end_frame': frames,
            'x': 24, 'y': height - 60, 'size': 38, 'role': 'hero', 'layer': 'front',
            'motion_key': 'opening_new', 'runs': [{'text': 'Hello', 'role': 'body'}, {'text': '？', 'role': 'accent'}]}],
        'panels': []}


class CommercialContractTests(unittest.TestCase):
    def test_real_asr_hash_and_clock_are_immutable(self):
        plan = plan_fixture()
        before = deepcopy(plan)
        self.assertEqual(commercial.validate_plan(plan), before)
        self.assertEqual(plan, before)
        for kind in ('source_text', 'word_hash', 'clock', 'duplicate', 'punctuation', 'unknown_role', 'nonfinite'):
            changed = deepcopy(plan)
            if kind == 'source_text':
                changed['original_text'] = 'New text'
            elif kind == 'word_hash':
                changed['asr_words'][0]['start_ms'] = 30
            elif kind == 'clock':
                changed['events'][0]['start_frame'] = 3
            elif kind == 'duplicate':
                changed['events'].append(deepcopy(changed['events'][0]))
                changed['events'][1]['id'] = 'second'
            elif kind == 'punctuation':
                changed['events'][0]['text'] += '!'
            elif kind == 'unknown_role':
                changed['events'][0]['role'] = 'invented'
            else:
                changed['events'][0]['x'] = float('nan')
            with self.subTest(kind=kind), self.assertRaises(ContractError):
                commercial.validate_plan(changed)

    def test_source_punctuation_coverage_and_ordinal_mapping(self):
        words = [{'text': '第一，', 'start_ms': 0, 'end_ms': 300}, {'text': 'Hello。', 'start_ms': 400, 'end_ms': 900}]
        plan = plan_fixture()
        plan.update(asr_words=words, words_sha256=commercial.canonical_hash(words), original_text='第一，Hello。')
        base = plan['events'][0]
        plan['events'] = [{**base, 'id': 'num', 'text': '01', 'source_quote': '第一，',
            'source_char_range': [0, 3], 'representation': 'ordinal', 'runs': [{'text': '01', 'role': 'outline'}]},
            {**base, 'text': 'Hello', 'source_quote': 'Hello。', 'source_char_range': [3, 9],
             'start_frame': 10, 'runs': [{'text': 'Hello', 'role': 'body'}]}]
        commercial.validate_plan(plan)
        plan['events'][0]['text'] = '04'
        with self.assertRaisesRegex(ContractError, 'ordinal'):
            commercial.validate_plan(plan)

    def test_frame_type_and_panel_bounds_fail_before_font_or_media(self):
        plan = plan_fixture()
        plan['events'][0]['end_frame'] = 24.0
        with self.assertRaises(ContractError):
            commercial.validate_plan(plan)
        plan = plan_fixture()
        plan['panels'] = [{'id': 'card', 'start_frame': 0, 'end_frame': 24,
                           'x': 300, 'y': 50, 'width': 60, 'height': 100, 'fill': '#FFFFFF'}]
        with self.assertRaisesRegex(ContractError, 'outside'):
            commercial.validate_plan(plan)

    def test_decorative_layer_remains_source_bound_without_double_coverage(self):
        plan = plan_fixture()
        duplicate = {**deepcopy(plan['events'][0]), 'id': 'background', 'decorative': True, 'role': 'background'}
        plan['events'].append(duplicate)
        commercial.validate_plan(plan)
        duplicate['source_quote'] = 'Invented'
        with self.assertRaises(ContractError):
            commercial.validate_plan(plan)


    def test_planner_metadata_survives_and_word_metadata_is_source_bound(self):
        plan = plan_fixture()
        plan.update(coordinate_contract='x glyph left; y baseline',
            source_coverage={'exactly_once':True,'source_char_count':6},
            subject_occlusion='requires_source_bound_renderer_matte', face_samples=[],
            face_evidence='not_measured', visual_acceptance='requires_actual_render_review', layout_repairs=[])
        event = plan['events'][0]
        event.update(scene_id='scene-1', first_word=0, end_word=1, semantic_role='hero',
                     bbox_norm=[.1,.6,.9,.8], reading_region_shift=-20)
        verified= commercial.validate_plan(plan)
        self.assertEqual(verified,plan)
        event['first_word']=1
        with self.assertRaises(ContractError):
            commercial.validate_plan(plan)
        event['first_word']=0
        plan['source_coverage']['source_char_count']=5
        with self.assertRaisesRegex(ContractError,'source_coverage'):
            commercial.validate_plan(plan)


class CommercialRasterTests(unittest.TestCase):
    def test_transparent_captions_do_not_darken_recomposed_subject(self):
        plan = plan_fixture(width=320, height=480)
        source = Image.new('RGB', (320, 480), (180, 140, 110))
        gradient = commercial._gradient(320, 480)
        captions = commercial._draw(source.tobytes(), 12, [], [], [], {}, plan,
                                    gradient, transparent=True)
        self.assertIsNone(captions.getchannel('A').getbbox())
        self.assertEqual(Image.alpha_composite(source.convert('RGBA'), captions).convert('RGB').tobytes(),
                         source.tobytes())
        original = commercial._draw(source.tobytes(), 12, [], [], [], {}, plan, gradient)
        self.assertLess(original.getpixel((160, 450))[0], source.getpixel((160, 450))[0])

    @classmethod
    def setUpClass(cls):
        try:
            typography.resource_manifest()
        except FileNotFoundError as error:
            raise unittest.SkipTest(str(error))

    def test_explicit_missing_font_fails_without_switching_style(self):
        with patch.dict(os.environ, {'GQAI_COMMERCIAL_SERIF_FONT': '/missing/display-font.otf'}):
            with self.assertRaisesRegex(FileNotFoundError, 'SERIF_FONT'):
                typography.make_text('Title', 40, 'hero')

    def test_assets_share_baseline_and_gray_handoff_is_continuous(self):
        event = plan_fixture()['events'][0]
        first, second = commercial.aligned_assets(commercial._text_asset(event), commercial._text_asset(event, True))
        self.assertEqual(first['image'].size, second['image'].size)
        self.assertEqual(first['baseline'], second['baseline'])
        self.assertEqual(first['pad_x'], second['pad_x'])
        event.update(inherit_at_frame=8, inherit_y=350, inherit_scale=.8)
        states = [motion_state(event, n, fps=24, width=320, height=480) for n in (8, 10, 14, 18)]
        mixes = [state['muted_mix'] for state in states]
        self.assertEqual(mixes[0], 0)
        self.assertGreater(mixes[1], 0)
        self.assertLess(mixes[1], mixes[2])
        self.assertEqual(mixes[-1], 1)

    def test_long_title_is_width_fitted_and_geometry_is_disclosed(self):
        plan = plan_fixture()
        plan['events'][0]['size'] = 100
        _, proof = commercial.prepare_assets(plan)
        self.assertTrue(proof[0]['width_fitted'])
        self.assertLess(proof[0]['font_size'], 100)
        self.assertLessEqual(proof[0]['motion_envelope'][2], 320)
        self.assertEqual(plan['events'][0]['size'], 100)

    def test_outside_baseline_is_rejected_without_repositioning(self):
        plan = plan_fixture()
        plan['events'][0]['y'] = 2
        with self.assertRaisesRegex(ContractError, 'glyph motion'):
            commercial.prepare_assets(plan)

    def test_question_glyphs_and_runs_survive_flat_colored_raster(self):
        first = typography.make_text('Hello？', 38, 'hero', [{'text': 'Hello', 'role': 'body'}, {'text': '？', 'role': 'accent'}])
        self.assertGreater(first['advance'], 0)
        self.assertEqual(first['image'].mode, 'RGBA')
        first['image'].putalpha(0)
        self.assertIsNotNone(typography.make_text('Hello？', 38, 'hero')['image'].getchannel('A').getbbox())


class CommercialMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ffmpeg = commercial._tool('ffmpeg')
            typography.resource_manifest()
        except (FileNotFoundError, CoreError) as error:
            raise unittest.SkipTest(str(error))

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {'GQAI_WORKSPACE_ROOT': str(self.root)})
        self.environment.start()
        self.source = self.root / 'source.mp4'
        subprocess.run([self.ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=c=gray:s=320x480:r=24:d=1',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-shortest', str(self.source)], check=True, capture_output=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.plan = plan_fixture(sha256(self.source))

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def test_real_render_preserves_source_audio_and_verifies_nondefault_clock(self):
        output = self.root / 'picture.mp4'
        result = commercial.render(self.plan, self.source, output)
        self.assertTrue(output.is_file())
        self.assertTrue(result['full_decode_verified'])
        self.assertTrue(result['verification']['passed'])
        self.assertEqual(result['frames'], 24)
        self.assertEqual(result['media']['fps'], 24)
        self.assertEqual(result['source_sha256'], sha256(self.source))
        self.assertEqual(result['source_audio_streams'], 1)
        proof = json.loads(Path(result['proof_path']).read_text('utf-8'))
        self.assertEqual(proof['words_sha256'], self.plan['words_sha256'])
        self.assertEqual(proof['audio_copy_mode'], 'stream_copy')
        self.assertTrue(proof['fonts']['fonts']['serif_heavy']['sha256'])
        self.assertFalse(list(self.root.glob('.commercial-*')))
        with self.assertRaises(OutputExistsError):
            commercial.render(self.plan, self.source, output)

    def test_hash_and_late_failure_do_not_publish_output_or_success_proof(self):
        output = self.root / 'failed.mp4'
        bad = deepcopy(self.plan)
        bad['source_sha256'] = '2' * 64
        with self.assertRaises(AssetMismatchError):
            commercial.render(bad, self.source, output)
        original_command = commercial._command
        def reject_verify(arguments, phase='commercial_render'):
            if phase == 'commercial_verification' and '-xerror' in arguments:
                raise RenderFailedError('injected verify failure', phase=phase)
            return original_command(arguments, phase)
        with patch.object(commercial, '_command', side_effect=reject_verify):
            with self.assertRaises(RenderFailedError):
                commercial.render(self.plan, self.source, output)
        self.assertFalse(output.exists())
        self.assertFalse(output.with_suffix('.proof.json').exists())
        self.assertFalse(list(self.root.glob('.commercial-*')))

    def test_dynamic_program_changes_real_frames_and_preserves_audio(self):
        program = {'schema':'gqai-picture-program-1.0', 'code':
            "function(ctx,input){if(input.words[0].text!=='Hello？'||!Object.isFrozen(input.words[0]))"
            "throw Error('missing final word clock');"
            "ctx.fillStyle=input.frame<input.words[0].end_ms*input.fps/1000?'#ee2200':'#0022ee';"
            "ctx.fillRect(0,0,input.width,80);}"}
        plan = deepcopy(self.plan);plan['execution_program']=program
        output = self.root/'program.mp4'
        result = commercial.render(plan,self.source,output)
        self.assertEqual(result['execution_program_sha256'],commercial.canonical_hash(program))
        self.assertTrue(result['source_audio_preserved'])
        self.assertEqual(result['output_frames_verified'],24)
        proof=json.loads(Path(result['proof_path']).read_text('utf-8'))
        self.assertEqual([font['weight'] for font in proof['execution_fonts']],['500','700'])
        colors=[]
        for timestamp in (0,.75):
            raw=subprocess.run([self.ffmpeg,'-v','error','-ss',str(timestamp),'-i',str(output),
                '-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','-'],check=True,capture_output=True).stdout
            colors.append(Image.frombytes('RGB',(320,480),raw).getpixel((100,30)))
        self.assertGreater(colors[0][0],200);self.assertLess(colors[0][2],30)
        self.assertGreater(colors[1][2],200);self.assertLess(colors[1][0],30)

    def test_invalid_program_and_unbounded_program_never_publish(self):
        from gqai_core.execution_program import check, LocalExecutionResourceError
        for code, error in [('bad javascript ???', ValueError), ('while(true){}', LocalExecutionResourceError)]:
            program={'schema':'gqai-picture-program-1.0','code':code}
            with self.subTest(code=code),self.assertRaises(error):
                check(program,64,64,24,24)
        self.assertFalse((self.root/'program.mp4').exists())

    def test_behind_text_obtains_current_source_matte_provider(self):
        # Existing Core matte fixture uses a different project clock, so this
        # test proves provider selection/source binding without claiming render.
        plan = deepcopy(self.plan)
        plan['events'][0]['layer'] = 'behind'
        with patch.object(commercial.MatteResourceProvider, 'ensure', side_effect=RenderFailedError('no matte')):
            with self.assertRaisesRegex(RenderFailedError, 'no matte'):
                commercial.render(plan, self.source, self.root / 'behind.mp4')
        self.assertFalse((self.root / 'behind.mp4').exists())


    def test_real_subject_matte_mapping_is_verified_and_used_without_remapping(self):
        matte_root=self.root/'matte'
        mask_root=matte_root/'masks'
        mask_root.mkdir(parents=True)
        entries=[]
        for frame in range(24):
            path=mask_root/f'frame-{frame:06d}.png'
            Image.new('L',(320,480),128).save(path)
            entries.append({'frame_index':frame,'uri':f'masks/frame-{frame:06d}.png',
                            'sha256':sha256(path),'status':'measured','confidence':.9})
        artifact={'schema':'aperture-matte-artifact-0.1',
            'source_video':{'sha256':sha256(self.source),'width':320,'height':480,
                'fps':{'numerator':24,'denominator':1},'frame_count':24,
                'frame_contract':'zero-based half-open [start, end)'},
            'target':{'type':'first_frame_bbox','frame_index':0,'bbox_norm':[0,0,1,1]},
            'format':{'container':'png_sequence','pixel_format':'gray8',
                'semantics':'0=background,255=target','filename_pattern':'masks/frame-%06d.png'},
            'policy':{'measurement_only':True,'selects_effects':False},'frames':entries}
        manifest=matte_root/'matte.json'
        atomic_write_json(manifest,artifact)
        mapping={'schema':'gqai-commercial-matte-map-v1','source_sha256':sha256(self.source),
            'width':320,'height':480,'fps':24,'frame_count':24,'manifest':str(manifest),
            'manifest_sha256':sha256(manifest),'frames':[{'frame':e['frame_index'],
                'mask_path':str(matte_root/e['uri']),'mask_sha256':e['sha256']} for e in entries]}
        map_path=self.root/'matte-map.json'
        atomic_write_json(map_path,mapping)
        plan=deepcopy(self.plan)
        plan['events'][0]['layer']='behind'
        result=commercial.render(plan,self.source,self.root/'behind-mapped.mp4',map_path)
        self.assertEqual(result['matte']['frames_verified'],24)
        self.assertTrue(result['matte']['mask_hashes_verified'])
        plan['events'][0]['layer']='front'
        plan['execution_program']={'schema':'gqai-picture-program-1.0','requires_subject':True,
            'code':"ctx.fillStyle='#ff0000';ctx.fillRect(0,0,input.width,input.height);ctx.drawImage(input.subject,0,0);ctx.drawImage(input.captions,0,0);"}
        program_output=self.root/'background-program.mp4'
        result=commercial.render(plan,self.source,program_output,map_path)
        self.assertEqual(result['matte']['frames_verified'],24)
        self.assertTrue(result['source_audio_preserved'])
        raw=subprocess.run([self.ffmpeg,'-v','error','-i',str(program_output),'-frames:v','1',
            '-f','rawvideo','-pix_fmt','rgb24','-'],check=True,capture_output=True).stdout
        r,g,b=Image.frombytes('RGB',(320,480),raw).getpixel((100,100))
        self.assertGreater(r,g+80);self.assertGreater(g,30,'Measured subject alpha must preserve source pixels')
        mapping['frames'][0]['mask_sha256']='0'*64
        atomic_write_json(map_path,mapping)
        with self.assertRaises(AssetMismatchError):
            commercial.render(plan,self.source,self.root/'bad-map.mp4',map_path)
        self.assertFalse((self.root/'bad-map.mp4').exists())
