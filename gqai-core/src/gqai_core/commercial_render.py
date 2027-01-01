"""Render source-bound commercial plans through Core's local media stack."""
from __future__ import annotations
import argparse
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from uuid import uuid4
from PIL import Image, ImageDraw, ImageFilter
from . import commercial_typography as typography
from .commercial_motion import MOTION_KEYS, MOTION_VERSION, motion_state, smooth
from .contracts import atomic_write_json, load_json, sha256
from .errors import (AssetMismatchError, ContractError, CoreError, OutputExistsError,
                     RenderFailedError, RuntimeUnavailableError)
from .matte_contract import load_matte_artifact
from .resources import MatteResourceProvider
from .workspace import resolve_in_workspace, workspace_root

SCHEMA = 'gqai-commercial-composition-1.0'
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
HASH = re.compile(r'^[0-9a-fA-F]{64}$')
IDENTIFIER = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,95}$')
ROLES = frozenset(typography.STYLE)
GRADE = 'eq=contrast=1.025:brightness=0.01:saturation=0.88'


def display_text(value):
    return ''.join(c for c in value if not unicodedata.category(c).startswith('P') or c in '?？')


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()


def _fail(message, field='plan'):
    raise ContractError(message, phase='commercial_validation', details={'field': field})


def _number(value, field, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        _fail(f'{field} requires a finite number from {low} to {high}', field)


def _integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        _fail(f'{field} requires an integer from {low} to {high}', field)


def _color(value, field):
    if not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value):
        _fail(f'{field} must use #RRGGBB', field)


