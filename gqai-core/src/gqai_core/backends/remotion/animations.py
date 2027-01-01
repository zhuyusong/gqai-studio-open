"""Validate declarative Remotion animations and materialize alpha frame resources."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from ...contracts import atomic_write_json
from ...errors import CapabilityMissingError, RenderFailedError, RuntimeUnavailableError

EFFECT_ID = 'REMOTION_ANIMATION@1'
VERSION = '4.0.502'
PRESETS = {'text-pop', 'slide-up', 'rotate-in', 'pulse-ring'}


def validate_animation(params: dict[str, Any]) -> dict[str, Any]:
    allowed = {'preset', 'text', 'font_size', 'color', 'position_norm', 'strength'}
    if not isinstance(params, dict) or set(params) - allowed:
        raise CapabilityMissingError('unsupported Remotion animation parameters', phase='routing')
    result = deepcopy(params)
    if result.get('preset') not in PRESETS:
        raise CapabilityMissingError('unsupported Remotion animation preset', phase='routing',
                                     details={'available': sorted(PRESETS)})
    text = result.get('text', '')
    if not isinstance(text, str) or len(text) > 500 or (result['preset'] != 'pulse-ring' and not text.strip()):
        raise CapabilityMissingError('Remotion text presets require 1..500 characters', phase='routing')
    result['text'] = text
    for key, default, low, high in [('font_size', 96, 16, 256), ('strength', 1, .05, 2)]:
        number = result.get(key, default)
        if type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high:
            raise CapabilityMissingError(f'invalid Remotion {key}', phase='routing')
        result[key] = number
    position = result.get('position_norm', [.5, .2])
    if (not isinstance(position, list) or len(position) != 2
            or any(type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 1 for n in position)):
        raise CapabilityMissingError('invalid Remotion position_norm', phase='routing')
    result['position_norm'] = position
    color = result.get('color', '#FFD447')
    if not isinstance(color, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
        raise CapabilityMissingError('Remotion color must use #RRGGBB', phase='routing')
    result['color'] = color
    return result


def runtime_root() -> Path:
    return Path(__file__).resolve().parent / 'runtime'


def runtime_command() -> list[str]:
    root = runtime_root()
    expected = {'@remotion/bundler': VERSION, '@remotion/renderer': VERSION,
                'remotion': VERSION, 'react': '19.1.1', 'react-dom': '19.1.1'}
    try:
        declared = json.loads((root/'package.json').read_text(encoding='utf-8'))['dependencies']
        installed = {name: json.loads((root/'node_modules'/name/'package.json').read_text(encoding='utf-8'))['version']
                     for name in expected}
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeUnavailableError('Remotion runtime is incomplete; run install-local.ps1',
                                      phase='preflight', details={'runtime': str(root)}) from exc
    if any(declared.get(name) != version or installed.get(name) != version for name, version in expected.items()):
        raise RuntimeUnavailableError('Remotion dependency versions do not match the pinned runtime', phase='preflight')
    node = shutil.which('node')
    if not node:
        raise RuntimeUnavailableError('Remotion requires Node.js on PATH', phase='preflight')
    return [node, str(root/'render.mjs')]


def materialize_animations(plan: dict[str, Any], project_dir: Path) -> str:
    animations = [effect for effect in plan['effects'] if effect.get('adapter') == 'remotion']
    if not animations:
        return ''
    command = runtime_command()
    request = project_dir/'remotion-request.json'
    output = project_dir/'assets/remotion'
    atomic_write_json(request, {'project': plan['project'], 'effects': animations})
    temporary = project_dir/'remotion-temp'
    temporary.mkdir(exist_ok=True)
    environment = dict(os.environ, TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary))
    completed = subprocess.run([*command, str(request), str(output)],
                               cwd=runtime_root(), env=environment, capture_output=True, text=True,
                               encoding='utf-8', errors='replace', check=False,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if completed.returncode:
        raise RenderFailedError('Remotion animation rendering failed', phase='compiling',
                                details={'returncode': completed.returncode,
                                         'stderr': completed.stderr[-4000:], 'stdout': completed.stdout[-2000:]})
    for effect in animations:
        count = effect['range'][1] - effect['range'][0]
        directory = output/effect['id']
        expected = {f'frame-{frame:06d}.png' for frame in range(count)}
        actual = {path.name for path in directory.glob('*.png')}
        if actual != expected or any((directory/name).stat().st_size == 0 for name in expected):
            raise RenderFailedError('Remotion produced an incomplete alpha frame sequence', phase='compiling',
                                    details={'effect': effect['id'], 'expected_frames': count, 'actual_frames': len(actual)})
        effect['params']['frames_template'] = f'./assets/remotion/{effect["id"]}/frame-{{frame}}.png'
        effect['params']['rendered_frames'] = count
    return completed.stdout + completed.stderr
