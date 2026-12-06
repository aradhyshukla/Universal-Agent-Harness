"""Deterministic tests for stack-aware sensor selection and safe execution."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import sensor_runner as sensor_mod  # noqa: E402


class TestSensors(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_python_project_selection_and_missing_pytest(self) -> None:
        ws = self.root / "py_proj"
        (ws / "tests").mkdir(parents=True)
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        (ws / "tests" / "test_app.py").write_text("import unittest\n", encoding="utf-8")

        plan = sensor_mod.select_sensors(ws, changed_files=[str(ws / "app.py")], complexity="standard")
        ids = [s["sensorId"] for s in plan["sensors"]]
        self.assertTrue(plan["requiresValidation"])
        self.assertIn("py_unittest", ids)
        self.assertIn("py_compile", ids)

        # If pytest.ini is present without pytest installed, report unavailable instead of PASS.
        (ws / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        plan_pt = sensor_mod.select_sensors(ws, complexity="standard")
        pt_sensors = {s["sensorId"]: s for s in plan_pt["sensors"]}
        if not pt_sensors["py_pytest"]["available"]:
            self.assertIn("not installed", pt_sensors["py_pytest"]["blockedReason"])

    def test_js_ts_ml_unsupported_and_readonly_selection(self) -> None:
        ws_js = self.root / "js_proj"
        ws_js.mkdir()
        (ws_js / "package.json").write_text(
            json.dumps({"scripts": {"test": "vitest", "build": "vite build"}, "dependencies": {"react": "19.0.0"}}),
            encoding="utf-8",
        )
        plan_js = sensor_mod.select_sensors(ws_js, complexity="standard")
        ids_js = {s["sensorId"]: s for s in plan_js["sensors"]}
        self.assertIn("js_test", ids_js)
        self.assertIn("js_build", ids_js)
        self.assertFalse(ids_js["js_test"]["available"])  # node_modules missing
        self.assertTrue(any("UNVERIFIED" in n for n in plan_js["notes"]))

        ws_ml = self.root / "ml_proj"
        ws_ml.mkdir()
        (ws_ml / "train.py").write_text("import torch\n", encoding="utf-8")
        (ws_ml / "pyproject.toml").write_text('dependencies = ["torch", "pandas"]\n', encoding="utf-8")
        plan_ml = sensor_mod.select_sensors(ws_ml, complexity="complex")
        self.assertIn("ml_data", plan_ml["stackInfo"]["stacks"])
        self.assertTrue(any("heavy training" in n.lower() for n in plan_ml["notes"]))

        ws_other = self.root / "other_proj"
        ws_other.mkdir()
        (ws_other / "data.bin").write_bytes(b"123")
        plan_other = sensor_mod.select_sensors(ws_other, complexity="standard")
        self.assertEqual(plan_other["sensors"], [])

        plan_ro = sensor_mod.select_sensors(ws_js, complexity="lightweight", changed_files=[])
        self.assertFalse(plan_ro["requiresValidation"])
        self.assertEqual(plan_ro["sensors"], [])

    def test_sensor_execution_pass_fail_timeout_missing_unsafe_and_sanitized(self) -> None:
        ws = self.root / "exec_proj"
        ws.mkdir()
        (ws / "ok_test.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        (ws / "bad_test.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.assertEqual(1, 2)\n",
            encoding="utf-8",
        )
        (ws / "secret_out.py").write_text(
            "print('" + "AIza" + "SyD-1234567890abcdefghij123456')\nprint('x' * 30000)\n",
            encoding="utf-8",
        )
        (ws / "zero_test.py").write_text("import unittest\n", encoding="utf-8")

        common = {
            "sensor_id": "py_unittest",
            "sensor_category": "functional",
            "working_directory": ws,
            "allowed_workspaces": [str(ws)],
            "conversation_id": "conv-1",
            "task_id": "task-1",
            "user_turn_key": "user_step:1:abc",
            "source_fingerprint": "fp:1:abc",
            "attempt_number": 0,
        }

        r_ok = sensor_mod.run_sensor_command(**common, argv=[sys.executable, "-m", "unittest", "ok_test.py"])
        self.assertEqual(r_ok["status"], "PASS")
        self.assertEqual(r_ok["testCounts"]["passed"], 1)

        r_fail = sensor_mod.run_sensor_command(**common, argv=[sys.executable, "-m", "unittest", "bad_test.py"])
        self.assertEqual(r_fail["status"], "FAIL")
        self.assertEqual(r_fail["failureClassification"], "implementation_defect")

        r_to = sensor_mod.run_sensor_command(
            **common,
            argv=[sys.executable, "-c", "import time; time.sleep(5)"],
            timeout_s=1,
        )
        self.assertEqual(r_to["status"], "TIMEOUT")
        self.assertEqual(r_to["failureClassification"], "timeout")

        r_miss = sensor_mod.run_sensor_command(**common, argv=["nonexistent_tool_xyz_123"])
        self.assertEqual(r_miss["status"], "BLOCKED")
        self.assertEqual(r_miss["failureClassification"], "missing_dependency_or_tool")

        outside = self.root / "outside"
        outside.mkdir()
        r_wd = sensor_mod.run_sensor_command(
            **{**common, "working_directory": outside},
            argv=[sys.executable, "--version"],
        )
        self.assertEqual(r_wd["status"], "BLOCKED")
        self.assertEqual(r_wd["failureClassification"], "governance_denial")

        r_bad_args = sensor_mod.run_sensor_command(**common, argv=[])
        self.assertEqual(r_bad_args["status"], "ERROR")

        r_sec = sensor_mod.run_sensor_command(**common, argv=[sys.executable, "secret_out.py"])
        self.assertEqual(r_sec["status"], "PASS")
        self.assertNotIn("AIzaSyD", r_sec["outputSummary"])
        self.assertIn("[REDACTED]", r_sec["outputSummary"])
        self.assertLessEqual(len(r_sec["outputSummary"].encode("utf-8")), 2200)

        r_zero = sensor_mod.run_sensor_command(**common, argv=[sys.executable, "-m", "unittest", "zero_test.py"])
        self.assertEqual(r_zero["status"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
