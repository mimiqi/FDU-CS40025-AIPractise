"""Focused checks for the local wrapper, not duplicate tests of upstream logic."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import manage


class LocalEntryTests(unittest.TestCase):
    def test_env_is_literal_and_process_values_take_precedence(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".env"
            path.write_text("export DASHSCOPE_API_KEY='fixture-only'\nDASHSCOPE_BASE_URL=literal-$(not-executed)\n", encoding="utf-8")
            environ = {"DASHSCOPE_API_KEY": "process-fixture"}
            manage.load_env(path, environ)
            self.assertEqual(environ["DASHSCOPE_API_KEY"], "process-fixture")
            self.assertEqual(environ["DASHSCOPE_BASE_URL"], "literal-$(not-executed)")

    def test_missing_credentials_stop_before_upstream_import(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(manage, "load_env"), patch("sys.stderr"):
            self.assertEqual(manage.main(["smoke"]), 2)

    def test_smoke_is_bounded_and_uses_supplied_dataset(self):
        args = manage.upstream_args("smoke", ["--limit", "908", "--max-requests", "2000"])
        self.assertEqual(args[args.index("--tests") + 1], str(manage.DATA / "tests.xlsx"))
        self.assertEqual(args[len(args) - 2:], ["--recovery-attempts", "1"])
        last_limit = max(i for i, value in enumerate(args) if value == "--limit")
        last_budget = max(i for i, value in enumerate(args) if value == "--max-requests")
        self.assertEqual(args[last_limit + 1], "3")
        self.assertEqual(args[last_budget + 1], "10")


if __name__ == "__main__":
    unittest.main()