def validate_plan(plan):
    """Validate exact source coverage and real word clocks without mutating input."""
    if not isinstance(plan, dict) or plan.get('schema') != SCHEMA:
        _fail(f'commercial plan must use {SCHEMA}')
    allowed = {'schema', 'source_sha256', 'words_sha256', 'timing_origin', 'original_text',
        'asr_words', 'width', 'height', 'fps', 'frames', 'events', 'panels', 'scenes',
        'sound_events', 'design_profile', 'design_summary', 'coordinate_contract',
        'source_coverage', 'subject_occlusion', 'face_samples', 'face_evidence',
        'visual_acceptance', 'layout_repairs', 'execution_program'}
    if set(plan) - allowed:
        _fail('unknown commercial plan fields: ' + ', '.join(sorted(set(plan) - allowed)))
    for key in ('source_sha256', 'words_sha256'):
        if not isinstance(plan.get(key), str) or not HASH.fullmatch(plan[key]):
            _fail(f'{key} requires a SHA-256 digest', key)
    if plan.get('timing_origin') != 'final_asr':
        _fail('commercial timing must originate from final_asr', 'timing_origin')
    for key in ('width', 'height'):
        _integer(plan.get(key), key, 64, 8192)
        if plan[key] % 2:
            _fail('H.264 picture dimensions must be even', key)
    _integer(plan.get('fps'), 'fps', 1, 120)
    _integer(plan.get('frames'), 'frames', 1, 120 * 60 * 60)
    if plan.get('execution_program') is not None:
        from .execution_program import validate
        validate(plan['execution_program'], frames=plan['frames'])
    original = plan.get('original_text')
    if (not isinstance(original, str) or not original or len(original) > 100000
            or any(unicodedata.category(c).startswith('C') for c in original)):
        _fail('original_text requires printable source text', 'original_text')
    words = plan.get('asr_words')
    if not isinstance(words, list) or not words or canonical_hash(words) != plan['words_sha256']:
        _fail('asr_words canonical SHA-256 differs from words_sha256', 'asr_words')
    char_starts, last_end, texts, offsets = [], -1, [], [0]
    for word in words:
        if (not isinstance(word, dict) or set(word) - {'id', 'text', 'start_ms', 'end_ms'}
                or not isinstance(word.get('text'), str) or not word['text']):
            _fail('asr_words require text/start_ms/end_ms and optional id', 'asr_words')
        _number(word.get('start_ms'), 'word.start_ms', 0, plan['frames'] / plan['fps'] * 1000)
        _number(word.get('end_ms'), 'word.end_ms', word['start_ms'], plan['frames'] / plan['fps'] * 1000)
        if word['end_ms'] <= word['start_ms'] or word['start_ms'] < last_end:
            _fail('asr_words require ordered non-overlapping positive intervals', 'asr_words')
        last_end = word['end_ms']
        texts.append(word['text'])
        offsets.append(offsets[-1] + len(word['text']))
        char_starts.extend([math.ceil(word['start_ms'] * plan['fps'] / 1000 - 1e-9)] * len(word['text']))
    if ''.join(texts) != original:
        _fail('asr_words must concatenate to original_text exactly', 'asr_words')
    values = plan.get('events')
    if not isinstance(values, list) or not 1 <= len(values) <= 2000:
        _fail('events must contain 1..2000 source-bound text layers', 'events')
    cover = [0] * len(original)
    identities, source_order = set(), []
    fields = {'id', 'text', 'source_quote', 'source_char_range', 'start_frame', 'end_frame',
        'x', 'y', 'size', 'role', 'runs', 'vertical', 'line_step', 'layer', 'motion_key',
        'inherit_at_frame', 'inherit_y', 'inherit_scale', 'inherit_alpha', 'inherit_role',
        'exit_start_frame', 'representation', 'opacity', 'enter_frames', 'transition_frames',
        'decorative', 'scene_id', 'first_word', 'end_word', 'semantic_role', 'bbox_norm', 'reading_region_shift'}
    for event in values:
        if not isinstance(event, dict) or set(event) - fields:
            _fail('event contains unsupported fields', 'events')
        name = event.get('id')
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or name in identities:
            _fail('text and panel ids must be unique safe identifiers', 'event.id')
        identities.add(name)
        text, quote, bounds = event.get('text'), event.get('source_quote'), event.get('source_char_range')
        if (not isinstance(text, str) or not text.strip() or len(text) > 500 or text != display_text(text)
                or any(unicodedata.category(c).startswith('C') for c in text)):
            _fail('display text requires a printable line with question-mark punctuation only', name)
        if (not isinstance(bounds, list) or len(bounds) != 2 or any(type(v) is not int for v in bounds)
                or not 0 <= bounds[0] < bounds[1] <= len(original) or original[bounds[0]:bounds[1]] != quote):
            _fail('source_char_range/source_quote differ from original_text', name)
        representation = event.get('representation', 'literal')
        ordinals = dict(zip(('第一', '第二', '第三', '第四', '第五', '第六', '第七', '第八', '第九'), map(str, range(1, 10))))
        if representation == 'ordinal':
            expected = ordinals.get(display_text(quote))
            if expected is None or text not in (expected, expected.zfill(2)):
                _fail('ordinal representation only supports original 第一 through 第九', name)
        elif representation != 'literal' or text != display_text(quote):
            _fail('display text changes the authored source quote', name)
        if 'decorative' in event and type(event['decorative']) is not bool:
            _fail('decorative must be boolean', name)
        if not event.get('decorative'):
            for position in range(*bounds):
                cover[position] += 1
        start, end = event.get('start_frame'), event.get('end_frame')
        _integer(start, f'{name}.start_frame', 0, plan['frames'] - 1)
        _integer(end, f'{name}.end_frame', start + 1, plan['frames'])
        if 'first_word' in event:
            _integer(event['first_word'], f'{name}.first_word', 0, len(words)-1)
            if event['first_word'] != bisect_right(offsets, bounds[0])-1:
                _fail('first_word metadata differs from source span', name)
        if 'end_word' in event:
            _integer(event['end_word'], f'{name}.end_word', 1, len(words))
            if event['end_word'] != bisect_left(offsets, bounds[1]):
                _fail('end_word metadata differs from source span', name)
        for key in ('scene_id', 'semantic_role'):
            if key in event and (not isinstance(event[key], str) or not event[key]):
                _fail(f'{key} metadata requires a nonempty string', name)
        if 'bbox_norm' in event:
            box = event['bbox_norm']
            if not isinstance(box, list) or len(box) != 4:
                _fail('bbox_norm metadata requires four normalized bounds', name)
            for coordinate in box:
                _number(coordinate, f'{name}.bbox_norm', 0, 1)
            if box[0] >= box[2] or box[1] >= box[3]:
                _fail('bbox_norm metadata must have positive area', name)
        if 'reading_region_shift' in event:
            _number(event['reading_region_shift'], f'{name}.reading_region_shift', -plan['height'], plan['height'])
        if abs(start - char_starts[bounds[0]]) > 1:
            _fail('event entrance differs from its final ASR word anchor', name)
        if not event.get('decorative'):
            source_order.append((bounds[0], start))
        for key, low, high in (('x', 0, plan['width']), ('y', 0, plan['height']), ('size', 8, min(2048, plan['height']))):
            _number(event.get(key), f'{name}.{key}', low, high)
        if event.get('role', 'body') not in ROLES or event.get('inherit_role', 'muted') not in ROLES:
            _fail('unknown commercial typography role', name)
        if event.get('layer', 'front') not in ('front', 'behind'):
            _fail('layer must be front or behind', name)
        if event.get('motion_key', 'body') not in MOTION_KEYS:
            _fail('unknown commercial motion_key', name)
        if 'vertical' in event and type(event['vertical']) is not bool:
            _fail('vertical must be boolean', name)
        for key, low, high in (('line_step', 1, plan['height']), ('inherit_y', 0, plan['height']),
            ('inherit_scale', .1, 2), ('inherit_alpha', 0, 1), ('opacity', 0, 1)):
            if key in event:
                _number(event[key], f'{name}.{key}', low, high)
        for key in ('inherit_at_frame', 'exit_start_frame'):
            if key in event:
                _integer(event[key], f'{name}.{key}', start, end)
        for key in ('enter_frames', 'transition_frames'):
            if key in event:
                _integer(event[key], f'{name}.{key}', 0 if key == 'enter_frames' else 1, plan['fps'] * 3)
        if 'runs' in event:
            runs = event['runs']
            if (not isinstance(runs, list) or not runs or any(not isinstance(run, dict)
                    or set(run) - {'text', 'role'} or not isinstance(run.get('text'), str)
                    or not run['text'] or run.get('role', event.get('role', 'body')) not in ROLES for run in runs)
                    or ''.join(run['text'] for run in runs) != text):
                _fail('runs must exactly cover text and select declared roles', name)
    if any(value != 1 for value in cover):
        _fail('source character coverage must be exactly once, including source punctuation', 'events')
    ordered = sorted(source_order)
    if any(current[1] < previous[1] for previous, current in zip(ordered, ordered[1:])):
        _fail('display entrances must retain source order', 'events')
    panels = plan.get('panels', [])
    if not isinstance(panels, list) or len(panels) > 500:
        _fail('panels require at most 500 objects', 'panels')
    panel_fields = {'id', 'start_frame', 'end_frame', 'x', 'y', 'width', 'height', 'fill', 'alpha', 'border', 'radius', 'border_alpha', 'scene_id', 'layer'}
    for panel in panels:
        if not isinstance(panel, dict) or set(panel) - panel_fields:
            _fail('panel contains unsupported fields', 'panels')
        name = panel.get('id')
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or name in identities:
            _fail('text and panel ids must be unique safe identifiers', 'panel.id')
        identities.add(name)
        _integer(panel.get('start_frame'), f'{name}.start_frame', 0, plan['frames'] - 1)
        _integer(panel.get('end_frame'), f'{name}.end_frame', panel['start_frame'] + 1, plan['frames'])
        for key, high in (('x', plan['width']), ('y', plan['height']), ('width', plan['width']), ('height', plan['height'])):
            _number(panel.get(key), f'{name}.{key}', 0 if key in ('x', 'y') else 1, high)
        if panel['x'] + panel['width'] > plan['width'] or panel['y'] + panel['height'] > plan['height']:
            _fail('panel is outside the picture', name)
        if panel.get('layer', 'front') != 'front':
            _fail('commercial panels currently require front layer', name)
        if 'scene_id' in panel and (not isinstance(panel['scene_id'], str) or not panel['scene_id']):
            _fail('panel scene_id metadata requires a nonempty string', name)
        _color(panel.get('fill', '#12191E'), name)
        if panel.get('border') is not None:
            _color(panel['border'], name)
        for key, high in (('alpha', 1), ('border_alpha', 1), ('radius', min(plan['width'], plan['height']) / 2)):
            if key in panel:
                _number(panel[key], f'{name}.{key}', 0, high)
    for key in ('coordinate_contract', 'subject_occlusion', 'face_evidence', 'visual_acceptance', 'design_profile', 'design_summary'):
        if key in plan and not isinstance(plan[key], str):
            _fail(f'{key} metadata requires a string', key)
    coverage = plan.get('source_coverage')
    if coverage is not None:
        if (not isinstance(coverage, dict) or coverage.get('exactly_once') is not True
                or coverage.get('source_char_count') != len(original)):
            _fail('source_coverage metadata differs from verified source coverage', 'source_coverage')
    for key in ('scenes', 'sound_events', 'face_samples', 'layout_repairs'):
        if key in plan and not isinstance(plan[key], list):
            _fail(f'{key} metadata must be an array', key)
    return deepcopy(plan)


