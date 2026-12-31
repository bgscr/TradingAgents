"""Exercise the real launcher and policy with an in-memory controller only."""

import os
import unittest
from copy import copy
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import Mock, call, patch

from scripts.offline_test_policy import IsolationMonitor, OfflineTestPlan
from scripts.offline_test_supervisor import OfflineTestSupervisor

_BASE = Path("C:/synthetic" if os.name == "nt" else "/synthetic")
_ROOT = _BASE / "run"
_SOURCE = _BASE / "source"
_PYTHON = _BASE / "runtime" / "python"


class _Controller(OfflineTestSupervisor):
    """Record requests without importing the application or starting a process."""

    def __init__(self, *, root=_ROOT, source=_SOURCE, interpreter=_PYTHON):
        super().__init__(root=root, source=source, interpreter=interpreter)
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
        inherited = {
            "OPENAI_API_KEY": "synthetic",
            "HTTPS_PROXY": "synthetic",
            "RUN_LIVE_DEEPSEEK_TESTS": "1",
            "RUN_LIVE_TUSHARE_TESTS": "1",
            "PYTEST_ADDOPTS": "-m live",
            "PYTHONPATH": "other",
            "HOME": "other",
        }
        controller = _Controller()
        backend = controller.backend
        with patch.object(os, "environ", inherited.copy()):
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
        self.assertEqual(launch.argv, (str(_PYTHON), "-m", "pytest", *expected.pytest_args))
        self.assertEqual(launch.env, expected.env)
        with self.assertRaises(TypeError):
            launch.env["PYTEST_ADDOPTS"] = "-m live"
        with self.assertRaises(FrozenInstanceError):
            launch.cwd = _ROOT
        with self.assertRaises(RuntimeError):
            controller.run()
        backend.start_and_wait.assert_called_once()
        backend.close.assert_called_once()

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
