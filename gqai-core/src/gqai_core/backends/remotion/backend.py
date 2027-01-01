"""Explicit Remotion routing through the mixed animation/composition pipeline."""
from __future__ import annotations

from dataclasses import replace

from ...errors import CapabilityMissingError
from .animations import EFFECT_ID, PRESETS, VERSION, runtime_command


class RemotionBackend:
    name = 'remotion'
    aliases = ('remotion',)

    def capability(self) -> dict:
        return {'status': 'ready', 'roles': ['animation', 'mixed_composition'],
                'effect_ids': [EFFECT_ID], 'presets': sorted(PRESETS), 'version': VERSION,
                'compositor': 'hyperframes', 'supports_overlapping_effects': True,
                'supports_sfx_events': False, 'output_formats': ['mp4', 'mov', 'webm']}

    def prepare(self, table, video, workspace):
        from ..hyperframes.backend import HyperFramesBackend
        if not any(effect['effect_id'] == EFFECT_ID for effect in table['effects']):
            raise CapabilityMissingError('remotion backend requires REMOTION_ANIMATION@1', phase='routing')
        runtime_command()
        prepared = HyperFramesBackend().prepare(table, video, workspace)
        return replace(prepared, backend=self.name,
                       diagnostics={**prepared.diagnostics, 'animation_renderer': 'remotion', 'remotion_version': VERSION})

    def render(self, preparation, plan_path, staged_output, workspace):
        from ..hyperframes.backend import HyperFramesBackend
        return HyperFramesBackend().render(preparation, plan_path, staged_output, workspace)
