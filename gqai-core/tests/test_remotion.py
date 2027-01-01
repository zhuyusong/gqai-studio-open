import unittest
from gqai_core.backends.remotion.animations import validate_animation, EFFECT_ID
from gqai_core.backends.registry import BackendRegistry, PENDING_BACKENDS
from gqai_core.errors import CapabilityMissingError


class RemotionContractTests(unittest.TestCase):
    def test_explicit_remotion_is_registered(self):
        self.assertEqual(BackendRegistry().resolve('remotion').name, 'remotion')
        self.assertNotIn('remotion', PENDING_BACKENDS)
        self.assertIn(EFFECT_ID, BackendRegistry().capabilities()['hyperframes']['effect_ids'])

    def test_input_cannot_inject_code_or_file_paths(self):
        for extra in [{'code': 'alert(1)'}, {'asset_uri': '../outside'}, {'frames_template': 'outside'}]:
            with self.subTest(extra=extra), self.assertRaises(CapabilityMissingError):
                validate_animation({'preset': 'text-pop', 'text': 'title', **extra})

    def test_nonfinite_and_out_of_bounds_parameters_are_rejected(self):
        for extra in [{'font_size': float('nan')}, {'position_norm': [1.1, .5]}, {'strength': True}]:
            with self.subTest(extra=extra), self.assertRaises(CapabilityMissingError):
                validate_animation({'preset': 'slide-up', 'text': 'title', **extra})

    def test_missing_text_is_rejected_except_ring(self):
        with self.assertRaises(CapabilityMissingError):
            validate_animation({'preset': 'text-pop'})
        self.assertEqual(validate_animation({'preset': 'pulse-ring'})['text'], '')


if __name__ == '__main__':
    unittest.main()
