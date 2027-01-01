import unittest
from gqai_core.decoration_contract import validate_decorations


class DecorationContractTests(unittest.TestCase):
    def test_supported_shapes_are_declarative_and_bounded(self):
        for kind in ('rays','sparkles','speed-lines','ellipse','badge','flame'):
            values = [{'kind': kind, 'bbox_norm': [.1,.1,.9,.9], 'color': '#fF0011'}]
            self.assertEqual(validate_decorations(values), values)

    def test_no_model_code_or_invalid_values(self):
        base = {'kind':'badge', 'bbox_norm':[.1,.1,.9,.9], 'color':'#ff0000'}
        for patch in ({'svg':'<script>alert(1)</script>'}, {'opacity': float('nan')},
                      {'bbox_norm':[1,0,0,1]}, {'color':'red'}, {'kind':'arbitrary-css'}, {'label':'x'*9}):
            with self.assertRaises(ValueError): validate_decorations([{**base, **patch}])

    def test_accepts_reference_reproduction_primitives(self):
        for kind in ('waveform', 'box', 'dim'):
            value = [{'kind': kind, 'bbox_norm': [0, 0, 1, 1], 'color': '#112233'}]
            self.assertEqual(validate_decorations(value), value)
