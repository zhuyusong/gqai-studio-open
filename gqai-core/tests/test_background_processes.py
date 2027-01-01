"""Verify real command execution from a console-free desktop process."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "nt", "Windows console behavior")
class BackgroundProcessTests(unittest.TestCase):
    def test_media_command_from_pythonw_keeps_output_and_failure_details(self):
        worker = r'''
import ctypes, json, sys
from pathlib import Path
from gqai_core.composition_cli import _run
from gqai_core.errors import RenderFailedError

python = str(Path(sys.executable).with_name('python.exe'))
report = {'parent_console': ctypes.windll.kernel32.GetConsoleWindow()}
result = _run([python, '-c', 'import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())'])
report['child_console'] = int(result.stdout.strip())
try:
    _run([python, '-c', 'import ctypes,sys; print(ctypes.windll.kernel32.GetConsoleWindow(), file=sys.stderr); sys.exit(7)'])
except RenderFailedError as error:
    report['error'] = error.to_dict()
Path(sys.argv[1]).write_text(json.dumps(report), encoding='utf-8')
'''
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            completed = subprocess.run(
                [str(Path(sys.executable).with_name("pythonw.exe")), "-c", worker, str(report)],
                capture_output=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            value = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(value["parent_console"], 0)
            self.assertEqual(value["child_console"], 0)
            self.assertEqual(value["error"]["code"], "RENDER_FAILED")
            self.assertEqual(value["error"]["phase"], "composition")
            self.assertEqual(value["error"]["details"]["stderr"].strip(), "0")