def _tool(name):
    found = os.environ.get(f'GQAI_{name.upper()}', '').strip() or shutil.which(name)
    if not found:
        candidate = Path('C:/ffmpeg/bin') / (name + '.exe')
        found = str(candidate) if candidate.is_file() else None
    if not found:
        raise RuntimeUnavailableError(f'{name} runtime is unavailable', phase='commercial_preflight')
    return str(found)


def _command(arguments, phase='commercial_render'):
    completed = subprocess.run([str(v) for v in arguments], capture_output=True, creationflags=FLAGS)
    if completed.returncode:
        raise RenderFailedError('commercial media command failed', phase=phase,
            details={'command': [str(v) for v in arguments], 'returncode': completed.returncode,
                     'stderr': completed.stderr.decode('utf-8', 'replace')[-2000:]})
    return completed


def _probe(source, count=False):
    command = [_tool('ffprobe'), '-v', 'error']
    if count:
        command.append('-count_frames')
    return json.loads(_command(command + ['-show_streams', '-show_format', '-of', 'json', str(source)],
                              'commercial_verification').stdout)


def _media_clock(info, plan):
    videos = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'video']
    if len(videos) != 1:
        _fail('commercial source must contain exactly one video stream')
    video = videos[0]
    if (video.get('width'), video.get('height')) != (plan['width'], plan['height']):
        _fail('source geometry differs from the commercial plan')
    for key in ('avg_frame_rate', 'r_frame_rate'):
        try:
            fps = float(Fraction(video[key]))
        except (KeyError, ValueError, ZeroDivisionError):
            _fail('source frame rate cannot be verified')
        if abs(fps - plan['fps']) > .00001:
            _fail('commercial source requires a constant integer frame rate matching the plan')
    frames = video.get('nb_read_frames', video.get('nb_frames'))
    if frames not in (None, 'N/A') and int(frames) != plan['frames']:
        _fail('source frame count differs from the commercial plan')
    return video


