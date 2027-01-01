"""Atomic status persistence survives short Windows file locks and keeps old data on failure."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gqai_roughcut import media


class AtomicStatusTests(unittest.TestCase):
    def test_windows_transient_lock_retries_the_same_complete_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'status.json'
            media.atomic_json(path,{'status':'old'})
            replace=Path.replace
            calls=[]
            def locked(source,target):
                calls.append(source)
                self.assertEqual(json.loads(source.read_text('utf-8')),{'status':'配音完成'})
                if len(calls)<3:
                    error=PermissionError('short Windows sharing lock');error.winerror=5
                    raise error
                return replace(source,target)
            with patch.object(Path,'replace',locked),patch.object(media.time,'sleep') as sleep:
                media.atomic_json(path,{'status':'配音完成'})
            self.assertEqual(len(set(calls)),1)
            self.assertEqual(sleep.call_count,2)
            self.assertEqual(json.loads(path.read_text('utf-8')),{'status':'配音完成'})
            self.assertEqual(list(path.parent.iterdir()),[path])

    def test_permanent_or_non_windows_error_preserves_previous_status_and_cleans_owned_temp(self):
        for code in (5,None):
            with self.subTest(code=code),tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'status.json'
                media.atomic_json(path,{'status':'old'})
                original=path.read_bytes()
                error=PermissionError('denied')
                if code is not None:error.winerror=code
                with patch.object(Path,'replace',side_effect=error) as replace,patch.object(media.time,'sleep'):
                    with self.assertRaises(PermissionError):media.atomic_json(path,{'status':'new'})
                self.assertEqual(replace.call_count,6 if code==5 else 1)
                self.assertEqual(path.read_bytes(),original)
                self.assertEqual(list(path.parent.iterdir()),[path])
