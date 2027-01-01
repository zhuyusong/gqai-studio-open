"""Validate frame-bound host scenes; semantic planning and ASR stay upstream."""
from __future__ import annotations

import math
import re

RENDERER = 'host-scenes-v1'
IDENTIFIER = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}')
COLOR = re.compile(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?')


def _fail(field, message):
    raise ValueError(f'{RENDERER}.{field}: {message}')


def _object(value, allowed, field):
    if not isinstance(value, dict) or set(value) - set(allowed.split()):
        _fail(field, 'contains invalid or unknown fields')


def _number(value, field, low=-100000, high=100000):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        _fail(field, f'requires a finite number in [{low}, {high}]')


def _integer(value, field, low=0, high=432000):
    if type(value) is not int or not low <= value <= high:
        _fail(field, f'requires an integer in [{low}, {high}]')


def _vector(value, count, field, positive=False):
    if not isinstance(value, list) or len(value) != count:
        _fail(field, f'requires {count} numbers')
    for i, number in enumerate(value):
        _number(number, f'{field}[{i}]')
    if positive and any(v <= 0 for v in value[-2:]):
        _fail(field, 'width and height must be positive')


def _text(value, field, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > 2000:
        _fail(field, 'requires printable text up to 2000 characters')
    if any(ord(c) < 32 and c != '\n' for c in value):
        _fail(field, 'contains control characters')


def _list(value, field, limit=2000, nonempty=False):
    if not isinstance(value, list) or len(value) > limit or (nonempty and not value):
        _fail(field, 'requires a bounded array')


def _identity(value, field):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        _fail(field, 'requires a safe identifier')


def _color(value, field):
    if not isinstance(value, str) or not COLOR.fullmatch(value):
        _fail(field, 'requires #RRGGBB or #RRGGBBAA')


def _timing(value, field, first, end):
    onset = value.get('first_frame', first)
    _integer(onset, field + '.first_frame', first, end - 1)
    fade = value.get('fade_frames', 15)
    _integer(fade, field + '.fade_frames')
    return onset


def _fit(value, field):
    if value not in ('contain', 'cover'):
        _fail(field, 'requires contain or cover')


def _presenter(value, field):
    if value is False:
        return
    _object(value, 'rect crop fit circle', field)
    _vector(value.get('rect'), 4, field + '.rect', positive=True)
    _fit(value.get('fit', 'cover'), field + '.fit')
    if type(value.get('circle', False)) is not bool:
        _fail(field + '.circle', 'requires a boolean')
    if 'crop' in value:
        crop = value['crop']
        _vector(crop, 4, field + '.crop', positive=True)
        if min(crop) < 0 or crop[0] + crop[2] > 1.000001 or crop[1] + crop[3] > 1.000001:
            _fail(field + '.crop', 'requires a normalized source rectangle')


def _asset(value, ids, field):
    if not isinstance(value, str) or value not in ids:
        _fail(field, 'references an undeclared asset')


def _item(item, field, ids, first, end):
    common = 'type rect first_frame fade_frames'
    kind = item.get('type') if isinstance(item, dict) else None
    fields = {'text': 'text size color align italic', 'image': 'asset fit circle',
              'stack': 'asset count step changes', 'transfer': 'asset to duration_frames arc'}
    if not isinstance(kind, str) or kind not in fields:
        _fail(field, 'requires text, image, stack or transfer')
    _object(item, common + ' ' + fields[kind], field)
    _vector(item.get('rect'), 4, field + '.rect', positive=True)
    onset = _timing(item, field, first, end)
    if kind == 'text':
        _text(item.get('text'), field + '.text')
        _number(item.get('size', 44), field + '.size', 1, 1000)
        _color(item.get('color', '#BBC5CA'), field + '.color')
        if item.get('align', 'left') not in ('left', 'center', 'right'):
            _fail(field + '.align', 'requires left, center or right')
        if type(item.get('italic', False)) is not bool:
            _fail(field + '.italic', 'requires a boolean')
    else:
        _asset(item.get('asset'), ids, field + '.asset')
    if kind == 'image':
        _fit(item.get('fit', 'contain'), field + '.fit')
        if type(item.get('circle', False)) is not bool:
            _fail(field + '.circle', 'requires a boolean')
    elif kind == 'stack':
        count = item.get('count')
        _integer(count, field + '.count', 0, 512)
        _vector(item.get('step', [0, -13]), 2, field + '.step')
        changes = item.get('changes', [])
        _list(changes, field + '.changes')
        last = first - 1
        for i, change in enumerate(changes):
            name = f'{field}.changes[{i}]'
            _object(change, 'frame delta', name)
            _integer(change.get('frame'), name + '.frame', max(first, last), end - 1)
            _integer(change.get('delta'), name + '.delta', -512, 512)
            last = change['frame']
            count += change['delta']
            _integer(count, name + '.resulting_count', 0, 512)
    elif kind == 'transfer':
        if 'first_frame' not in item:
            _fail(field + '.first_frame', 'is required for a transfer')
        _vector(item.get('to'), 2, field + '.to')
        _integer(item.get('duration_frames'), field + '.duration_frames', 1, end - onset)
        _number(item.get('arc', 55), field + '.arc', -2000, 2000)


def validate(data, assets, *, frames=None):
    """Validate design coordinates and project frames, without inferring meaning."""
    _object(data, 'width height background scenes presenter captions caption_style label', 'data')
    for key in ('width', 'height'):
        _integer(data.get(key), key, 64, 8192)
    _color(data.get('background', '#0B1118'), 'background')
    if 'presenter' in data:
        _presenter(data['presenter'], 'presenter')
    if 'label' in data:
        _text(data['label'], 'label', empty=True)
    ids = {asset['id'] for asset in assets}
    scenes = data.get('scenes')
    _list(scenes, 'scenes', nonempty=True)
    cursor, seen = 0, set()
    for i, scene in enumerate(scenes):
        field = f'scenes[{i}]'
        _object(scene, 'id type first_frame end_frame asset fit presenter board', field)
        _identity(scene.get('id'), field + '.id')
        if scene['id'] in seen:
            _fail(field + '.id', 'must be unique')
        seen.add(scene['id'])
        if scene.get('type') not in ('board', 'footage', 'presenter'):
            _fail(field + '.type', 'requires board, footage or presenter')
        _integer(scene.get('first_frame'), field + '.first_frame', cursor, cursor)
        first = scene['first_frame']
        _integer(scene.get('end_frame'), field + '.end_frame', first + 1)
        end = cursor = scene['end_frame']
        if 'presenter' in scene:
            _presenter(scene['presenter'], field + '.presenter')
        if scene['type'] == 'footage':
            _asset(scene.get('asset'), ids, field + '.asset')
            _fit(scene.get('fit', 'cover'), field + '.fit')
        elif 'asset' in scene or 'fit' in scene:
            _fail(field, 'asset and fit belong to footage scenes')
        if scene['type'] != 'board':
            if 'board' in scene:
                _fail(field + '.board', 'belongs to board scenes')
            continue
        board = scene.get('board')
        _object(board, 'width height title subtitle transform pivot camera nodes relations', field + '.board')
        for key in ('width', 'height'):
            _number(board.get(key), field + '.board.' + key, 1, 100000)
        for key in ('title', 'subtitle'):
            _text(board.get(key, ''), field + '.board.' + key, empty=True)
        _vector(board.get('transform', [1, 0, 0, 1, 0, 0]), 6, field + '.board.transform')
        transform = board.get('transform', [1, 0, 0, 1, 0, 0])
        if abs(transform[0] * transform[3] - transform[1] * transform[2]) < 1e-8:
            _fail(field + '.board.transform', 'must be invertible')
        _vector(board.get('pivot', [700, 1100]), 2, field + '.board.pivot')
        camera = board.get('camera', [])
        _list(camera, field + '.board.camera')
        zoom = 1
        last = first
        for j, key in enumerate(camera):
            name = f'{field}.board.camera[{j}]'
            _object(key, 'first_frame duration_frames pan_y zoom', name)
            _integer(key.get('first_frame'), name + '.first_frame', last, end - 1)
            last = key['first_frame']
            _integer(key.get('duration_frames'), name + '.duration_frames', 1, end - last)
            _number(key.get('pan_y', 0), name + '.pan_y')
            _number(key.get('zoom', 0), name + '.zoom', -.5, .5)
            zoom += min(0, key.get('zoom', 0))
        if zoom <= .05:
            _fail(field + '.board.camera', 'combined zoom may not collapse the board')
        nodes = board.get('nodes')
        _list(nodes, field + '.board.nodes', nonempty=True)
        node_ids = set()
        for j, node in enumerate(nodes):
            name = f'{field}.board.nodes[{j}]'
            _object(node, 'id rect title first_frame fade_frames items', name)
            _identity(node.get('id'), name + '.id')
            if node['id'] in node_ids:
                _fail(name + '.id', 'must be unique in the board')
            node_ids.add(node['id'])
            _vector(node.get('rect'), 4, name + '.rect', positive=True)
            x, y, width, height = node['rect']
            if min(x, y) < 0 or x + width > board['width'] or y + height > board['height']:
                _fail(name + '.rect', 'must fit within the physical board')
            _text(node.get('title', ''), name + '.title', empty=True)
            _timing(node, name, first, end)
            _list(node.get('items', []), name + '.items')
            for k, item in enumerate(node.get('items', [])):
                _item(item, f'{name}.items[{k}]', ids, first, end)
        relations = board.get('relations', [])
        _list(relations, field + '.board.relations')
        for j, relation in enumerate(relations):
            name = f'{field}.board.relations[{j}]'
            _object(relation, 'from to kind first_frame fade_frames', name)
            _identity(relation.get('from'), name + '.from')
            _identity(relation.get('to'), name + '.to')
            if relation.get('from') not in node_ids or relation.get('to') not in node_ids or relation['from'] == relation['to']:
                _fail(name, 'requires two distinct existing node ids')
            if relation.get('kind', 'flow') not in ('parallel', 'condition', 'flow'):
                _fail(name + '.kind', 'requires parallel, condition or flow')
            _timing(relation, name, first, end)
    if frames is not None and cursor != frames:
        _fail('scenes', 'must cover the exact project frame interval')
    captions = data.get('captions', [])
    _list(captions, 'captions', limit=20000)
    last = 0
    for i, caption in enumerate(captions):
        name = f'captions[{i}]'
        _object(caption, 'text first_frame end_frame reveals', name)
        _text(caption.get('text'), name + '.text')
        _integer(caption.get('first_frame'), name + '.first_frame', last, cursor - 1)
        _integer(caption.get('end_frame'), name + '.end_frame', caption['first_frame'] + 1, cursor)
        if 'reveals' in caption:
            reveals = caption['reveals']
            _list(reveals, name + '.reveals', nonempty=True)
            reveal_frame, end_char = caption['first_frame'] - 1, 0
            for j, reveal in enumerate(reveals):
                reveal_name = f'{name}.reveals[{j}]'
                _object(reveal, 'first_frame end_char', reveal_name)
                _integer(reveal.get('first_frame'), reveal_name + '.first_frame',
                         reveal_frame + 1, caption['end_frame'] - 1)
                _integer(reveal.get('end_char'), reveal_name + '.end_char',
                         end_char + 1, len(caption['text']))
                reveal_frame, end_char = reveal['first_frame'], reveal['end_char']
            if reveals[0]['first_frame'] < caption['first_frame'] or end_char != len(caption['text']):
                _fail(name + '.reveals', 'must stay in the caption and reveal every Unicode code point')
        last = caption['end_frame']
    style = data.get('caption_style', {})
    _object(style, 'rect size color', 'caption_style')
    if 'rect' in style:
        _vector(style['rect'], 4, 'caption_style.rect', positive=True)
    _number(style.get('size', 62), 'caption_style.size', 1, 1000)
    _color(style.get('color', '#F3F2EC'), 'caption_style.color')
    caption_rect = style.get('rect', [data['width'] * .075, data['height'] * .885, data['width'] * .85, data['height'] * .1])
    cx, cy, cw, ch = caption_rect
    if min(cx, cy) < 0 or cx + cw > data['width'] or cy + ch > data['height']:
        _fail('caption_style.rect', 'must fit within the design picture')
    if captions:
        for scene in scenes:
            presenter = scene.get('presenter', data.get('presenter', False))
            if scene['type'] == 'presenter' and 'presenter' not in scene:
                continue
            if presenter is not False:
                x, y, w, h = presenter['rect']
                if x < cx + cw and cx < x + w and y < cy + ch and cy < y + h:
                    _fail('caption_style.rect', 'must be separate from every fixed presenter window')
    return data