def _text_asset(event, muted=False, size=None):
    size = event['size'] if size is None else size
    role = event.get('inherit_role', 'muted') if muted else event.get('role', 'body')
    runs = None if muted else event.get('runs')
    if not event.get('vertical'):
        return typography.make_text(event['text'], size, role, runs)
    roles = [r.get('role', role) for r in runs for _ in r['text']] if runs else [role] * len(event['text'])
    chars = [typography.make_text(c, size, r) for c, r in zip(event['text'], roles)]
    pad, base = max(c['pad_x'] for c in chars), max(c['baseline'] for c in chars)
    step = event.get('line_step', event['size'] * 1.14) * size / event['size']
    width = math.ceil(max(c['advance'] for c in chars) + 2 * pad + 6)
    height = math.ceil(base + (len(chars) - 1) * step + max(c['image'].height - c['baseline'] for c in chars) + 4)
    image = Image.new('RGBA', (width, height))
    for i, char in enumerate(chars):
        image.alpha_composite(char['image'], (round(pad - char['pad_x']), round(base + i * step - char['baseline'])))
    return dict(image=image, baseline=base, pad_x=pad, advance=max(c['advance'] for c in chars))


def aligned_assets(first, second):
    """Align both styles' actual glyph origins before continuous muted_mix."""
    pad, base = round(max(first['pad_x'], second['pad_x'])), round(max(first['baseline'], second['baseline']))
    width = max(round(pad - value['pad_x']) + value['image'].width for value in (first, second))
    height = max(round(base - value['baseline']) + value['image'].height for value in (first, second))
    result = []
    for value in (first, second):
        image = Image.new('RGBA', (width, height))
        image.alpha_composite(value['image'], (round(pad - value['pad_x']), round(base - value['baseline'])))
        result.append(dict(image=image, baseline=base, pad_x=pad, advance=value['advance']))
    return result


def _bounds(event, asset, state):
    scale = state['scale']
    left = event['x'] + state['dx'] - asset['pad_x'] * scale
    top = event['y'] + state['dy'] - asset['baseline'] * scale
    ink = asset['ink_bbox']
    return [left + ink[0] * scale, top + ink[1] * scale, left + ink[2] * scale, top + ink[3] * scale]


def prepare_assets(plan):
    """Measure and bound actual glyphs; only disclosed width fitting is allowed."""
    events, proof = [], []
    for original in plan['events']:
        event = deepcopy(original)
        size = float(event['size'])
        minimum = min(size, max(12., plan['height'] * .014))
        while True:
            asset, muted = aligned_assets(_text_asset(event, size=size), _text_asset(event, True, size))
            first_ink, second_ink = (q['image'].getchannel('A').getbbox() for q in (asset, muted))
            asset['ink_bbox'] = [min(first_ink[0], second_ink[0]), min(first_ink[1], second_ink[1]), max(first_ink[2], second_ink[2]), max(first_ink[3], second_ink[3])]
            envelope = None
            for frame in range(event['start_frame'], event['end_frame']):
                state = motion_state(event, frame, fps=plan['fps'], width=plan['width'], height=plan['height'])
                if state['alpha'] <= 0:
                    continue
                bounds = _bounds(event, asset, state)
                envelope = bounds if envelope is None else [min(envelope[0], bounds[0]), min(envelope[1], bounds[1]),
                    max(envelope[2], bounds[2]), max(envelope[3], bounds[3])]
            if envelope and all((envelope[0] >= 0, envelope[1] >= 0,
                                 envelope[2] <= plan['width'], envelope[3] <= plan['height'])):
                break
            if (not envelope or envelope[0] < 0 or envelope[1] < 0 or envelope[3] > plan['height'] or size <= minimum):
                _fail(f"glyph motion bounds leave the picture for {event['id']}: {envelope}", event['id'])
            size = max(minimum, min(size - 1, size * .97))
        event['_asset'], event['_muted'] = asset, muted
        events.append(event)
        proof.append({**deepcopy(original), 'font_size': size, 'requested_font_size': original['size'],
            'advance': asset['advance'], 'image_size': list(asset['image'].size),
            'baseline': asset['baseline'], 'pad_x': asset['pad_x'], 'motion_envelope': envelope,
            'geometry_verified': True, 'width_fitted': size != original['size']})
    return events, proof


