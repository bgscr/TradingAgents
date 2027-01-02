"""Synthetic contract tests. No pytest import, filesystem access or child process."""

import json
import os
import sys
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import test_policy_qualified_offline as bounded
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


class BoundedOfflineRunnerTests(unittest.TestCase):
    """Exercise the separate -I -B -S entry point with in-memory substitutes."""

    def run_stub(self, *selectors, blocked=(), allowed=(), stack_error=None, pytest_code=0):
        self.files = {}
        self.hooks = []
        self.env = dict.fromkeys(
            ("HTTPS_PROXY", "LANGSMITH_TRACING", "AWS_SHARED_CREDENTIALS_FILE",
             "HOME", "TMPDIR", "OPENAI_API_KEY", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"),
            "inherited",
        )
        self.env["RUN_LIVE_TUSHARE_TESTS"] = "1"
        files = self.files

        class MemoryPath(PurePosixPath):
            @classmethod
            def cwd(cls):
                return cls("/source")

            def resolve(self, *, strict=False):
                return MemoryPath("/outside.py") if self.name == "alias.py" else self

            def is_file(self):
                return self.name != "missing.py"

            def mkdir(self, **kwargs):
                files[self.name] = None

            def write_text(self, data, *, encoding):
                files[self.name] = json.loads(data)

        def run_tests(argv):
            for event, values in allowed:
                self.hooks[0](event, values)
            for event, values in blocked:
                with self.assertRaisesRegex(RuntimeError, "offline guard"):
                    self.hooks[0](event, values)
            return pytest_code

        self.run_tests = Mock(side_effect=run_tests)
        runtime = SimpleNamespace(
            flags=SimpleNamespace(isolated=True, no_site=True), dont_write_bytecode=True,
            path=[], addaudithook=self.hooks.append, version="test", executable="/python", modules={},
        )
        system = SimpleNamespace(
            environ=self.env, fsdecode=os.fsdecode, O_WRONLY=os.O_WRONLY, O_RDWR=os.O_RDWR,
            O_CREAT=os.O_CREAT, O_TRUNC=os.O_TRUNC, O_APPEND=os.O_APPEND,
        )
        self.stack = Mock(return_value=[], side_effect=stack_error)
        selectors = selectors or ("tests/test_synthetic.py",)
        argv = ["runner", "--dependencies", "/deps", "--scratch-root", "/offline-run", *selectors]
        with (
            patch.object(sys, "argv", argv),
            patch.object(bounded, "sys", runtime),
            patch.object(bounded, "os", system),
            patch.object(bounded, "Path", MemoryPath),
            patch.object(bounded, "__file__", "/source/scripts/runner.py"),
            patch.object(bounded, "traceback", SimpleNamespace(extract_stack=self.stack)),
            patch.dict(sys.modules, pytest=SimpleNamespace(main=self.run_tests)),
            redirect_stderr(StringIO()),
        ):
            return bounded.main()

    def test_clean_environment_and_explicit_marker(self):
        selector = "tests/test_synthetic.py::test_case"
        self.assertEqual(self.run_stub(selector), 0)
        self.assertNotIn("inherited", self.env.values())
        self.assertEqual(self.env["HOME"], "/offline-run/profile")
        self.assertEqual(self.env["TMPDIR"], "/offline-run/temp")
        self.assertEqual(self.env["RUN_LIVE_TUSHARE_TESTS"], "0")
        self.assertEqual(self.env["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(self.env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"], "1")
        argv = self.run_tests.call_args.args[0]
        self.assertEqual(argv[argv.index("-m") + 1], "not live and not installed_release")
        self.assertEqual(argv[-1], selector)

    def test_reject_unsafe_selectors_before_scratch_creation(self):
        for args in (
            ("--", "-m", "live"), ("@arguments.txt",), ("",), ("tests",),
            ("tests/../outside.py",), ("/outside.py::test_case",),
            ("tests/alias.py",), ("tests/missing.py",),
        ):
            with self.subTest(args=args):
                with self.assertRaises(SystemExit) as caught:
                    self.run_stub(*args)
                self.assertEqual(caught.exception.code, 2)
                self.assertEqual(self.files, {})
                self.assertEqual(self.hooks, [])
                self.run_tests.assert_not_called()

    def test_caught_violation_fails_without_hiding_pytest_result(self):
        for raw, expected in ((0, 1), (4, 4)):
            with self.subTest(raw=raw):
                blocked = [("socket.getaddrinfo", ())]
                self.assertEqual(self.run_stub(blocked=blocked, pytest_code=raw), expected)
                result = self.files["result.json"]
                self.assertEqual(result["exit_code"], expected)
                self.assertEqual(result["pytest_exit_code"], raw)
                self.assertEqual(result["guard_denials"][0]["event"], "socket.getaddrinfo")

    def test_caught_writes_fail_even_when_pytest_reports_success(self):
        inside, outside = "/offline-run/file", "/outside/file"
        for event, values in (
            ("open", (outside, "w", os.O_WRONLY)),
            ("os.mkdir", (outside,)),
            ("os.rename", (inside, outside)),
            ("os.link", (outside, inside)),
            ("os.symlink", (inside, outside)),
            ("sqlite3.connect", (outside,)),
            ("open", (object(), "w", os.O_CREAT)),
        ):
            with self.subTest(event=event, values=values):
                self.assertEqual(self.run_stub(blocked=[(event, values)]), 1)
                records = self.files["result.json"]["guard_denials"]
                self.assertEqual([record["event"] for record in records], [event])
                self.assertNotIn(outside, json.dumps(records))

    def test_broken_diagnostics_cannot_erase_denials(self):
        blocked = [("socket.getaddrinfo", ()), ("subprocess.Popen", ()), ("os.mkdir", ("/other",))]
        for raw, expected in ((0, 1), (4, 4)):
            with self.subTest(raw=raw):
                code = self.run_stub(blocked=blocked, stack_error=OSError("private"), pytest_code=raw)
                self.assertEqual(code, expected)
                self.assertEqual(self.stack.call_count, len(blocked))
                result = self.files["result.json"]
                self.assertEqual(result["pytest_exit_code"], raw)
                self.assertEqual(result["guard_denials"], [
                    {"event": event, "disposition": "BLOCKED_BEFORE_OPERATION", "stack": []}
                    for event, _ in blocked
                ])

    def test_permitted_synthetic_events_stay_clean(self):
        inside = "/offline-run/file"
        allowed = [
            ("open", ("/outside/file", "r", os.O_RDONLY)),
            ("open", (inside, "w", os.O_WRONLY)),
            ("os.mkdir", ("/offline-run/dir",)),
            ("os.rename", (inside, "/offline-run/other")),
            ("sqlite3.connect", (":memory:",)),
            ("sqlite3.connect", (inside,)),
        ]
        self.assertEqual(self.run_stub(allowed=allowed), 0)
        self.assertEqual(self.files["result.json"]["guard_denials"], [])
        self.stack.assert_not_called()
