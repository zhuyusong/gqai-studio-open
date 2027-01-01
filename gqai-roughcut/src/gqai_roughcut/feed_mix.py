"""Local feed-ad combinations, timeline reservations and FFmpeg rendering."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import random
import subprocess
import tempfile
import threading
import time
import uuid

from . import material_library
from .media import atomic_json, file_sha256, probe

GROUPS = {'hook': '开头', 'selling': '卖点', 'proof': '效果', 'cta': '结尾', 'general': '通用'}
LOCK = threading.RLock()
ACTIVE: dict[str, tuple[str, threading.Event]] = {}


class MixError(ValueError):
    pass


class Cancelled(MixError):
    pass


def directory(root: Path) -> Path:
    path = root / 'feed-mix'
    path.mkdir(parents=True, exist_ok=True)
    return path


def load(path: Path, default=None):
    return json.loads(path.read_text('utf-8')) if path.is_file() else default


def batch_path(root: Path, identity: str) -> Path:
    if len(identity) != 32 or any(c not in '0123456789abcdef' for c in identity):
        raise MixError('混剪任务不存在')
    path = directory(root) / identity / 'batch.json'
    if not path.is_file():
        raise MixError('混剪任务不存在')
    return path


def library(root: Path) -> list[dict]:
    groups = load(directory(root) / 'groups.json', {})
    return [{**material_library.public(asset), 'group': groups.get(asset['id'], 'general')}
            for asset in material_library.assets(root) if asset['kind'] in {'video', 'audio'}]


def set_group(root: Path, identity: str, group: str) -> None:
    if group not in GROUPS or material_library.selected(root, identity)['kind'] != 'video':
        raise MixError('请选择视频及有效分组')
    with LOCK:
        path = directory(root) / 'groups.json'
        groups = load(path, {})
        groups[identity] = group
        atomic_json(path, groups)


def batches(root: Path) -> list[dict]:
    result = []
    for path in directory(root).glob('*/batch.json'):
        value = load(path)
        # Interrupted jobs remain visible; restarting never silently repeats work.
        active = ACTIVE.get(str(root.resolve()))
        if value['status'] in {'queued', 'rendering'} and (active is None or active[0] != value['id']):
            value = {**value, 'status': 'interrupted', 'message': '上次运行已中断，可重新导出未完成的视频'}
        result.append(value)
    return sorted(result, key=lambda b: b['created_at'], reverse=True)


def timeline_similarity(left: dict, right: dict) -> float:
    """Measure reused source intervals, including reordered footage, in seconds."""
    def intervals(item):
        result = {}
        for clip in item['clips']:
            result.setdefault(clip['material_id'], []).append((clip['start'], clip['start'] + clip['duration']))
        merged = {}
        for key, ranges in result.items():
            output = []
            for start, end in sorted(ranges):
                if output and start <= output[-1][1]:
                    output[-1] = (output[-1][0], max(output[-1][1], end))
                else:
                    output.append((start, end))
            merged[key] = output
        return merged
    a, b = intervals(left), intervals(right)
    total_a = sum(e - s for ranges in a.values() for s, e in ranges)
    total_b = sum(e - s for ranges in b.values() for s, e in ranges)
    overlap = sum(max(0, min(e, y) - max(s, x)) for key, ranges in a.items()
                  for s, e in ranges for x, y in b.get(key, []))
    return overlap / max(.001, min(total_a, total_b))


def source_pool(root: Path, settings: dict) -> list[dict]:
    groups = load(directory(root) / 'groups.json', {})
    pool = []
    for identity in dict.fromkeys(settings['material_ids']):
        asset = material_library.selected(root, identity)
        if asset['kind'] != 'video':
            raise MixError('混剪素材必须为视频')
        media = probe(asset['path'])
        if not media.get('has_video') or media['duration_seconds'] < .25:
            raise MixError(f"素材过短或缺少视频轨道：{asset['name']}")
        pool.append({**asset, 'media': media, 'group': groups.get(identity, 'general')})
    if not pool:
        raise MixError('请至少选择一个视频素材')
    return pool


def variant(pool: list[dict], settings: dict, rng: random.Random, index: int) -> dict:
    frames = round(settings['duration'] * 30)
    clip_frames = max(15, round(settings['clip_duration'] * 30))
    count = max(1, math.ceil(frames / clip_frames))
    clips, used = [], {}
    remaining = frames
    for slot in range(count):
        wanted = 'hook' if slot == 0 else 'cta' if slot == count - 1 else ('selling' if slot % 2 else 'proof')
        length = min(clip_frames, remaining)
        candidates = []
        for asset in pool:
            capacity = math.floor(asset['media']['duration_seconds'] * 30)
            allowance = math.floor(frames * settings['max_source_ratio']) - used.get(asset['id'], 0)
            if min(capacity, allowance) >= length and (not clips or clips[-1]['material_id'] != asset['id'] or len(pool) == 1):
                candidates.append(asset)
        if not candidates:
            raise MixError('素材数量或时长不足，请增加素材、缩短单段时长或提高单素材占比上限')
        matching = [a for a in candidates if a['group'] == wanted]
        fallback = [a for a in candidates if a['group'] in {'general', 'selling', 'proof'}]
        asset = rng.choice(matching or fallback or candidates)
        available = max(0, math.floor(asset['media']['duration_seconds'] * 30) - length)
        start = rng.randint(0, available) / 30
        clips.append({'material_id': asset['id'], 'name': asset['name'], 'group': asset['group'],
                      'start': round(start, 6), 'duration': round(length / 30, 6)})
        used[asset['id']] = used.get(asset['id'], 0) + length
        remaining -= length
    titles = settings['titles']
    return {'id': uuid.uuid4().hex, 'index': index, 'clips': clips, 'status': 'planned',
            'title': titles[(index - 1) % len(titles)] if titles else '', 'progress': 0,
            'duration': frames / 30}


def choose_variant(pool, settings, rng, index, existing):
    last_error = None
    for _ in range(300):
        try:
            item = variant(pool, settings, rng, index)
        except MixError as exc:
            last_error = exc
            continue
        score = max((timeline_similarity(item, old) for old in existing), default=0)
        if score < settings['similarity_limit']:
            item['source_overlap'] = round(score, 4)
            return item
    raise MixError(str(last_error) if last_error else '素材可用组合不足，无法满足去重要求；请增加素材或减少条数')


def create_plan(root: Path, settings: dict) -> dict:
    with LOCK:
        pool = source_pool(root, settings)
        if settings.get('bgm_id'):
            audio = material_library.selected(root, settings['bgm_id'])
            if audio['kind'] != 'audio' or not probe(audio['path']).get('has_audio'):
                raise MixError('背景音乐必须为有效音频')
        existing = [item for batch in batches(root) for item in batch['items']
                    if item['status'] == 'ready' or batch['status'] in {'queued', 'rendering'}]
        seed = settings.get('seed')
        if seed is None:
            seed = random.SystemRandom().randrange(2**31)
        settings = {**settings, 'seed': seed}
        rng, items = random.Random(seed), []
        for index in range(1, settings['count'] + 1):
            items.append(choose_variant(pool, settings, rng, index, existing + items))
        identity = uuid.uuid4().hex
        folder = directory(root) / identity
        folder.mkdir()
        value = {'id': identity, 'created_at': time.time(), 'settings': settings,
                 'status': 'planned', 'message': '方案已生成，请检查素材顺序后导出', 'items': items}
        atomic_json(folder / 'batch.json', value)
        return value


def run_media(args: list[str], cancel: threading.Event, *, cwd: Path, timeout: int = 600) -> bytes:
    command = os.environ.get('GQAI_FFMPEG', 'ffmpeg')
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen([command, '-hide_banner', '-nostdin', '-loglevel', 'error', '-y', *args],
                                 stdout=subprocess.PIPE, stderr=errors, cwd=cwd,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel.is_set():
                    raise Cancelled('已取消导出，已完成的视频会保留')
                if time.monotonic() > deadline:
                    raise MixError('视频处理超时，请缩短视频或降低分辨率后重试')
                try:
                    output, _ = child.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if child.returncode:
                errors.seek(0)
                detail = errors.read()[-2000:].decode('utf-8', errors='replace')
                raise MixError('FFmpeg 处理失败：' + detail)
            return output
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()


def visual_signature(path: Path, duration: float, cancel: threading.Event) -> str:
    # Fixed sampling density makes signatures comparable across output durations.
    data = run_media(['-i', str(path), '-vf', f'fps=12/{duration:.6f},scale=8:8:flags=area',
                      '-frames:v', '12', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'],
                     cancel, cwd=path.parent, timeout=60)
    if len(data) != 12 * 8 * 8 * 3:
        raise MixError('成片抽帧校验失败')
    return data.hex()


def visual_similarity(left: str, right: str) -> float:
    a, b = bytes.fromhex(left), bytes.fromhex(right)
    if not a or len(a) != len(b):
        return 0
    return 1 - sum(abs(x - y) for x, y in zip(a, b)) / (255 * len(a))


def ass_text(text: str) -> str:
    return text.replace('\\', '＼').replace('{', '（').replace('}', '）').replace('\r', '').replace('\n', '\\N')


def ass_clock(seconds: float) -> str:
    ticks = round(seconds * 100)
    return f'{ticks // 360000}:{ticks // 6000 % 60:02d}:{ticks // 100 % 60:02d}.{ticks % 100:02d}'


def write_subtitles(path: Path, item: dict, settings: dict, width: int, height: int) -> bool:
    captions = settings['captions']
    if not captions and not item['title']:
        return False
    font_size = max(22, round(width * .043))
    text = (f'[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n'
            '[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n'
            f'Style: Caption,Microsoft YaHei,{font_size},&H00FFFFFF,&H00FFFFFF,&H00111111,&H90000000,-1,0,0,0,100,100,0,0,1,2,1,2,40,40,{round(height * .12)},1\n'
            f'Style: Title,Microsoft YaHei,{round(font_size * 1.2)},&H00FFFFFF,&H00FFFFFF,&H00111111,&H90000000,-1,0,0,0,100,100,0,0,1,2,1,8,40,40,{round(height * .10)},1\n'
            '[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n')
    if item['title']:
        text += f"Dialogue: 0,0:00:00.00,{ass_clock(item['duration'])},Title,,0,0,0,,{ass_text(item['title'])}\n"
    for i, line in enumerate(captions):
        text += (f"Dialogue: 0,{ass_clock(item['duration'] * i / len(captions))},"
                 f"{ass_clock(item['duration'] * (i + 1) / len(captions))},Caption,,0,0,0,,{ass_text(line)}\n")
    path.write_text(text, encoding='utf-8-sig')
    return True


def render_item(root: Path, folder: Path, item: dict, settings: dict, cancel: threading.Event, progress) -> tuple[Path, str]:
    width, height = (720, 1280) if settings['orientation'] == 'portrait' else (1280, 720)
    with tempfile.TemporaryDirectory(prefix='render-', dir=folder) as scratch:
        work = Path(scratch)
        segments = []
        for index, clip in enumerate(item['clips']):
            asset = material_library.selected(root, clip['material_id'])
            if file_sha256(asset['path']) != clip['material_id']:
                raise MixError('素材内容已变化，请重新导入并生成方案')
            media = probe(asset['path'])
            fit = (f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2'
                   if settings['fit'] == 'contain' else f'scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}')
            args = ['-ss', str(clip['start']), '-i', str(asset['path'])]
            has_audio = settings['keep_audio'] and media.get('has_audio')
            if not has_audio:
                args += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
            segment = work / f'clip-{index:03d}.mp4'
            args += ['-map', '0:v:0', '-map', '0:a:0' if has_audio else '1:a:0',
                     '-vf', fit + ',setsar=1,fps=30,setpts=PTS-STARTPTS',
                     '-af', 'aresample=48000,aformat=channel_layouts=stereo,apad',
                     '-t', str(clip['duration']), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
                     '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', '-ac', '2', str(segment)]
            run_media(args, cancel, cwd=work)
            segments.append(segment)
            progress(round((index + 1) / len(item['clips']) * 65))
        (work / 'clips.txt').write_text(''.join(f"file '{p.name}'\n" for p in segments), encoding='utf-8')
        joined = work / 'joined.mp4'
        run_media(['-f', 'concat', '-safe', '1', '-i', 'clips.txt', '-c', 'copy', str(joined)], cancel, cwd=work)
        subtitles = write_subtitles(work / 'captions.ass', item, settings, width, height)
        output = folder / (item['id'] + '.mp4')
        temporary = work / 'final.mp4'
        args = ['-i', str(joined)]
        if settings.get('bgm_id'):
            bgm = material_library.selected(root, settings['bgm_id'])
            args += ['-stream_loop', '-1', '-i', str(bgm['path']), '-filter_complex',
                     f"[1:a]volume={settings['bgm_volume']}[music];[0:a][music]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]", '-map', '0:v:0', '-map', '[a]']
        else:
            args += ['-map', '0:v:0', '-map', '0:a:0']
        if subtitles:
            args += ['-vf', 'subtitles=captions.ass', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21']
        else:
            args += ['-c:v', 'copy']
        args += ['-t', str(item['duration']), '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', str(temporary)]
        run_media(args, cancel, cwd=work)
        progress(85)
        info = probe(temporary)
        if abs(info['duration_seconds'] - item['duration']) > .15 or not info.get('has_audio'):
            raise MixError('成片时长或音轨校验失败')
        signature = visual_signature(temporary, item['duration'], cancel)
        temporary.replace(output)
        return output, signature


def render_batch(root: Path, identity: str, cancel: threading.Event) -> None:
    path = batch_path(root, identity)
    value = load(path)
    def save():
        with LOCK:
            atomic_json(path, value)
    try:
        value.update(status='rendering', message='正在本机导出，请保持程序运行')
        save()
        pool = source_pool(root, value['settings'])
        rng = random.Random(value['settings']['seed'] + 1)
        known = [item for batch in batches(root) for item in batch['items'] if item['status'] == 'ready']
        for item in value['items']:
            if item['status'] == 'ready':
                continue
            if cancel.is_set():
                raise Cancelled('已取消导出，已完成的视频会保留')
            def progress(number):
                item.update(progress=number)
                save()
            try:
                for attempt in range(3):
                    item.update(status='rendering', progress=0, attempt=attempt + 1, error='')
                    save()
                    output, signature = render_item(root, path.parent, item, value['settings'], cancel, progress)
                    duplicate = next((old for old in known if old.get('visual_signature') and
                                      visual_similarity(signature, old['visual_signature']) >= .96), None)
                    if duplicate is None:
                        item.update(status='ready', progress=100, visual_signature=signature,
                                    file=output.name, sha256=file_sha256(output))
                        known.append(item.copy())
                        break
                    output.unlink(missing_ok=True)
                    if attempt == 2:
                        raise MixError('成片画面与历史视频过于相似，重排三次仍未通过；请补充不同画面素材')
                    other = [old for old in value['items'] if old['id'] != item['id']]
                    replacement = choose_variant(pool, value['settings'], rng, item['index'], known + other)
                    item.update(clips=replacement['clips'], source_overlap=replacement['source_overlap'])
                save()
            except Cancelled:
                item.update(status='cancelled', error='已取消')
                raise
            except Exception as exc:
                item.update(status='failed', error=str(exc)[-2400:], progress=0)
                save()
        ready = sum(item['status'] == 'ready' for item in value['items'])
        value.update(status='completed' if ready == len(value['items']) else 'partial',
                     message=f"导出完成：{ready}/{len(value['items'])} 条通过校验")
    except Cancelled as exc:
        value.update(status='cancelled', message=str(exc))
    except Exception as exc:
        value.update(status='failed', message=str(exc)[-2400:])
    finally:
        for item in value['items']:
            if item['status'] == 'rendering':
                item.update(status='failed', error='导出中断，可重试')
        save()


def public_batch(value: dict) -> dict:
    items = []
    for item in value['items']:
        clean = {k: v for k, v in item.items() if k not in {'visual_signature', 'file'}}
        if item['status'] == 'ready':
            clean['url'] = f"/api/feed-mix/batches/{value['id']}/videos/{item['id']}"
        items.append(clean)
    return {**value, 'items': items}