def _load_matte(path, plan, source):
    root = workspace_root()
    if path is None:
        table = {'project': {'width': plan['width'], 'height': plan['height'], 'fps': plan['fps'],
                            'duration_frames': plan['frames']},
            'effects': [{'effect_id': 'OBJECT_SELECTION_GLOW@1', 'range': [0, plan['frames']],
                         'params': {'target': {'type': 'first_frame_bbox', 'bbox_norm': [0, 0, 1, 1]}}}]}
        measured, diagnostics = MatteResourceProvider().ensure(table, source, root)
        path = resolve_in_workspace(measured['effects'][0]['params']['matte_artifact_uri'], must_be_file=True)
    else:
        path = resolve_in_workspace(path, must_be_file=True)
        diagnostics = {'provided': True}
    value = load_json(path)
    if value.get('schema') == 'gqai-commercial-matte-map-v1':
        for key, expected in (('source_sha256', plan['source_sha256']), ('width', plan['width']),
                             ('height', plan['height']), ('fps', plan['fps']), ('frame_count', plan['frames'])):
            if value.get(key) != expected:
                raise AssetMismatchError('commercial matte map differs from current source',
                    phase='commercial_resources', details={'field': key, 'expected': expected, 'actual': value.get(key)})
        manifest = resolve_in_workspace(value.get('manifest', ''), must_be_file=True)
        if sha256(manifest) != value.get('manifest_sha256'):
            raise AssetMismatchError('commercial matte map manifest hash changed', phase='commercial_resources')
        artifact = load_json(manifest)
        target = artifact.get('target', {}).get('bbox_norm')
        verified = load_matte_artifact(manifest, workspace=root, expected_video_sha256=plan['source_sha256'],
            expected_width=plan['width'], expected_height=plan['height'], expected_fps=plan['fps'],
            expected_frame_count=plan['frames'], expected_bbox_norm=target)
        entries = value.get('frames')
        if not isinstance(entries, list) or len(entries) != plan['frames']:
            _fail('commercial matte mapping must cover every source frame', 'matte_map')
        masks = []
        for index, (entry, measured) in enumerate(zip(entries, verified['frames'])):
            if not isinstance(entry, dict) or entry.get('frame') != index:
                _fail('commercial matte map must retain ordered source indices', 'matte_map')
            mask = resolve_in_workspace(entry.get('mask_path', ''), must_be_file=True)
            expected = (manifest.parent / measured['uri']).resolve()
            if mask != expected or sha256(mask) != entry.get('mask_sha256'):
                raise AssetMismatchError('commercial matte map differs from measured source frame',
                    phase='commercial_resources', details={'frame': index})
            masks.append((mask, measured['sha256']))
    elif value.get('schema') == 'aperture-matte-artifact-0.1':
        manifest, target = path, value.get('target', {}).get('bbox_norm')
        verified = load_matte_artifact(manifest, workspace=root, expected_video_sha256=plan['source_sha256'],
            expected_width=plan['width'], expected_height=plan['height'], expected_fps=plan['fps'],
            expected_frame_count=plan['frames'], expected_bbox_norm=target)
        masks = [((manifest.parent / entry['uri']).resolve(), entry['sha256']) for entry in verified['frames']]
    else:
        _fail('unsupported commercial matte manifest/map schema', 'matte_map')
    return masks, {'map': str(path), 'map_sha256': sha256(path), 'manifest': str(manifest),
        'manifest_sha256': sha256(manifest), 'source_sha256': plan['source_sha256'],
        'frames_verified': len(masks), 'mask_hashes_verified': True, 'diagnostics': diagnostics}


def _gradient(width, height):
    stops = [(0, 0), (.547, 0), (.625, 30), (.703, 105), (.797, 178), (.891, 222), (1., 235)]
    image = Image.new('RGBA', (1, height))
    for y in range(height):
        position = y / height
        for (left, lv), (right, rv) in zip(stops, stops[1:]):
            if left <= position <= right:
                image.putpixel((0, y), (12, 16, 21, round(lv + (rv - lv) * (position - left) / (right - left))))
                break
    return image.resize((width, height))


def _draw_event(frame_image, event, frame, plan):
    state = motion_state(event, frame, fps=plan['fps'], width=plan['width'], height=plan['height'])
    if state['alpha'] <= 0:
        return
    asset = event['_asset']
    mix = state['muted_mix']
    image = Image.blend(asset['image'], event['_muted']['image'], mix) if mix else asset['image']
    scale = state['scale']
    if abs(scale - 1) > .001:
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
    if state['blur'] > .01:
        image = image.filter(ImageFilter.GaussianBlur(state['blur']))
    if state['reveal'] < 1:
        image = (image.crop((0, 0, image.width, max(1, round(image.height * state['reveal'])))) if event.get('vertical')
                 else image.crop((0, 0, max(1, round(image.width * state['reveal'])), image.height)))
    alpha = max(0, min(1, state['alpha']))
    if alpha < .999:
        image = image.copy()
        image.putalpha(image.getchannel('A').point([round(value * alpha) for value in range(256)]))
    position = (round(event['x'] + state['dx'] - asset['pad_x'] * scale),
                round(event['y'] + state['dy'] - asset['baseline'] * scale))
    frame_image.alpha_composite(image, position)


