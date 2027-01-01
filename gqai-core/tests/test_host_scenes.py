"""Real browser pixels exercise scene cuts, clocks, fixed overlays and reuse."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from gqai_core.contracts import sha256
from gqai_core.execution_program import PictureProgram, check, validate


def program():
    return {'schema': 'gqai-picture-program-1.0', 'renderer': 'host-scenes-v1',
        'assets': [], 'data': {'width': 1080, 'height': 1920,
        'presenter': {'rect': [40, 1180, 280, 420], 'crop': [0, .25, 1, .75], 'circle': True},
        'caption_style': {'rect': [50, 1700, 980, 150], 'size': 62, 'color': '#00FF00'},
        'captions': [{'text': '替换任意实际文案后字幕仍会自动换行并保持在独立安全区域', 'first_frame': 0, 'end_frame': 210}],
        'scenes': [
            {'id': 'board-scene', 'type': 'board', 'first_frame': 0, 'end_frame': 150,
             'board': {'width': 960, 'height': 3120, 'title': '不同文案的数据画板', 'subtitle': 'DATA DRIVEN',
                 'transform': [.848, -.0833, 0, .874, 230, 240],
                 'camera': [{'first_frame': 100, 'duration_frames': 20, 'pan_y': 280, 'zoom': .03}],
                 'nodes': [{'id': f'node-{i}', 'rect': [60, 285+i*405, 840, 350], 'title': f'自由节点 {i}',
                     'items': []} for i in range(7)],
                 'relations': [{'from': 'node-0', 'to': 'node-3', 'kind': 'parallel', 'first_frame': 30},
                               {'from': 'node-3', 'to': 'node-6', 'kind': 'condition', 'first_frame': 80}]}},
            {'id': 'real-video-choice', 'type': 'footage', 'first_frame': 150, 'end_frame': 180,
             'asset': 'wide', 'fit': 'cover', 'presenter': False},
            {'id': 'presenter-choice', 'type': 'presenter', 'first_frame': 180, 'end_frame': 210}]}}


class HostSceneContractTests(unittest.TestCase):
    def setUp(self):
        self.value = program()
        self.value['assets'] = [{'id': 'wide', 'kind': 'image', 'uri': 'unused.png', 'sha256': 'a'*64}]

    def test_arbitrary_nodes_and_scene_types_validate_without_mutation(self):
        before = deepcopy(self.value)
        self.assertIs(validate(self.value, frames=210), self.value)
        self.assertEqual(before, self.value)

    def test_invalid_relationship_assets_clocks_and_overlapping_overlays_fail(self):
        mutations = [
            lambda d: d['scenes'][0]['board']['relations'][0].update(to='missing'),
            lambda d: d['scenes'][1].update(asset='missing'),
            lambda d: d['scenes'][1].update(first_frame=151),
            lambda d: d['scenes'][0]['board']['nodes'][0].update(first_frame=150),
            lambda d: d['scenes'][0]['board']['camera'][0].update(duration_frames=100),
            lambda d: d['scenes'][0]['board']['nodes'][1].update(id='node-0'),
            lambda d: d['presenter'].update(rect=[40, 1750, 280, 150]),
            lambda d: d['presenter'].update(crop=[0, .5, 1, .75]),
            lambda d: d.update(width=True),
        ]
        for mutation in mutations:
            value = deepcopy(self.value)
            mutation(value['data'])
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate(value, frames=210)
        with self.assertRaises(ValueError):
            validate(self.value, frames=211)

    def test_custom_code_data_stays_compatible_and_rejects_non_json(self):
        value = {'schema': 'gqai-picture-program-1.0', 'code': 'ctx.fillRect(0,0,1,1);', 'data': {'title': '新文案'}}
        validate(value)
        for data in ({'x': float('nan')}, {'x': object()}, {1: 'bad key'}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate(dict(value, data=data))
        with self.assertRaises(ValueError):
            validate(dict(self.value, code=value['code']))

    def test_caption_reveals_use_ordered_unicode_code_points_and_full_final_coverage(self):
        caption={'text':'你😀好。','first_frame':10,'end_frame':100,
                 'reveals':[{'first_frame':20,'end_char':2},{'first_frame':50,'end_char':4}]}
        self.value['data']['captions']=[caption]
        validate(self.value,frames=210)
        mutations=[
            lambda c:c['reveals'][0].update(first_frame=9),
            lambda c:c['reveals'][1].update(first_frame=100),
            lambda c:c['reveals'][1].update(first_frame=20),
            lambda c:c['reveals'][1].update(end_char=2),
            lambda c:c['reveals'][1].update(end_char=3),
            lambda c:c['reveals'][1].update(end_char=5),
            lambda c:c['reveals'][0].update(end_char=True),
            lambda c:c.update(reveals=[])]
        for mutation in mutations:
            value=deepcopy(self.value);mutation(value['data']['captions'][0])
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):validate(value)

    def test_camera_zoom_is_a_bounded_increment_not_an_absolute_multiplier(self):
        key=self.value['data']['scenes'][0]['board']['camera'][0]
        for delta in (-.5,0,.04,.5):
            key['zoom']=delta;validate(self.value)
        for multiplier in (-.51,.51,.96,1.04):
            key['zoom']=multiplier
            with self.subTest(zoom=multiplier),self.assertRaises(ValueError):validate(self.value)


class HostScenePixelTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {'GQAI_WORKSPACE_ROOT': str(self.root)})
        self.environment.start()
        self.value = program()
        for name, color, size in [('wide', '#1428C8', (300, 100)), ('marker', '#FA1E1E', (80, 80)), ('late', '#F37B15', (80, 80))]:
            path = self.root / (name + '.png')
            Image.new('RGB', size, color).save(path)
            self.value['assets'].append({'id': name, 'kind': 'image', 'uri': str(path), 'sha256': sha256(path)})
        self.source = Image.new('RGB', (216, 384), '#19A0A0')
        ImageDraw.Draw(self.source).rectangle((0, 0, 215, 95), fill='#E8D35A')
        self.transparent = Image.new('RGBA', self.source.size)

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()

    def draw(self, runner, frame):
        return runner.draw(self.source, self.source, self.transparent, None, frame)

    def mask(self, image, color):
        pixels = image.tobytes()
        return bytes(1 if all(abs(pixels[offset+i]-color[i])<12 for i in range(3)) else 0 for offset in range(0, len(pixels), 3))

    def evidence(self, frames, name):
        target = os.environ.get('GQAI_SCENE_TEST_EVIDENCE')
        if not target:
            return
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        proof = {'scope': 'actual isolated Core browser pixels; no claim of packaged-exe or ASR acceptance',
                 'renderer_sha256': sha256(Path(__file__).parents[1]/'src/gqai_core/backends/hyperframes/runtime/host-scenes.js'),
                 'frames': []}
        for frame, image in frames.items():
            output = path / f'{name}-{frame:06d}.png'
            image.save(output)
            proof['frames'].append({'frame': frame, 'path': str(output), 'sha256': sha256(output)})
        (path / f'{name}-proof.json').write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding='utf-8')

    def test_scene_choices_no_early_elements_camera_and_fixed_overlays(self):
        self.value['data']['scenes'][0]['board']['nodes'][0]['items'] = [
            {'type': 'image', 'asset': 'marker', 'rect': [200, 140, 150, 120], 'first_frame': 90, 'fade_frames': 0}]
        self.value['data']['scenes'][0]['board']['nodes'][1].update(first_frame=100, fade_frames=0,
            items=[{'type': 'image', 'asset': 'late', 'rect': [200, 140, 150, 120]}])
        runner = PictureProgram(self.value, 216, 384, 30)
        try:
            self.assertEqual(runner.initialization['font_families'], ['GQAIHostSans'])
            self.assertEqual(len(runner.font_evidence), 1)
            self.assertEqual(sha256(Path(runner.font_evidence[0]['path'])), runner.font_evidence[0]['sha256'])
            frames = {frame: self.draw(runner, frame) for frame in (4, 29, 45, 64, 74, 89, 90, 99, 100, 101, 120, 150, 180, 209)}
            self.assertEqual(sum(self.mask(frames[64], (250, 30, 30))), 0)
            self.assertEqual(sum(self.mask(frames[89], (250, 30, 30))), 0)
            self.assertGreater(sum(self.mask(frames[90], (250, 30, 30))), 250)
            self.assertEqual(sum(self.mask(frames[99], (243, 123, 21))), 0)
            self.assertEqual(sum(self.mask(frames[74], (243, 123, 21))), 0)
            self.assertGreater(sum(self.mask(frames[100], (243, 123, 21))), 250)
            baseline=deepcopy(self.value)
            baseline['data']['scenes'][0]['board']['relations']=[]
            runner.request({'program':baseline})
            self.assertEqual(frames[4].tobytes(),self.draw(runner,4).tobytes())
            self.assertEqual(frames[29].tobytes(),self.draw(runner,29).tobytes())
            self.assertNotEqual(frames[45].tobytes(),self.draw(runner,45).tobytes())
            runner.request({'program':self.value})
            self.assertNotEqual(frames[90].crop((80, 40, 215, 230)).tobytes(), frames[120].crop((80, 40, 215, 230)).tobytes())
            distance = lambda a,b: sum(abs(x-y) for x,y in zip(a.tobytes(), b.tobytes()))
            self.assertLess(distance(frames[100], frames[101]), distance(frames[100], frames[120]))
            # Camera seeks move the physical board, with identical fixed-window interior and caption glyph positions.
            self.assertEqual(frames[90].crop((25, 268, 48, 287)).tobytes(), frames[120].crop((25, 268, 48, 287)).tobytes())
            before = self.mask(frames[90].crop((0, 335, 216, 384)), (0, 255, 0))
            after = self.mask(frames[120].crop((0, 335, 216, 384)), (0, 255, 0))
            # Edge antialiasing composites over a moving background; glyph positions stay within a pixel.
            self.assertLess(sum(a!=b for a,b in zip(before,after)), sum(before)*.05)
            self.assertEqual(frames[150].getpixel((110, 150)), (20, 40, 200))
            self.assertEqual(frames[150].getpixel((0, 0)), (20, 40, 200))
            self.assertEqual(frames[180].getpixel((110, 150)), (25, 160, 160))
            self.assertEqual(frames[180].getpixel((110, 20)), (232, 211, 90))
            self.assertEqual(frames[180].getpixel((0, 0)), (232, 211, 90))
            self.assertEqual(hashlib.sha256(frames[89].tobytes()).digest(), hashlib.sha256(self.draw(runner, 89).tobytes()).digest())
            runner.verify_assets()
            self.evidence(frames, 'scene-switch')
        finally:
            runner.close()

    def test_missing_explicit_typeface_fails_without_browser_font_fallback(self):
        with patch.dict(os.environ, {'GQAI_COMMERCIAL_SANS_FONT': str(self.root/'missing-font.otf')}):
            with self.assertRaises(FileNotFoundError):
                PictureProgram(self.value,216,384,30)
        value=deepcopy(self.value)
        value['data']['captions'][0]['text']=chr(0x10FFFF)
        with self.assertRaisesRegex(ValueError,'缺少字形'):
            PictureProgram(value,216,384,30)

    def test_three_and_four_nodes_use_the_identical_renderer(self):
        d=self.value['data'];d.update(presenter=False, captions=[])
        d['scenes']=[d['scenes'][0]]
        board=d['scenes'][0]['board']
        board.update(height=1900, transform=[.48,0,0,.48,200,0], camera=[], relations=[])
        board['nodes']=board['nodes'][:4]
        runner=PictureProgram(self.value,216,384,30)
        try:
            four=self.draw(runner,0)
            alternate=deepcopy(self.value)
            alternate['data']['scenes'][0]['board']['nodes'].pop()
            runner.request({'program':alternate})
            three=self.draw(runner,0)
            self.assertNotEqual(four.getpixel((100,165)),three.getpixel((100,165)))
            self.evidence({3:three,4:four},'node-count')
        finally:runner.close()

    def test_stack_transfers_have_data_driven_counts_and_half_open_arrival(self):
        d = self.value['data']
        d.update(presenter=False, captions=[])
        d['scenes'] = [d['scenes'][0]]
        scene = d['scenes'][0]
        scene['end_frame'] = 90
        scene['board'].update(width=960, height=1000, transform=[1, 0, 0, 1, 0, 0], camera=[], relations=[])
        scene['board']['nodes'] = [{'id': 'arbitrary-transfer', 'rect': [0, 300, 900, 500], 'title': '', 'items': [
            {'type': 'stack', 'asset': 'marker', 'rect': [200, 150, 50, 50], 'count': 2, 'step': [0, -50], 'changes': [{'frame': 30, 'delta': -1}]},
            {'type': 'stack', 'asset': 'marker', 'rect': [500, 150, 50, 50], 'count': 0, 'changes': [{'frame': 60, 'delta': 1}]},
            {'type': 'transfer', 'asset': 'marker', 'rect': [200, 100, 50, 50], 'to': [500, 150], 'first_frame': 30, 'duration_frames': 30, 'arc': 30}]}]
        runner = PictureProgram(self.value, 216, 384, 30)
        try:
            frames = {frame: self.draw(runner, frame) for frame in (29, 30, 45, 59, 60, 89)}
            for frame in frames:
                self.assertGreater(sum(self.mask(frames[frame], (250, 30, 30))), 120)
            self.assertEqual(frames[29].getpixel((104, 94))[0] < 100, True)
            self.assertEqual(frames[60].getpixel((104, 94)), (250, 30, 30))
            self.assertEqual(frames[60].tobytes(), frames[89].tobytes())
            self.evidence(frames, 'transfer')
        finally:
            runner.close()

    def test_custom_code_receives_immutable_data_snapshot_on_sparse_seek(self):
        value = {'schema': 'gqai-picture-program-1.0', 'data': {'colors': ['#123456']},
                 'code': "if(!Object.isFrozen(input.data.colors))throw new Error('mutable data');ctx.fillStyle=input.data.colors[0];ctx.fillRect(0,0,64,64);"}
        runner = PictureProgram(value, 64, 64, 30)
        try:
            value['data']['colors'][0] = '#FFFFFF'
            source = Image.new('RGB', (64, 64))
            transparent = Image.new('RGBA', source.size)
            for frame in (0, 60, 0):
                self.assertEqual(runner.draw(source, source, transparent, None, frame).getpixel((20, 20)), (18, 52, 86))
        finally:
            runner.close()

    def test_caption_reveals_hide_future_words_and_keep_full_text_layout_fixed(self):
        full='剩下的钱就能留在预算里'
        d=self.value['data'];d.update(presenter=False,scenes=[{'id':'talk','type':'presenter','first_frame':0,'end_frame':181}],
            caption_style={'rect':[40,1640,1000,180],'size':62,'color':'#00FF00'},
            captions=[{'text':full,'first_frame':30,'end_frame':180,'reveals':[
                {'first_frame':45,'end_char':4},{'first_frame':75,'end_char':5},
                {'first_frame':105,'end_char':len(full)}]}])
        runner=PictureProgram(self.value,540,960,30)
        source=Image.new('RGB',(540,960),'#20242A');transparent=Image.new('RGBA',source.size)
        draw=lambda frame:runner.draw(source,source,transparent,None,frame)
        def ink(image):
            return {divmod(i,image.width)[::-1] for i,bit in enumerate(self.mask(image,(0,255,0))) if bit}
        try:
            frames={frame:draw(frame) for frame in (29,30,44,45,49,74,75,104,105,179,180)}
            for frame in (29,30,44,180):self.assertEqual(frames[frame].tobytes(),source.tobytes())
            self.assertEqual(frames[45].tobytes(),frames[49].tobytes())
            self.assertEqual(frames[49].tobytes(),frames[74].tobytes())
            first,second,complete=ink(frames[45]),ink(frames[75]),ink(frames[105])
            self.assertGreater(len(first),100)
            self.assertLess(len(first),len(second));self.assertLess(len(second),len(complete))
            self.assertTrue(first.issubset(second));self.assertTrue(second.issubset(complete))
            self.assertEqual(min(x for x,y in first),min(x for x,y in complete))
            self.assertEqual(min(y for x,y in first),min(y for x,y in complete))
            self.assertEqual(frames[104].tobytes(),frames[75].tobytes())
            self.assertEqual(frames[105].tobytes(),frames[179].tobytes())
            legacy=deepcopy(self.value);del legacy['data']['captions'][0]['reveals']
            runner.request({'program':legacy})
            self.assertEqual(frames[105].tobytes(),draw(105).tobytes())
            runner.request({'program':self.value})
            self.assertEqual(frames[74].tobytes(),draw(74).tobytes())
            # A narrow, short rectangle forces full-text wrapping and font reduction.
            wrapped=deepcopy(self.value);wrapped['data']['caption_style'].update(rect=[80,1400,450,150],size=80)
            runner.request({'program':wrapped})
            partial,final=draw(49),draw(105)
            partial_ink,final_ink=ink(partial),ink(final)
            self.assertTrue(partial_ink.issubset(final_ink))
            top=min(y for x,y in partial_ink)
            self.assertEqual(min(x for x,y in partial_ink),min(x for x,y in final_ink if y<top+20))
            self.evidence(frames,'caption-reveal')
            self.evidence({49:partial,105:final},'caption-wrap')
        finally:runner.close()

    def test_half_size_design_scales_board_and_node_labels_without_moving_items(self):
        d=self.value['data'];d.update(width=540,height=960,presenter=False,captions=[],caption_style={},label='')
        board={'width':432,'height':780,'title':'节点可见性','transform':[1,0,0,1,70,30],
            'pivot':[270,480],'camera':[{'first_frame':30,'duration_frames':30,'pan_y':30,'zoom':.04}],
            'nodes':[{'id':f'n{i}','rect':[15,130+i*150,400,140],'title':f'标题{i}',
                'first_frame':0 if i<3 else 90,'fade_frames':0,
                'items':[{'type':'image','asset':'marker' if i<3 else 'late','rect':[180,50,100,70]}]} for i in range(4)]}
        d['scenes']=[{'id':'small-design','type':'board','first_frame':0,'end_frame':180,'board':board}]
        runner=PictureProgram(self.value,540,960,30)
        try:
            frames={frame:self.draw(runner,frame) for frame in (29,30,31,60,64,89,90,120,179)}
            for frame in (64,89):self.assertEqual(sum(self.mask(frames[frame],(243,123,21))),0)
            for frame in (90,120,179):self.assertGreater(sum(self.mask(frames[frame],(243,123,21))),5000)
            # Explicit image geometry stays [180,50,100,70] within each node.
            self.assertEqual(frames[29].getpixel((280,230)),(250,30,30))
            # The half-size title lives in its node header, without the former giant footer glyphs.
            pixels=self.mask(frames[29].crop((155,170,325,185)),(243,242,236))
            self.assertGreater(sum(pixels),25)
            self.assertEqual(sum(self.mask(frames[29].crop((155,210,325,265)),(243,242,236))),0)
            self.evidence(frames,'half-size-design')
        finally:runner.close()

    def test_explicit_header_replaces_automatic_header_but_matching_body_does_not(self):
        d=self.value['data'];d.update(presenter=False,captions=[])
        node={'id':'explicit','rect':[30,170,860,340],'title':'条件','items':[
            {'type':'text','text':'条件','rect':[40,24,240,64],'size':52,'color':'#00FF00'},
            {'type':'image','asset':'marker','rect':[320,24,520,293]}]}
        d['scenes']=[{'id':'headers','type':'board','first_frame':0,'end_frame':180,
            'board':{'width':960,'height':1000,'transform':[1,0,0,1,0,0],'nodes':[node]}}]
        runner=PictureProgram(self.value,1080,1920,30)
        try:
            explicit=self.draw(runner,29)
            area=(30,170,890,510)
            self.assertEqual(sum(self.mask(explicit.crop(area),(243,242,236))),0)
            number_area=(50,190,180,360)
            self.assertEqual(sum(self.mask(explicit.crop(number_area),(101,118,144))),0)
            self.assertGreater(sum(self.mask(explicit.crop(area),(0,255,0))),300)
            self.assertEqual(explicit.getpixel((600,300)),(250,30,30))
            body=deepcopy(self.value)
            body['data']['scenes'][0]['board']['nodes'][0]['items'][0]['rect']=[40,230,240,64]
            runner.request({'program':body});ordinary=self.draw(runner,29)
            self.assertGreater(sum(self.mask(ordinary.crop(area),(243,242,236))),100)
            self.assertGreater(sum(self.mask(ordinary.crop(number_area),(101,118,144))),100)
            self.assertGreater(sum(self.mask(ordinary.crop(area),(0,255,0))),300)
            self.evidence({29:explicit,30:ordinary},'explicit-header')
        finally:runner.close()

    def test_automatic_header_reserves_late_image_space_without_moving_the_image(self):
        d=self.value['data'];d.update(presenter=False,captions=[])
        node={'id':'condition','rect':[40,220,780,250],'title':'如果 · 支出增加','items':[
            {'type':'image','asset':'marker','rect':[460,30,280,187],'first_frame':60,'fade_frames':0}]}
        d['scenes']=[{'id':'headers','type':'board','first_frame':0,'end_frame':180,
            'board':{'width':860,'height':1000,'transform':[1,0,0,1,0,0],'nodes':[node]}}]
        runner=PictureProgram(self.value,1080,1920,30)
        try:
            frames={frame:self.draw(runner,frame) for frame in (29,59,60,90,29)}
            area=(40,220,820,470)
            before,after=frames[29].crop(area),frames[90].crop(area)
            white=self.mask(before,(243,242,236))
            self.assertGreater(sum(white),300)
            self.assertEqual(white,self.mask(after,(243,242,236)))
            self.assertEqual(self.mask(before,(101,118,144)),self.mask(after,(101,118,144)))
            ink=[i%before.width for i,bit in enumerate(white) if bit]
            self.assertLess(max(ink),460)
            self.assertEqual(frames[60].getpixel((640,340)),(250,30,30))
            self.assertEqual(frames[60].tobytes(),frames[90].tobytes())
            self.evidence(frames,'reserved-header')
        finally:runner.close()

    def test_caption_orphan_balancing_preserves_unicode_prefix_positions(self):
        full='一二三四五六七八九十甲'
        d=self.value['data'];d.update(presenter=False,
            scenes=[{'id':'talk','type':'presenter','first_frame':0,'end_frame':180}],
            caption_style={'rect':[80,1400,800,220],'size':80,'color':'#00FF00'},
            captions=[{'text':full,'first_frame':0,'end_frame':180,'reveals':[
                {'first_frame':10,'end_char':3},{'first_frame':30,'end_char':6},{'first_frame':60,'end_char':11}]}])
        runner=PictureProgram(self.value,1080,1920,30)
        def ink(frame):
            image=frames[frame]
            return {divmod(i,image.width)[::-1] for i,bit in enumerate(self.mask(image,(0,255,0))) if bit}
        try:
            frames={frame:self.draw(runner,frame) for frame in (9,10,29,30,59,60,100)}
            self.assertFalse(ink(9))
            partial,middle,complete=ink(10),ink(30),ink(60)
            self.assertTrue(partial < middle < complete)
            self.assertEqual(frames[10].tobytes(),frames[29].tobytes())
            self.assertEqual(frames[30].tobytes(),frames[59].tobytes())
            self.assertEqual(frames[60].tobytes(),frames[100].tobytes())
            upper={point for point in complete if point[1]<1496}
            lower=complete-upper
            self.assertTrue(upper and lower)
            a=max(x for x,y in upper)-min(x for x,y in upper)
            b=max(x for x,y in lower)-min(x for x,y in lower)
            self.assertLess(max(a,b)/min(a,b),2)
            self.evidence(frames,'caption-orphan')
        finally:runner.close()

    def test_empty_slots_never_draw_numbers_or_change_later_content_ordinals(self):
        d=self.value['data'];d.update(width=540,height=960,presenter=False,captions=[],caption_style={},label='')
        nodes=[{'id':f'n{i}','rect':[15,130+i*150,400,140],'title':f'标题{i}',
                'first_frame':0 if i<2 else 60+i*15,'fade_frames':0,'items':[]} for i in range(4)]
        d['scenes']=[{'id':'slots','type':'board','first_frame':0,'end_frame':180,
            'board':{'width':432,'height':780,'transform':[1,0,0,1,70,30],'nodes':nodes}}]
        runner=PictureProgram(self.value,540,960,30)
        try:
            complete=self.draw(runner,120)
            occupied=deepcopy(self.value)
            actual=occupied['data']['scenes'][0]['board']['nodes']
            actual[2:2]=[{'id':f'slot{i}','rect':nodes[i]['rect'],'items':[]} for i in (2,3)]
            runner.request({'program':occupied})
            early,late=self.draw(runner,29),self.draw(runner,120)
            for top in (460,610):
                area=(95,top+4,150,top+100)
                self.assertEqual(sum(self.mask(early.crop(area),(101,118,144))),0)
                self.assertEqual(complete.crop(area).tobytes(),late.crop(area).tobytes())
            self.evidence({29:early,120:late},'empty-slot-numbers')
        finally:runner.close()


if __name__ == '__main__':
    unittest.main()
