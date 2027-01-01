import json
from pathlib import Path
import tempfile
import unittest

from gqai_roughcut.builder import _load_alignment


class AlignmentManifestTests(unittest.TestCase):
    def test_alignment_is_carried_as_data_not_interpreted(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "alignment.json"
            source.write_text(json.dumps({
                "tokens": [{"text": "你", "start_sec": 0, "end_sec": .2}],
                "sentences": [{"text": "你好", "start_sec": 0, "end_sec": .4}],
            }, ensure_ascii=False), encoding="utf-8")
            value = _load_alignment(source)
            self.assertEqual(value["tokens"][0]["text"], "你")
            self.assertIn("source_sha256", value)


if __name__ == "__main__":
    unittest.main()
