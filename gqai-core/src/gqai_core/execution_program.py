"""Run model-authored picture programs in an isolated, network-free browser."""
from __future__ import annotations
import argparse
import base64
from fractions import Fraction
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from queue import Queue, Empty
import threading
from PIL import Image, ImageFont
from .contracts import sha256
from .workspace import resolve_in_workspace, workspace_root

SCHEMA = 'gqai-picture-program-1.0'
RUNTIME = Path(__file__).parent / 'backends/hyperframes/runtime'
REQUEST_TIMEOUT_SECONDS = 75


class LocalExecutionResourceError(RuntimeError):
    """A local deadline says nothing conclusive about model-code correctness."""
    def __init__(self, message, *, phase, frame=None, deadline_ms=75000,
                 code='picture_local_timeout'):
        super().__init__(message)
        self.code, self.phase = code, phase
        self.frame, self.deadline_ms = frame, deadline_ms
        self.details = {'code': code, 'phase': phase, 'frame': frame, 'deadline_ms': deadline_ms}


def validate(program, *, frames=None):
    if (not isinstance(program, dict) or set(program)-{'schema','code','renderer','data','requires_subject','assets','asset_geometry'}
            or program.get('schema') != SCHEMA
            or type(program.get('requires_subject', False)) is not bool):
        raise ValueError('画面执行程序需要合法schema、code和requires_subject')
    if 'asset_geometry' in program and program['asset_geometry'] != 'natural':
        raise ValueError('asset_geometry仅支持显式natural，旧Canvas缺省保留输出画幅')
    if 'renderer' in program:
        from .host_scenes import RENDERER
        if program['renderer'] not in {RENDERER, 'image-pipeline-v1'} or 'code' in program:
            raise ValueError('画面renderer必须为host-scenes-v1或image-pipeline-v1，且与code互斥')
    elif not isinstance(program.get('code'), str) or not 1 <= len(program['code']) <= 60000:
        raise ValueError('画面执行程序需要有效code或renderer')
    if 'data' in program:
        if not isinstance(program['data'], dict):
            raise ValueError('画面程序data需要JSON对象')
        def json_value(value, depth=0):
            if depth > 32:
                raise ValueError('画面程序data嵌套过深')
            if value is None or type(value) in (str, bool, int):
                return
            if type(value) is float and math.isfinite(value):
                return
            if isinstance(value, list):
                for child in value:json_value(child, depth + 1)
                return
            if isinstance(value, dict) and all(isinstance(key, str) for key in value):
                for child in value.values():json_value(child, depth + 1)
                return
            raise ValueError('画面程序data必须是有限数值的纯JSON')
        json_value(program['data'])
        if len(json.dumps(program['data'], ensure_ascii=False).encode('utf-8')) > 2000000:
            raise ValueError('画面程序data过大')
    assets = program.get('assets', [])
    if not isinstance(assets, list) or len(assets)>16:
        raise ValueError('画面素材列表无效')
    ids = set()
    for asset in assets:
        if (not isinstance(asset, dict) or set(asset)-{'id','kind','source','prompt','uri','sha256'}
                or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}',str(asset.get('id','')))
                or asset['id'] in ids or asset.get('kind') not in ('image','video')
                or not isinstance(asset.get('uri'),str)
                or not re.fullmatch(r'[a-f0-9]{64}',str(asset.get('sha256','')))):
            raise ValueError('画面素材必须由宿主绑定真实文件和SHA-256')
        ids.add(asset['id'])
    if program.get('renderer') == 'image-pipeline-v1':
        from .image_pipeline import validate_pipeline
        data = program.get('data')
        if (not isinstance(data, dict) or set(data) != {'pipeline', 'duration_frames'}
                or type(data['duration_frames']) is not int or data['duration_frames'] < 1
                or (frames is not None and data['duration_frames'] != frames)):
            raise ValueError('image-pipeline-v1需要pipeline与匹配项目的duration_frames')
        reserved = {'base_video', 'source', 'original', 'captions', 'subject'}
        if ids & reserved:
            raise ValueError('管线素材id不能覆盖画面输入保留名称')
        checked = validate_pipeline(data['pipeline'], data['duration_frames'], available_sources=reserved | ids,
                                    runtime_root=RUNTIME)
        for node in checked['nodes']:
            if node['op'] == 'source' and node['source'] in reserved:
                if node.get('source_start_frame', 0):
                    raise ValueError('当前画面输入不支持偏移；需要偏移时请绑定独立视频素材')
                if node['source'] == 'subject' and not program.get('requires_subject'):
                    raise ValueError('管线使用subject时需要requires_subject=true')
    elif 'renderer' in program:
        from .host_scenes import validate as validate_scenes
        validate_scenes(program.get('data'), assets, frames=frames)
    return program


