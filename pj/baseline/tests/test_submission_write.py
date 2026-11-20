"""Windows replacement failures must not damage the last complete submission."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tableqa.xlsxio import Question, read_rows, write_submission


class SubmissionWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/"submission.xlsx"
        self.questions = [Question("1", "fixture.pdf", "extract", "fixture", answer_format="string")]
        write_submission(self.path, self.questions, {"1":"old"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_temporary_windows_lock_then_success(self):
        from os import replace
        calls = []
        def transient(source, target):
            calls.append(target)
            if len(calls) == 1:
                error = PermissionError("temporary lock")
                error.winerror = 32
                raise error
            replace(source, target)
        with patch("tableqa.xlsxio.os.replace", side_effect=transient), patch("tableqa.xlsxio.time.sleep") as wait:
            write_submission(self.path, self.questions, {"1":"new"})
        self.assertEqual(wait.call_count, 1)
        self.assertEqual(read_rows(self.path, {"id","answer"})[0]["answer"], "new")

    def test_persistent_lock_preserves_previous_bytes_and_stops(self):
        original = self.path.read_bytes()
        error = PermissionError("persistent lock")
        error.winerror = 5
        with patch("tableqa.xlsxio.os.replace", side_effect=error) as replace, patch("tableqa.xlsxio.time.sleep") as wait:
            with self.assertRaises(PermissionError):
                write_submission(self.path, self.questions, {"1":"new"})
        self.assertEqual(replace.call_count, 5)
        self.assertEqual(wait.call_count, 4)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob(".submission-*.xlsx")), [])


if __name__ == "__main__":
    unittest.main()
