"""Exercise the real launcher and policy with an in-memory controller only."""

import os
import unittest
from copy import copy
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import ANY, Mock, call, patch

from scripts.offline_test_policy import IsolationMonitor, OfflineTestGroup, OfflineTestPlan
from scripts.offline_test_supervisor import OfflineTestSupervisor

_BASE = Path("C:/synthetic" if os.name == "nt" else "/synthetic")
_ROOT = _BASE / "run"
_SOURCE = _BASE / "source"
_PYTHON = _BASE / "runtime" / "python"
_OMITTED = object()


class _Controller(OfflineTestSupervisor):
    """Record requests without importing the application or starting a process."""

    def __init__(self, *, root=_ROOT, source=_SOURCE, interpreter=_PYTHON, group=_OMITTED):
        selection = {} if group is _OMITTED else {"group": group}
        super().__init__(root=root, source=source, interpreter=interpreter, **selection)
        self.backend = Mock()
        self.backend.ready.return_value = True
        self.backend.verify.return_value = True
        self.backend.start_and_wait.return_value = 0
        self.backend.finished.return_value = True
        self.backend.close.return_value = True

    def ready(self, root):
        return self.backend.ready(root)

    def _verify_launch(self, launch):
        return self.backend.verify(launch)

    def _start_and_wait(self, launch):
        return self.backend.start_and_wait(launch)

    def finished_cleanly(self, root):
        return self.backend.finished(root)

    def _close(self):
        return self.backend.close()


