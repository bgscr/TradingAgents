"""Synthetic contract tests. No pytest import, filesystem access or child process."""

import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.offline_test_policy import IsolationMonitor, OfflineTestPlan

_ROOT = Path("C:/synthetic/run" if os.name == "nt" else "/synthetic/run")


def _monitor():
    monitor = Mock(spec=IsolationMonitor)
    monitor.ready.return_value = True
    monitor.finished_cleanly.return_value = True
    return monitor


class OfflineTestPolicyTests(unittest.TestCase):
    def test_only_synthetic_paths_and_fixed_switches_reach_the_plan(self):
        inherited = {
            "OPENAI_API_KEY": "synthetic",
            "DEEPSEEK_API_KEY": "synthetic",
            "TUSHARE_TOKEN": "synthetic",
            "RUN_LIVE_DEEPSEEK_TESTS": "1",
            "RUN_LIVE_TUSHARE_TESTS": "1",
            "HTTPS_PROXY": "synthetic",
            "LANGCHAIN_TRACING_V2": "true",
            "PYTEST_ADDOPTS": "-m live",
            "PYTEST_PLUGINS": "synthetic",
            "PYTHONPATH": "synthetic",
            "PYTHON_DOTENV_DISABLED": "0",
            "TRADINGAGENTS_OFFLINE_TEST_DISABLE_LOCAL_PROFILE": "1",
            "TRADINGAGENTS_PROJECT_ROOT": "other",
            "HOME": "other",
        }
        monitor = _monitor()
        with patch.object(os, "environ", inherited.copy()):
            plan = OfflineTestPlan(_ROOT, monitor=monitor)
            self.assertEqual(os.environ, inherited)
        monitor.ready.assert_called_once_with(_ROOT)
        project = _ROOT / "project"
        history = project / "data" / "market_history"
        self.assertEqual(
            plan.env,
            {
                "HOME": str(_ROOT / "home"),
                "USERPROFILE": str(_ROOT / "home"),
                "TMPDIR": str(_ROOT / "tmp"),
                "TEMP": str(_ROOT / "tmp"),
                "TMP": str(_ROOT / "tmp"),
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHON_DOTENV_DISABLED": "1",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "TRADINGAGENTS_PROJECT_ROOT": str(project),
                "TRADINGAGENTS_RESULTS_DIR": str(project / "logs"),
                "TRADINGAGENTS_CACHE_DIR": str(project / "data" / "cache"),
                "TRADINGAGENTS_MEMORY_LOG_PATH": str(project / "data" / "memory" / "trading_memory.md"),
                "TRADINGAGENTS_MARKET_HISTORY_DATABASE_PATH": str(history / "market_history.sqlite3"),
                "TRADINGAGENTS_MARKET_HISTORY_PAYLOAD_ROOT": str(history / "payloads"),
                "TRADINGAGENTS_MARKET_HISTORY_BACKUP_ROOT": str(history / "backups"),
            },
        )
        self.assertEqual(
            plan.pytest_args,
            ("-p", "no:cacheprovider", "-m", "not live and not installed_release"),
        )
        with self.assertRaises(TypeError):
            plan.env["RUN_LIVE_DEEPSEEK_TESTS"] = "1"
        plan.require_success(0)
        monitor.finished_cleanly.assert_called_once_with(_ROOT)

    def test_unsafe_paths_rejected_before_verification(self):
        monitor = _monitor()
        for root in (
            Path("relative"),
            Path(_ROOT.anchor),
            Path("//server/share/run"),
            _ROOT / "..",
            _ROOT / "bad\0name",
        ):
            with self.subTest(root=root), self.assertRaises(ValueError):
                OfflineTestPlan(root, monitor=monitor)
        monitor.ready.assert_not_called()

    def test_no_environment_or_truthy_value_can_authorize_startup(self):
        with patch.object(os, "environ", {"OFFLINE": "1"}), self.assertRaises(RuntimeError):
            OfflineTestPlan(_ROOT)
        for invalid in (True, Mock(spec=["ready"])):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                OfflineTestPlan(_ROOT, monitor=invalid)
        monitor = _monitor()
        for result in (None, False, 1, "verified"):
            monitor.ready.return_value = result
            with self.subTest(result=result), self.assertRaises(RuntimeError):
                OfflineTestPlan(_ROOT, monitor=monitor)
        monitor.ready.side_effect = OSError
        with self.assertRaises(OSError):
            OfflineTestPlan(_ROOT, monitor=monitor)

    def test_caught_violation_or_missing_evidence_overrides_zero_exit(self):
        for result in (False, None, 1, "clean", OSError()):
            monitor = _monitor()
            monitor.finished_cleanly.side_effect = [result, True]
            plan = OfflineTestPlan(_ROOT, monitor=monitor)
            with self.subTest(result=result), self.assertRaises((RuntimeError, OSError)):
                plan.require_success(0)
            with self.assertRaises(RuntimeError):
                plan.require_success(0)
            monitor.finished_cleanly.assert_called_once_with(_ROOT)

    def test_failed_or_unknown_exit_cannot_pass_with_a_clean_monitor(self):
        for code in (1, -1, None, False, 0.0):
            plan = OfflineTestPlan(_ROOT, monitor=_monitor())
            with self.subTest(code=code), self.assertRaises(RuntimeError):
                plan.require_success(code)
            with self.assertRaises(RuntimeError):
                plan.require_success(0)
