"""One-shot launcher for a trusted external offline test supervisor.

The trusted controller imports this module from its own reviewed installation,
creates a fresh adapter for one reviewed group and calls run(). Never take
the group or adapter from the test tree, command line or environment.
There is no local execution fallback.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import final

from scripts.offline_test_policy import IsolationMonitor, OfflineTestGroup, OfflineTestPlan


@dataclass(frozen=True, slots=True)
class OfflineLaunch:
    """Exact child inputs in the isolated filesystem namespace."""

    root: Path
    cwd: Path
    argv: tuple[str, ...]
    env: Mapping[str, str]


def _check_layout(root: Path, source: Path, interpreter: Path) -> None:
    # OfflineTestPlan checks root. These are lexical rejections only. The
    # adapter must verify the actual objects and keep them pinned until exit.
    for path in (source, interpreter):
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path == path.parent
            or ".." in path.parts
            or "\0" in str(path)
            or path.anchor.startswith(("//", "\\\\"))
        ):
            raise ValueError("expected absolute local source and interpreter paths")
    for left, right in ((source, root), (interpreter, root), (interpreter, source)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("source, interpreter and synthetic root must be separate")


class OfflineTestSupervisor(IsolationMonitor, ABC):
    """Implement only in a trusted controller outside the monitored tree.

    The controller supplies fixed paths, owns the isolation and retains all
    violation records independently of the child. Python cannot attest these
    properties. Refuse the run if the external service cannot prove them.
    """

    # Each reviewed adapter class pins one group independently of the request.
    # Only separately qualified whole-tree controllers may select the startup
    # and concurrency groups. A no-descendants adapter must never select them.
    _AUTHORIZED_GROUP = OfflineTestGroup.FULL

    def __init__(
        self,
        *,
        root: Path,
        source: Path,
        interpreter: Path,
        group: OfflineTestGroup = OfflineTestGroup.FULL,
    ) -> None:
        self._paths = root, source, interpreter
        self._group = group
        self._claim = Lock()

    @final
    def run(self) -> None:
        """Launch once. Return only on clean exit and successful teardown."""
        # Never release this claim, including on failure. Concurrent callers
        # and shallow copies of a prepared session share the same lock.
        if not self._claim.acquire(blocking=False):
            raise RuntimeError("offline test session already consumed")

        try:
            root, source, interpreter = self._paths
            group = self._group
            if group is not type(self)._AUTHORIZED_GROUP:
                raise ValueError("unauthorized offline test group")
            plan = OfflineTestPlan(root, monitor=self, group=group)
            _check_layout(root, source, interpreter)
            launch = OfflineLaunch(
                root=root,
                cwd=source,
                argv=(str(interpreter), "-m", "pytest", *plan.pytest_args),
                env=plan.env,
            )
            if self._verify_launch(launch) is not True:
                raise RuntimeError("offline launch was not verified")
            returncode = self._start_and_wait(launch)
            plan.require_success(returncode)
        finally:
            if self._close() is not True:
                raise RuntimeError("offline teardown was not verified")

    @abstractmethod
    def ready(self, root: Path) -> bool:
        """Verify fresh private storage, whole-tree network denial and monitoring.

        Enforce the full IsolationMonitor contract before any child starts.
        Keep the synthetic home, tmp and project separate from host profiles.
        """

    @abstractmethod
    def _verify_launch(self, launch: OfflineLaunch) -> bool:
        """Bind this session to the exact request before starting any child.

        Independently bind the authorized commit and clean read-only source
        as cwd, pytest config and hooks, interpreter and dependencies, exact
        group argv, descendant policy, private root without aliases, replacement
        environment and absence of inherited host handles. Refuse missing or
        mismatched modules or test nodes. Never drop a selector or fall back.
        """

    @abstractmethod
    def _start_and_wait(self, launch: OfflineLaunch) -> int:
        """Start only the bound request without a shell and wait for the tree.

        Enforce the binding atomically at start. Refuse stale or lost isolation.
        Replace the entire environment. Raise on timeout or incomplete wait.
        """

    @abstractmethod
    def finished_cleanly(self, root: Path) -> bool:
        """Verify tree exit, uninterrupted monitoring and no recorded violations."""

    @abstractmethod
    def _close(self) -> bool:
        """Stop and reap even partially started trees and preserve external evidence.

        Return True only after releasing the session. This runs on every path
        including failed setup, cancellation and monitoring loss.
        """


if __name__ == "__main__":
    raise SystemExit("offline tests require a trusted external supervisor")