def _draw(source_bytes, frame, events, panels, masks, mask_cache, plan, gradient, transparent=False):
    source = Image.frombytes('RGB', (plan['width'], plan['height']), source_bytes).convert('RGBA')
    image = Image.new('RGBA', source.size) if transparent else source.copy()
    behind = [event for event in events if event.get('layer') == 'behind'
              and event['start_frame'] <= frame < event['end_frame']]
    for event in behind:
        _draw_event(image, event, frame, plan)
    if behind and not transparent:
        path, expected_hash = masks[frame]
        if path not in mask_cache:
            if sha256(path) != expected_hash:
                raise AssetMismatchError('subject mask changed before composition', phase='commercial_resources', details={'frame': frame})
            with Image.open(path) as mask:
                if mask.mode != 'L' or mask.size != (plan['width'], plan['height']):
                    _fail('decoded subject mask geometry or gray8 mode changed', 'matte_map')
                mask_cache[path] = mask.copy()
            while len(mask_cache) > 8:
                mask_cache.popitem(last=False)
        image = Image.composite(source, image, mask_cache[path])
    # The execution program composes captions onto its own background/subject.
    # A full-frame readability scrim here would darken that subject a second time.
    if not transparent:
        image.alpha_composite(gradient)
    for panel in panels:
        if not panel['start_frame'] <= frame < panel['end_frame']:
            continue
        age = frame - panel['start_frame'] + 1
        alpha = smooth(age / max(1, round(8 * plan['fps'] / 30)))
        alpha *= min(1, (panel['end_frame'] - frame) / max(1, round(6 * plan['fps'] / 30))) * panel.get('alpha', .75)
        layer = Image.new('RGBA', image.size)
        draw = ImageDraw.Draw(layer)
        rgb = lambda color: tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        x, y, width, height = (panel[key] for key in ('x', 'y', 'width', 'height'))
        draw.rounded_rectangle((x, y, x + width, y + height), radius=panel.get('radius', 5),
            fill=rgb(panel.get('fill', '#12191E')) + (round(alpha * 255),))
        if panel.get('border'):
            draw.line((x, y, x, y + height), fill=rgb(panel['border']) + (round(alpha * 255 * panel.get('border_alpha', 1)),),
                      width=max(1, round(3 * plan['width'] / 720)))
        image.alpha_composite(layer)
    for event in events:
        if event.get('layer', 'front') == 'front' and event['start_frame'] <= frame < event['end_frame']:
            _draw_event(image, event, frame, plan)
    return image if transparent else image.convert('RGB')