def png(image):
    # These frames cross a local pipe on every project frame. Prefer fast
    # lossless compression over archival size; retain exact RGB/alpha pixels.
    output = BytesIO(); image.save(output,format='PNG',compress_level=1)
    return base64.b64encode(output.getvalue()).decode('ascii')


class _VideoAsset:
    """Decode an asset on the project clock, retaining its display aspect ratio."""
    def __init__(self, path, width, height, fps, *, natural_geometry=True, loop=True):
        from .commercial_render import _probe, _tool
        video = next((stream for stream in _probe(path).get('streams', [])
                      if stream.get('codec_type') == 'video'), None)
        if video is None or not video.get('width') or not video.get('height'):
            raise ValueError('执行素材视频没有有效画幅')
        try:
            sar = Fraction(video.get('sample_aspect_ratio', '1:1').replace(':', '/'))
        except (ValueError, ZeroDivisionError):
            sar = Fraction(1)
        if sar <= 0:
            sar = Fraction(1)
        display_width, display_height = video['width'] * float(sar), video['height']
        rotation = next((data.get('rotation', 0) for data in video.get('side_data_list', [])
                         if 'rotation' in data), video.get('tags', {}).get('rotate', 0))
        if round(float(rotation)) % 180 == 90:
            display_width, display_height = display_height, display_width
        if natural_geometry:
            scale = min(1, width / display_width, height / display_height)
            self.size = (max(1, round(display_width * scale)), max(1, round(display_height * scale)))
        else:
            # Saved Canvas code may rely on drawImage(asset, x, y) receiving
            # output-sized video bitmaps. New programs opt into natural geometry.
            self.size = (width, height)
        self.command = [_tool('ffmpeg'), '-v', 'error', '-nostdin', *(['-stream_loop', '-1'] if loop else []),
                        '-i', str(path), '-map', '0:v:0', '-an', '-vf',
                        f'fps={fps},scale={self.size[0]}:{self.size[1]},setsar=1',
                        '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
        self.process = None
        self.index = -1
        self.image = None
        self._start()

    def _start(self):
        self.close()
        self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.index = -1
        self.image = None

    def frame(self, frame):
        if type(frame) is not int or frame < 0:
            raise ValueError('执行素材视频需要非负整数项目帧')
        if frame < self.index:
            self._start()
        length = self.size[0] * self.size[1] * 3
        while self.index < frame:
            data = bytearray()
            while len(data) < length:
                chunk = self.process.stdout.read(length - len(data))
                if not chunk:
                    raise ValueError('执行素材视频没有完整画面帧')
                data.extend(chunk)
            self.index += 1
            if self.index == frame:
                self.image = Image.frombytes('RGB', self.size, bytes(data))
        return self.image

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                if stream is not None:
                    stream.close()
            self.process = None


def _word_snapshot(words):
    """Keep the host's final word clock separate from model-owned program data."""
    words = [] if words is None else words
    if not isinstance(words, list):
        raise ValueError('画面词钟需要最终ASR列表')
    previous_end = 0
    for word in words:
        if (not isinstance(word, dict) or set(word)-{'id','text','start_ms','end_ms'}
                or not isinstance(word.get('text'), str) or not word['text']
                or type(word.get('start_ms')) not in (int,float) or not math.isfinite(word['start_ms'])
                or type(word.get('end_ms')) not in (int,float) or not math.isfinite(word['end_ms'])
                or word['start_ms'] < previous_end or word['end_ms'] <= word['start_ms']):
            raise ValueError('画面词钟需要原文和有序不重叠的毫秒区间')
        previous_end = word['end_ms']
    return json.loads(json.dumps(words, ensure_ascii=False, allow_nan=False))


class PictureProgram:
    def __init__(self, program, width, height, fps, *, words=None):
        self.program=json.loads(json.dumps(validate(program))); self.width=width; self.height=height; self.fps=fps
        if self.program.get('renderer') == 'image-pipeline-v1':
            from .image_pipeline import compile_pipeline
            self.program['data']['pipeline'] = compile_pipeline(self.program['data']['pipeline'], RUNTIME)
        self.words=_word_snapshot(words)
        self.images={}; self.videos={}; self.asset_paths=[]; self.font_evidence=[]
        self.process=None
        scratch=workspace_root()/'runtime';scratch.mkdir(exist_ok=True)
        self.temporary=tempfile.TemporaryDirectory(prefix='execution-browser-',dir=scratch,ignore_cleanup_errors=True)
        try:
            from .commercial_typography import font_path
            fonts=[]
            if program.get('renderer')=='host-scenes-v1':
                path=font_path('noto_bold')
                digest=sha256(path)
                font=ImageFont.truetype(str(path),32)
                missing=bytes(font.getmask(chr(0x10FFFF)))
                def texts(value):
                    if isinstance(value,dict):
                        for key,child in value.items():
                            if key in ('text','title','subtitle','label') and isinstance(child,str):yield child
                            else:yield from texts(child)
                    elif isinstance(value,list):
                        for child in value:yield from texts(child)
                characters=set('0123456789'+''.join(texts(program['data'])))
                for character in characters:
                    if not character.isspace():
                        mask=font.getmask(character)
                        if not mask.getbbox() or bytes(mask)==missing:
                            raise ValueError(f'画面字体缺少字形{character!r}：{path}')
                self.font_evidence=[{'family':'GQAIHostSans','path':str(path),'sha256':digest,'weight':'700'}]
                fonts=[{'family':'GQAIHostSans','data':base64.b64encode(path.read_bytes()).decode('ascii'),'weight':'700'}]
                if sha256(path)!=digest:raise ValueError('画面字体加载期间变化')
            else:
                for face,weight in (('noto_medium','500'),('noto_bold','700')):
                    path=font_path(face)
                    digest=sha256(path)
                    fonts.append({'family':'GQAISans','data':base64.b64encode(path.read_bytes()).decode('ascii'),
                                  'weight':weight})
                    self.font_evidence.append({'family':'GQAISans','path':str(path),'sha256':digest,'weight':weight})
                    if sha256(path)!=digest:raise ValueError('画面字体加载期间变化')
            for asset in program.get('assets',[]):
                path=resolve_in_workspace(asset['uri'],must_be_file=True)
                if sha256(path)!=asset['sha256']:raise ValueError('执行素材摘要已变化')
                self.asset_paths.append((path,asset['sha256']))
                if asset['kind']=='image':
                    with Image.open(path) as image:self.images[asset['id']]=image.convert('RGBA')
                else:
                    natural = (self.program.get('renderer') == 'host-scenes-v1'
                               or self.program.get('asset_geometry') == 'natural')
                    self.videos[asset['id']]=_VideoAsset(path,width,height,fps,natural_geometry=natural,
                        loop=self.program.get('renderer') != 'image-pipeline-v1')
            node=os.environ.get('GQAI_NODE') or shutil.which('node')
            if not node:raise ValueError('执行画面程序需要Node运行时')
            self.process=subprocess.Popen([node,str(RUNTIME/'execution-worker.mjs')],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
                env=dict(os.environ,GQAI_EXECUTION_TEMP=self.temporary.name,TEMP=self.temporary.name,TMP=self.temporary.name),
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.responses=Queue()
            def read_responses():
                for line in self.process.stdout:self.responses.put(line)
                self.responses.put('')
            threading.Thread(target=read_responses,daemon=True).start()
            self.initialization=self.request({'program':self.program,'fonts':fonts,'words':self.words,
                                             'images':{key:png(image) for key,image in self.images.items()}})
            if self.initialization.get('font_families')!=[font['family'] for font in fonts]:
                raise ValueError('画面字体未在浏览器中显式加载')
        except BaseException:self.close();raise

    def request(self, value):
        if getattr(self, '_local_failure', None) is not None:
            raise self._local_failure
        self.process.stdin.write(json.dumps(value,ensure_ascii=False)+'\n');self.process.stdin.flush()
        frame=value.get('frame')
        if frame is None and value.get('check_frames'):
            frame=value['check_frames'][0]
        try:line=self.responses.get(timeout=REQUEST_TIMEOUT_SECONDS)
        except Empty:
            error=LocalExecutionResourceError('本机画面执行器等待超时，已停止且未重放本轮请求',
                phase='transport', frame=frame,
                deadline_ms=REQUEST_TIMEOUT_SECONDS*1000)
            self._stop_local_request(error)
            raise error from None
        if not line:
            error=self.process.stderr.read()
            raise ValueError('画面执行器未就绪：'+error[:1600])
        result=json.loads(line)
        if result.get('error'):
            if result.get('code') == 'picture_local_timeout':
                phase,frame,deadline=result.get('phase'),result.get('frame'),result.get('deadline_ms')
                deadlines={'initialization':30000,'prepare':30000,'draw':5000,'capture':30000,'transport':75000}
                allowed_frames=value.get('check_frames',[value.get('frame')])
                if (phase not in deadlines or deadline != deadlines.get(phase)
                        or (frame is not None and (type(frame) is not int or frame < 0))
                        or type(deadline) is not int or deadline <= 0
                        or (value.get('program') is not None and (phase!='initialization' or frame is not None))
                        or (value.get('program') is None and (phase=='initialization' or frame not in allowed_frames))):
                    raise ValueError('画面执行器返回无效的本机等待凭证')
                error=LocalExecutionResourceError('本机画面执行等待超时，原程序未判错且请求未重放：'+result['error'],
                    phase=phase,frame=frame,deadline_ms=deadline)
                self._stop_local_request(error)
                raise error
            raise ValueError('画面执行失败：'+result['error'])
        return result

    def _stop_local_request(self, error):
        self._local_failure=error
        if self.process.poll() is None:
            self._kill_worker()

    def _kill_worker(self):
        """Stop this worker and its own Chromium children before removing TEMP."""
        process = self.process
        if os.name == 'nt' and type(process.pid) is int:
            # Killing only Node leaves Chromium holding its profile files open.
            # /T is limited to the process tree that this instance started.
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if process.poll() is None:
            process.kill()
        process.wait()

    def draw(self, original, source, captions, subject, frame, *, capture=True):
        assets={}
        pipeline_sources = {}
        if self.program.get('renderer') == 'image-pipeline-v1':
            for node in self.program['data']['pipeline']['nodes']:
                if node['op'] == 'source' and node['source'] in self.videos:
                    selected = node.get('source_start_frame', 0) + frame
                    pipeline_sources[node['id']] = png(self.videos[node['source']].frame(selected))
        else:
            for key,video in self.videos.items():
                assets[key]=png(video.frame(frame))
        packet={'width':self.width,'height':self.height,'fps':self.fps,'frame':frame,
            'original':png(original),'source':png(source),'captions':png(captions),
            'subject':png(subject) if subject is not None else None,'assets':assets}
        if pipeline_sources:
            packet['pipeline_sources'] = pipeline_sources
        if not capture:
            packet['check_frames'] = [frame]
        result=self.request(packet)
        if not capture:
            if result.get('checked_frames') != [frame]:
                raise ValueError('执行程序没有确认当前真实项目帧')
            return None
        with Image.open(BytesIO(base64.b64decode(result['png']))) as image:
            if image.size!=(self.width,self.height):raise ValueError('执行程序改变了项目画幅')
            return image.convert('RGB')

    def close(self):
        process=getattr(self,'process',None)
        if process is not None and process.poll() is None:
            try:
                process.stdin.write('{"close":true}\n');process.stdin.flush();process.wait(timeout=10)
            except (OSError,subprocess.TimeoutExpired):pass
        for video in getattr(self,'videos',{}).values():
            video.close()
        for process in [getattr(self,'process',None)]:
            if process is None:continue
            if process.poll() is None:self._kill_worker()
            for stream in (process.stdin,process.stdout,process.stderr):
                if stream is not None:stream.close()
        if getattr(self,'temporary',None):self.temporary.cleanup()

    def verify_assets(self):
        if any(sha256(path)!=digest for path,digest in self.asset_paths):
            raise ValueError('执行素材在渲染期间变化')
        if any(sha256(Path(font['path']))!=font['sha256'] for font in self.font_evidence):
            raise ValueError('画面字体在渲染期间变化')


def check(program, width, height, fps, frames, *, words=None, all_frames=False):
    validate(program, frames=frames)
    runner=PictureProgram(program,width,height,fps,words=words)
    try:
        source=Image.new('RGB',(width,height),'#20242a')
        transparent=Image.new('RGBA',(width,height))
        if not all_frames:
            selected=sorted({0,frames//2,frames-1})
            for frame in selected:
                runner.draw(source,source,transparent,transparent,frame)
            runner.verify_assets()
            result={'checked_frames':selected,'runtime_sha256':sha256(RUNTIME/'execution-runtime.js'),
                    'fonts':runner.font_evidence}
            if program.get('renderer')=='host-scenes-v1':
                result.update(renderer_sha256=sha256(RUNTIME/'host-scenes.js'))
            return result
        packet={'width':width,'height':height,'fps':fps,
            'original':png(source),'source':png(source),'captions':png(transparent),
            'subject':png(transparent),'assets':{key:png(video.frame(0)) for key,video in runner.videos.items()}}
        checked=[]
        for first in range(0,frames,32):
            selected=list(range(first,min(first+32,frames)))
            result=runner.request(dict(packet,check_frames=selected))
            if result.get('checked_frames')!=selected:
                raise ValueError('执行程序未完成连续项目帧运行检查')
            checked.extend(selected)
        runner.verify_assets()
        result={'checked_frames':checked,'program_frames_evaluated':frames,
                'runtime_sha256':sha256(RUNTIME/'execution-runtime.js'),
                'worker_sha256':sha256(RUNTIME/'execution-worker.mjs'),
                'fonts':runner.font_evidence,'scope':'consecutive_dummy_frames_static_video_assets',
                'full_video_rendered':False,'visual_verified':False}
        if program.get('renderer')=='host-scenes-v1':
            result.update(renderer_sha256=sha256(RUNTIME/'host-scenes.js'),fonts=runner.font_evidence)
        return result
    finally:runner.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--check',type=Path,required=True)
    parser.add_argument('--all-frames',action='store_true')
    args=parser.parse_args();plan=json.loads(args.check.read_text('utf-8'))
    print(json.dumps(check(plan['execution_program'],plan['width'],plan['height'],plan['fps'],plan['frames'],
                           words=plan.get('asr_words'),all_frames=args.all_frames)))
