"""Validate declarative shapes before any browser rendering."""
import math
import re


def validate_decorations(items: object) -> list[dict]:
    if not isinstance(items, list) or len(items) > 12:
        raise ValueError('decorations must contain at most 12 shapes')
    for item in items:
        if (not isinstance(item, dict)
                or set(item) - {'kind', 'bbox_norm', 'color', 'opacity', 'label'}
                or item.get('kind') not in {'rays', 'sparkles', 'speed-lines', 'ellipse', 'badge', 'flame',
                                            'waveform', 'box', 'dim'}
                or not re.fullmatch(r'#[0-9a-fA-F]{6}', str(item.get('color', '')))):
            raise ValueError('unsupported decoration kind or fields')
        box = item.get('bbox_norm')
        if (not isinstance(box, list) or len(box) != 4
                or any(type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 1 for n in box)
                or not box[0] < box[2] or not box[1] < box[3]):
            raise ValueError('invalid decoration bbox')
        opacity = item.get('opacity', 1)
        if type(opacity) not in (float, int) or not math.isfinite(opacity) or not 0 <= opacity <= 1:
            raise ValueError('invalid decoration opacity')
        if not isinstance(item.get('label', ''), str) or len(item.get('label', '')) > 8:
            raise ValueError('invalid decoration label')
    return items
