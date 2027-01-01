"""Frame-driven commercial motion; no playback timers or authored source text."""
from __future__ import annotations

MOTION_VERSION = 'commercial-continuity-v1'
MOTION_KEYS = frozenset({'static', 'body', 'hero', 'opening_why', 'opening_old',
    'opening_new', 'risk', 'accumulate', 'chapter_num', 'ending_vertical'})


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, float(value)))


def smooth(value):
    value = clamp(value)
    return value * value * (3 - 2 * value)


def motion_state(event: dict, frame: int, *, fps: int, width: int, height: int) -> dict:
    """Evaluate zero-based global frames; event end is exclusive."""
    start, end = event['start_frame'], event['end_frame']
    state = dict(alpha=0., dx=0., dy=0., scale=1., blur=0., reveal=1., muted_mix=0.)
    if not start <= frame < end:
        return state
    key = event.get('motion_key', 'body')
    defaults = {'body': 5, 'hero': 9, 'opening_why': 8, 'opening_old': 6,
        'opening_new': 9, 'risk': 8, 'accumulate': 6, 'chapter_num': 10,
        'ending_vertical': 9, 'static': 0}
    desired = event.get('enter_frames', round(defaults[key] * fps / 30))
    enter = max(1., min(desired, (end - start) * .25))
    age = frame - start
    progress = clamp(age / enter)
    q = 1 - (1 - progress) ** 3
    sx, sy = width / 720, height / 1280
    state['alpha'] = 1. if key == 'static' else clamp(age / min(4 * fps / 30, enter))
    if key == 'hero':
        state.update(dy=14 * sy * (1 - q), reveal=q, scale=.97 + .03 * q)
    elif key == 'opening_why':
        state.update(dy=8 * sy * (1 - q), reveal=q, scale=.90 + .10 * q)
    elif key == 'opening_old':
        state['dy'] = 10 * sy * (1 - q)
    elif key == 'opening_new':
        state['dy'] = 30 * sy * (1 - q)
        state['blur'] = 3.2 * sy * (1 - clamp(age / min(5 * fps / 30, enter))) ** 2
    elif key == 'risk':
        state.update(dy=18 * sy * (1 - q), reveal=.3 + .7 * q)
        state['blur'] = 2.2 * sy * (1 - clamp(age / min(4 * fps / 30, enter))) ** 2
    elif key == 'accumulate':
        state['dx'] = -10 * sx * (1 - q)
    elif key == 'chapter_num':
        state['dy'] = 20 * sy * (1 - q)
    elif key == 'ending_vertical':
        sign = -1 if event['x'] < width / 2 else 1
        state['dx'] = sign * 18 * sx * (1 - q)
        state['reveal'] = q
    elif key != 'static':
        state['dy'] = 5 * sy * (1 - q)
    inherit = event.get('inherit_at_frame', float('inf'))
    if frame >= inherit:
        transition = max(1., event.get('transition_frames', round(8 * fps / 30)))
        iq = smooth((frame - inherit) / transition)
        fallback_y = event['y'] - 86 * sy if key == 'opening_old' else None
        destination = event.get('inherit_y', fallback_y)
        if destination is not None:
            state['dy'] += (destination - event['y']) * iq
        state['scale'] *= 1 + (event.get('inherit_scale', 1.) - 1) * iq
        state['alpha'] *= 1 + (event.get('inherit_alpha', .80) - 1) * iq
        state['muted_mix'] = iq
    default_exit = end - min(6 * fps / 30, (end - start) * .15)
    exit_at = event.get('exit_start_frame', default_exit)
    if frame >= exit_at:
        eq = smooth((frame - exit_at) / max(1., end - exit_at))
        state['alpha'] *= 1 - eq
        state['dy'] -= 8 * sy * eq
    state['alpha'] *= event.get('opacity', 1.)
    return state
