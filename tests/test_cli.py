import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class CliSmokeTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "srv6_mobility", *args],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            universal_newlines=True,
        )

    def test_demo_prints_report_and_simulation_notice(self):
        proc = self.run_cli("demo", "--no-recovery")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("模拟", proc.stdout)
        self.assertIn("错误锚点", proc.stdout)
        self.assertIn("恢复顺序", proc.stdout)
        self.assertIn("upf-old", proc.stdout)
        self.assertIn("teid_owner_mismatch", proc.stdout)

    def test_demo_with_recovery_section(self):
        proc = self.run_cli("demo")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("注入恢复计划后的复算结果", proc.stdout)
        self.assertIn("残留发现=0", proc.stdout)

    def test_validate_json_with_strict_returns_critical_exit_code(self):
        json_path = str(REPO_ROOT / "examples" / "canonical_handover.json")
        proc = self.run_cli("validate", json_path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SRv6 移动用户面", proc.stdout)

        strict = self.run_cli("validate", json_path, "--strict")
        self.assertEqual(strict.returncode, 2, strict.stderr)

    def test_validate_json_output(self):
        json_path = str(REPO_ROOT / "examples" / "canonical_handover.json")
        proc = self.run_cli("validate", json_path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('"scenario_name"', proc.stdout)
        self.assertIn('"recovery_plan"', proc.stdout)


if __name__ == "__main__":
    unittest.main()
