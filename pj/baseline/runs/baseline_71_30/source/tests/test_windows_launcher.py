"""Exercise the launcher with Windows PowerShell's real file decoder/parser."""

import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_POWERSHELL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"


@unittest.skipUnless(os.name == "nt" and WINDOWS_POWERSHELL.is_file(), "Windows PowerShell 5.1 is unavailable")
class WindowsLauncherTests(unittest.TestCase):
    def test_default_file_decoding_and_parsing(self):
        command = (
            "$tokens = $null; $parseErrors = $null; "
            "$null = [System.Management.Automation.Language.Parser]::ParseFile("
            "$env:TABLEQA_SCRIPT_UNDER_TEST, [ref]$tokens, [ref]$parseErrors); "
            "if ($parseErrors.Count -gt 0) { "
            "$parseErrors | ForEach-Object { $_.ErrorId }; exit 1 }; exit 0"
        )
        result = subprocess.run(
            [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", command],
            env={**os.environ, "TABLEQA_SCRIPT_UNDER_TEST": str(ROOT / "run.ps1")},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_run_arguments_reach_python_help_without_api_calls(self):
        # --help exits in argparse before loading credentials or calling the model.
        result = subprocess.run(
            [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-File",
             str(ROOT / "run.ps1"), "run", "--workers", "2", "--max-requests", "2000", "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("usage:", result.stdout)
        self.assertIn("smoke", result.stdout)


if __name__ == "__main__":
    unittest.main()