class OfflineTestSupervisorTests(unittest.TestCase):
    def test_exact_request_and_order_with_replacement_environment(self):
        self._assert_request(_OMITTED, ())

    def test_only_reviewed_module_groups_extend_the_fixed_request(self):
        groups = {
            OfflineTestGroup.FULL: (),
            OfflineTestGroup.NEWS_TIME: (
                "tests/test_full_evidence_time.py",
                "tests/test_review_publication_and_preflight.py",
            ),
            OfflineTestGroup.NEWS_DIAGNOSTIC: (
                "tests/test_news_diagnostic.py",
                "tests/test_news_diagnostic_capture_boundaries.py",
                "tests/test_news_diagnostic_scoped_capture.py",
                "tests/test_news_diagnostic_arguments.py",
            ),
            OfflineTestGroup.NEWS_DIAGNOSTIC_STARTUP: ("tests/test_news_diagnostic_startup.py",),
            OfflineTestGroup.MEMORY: ("tests/test_memory_framing.py", "tests/test_memory_log.py"),
            OfflineTestGroup.MEMORY_GRAPH: (
                "tests/test_decision_graph_v2.py::test_public_propagate_publishes_audited_signal_and_memory",
                "tests/test_personal_graph_config.py",
            ),
            OfflineTestGroup.MEMORY_CONCURRENCY: ("tests/test_memory_concurrency.py",),
            OfflineTestGroup.OFFLINE_SUPERVISOR: (
                "tests/test_offline_test_policy.py",
                "tests/test_offline_test_supervisor.py",
            ),
        }
        self.assertEqual(set(OfflineTestGroup), set(groups))
        for group, selectors in groups.items():
            with self.subTest(group=group), patch.object(_Controller, "_AUTHORIZED_GROUP", group):
                self._assert_request(group, selectors)

    def _assert_request(self, group, selectors):
        inherited = {
            "OFFLINE_TEST_GROUP": "MEMORY",
            "OPENAI_API_KEY": "synthetic",
            "HTTPS_PROXY": "synthetic",
            "RUN_LIVE_DEEPSEEK_TESTS": "1",
            "RUN_LIVE_TUSHARE_TESTS": "1",
            "PYTEST_ADDOPTS": "-m live",
            "PYTHONPATH": "other",
            "HOME": "other",
        }
        with patch.object(os, "environ", inherited.copy()):
            controller = _Controller(group=group)
            backend = controller.backend
            controller.run()
            self.assertEqual(os.environ, inherited)

        launch = backend.verify.call_args.args[0]
        self.assertEqual(
            backend.mock_calls,
            [
                call.ready(_ROOT),
                call.verify(launch),
                call.start_and_wait(launch),
                call.finished(_ROOT),
                call.close(),
            ],
        )
        self.assertIs(backend.start_and_wait.call_args.args[0], launch)
        monitor = Mock(spec=IsolationMonitor)
        monitor.ready.return_value = True
        expected = OfflineTestPlan(_ROOT, monitor=monitor)
        self.assertEqual(launch.root, _ROOT)
        self.assertEqual(launch.cwd, _SOURCE)
        self.assertEqual(
            launch.argv, (str(_PYTHON), "-m", "pytest", *expected.pytest_args, *selectors)
        )
        self.assertEqual(launch.env, expected.env)
        with self.assertRaises(TypeError):
            launch.env["PYTEST_ADDOPTS"] = "-m live"
        with self.assertRaises(FrozenInstanceError):
            launch.cwd = _ROOT
        with self.assertRaises(RuntimeError):
            controller.run()
        backend.start_and_wait.assert_called_once()
        backend.close.assert_called_once()

    def test_invalid_group_consumes_session_and_closes_before_any_verification(self):
        for group in (
            None,
            False,
            "",
            "FULL",
            "MEMORY",
            OfflineTestGroup.MEMORY.value,
            "-m live",
            "../tests",
            Path("tests/test_memory_log.py"),
            "tests/test_memory_log.py::TestTradingMemoryLogCore",
            ("tests/test_memory_log.py",),
            ["--collect-only"],
            ANY,
            Mock(spec=OfflineTestGroup),
        ):
            with self.subTest(group=group):
                controller = _Controller(group=group)
                with self.assertRaisesRegex(ValueError, "unknown offline test group"):
                    OfflineTestPlan(_ROOT, monitor=controller, group=group)
                with self.assertRaisesRegex(ValueError, "unauthorized offline test group"):
                    controller.run()
                with self.assertRaisesRegex(RuntimeError, "already consumed"):
                    controller.run()
                self.assertEqual(controller.backend.mock_calls, [call.close()])

    def test_supervisor_only_adapter_cannot_run_other_groups_or_default(self):
        allowed = OfflineTestGroup.OFFLINE_SUPERVISOR
        with patch.object(_Controller, "_AUTHORIZED_GROUP", allowed):
            for group in (_OMITTED, *OfflineTestGroup):
                if group is allowed:
                    continue
                with self.subTest(group=group):
                    controller = _Controller(group=group)
                    with self.assertRaisesRegex(ValueError, "unauthorized offline test group"):
                        controller.run()
                    self.assertEqual(controller.backend.mock_calls, [call.close()])

    def test_unverified_candidate_cannot_start_or_fall_back(self):
        group = OfflineTestGroup.NEWS_TIME
        controller = _Controller(group=group)
        controller.backend.verify.return_value = False
        with patch.object(_Controller, "_AUTHORIZED_GROUP", group):
            with self.assertRaisesRegex(RuntimeError, "launch was not verified"):
                controller.run()
            with self.assertRaisesRegex(RuntimeError, "already consumed"):
                controller.run()
        controller.backend.verify.assert_called_once()
        launch = controller.backend.verify.call_args.args[0]
        self.assertIn("tests/test_full_evidence_time.py", launch.argv)
        controller.backend.start_and_wait.assert_not_called()
        controller.backend.close.assert_called_once()

    @patch.object(_Controller, "_AUTHORIZED_GROUP", OfflineTestGroup.MEMORY)
    def test_focused_run_rejects_recorded_violation_despite_zero_exit(self):
        controller = _Controller(group=OfflineTestGroup.MEMORY)
        controller.backend.finished.return_value = False
        with self.assertRaisesRegex(RuntimeError, "adverse isolation"):
            controller.run()
        controller.backend.start_and_wait.assert_called_once()
        controller.backend.finished.assert_called_once_with(_ROOT)
        controller.backend.close.assert_called_once()

    def test_copies_and_reentry_cannot_claim_the_same_session(self):
        controller = _Controller()
        duplicate = copy(controller)

        def reenter(_launch):
            with self.assertRaisesRegex(RuntimeError, "already consumed"):
                controller.run()
            return 0

        controller.backend.start_and_wait.side_effect = reenter
        controller.run()
        with self.assertRaisesRegex(RuntimeError, "already consumed"):
            duplicate.run()
        controller.backend.start_and_wait.assert_called_once()
        controller.backend.close.assert_called_once()

    def test_invalid_layout_never_reaches_launch_verification(self):
        for paths in (
            {"root": Path("relative")},
            {"source": Path("relative")},
            {"interpreter": Path("python")},
            {"source": Path("//server/share/source")},
            {"interpreter": _BASE / ".." / "python"},
            {"source": _BASE / "bad\0path"},
            {"source": Path(_BASE.anchor)},
            {"source": _ROOT},
            {"source": _ROOT / "project"},
            {"root": _SOURCE / "run"},
            {"interpreter": _ROOT / "python"},
            {"interpreter": _SOURCE / "python"},
        ):
            with self.subTest(paths=paths):
                controller = _Controller(**paths)
                with self.assertRaises(ValueError):
                    controller.run()
                controller.backend.verify.assert_not_called()
                controller.backend.start_and_wait.assert_not_called()
                controller.backend.close.assert_called_once()

    def test_incomplete_adapter_or_unverified_session_cannot_start(self):
        with patch.object(os, "environ", {"OFFLINE": "1"}):
            with self.assertRaises(TypeError):
                OfflineTestSupervisor(root=_ROOT, source=_SOURCE, interpreter=_PYTHON)
            for stage in ("ready", "verify"):
                for proof in (None, False, 1, "ok", OSError()):
                    with self.subTest(stage=stage, proof=proof):
                        controller = _Controller()
                        getattr(controller.backend, stage).side_effect = [proof, True]
                        with self.assertRaises((RuntimeError, OSError)):
                            controller.run()
                        with self.assertRaises(RuntimeError):
                            controller.run()
                        controller.backend.start_and_wait.assert_not_called()
                        controller.backend.finished.assert_not_called()
                        controller.backend.close.assert_called_once()

    def test_reject_failed_or_unknown_exit_even_when_tree_is_clean(self):
        for code in (1, -9, None, False, 0.0):
            with self.subTest(code=code):
                controller = _Controller()
                controller.backend.start_and_wait.return_value = code
                with self.assertRaisesRegex(RuntimeError, "did not exit successfully"):
                    controller.run()
                controller.backend.finished.assert_called_once_with(_ROOT)
                controller.backend.close.assert_called_once()

    def test_zero_exit_needs_clean_tree_and_teardown(self):
        for stage in ("finished", "close"):
            for proof in (False, None, 1, "clean", OSError()):
                with self.subTest(stage=stage, proof=proof):
                    controller = _Controller()
                    getattr(controller.backend, stage).side_effect = [proof, True]
                    with self.assertRaises((RuntimeError, OSError)):
                        controller.run()
                    with self.assertRaises(RuntimeError):
                        controller.run()
                    controller.backend.start_and_wait.assert_called_once()
                    controller.backend.finished.assert_called_once_with(_ROOT)
                    controller.backend.close.assert_called_once()

    def test_partial_start_wait_failure_and_cancellation_always_clean_up(self):
        for failure in (OSError(), TimeoutError(), KeyboardInterrupt()):
            with self.subTest(failure=failure):
                controller = _Controller()
                controller.backend.start_and_wait.side_effect = failure
                with self.assertRaises(type(failure)) as caught:
                    controller.run()
                self.assertIs(caught.exception, failure)
                controller.backend.finished.assert_not_called()
                controller.backend.close.assert_called_once()

    def test_failed_teardown_retains_the_original_error(self):
        controller = _Controller()
        failure = TimeoutError()
        controller.backend.start_and_wait.side_effect = failure
        controller.backend.close.return_value = False
        with self.assertRaisesRegex(RuntimeError, "teardown") as caught:
            controller.run()
        self.assertIs(caught.exception.__context__, failure)
        controller.backend.close.assert_called_once()
