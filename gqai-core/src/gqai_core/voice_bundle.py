"""Compile observed reference styles against the final voiceover's frame clock."""
from __future__ import annotations

import math
import re
import unicodedata

from .contracts import validate_execution_table

SCHEMA = 'gqai-reference-voice-bundle-1.0'
FRAME_CONTRACT = 'zero-based half-open [start, end)'
HEX = re.compile(r'#[0-9a-fA-F]{6}\Z')


def _range(value: object, total: int, label: str) -> tuple[int, int]:
    if (not isinstance(value, list) or len(value) != 2
            or any(type(x) is not int for x in value)
            or not 0 <= value[0] < value[1] <= total):
        raise ValueError(f'{label} 帧区间无效')
    return value[0], value[1]


def _style(value: object, height: int) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get('id'), str):
        raise ValueError('参考文字样式缺少 id')
    box = value.get('bbox_norm')
    if (not isinstance(box, list) or len(box) != 4
            or any(type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1 for x in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise ValueError('参考文字样式 bbox_norm 无效')
    fill, size = value.get('fill'), value.get('font_size_norm')
    if not isinstance(fill, str) or not HEX.fullmatch(fill):
        raise ValueError('参考文字样式 fill 无效')
    if type(size) not in (float, int) or not math.isfinite(size) or not 0 < size <= 1:
        raise ValueError('参考文字样式 font_size_norm 无效')
    result = {'box': box, 'color': fill, 'font_size': max(16, min(256, round(size * height)))}
    if 'decorations' in value:
        from .decoration_contract import validate_decorations
        result['decorations'] = validate_decorations(value['decorations'])
    for field in ('rotation_deg', 'skew_deg'):
        if field in value:
            angle = value[field]
            if type(angle) not in (float, int) or not math.isfinite(angle) or not -45 <= angle <= 45:
                raise ValueError(f'参考文字 {field} 无效')
            result[field] = angle
    if 'gradient' in value:
        gradient = value['gradient']
        if (not isinstance(gradient, dict) or not isinstance(gradient.get('colors'), list)
                or not 2 <= len(gradient['colors']) <= 4
                or any(not isinstance(c, str) or not HEX.fullmatch(c) for c in gradient['colors'])
                or type(gradient.get('angle_deg')) not in (float, int)
                or not 0 <= gradient['angle_deg'] <= 360):
            raise ValueError('参考文字 gradient 无效')
        result['gradient'] = gradient
    if 'glow' in value:
        glow = value['glow']
        if (not isinstance(glow, dict) or not isinstance(glow.get('color'), str)
                or not HEX.fullmatch(glow['color']) or type(glow.get('blur_norm')) not in (float, int)
                or not 0 <= glow['blur_norm'] <= .1):
            raise ValueError('参考文字 glow 无效')
        result['glow'] = {'color': glow['color'], 'blur_px': glow['blur_norm'] * height}
    stroke = value.get('stroke')
    if stroke is not None:
        if (not isinstance(stroke, dict) or not isinstance(stroke.get('color'), str)
                or not HEX.fullmatch(stroke['color'])
                or type(stroke.get('width_norm')) not in (float, int)
                or not math.isfinite(stroke['width_norm'])
                or not 0 <= stroke['width_norm'] <= .1):
            raise ValueError('参考文字样式 stroke 无效')
        result['stroke_color'] = stroke['color']
        result['stroke_width_px'] = min(30, round(stroke['width_norm'] * height, 2))
    animation = value.get('animation')
    if animation is not None:
        if not isinstance(animation, dict) or not isinstance(animation.get('name'), str):
            raise ValueError('参考文字动画无效')
        result['animation'] = animation['name']
        duration = animation.get('duration_ms')
        if type(duration) is not int or not 0 <= duration <= 10000:
            raise ValueError('参考文字动画时长无效')
        result['duration_ms'] = min(3000, max(200, duration))
    runs = value.get('runs')
    if runs is not None:
        if not isinstance(runs, list) or not runs:
            raise ValueError('参考混色文字 runs 无效')
        converted = []
        for run in runs:
            if not isinstance(run, dict) or not isinstance(run.get('text'), str) or not run['text']:
                raise ValueError('参考混色文字内容无效')
            run_fill = run.get('fill', fill)
            run_stroke = run.get('stroke', stroke or {'color': '#000000', 'width_norm': 0})
            if (not isinstance(run_fill, str) or not HEX.fullmatch(run_fill)
                    or not isinstance(run_stroke, dict)
                    or not isinstance(run_stroke.get('color'), str)
                    or not HEX.fullmatch(run_stroke['color'])
                    or type(run_stroke.get('width_norm')) not in (float, int)
                    or not 0 <= run_stroke['width_norm'] <= .1):
                raise ValueError('参考混色文字样式无效')
            converted.append({'text': run['text'], 'fill': run_fill,
                              'stroke_color': run_stroke['color'],
                              'stroke_width_px': min(30, round(run_stroke['width_norm'] * height, 2))})
        result['runs'] = converted
    return result


def _layout(text: str, style: dict, width: int, height: int) -> tuple[int, int, list[float]]:
    """Fit a final-voice phrase while keeping the observed region as its anchor."""
    box = style['box']
    max_width = max(64, round((box[2] - box[0]) * width))
    units = sum(1.0 if unicodedata.east_asian_width(char) in 'WF' else .56
                for char in text if char != '\n')
    line_budget = 2 if units <= 24 else 3
    per_line = max(1, math.ceil(units / line_budget))
    size = min(style['font_size'], max(24, math.floor(max_width / (per_line * 1.08))))
    estimated_lines = max(1, math.ceil(units * size * 1.08 / max_width))
    block_height = estimated_lines * size * 1.15
    margin = max(12, height * .015)
    center_y = (box[1] + box[3]) * height / 2
    center_y = max(margin + block_height / 2,
                   min(height - margin - block_height / 2, center_y))
    return size, max_width, [round((box[0] + box[2]) / 2, 6),
                             round(center_y / height, 6)]


def _fit_reference_text(text: str, style: dict, width: int) -> tuple[int, float]:
    """Fit a one-line editorial layer inside its observed reference box."""
    max_width = max(32, (style['box'][2] - style['box'][0]) * width)
    units = sum(1.0 if unicodedata.east_asian_width(char) in 'WF' else .56
                for char in text if char != '\n')
    size = min(style['font_size'], max(12, math.floor(max_width / (max(1, units) * 1.02))))
    return size, size / style['font_size']


def _fitted_stroke(width_px: float, font_size: int) -> float:
    """Keep an observed outline visible without letting it consume the glyph."""
    return round(min(width_px, max(.5, font_size * .045)), 2)


def compile_voice_bundle(bundle: dict, project: dict, asset: dict) -> dict:
    """Use only final ASR caption text/ranges; never infer timing from the reference."""
    if bundle.get('schema') != SCHEMA:
        raise ValueError('需要 gqai-reference-voice-bundle-1.0')
    final = bundle.get('final')
    if not isinstance(final, dict) or final.get('frame_contract') != FRAME_CONTRACT:
        raise ValueError('最终配音帧契约无效')
    video = final.get('video')
    if (not isinstance(video, dict) or video.get('sha256') != asset['sha256']
            or video.get('fps') != project['fps']
            or video.get('duration_frames') != project['duration_frames']):
        raise ValueError('交接包与最终基础视频不匹配')
    reference = bundle.get('reference')
    if not isinstance(reference, dict) or not isinstance(reference.get('styles'), list):
        raise ValueError('交接包缺少参考样式')
    styles = {}
    for entry in reference['styles']:
        style = _style(entry, project['height'])
        if entry['id'] in styles:
            raise ValueError('参考样式 id 重复')
        styles[entry['id']] = style
    if not styles:
        raise ValueError('交接包没有可用参考样式')
    speech = final.get('speech')
    captions = final.get('captions')
    if not isinstance(speech, list) or not speech or not isinstance(captions, list) or not captions:
        raise ValueError('交接包缺少最终配音或字幕')
    speech_ranges = {}
    for item in speech:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not str(item.get('text', '')).strip():
            raise ValueError('最终配音语句无效')
        if item['id'] in speech_ranges:
            raise ValueError('最终配音语句 id 重复')
        speech_ranges[item['id']] = _range(item.get('range'), project['duration_frames'], '最终配音')
    effects = []
    for caption in captions:
        if not isinstance(caption, dict) or not isinstance(caption.get('text'), str) or not caption['text'].strip():
            raise ValueError('最终配音字幕无效')
        start, end = _range(caption.get('range'), project['duration_frames'], '字幕')
        spoken = speech_ranges.get(caption.get('speech_id'))
        if spoken is None or start < spoken[0] or end > spoken[1]:
            raise ValueError('字幕未落在对应最终配音语句内')
        style = styles.get(caption.get('reference_style_id'))
        if style is None:
            raise ValueError('字幕引用了不存在的参考样式')
        if caption.get('render') is False:
            continue
        size, max_width, position = _layout(caption['text'], style,
                                             project['width'], project['height'])
        params = {'text': caption['text'], 'animation': style.get('animation', 'static'),
                  'color': style['color'], 'font_size': size,
                  'position_norm': position, 'max_width_px': max_width,
                  'duration_ms': style.get('duration_ms', 300), 'stagger_ms': 0, 'loop': False}
        for name in ('stroke_color', 'stroke_width_px'):
            if name in style:
                params[name] = style[name]
        if 'stroke_width_px' in params:
            # Keep the observed outline proportion when a long final phrase
            # requires a smaller font than the reference example. Vision models
            # occasionally report outline width against the whole frame; cap
            # the final value against the fitted glyph size as a render guard.
            params['stroke_width_px'] = _fitted_stroke(
                params['stroke_width_px'] * size / style['font_size'], size)
        effects.append({'effect_id': 'MIMOTYPE_TEXT@1', 'range': [start, end], 'params': params})
    visuals = final.get('visual_layers', [])
    if not isinstance(visuals, list):
        raise ValueError('最终视觉图层格式无效')
    for layer in visuals:
        if not isinstance(layer, dict) or not isinstance(layer.get('text'), str) or not layer['text'].strip():
            raise ValueError('最终视觉图层文字无效')
        start, end = _range(layer.get('range'), project['duration_frames'], '视觉图层')
        style = styles.get(layer.get('reference_style_id'))
        if style is None:
            raise ValueError('视觉图层引用了不存在的参考样式')
        speech_id = layer.get('speech_id')
        spoken = speech_ranges.get(speech_id)
        if spoken is None or not spoken[0] <= start < spoken[1]:
            raise ValueError('视觉图层起点未对齐最终配音')
        runs = style.get('runs') or [{'text': layer['text'], 'fill': style['color'],
                                     'stroke_color': style.get('stroke_color', '#000000'),
                                     'stroke_width_px': style.get('stroke_width_px', 0)}]
        if ''.join(run['text'] for run in runs) != layer['text']:
            raise ValueError('视觉图层文字与参考混色分段不一致')
        font_size, scale = _fit_reference_text(layer['text'], style, project['width'])
        runs = [{**run, 'stroke_width_px': _fitted_stroke(
                    run['stroke_width_px'] * scale, font_size)}
                for run in runs]
        effects.append({'effect_id': 'REFERENCE_TEXT@1', 'range': [start, end],
                        'params': {'text': layer['text'], 'runs': runs,
                                   'bbox_norm': style['box'], 'font_size': font_size,
                                   'animation': style.get('animation', 'static'),
                                   'duration_ms': style.get('duration_ms', 250),
                                   **{key: style[key] for key in ('gradient', 'glow', 'rotation_deg', 'skew_deg', 'decorations') if key in style}}})
    effects.sort(key=lambda item: (item['range'][0], item['range'][1]))
    return validate_execution_table({'schema': 'gqai-execution-table-1.0', 'project': project,
        'assets': {'base_video': asset}, 'effects': effects, 'subtitles': [], 'audio': {'sfx_events': []}})