def render(plan: dict | Path | str, source: Path | str, output: Path | str,
           matte_map: Path | str | None = None) -> dict:
    """Return a verified picture result; failures never publish the output path."""
    started = time.monotonic()
    source = resolve_in_workspace(source, must_be_file=True)
    output = resolve_in_workspace(output)
    if output == source or output.exists():
        raise OutputExistsError('commercial output requires a new path', phase='commercial_preflight')
    if output.suffix.lower() != '.mp4':
        _fail('commercial picture output must use .mp4', 'output')
    input_path = None
    if not isinstance(plan, dict):
        input_path = resolve_in_workspace(plan, must_be_file=True)
        if output == input_path:
            raise OutputExistsError('commercial output cannot replace its plan', phase='commercial_preflight')
        plan = load_json(input_path)
    plan = validate_plan(plan)
    digest = canonical_hash(plan)
    source_hash = sha256(source)
    if source_hash != plan['source_sha256']:
        raise AssetMismatchError('commercial plan belongs to another source video', phase='commercial_preflight')
    source_info = _probe(source)
    _media_clock(source_info, plan)
    source_audio = [stream for stream in source_info['streams'] if stream.get('codec_type') == 'audio']
    program = plan.get('execution_program')
    host_scenes = bool(program and program.get('renderer') == 'host-scenes-v1')
    if host_scenes:
        # These source-bound events are compatibility metadata. Host scenes
        # paint their own captions and load/verify their own execution font.
        events, glyph_proof = [], []
        font_proof = {'fonts': {}, 'scope': 'execution_fonts_only'}
    else:
        print('commercial: measuring fonts and glyph motion bounds', file=sys.stderr, flush=True)
        events, glyph_proof = prepare_assets(plan)
        font_proof = typography.resource_manifest()
    masks, matte_proof = None, None
    if any(event.get('layer') == 'behind' for event in events) or program and program.get('requires_subject'):
        print('commercial: resolving current-source subject matte', file=sys.stderr, flush=True)
        masks, matte_proof = _load_matte(matte_map, plan, source)
    elif matte_map is not None:
        _fail('matte_map supplied for a composition without behind layers', 'matte_map')
    proof_path = output.with_suffix('.proof.json')
    if proof_path.exists():
        raise OutputExistsError('commercial proof output already exists', phase='commercial_preflight')
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.parent / ('.commercial-' + uuid4().hex)
    temporary.mkdir()
    picture, staged = temporary / 'picture.mp4', temporary / 'staged.mp4'
    ffmpeg = _tool('ffmpeg')
    decoder = encoder = runner = None
    try:
        if program:
            from .execution_program import PictureProgram
            runner = PictureProgram(program, plan['width'], plan['height'], plan['fps'], words=plan['asr_words'])
        gradient = None if host_scenes else _gradient(plan['width'], plan['height'])
        mask_cache = OrderedDict()
        with (temporary / 'decode.log').open('wb') as decode_log, (temporary / 'encode.log').open('wb') as encode_log:
            decoder = subprocess.Popen([ffmpeg, '-v', 'error', '-nostdin', '-i', str(source), '-map', '0:v:0',
                '-an', '-vf', GRADE, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                stdout=subprocess.PIPE, stderr=decode_log, creationflags=FLAGS)
            encoder = subprocess.Popen([ffmpeg, '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                '-s', f"{plan['width']}x{plan['height']}", '-r', str(plan['fps']), '-i', '-', '-an',
                '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p', '-g', str(plan['fps']),
                '-movflags', '+faststart', '-n', str(picture)], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=encode_log, creationflags=FLAGS)
            frame_bytes = plan['width'] * plan['height'] * 3
            for frame in range(plan['frames']):
                buffer = bytearray()
                while len(buffer) < frame_bytes:
                    chunk = decoder.stdout.read(frame_bytes - len(buffer))
                    if not chunk:
                        raise RenderFailedError('source ended before its declared frame count',
                            phase='commercial_render', details={'frame': frame})
                    buffer.extend(chunk)
                source_image = Image.frombytes('RGB', (plan['width'], plan['height']), bytes(buffer))
                image = source_image if host_scenes else _draw(bytes(buffer), frame, events,
                    plan.get('panels', []), masks, mask_cache, plan, gradient)
                if runner:
                    subject = None
                    if program.get('requires_subject'):
                        path, expected_hash = masks[frame]
                        if sha256(path) != expected_hash:
                            raise AssetMismatchError('execution subject mask changed', phase='commercial_resources')
                        with Image.open(path) as mask:
                            if mask.mode != 'L' or mask.size != image.size:
                                _fail('execution subject mask geometry changed', 'matte_map')
                            subject = source_image.convert('RGBA'); subject.putalpha(mask)
                    captions = (Image.new('RGBA', image.size) if host_scenes else
                        _draw(bytes(buffer), frame, events, plan.get('panels', []), masks, mask_cache,
                              plan, gradient, transparent=True))
                    image = runner.draw(image, source_image, captions, subject, frame)
                encoder.stdin.write(image.tobytes())
                if frame % max(1, plan['fps'] * 4) == 0:
                    print(f"commercial: rendered {frame}/{plan['frames']} frames", file=sys.stderr, flush=True)
            encoder.stdin.close()
            if decoder.stdout.read(1):
                raise RenderFailedError('source contains extra video frames', phase='commercial_render')
            if decoder.wait() or encoder.wait():
                raise RenderFailedError('source decode or picture encode failed', phase='commercial_render',
                    details={'decode': (temporary / 'decode.log').read_text('utf-8', errors='replace')[-1500:],
                             'encode': (temporary / 'encode.log').read_text('utf-8', errors='replace')[-1500:]})
        print('commercial: preserving source audio and verifying encoded picture', file=sys.stderr, flush=True)
        _command([ffmpeg, '-v', 'error', '-nostdin', '-i', str(picture), '-i', str(source),
                  '-map', '0:v:0', '-map', '1:a?', '-c:v', 'copy', '-c:a', 'copy', '-map_metadata', '1',
                  '-movflags', '+faststart', '-n', str(staged)])
        _command([ffmpeg, '-v', 'error', '-xerror', '-nostdin', '-i', str(staged), '-f', 'null', '-'], 'commercial_verification')
        output_info = _probe(staged, count=True)
        verified_video = _media_clock(output_info, plan)
        if int(verified_video.get('nb_read_frames', 0)) != plan['frames']:
            raise RenderFailedError('encoded picture frame count was not verified', phase='commercial_verification')
        output_audio = [stream for stream in output_info['streams'] if stream.get('codec_type') == 'audio']
        if len(output_audio) != len(source_audio):
            raise RenderFailedError('source audio stream count changed', phase='commercial_verification')
        audio_fields = ('codec_name', 'sample_rate', 'channels', 'channel_layout')
        if any(any(first.get(key) != second.get(key) for key in audio_fields)
               for first, second in zip(source_audio, output_audio)):
            raise RenderFailedError('source audio format changed', phase='commercial_verification')
        if sha256(source) != source_hash or (input_path is not None and load_json(input_path) != plan):
            raise AssetMismatchError('commercial input changed while rendering', phase='commercial_verification')
        if not host_scenes and typography.resource_manifest()['fonts'] != font_proof['fonts']:
            raise AssetMismatchError('commercial fonts changed while rendering', phase='commercial_verification')
        if runner: runner.verify_assets()
        if matte_proof and (sha256(Path(matte_proof['map'])) != matte_proof['map_sha256']
                            or sha256(Path(matte_proof['manifest'])) != matte_proof['manifest_sha256']):
            raise AssetMismatchError('commercial matte evidence changed while rendering', phase='commercial_verification')
        media = {'width': plan['width'], 'height': plan['height'], 'fps': plan['fps'],
                 'duration_seconds': plan['frames'] / plan['fps'], 'frames': plan['frames']}
        result = {'schema': 'gqai-commercial-render-proof-1.0', 'status': 'rendered',
            'output': str(output), 'output_sha256': sha256(staged), 'proof_path': str(proof_path),
            'proof_json': str(proof_path), 'media': media, 'verification': {'passed': True},
            'source': str(source), 'source_sha256': source_hash, 'plan_sha256': digest,
            'plan_file_sha256': sha256(input_path) if input_path else None,
            'words_sha256': plan['words_sha256'], 'words_digest_origin': 'verified_canonical_final_asr_words',
            'timing_origin': plan['timing_origin'], 'original_text': plan['original_text'],
            'width': plan['width'], 'height': plan['height'], 'fps': plan['fps'], 'frames': plan['frames'],
            'exact_source_coverage_verified': True, 'display_punctuation_verified': True,
            'final_asr_word_clocks_verified': True, 'glyph_motion_bounds_verified': not host_scenes,
            'full_decode_verified': True, 'output_frames_verified': int(verified_video['nb_read_frames']),
            'source_audio_preserved': True, 'source_audio_streams': len(source_audio),
            'audio_copy_mode': 'stream_copy', 'fonts': font_proof, 'events': glyph_proof,
            'panels': [] if host_scenes else deepcopy(plan.get('panels', [])), 'matte': matte_proof,
            'compatibility_typography_omitted': host_scenes,
            'planner_metadata': {key: deepcopy(plan[key]) for key in ('scenes', 'sound_events',
                'coordinate_contract', 'source_coverage', 'subject_occlusion', 'face_samples',
                'face_evidence', 'visual_acceptance', 'layout_repairs') if key in plan},
            'motion_version': MOTION_VERSION, 'color_filter': GRADE,
            'renderer_sha256': sha256(Path(__file__)),
            'typography_sha256': sha256(Path(typography.__file__)),
            'elapsed_seconds': round(time.monotonic() - started, 3),
            'execution_program_sha256': canonical_hash(program) if program else None,
            'execution_fonts': deepcopy(runner.font_evidence) if runner else [],
            'visual_acceptance': 'requires_visual_audit; media verification does not establish aesthetics'}
        # Exclusive creation prevents a late competing output from being overwritten.
        with output.open('xb') as target, staged.open('rb') as payload:
            try:
                shutil.copyfileobj(payload, target)
            except BaseException:
                target.close()
                output.unlink(missing_ok=True)
                raise
        try:
            atomic_write_json(proof_path, result)
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        return result
    except CoreError:
        raise
    except Exception as error:
        raise RenderFailedError('commercial rendering failed', phase='commercial_render',
            details={'reason': str(error)}) from error
    finally:
        if runner: runner.close()
        for process in (decoder, encoder):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        if decoder is not None and decoder.stdout is not None:
            decoder.stdout.close()
        if encoder is not None and encoder.stdin is not None and not encoder.stdin.closed:
            encoder.stdin.close()
        # Remove only this invocation's checked scratch path.
        if temporary.resolve().parent == output.parent.resolve() and temporary.name.startswith('.commercial-'):
            shutil.rmtree(temporary)


def main():
    parser = argparse.ArgumentParser(description='Core picture rendering from a fixed commercial plan')
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--matte-map', type=Path)
    args = parser.parse_args()
    try:
        result = render(args.plan, args.source, args.output, args.matte_map)
    except CoreError as error:
        print(json.dumps({'status': 'failed', 'error': error.to_dict()}, ensure_ascii=False))
        return 1
    except Exception as error:
        print(json.dumps({'status': 'failed', 'error': {'code': 'COMMERCIAL_RENDER_FAILED', 'message': str(error)}}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
