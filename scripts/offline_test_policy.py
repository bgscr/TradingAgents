"""Pre-interpreter policy for a trusted, externally isolated test supervisor.

This module cannot create or attest OS isolation and has no runner. The supervisor
must own a fresh monitor per run, use a trusted absolute interpreter and clean
source/cwd, replace the entire environment, pass only the fixed pytest arguments
and require a clean result after waiting. Never accept a monitor from test code,
an environment flag or a CLI option. Ordinary pytest does not use this policy.
"""

from collections.abc import Mapping
from enum import Enum, auto
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

_PYTEST_ARGS = ("-p", "no:cacheprovider", "-m", "not live and not installed_release")


class OfflineTestGroup(Enum):
    """Controller-only choices. A focused run confers no release or CURRENT evidence."""

    FULL = auto()
    NEWS_TIME = auto()
    NEWS_DIAGNOSTIC = auto()
    NEWS_DIAGNOSTIC_STARTUP = auto()
    MEMORY = auto()
    MEMORY_GRAPH = auto()
    MEMORY_CONCURRENCY = auto()
    OFFLINE_SUPERVISOR = auto()


def _selectors_for(group: OfflineTestGroup) -> tuple[str, ...]:
    # Never convert caller input, even an enum's value, to a pytest argument.
    if group is OfflineTestGroup.FULL:
        return ()
    if group is OfflineTestGroup.NEWS_TIME:
        # The first module belongs to the reviewed candidate, not the base tree.
        return (
            "tests/test_full_evidence_time.py",
            "tests/test_review_publication_and_preflight.py",
        )
    if group is OfflineTestGroup.NEWS_DIAGNOSTIC:
        return (
            "tests/test_news_diagnostic.py",
            "tests/test_news_diagnostic_capture_boundaries.py",
            "tests/test_news_diagnostic_scoped_capture.py",
            "tests/test_news_diagnostic_arguments.py",
        )
    if group is OfflineTestGroup.NEWS_DIAGNOSTIC_STARTUP:
        return ("tests/test_news_diagnostic_startup.py",)
    if group is OfflineTestGroup.MEMORY:
        return ("tests/test_memory_framing.py", "tests/test_memory_log.py")
    if group is OfflineTestGroup.MEMORY_GRAPH:
        return (
            "tests/test_decision_graph_v2.py::test_public_propagate_publishes_audited_signal_and_memory",
            "tests/test_personal_graph_config.py",
        )
    if group is OfflineTestGroup.MEMORY_CONCURRENCY:
        return ("tests/test_memory_concurrency.py",)
    if group is OfflineTestGroup.OFFLINE_SUPERVISOR:
        return ("tests/test_offline_test_policy.py", "tests/test_offline_test_supervisor.py")
    raise ValueError("unknown offline test group")


class IsolationMonitor(Protocol):
    """Trusted supervisor interface. No default implementation."""

    def ready(self, root: Path) -> bool:
        """Confirm process-tree network denial, monitoring and filesystem isolation.

        Verify fresh private home, tmp and project directories under this root,
        separate from source, with no redirects or access to host profiles.
        """
        ...

    def finished_cleanly(self, root: Path) -> bool:
        """Confirm the entire tree exited with intact monitoring and no denied attempts.

        Even violations caught by application code must remain recorded externally.
        """
        ...


class OfflineTestPlan:
    """Prepare one run before importing pytest or the application."""

    def __init__(
        self,
        root: Path,
        *,
        monitor: IsolationMonitor | None = None,
        group: OfflineTestGroup = OfflineTestGroup.FULL,
    ) -> None:
        selectors = _selectors_for(group)
        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or root == root.parent
            or ".." in root.parts
            or "\0" in str(root)
            or root.anchor.startswith(("//", "\\\\"))
        ):
            raise ValueError("expected an absolute local sandbox directory")
        if (
            monitor is None
            or not callable(getattr(monitor, "ready", None))
            or not callable(getattr(monitor, "finished_cleanly", None))
            or monitor.ready(root) is not True
        ):
            raise RuntimeError("external test isolation was not verified")

        self._root = root
        self._monitor: IsolationMonitor | None = monitor
        self.pytest_args = _PYTEST_ARGS + selectors
        home = str(root / "home")
        temp = str(root / "tmp")
        project = root / "project"
        history = project / "data" / "market_history"
        # Redirect local profile lookup without latching off CLI/graph startup.
        self.env: Mapping[str, str] = MappingProxyType(
            {
                "HOME": home,
                "USERPROFILE": home,
                "TMPDIR": temp,
                "TEMP": temp,
                "TMP": temp,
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
            }
        )

    def require_success(self, returncode: int) -> None:
        """Reject incomplete evidence even when the test process reports success."""
        monitor, self._monitor = self._monitor, None
        if monitor is None or monitor.finished_cleanly(self._root) is not True:
            raise RuntimeError("missing or adverse isolation result")
        if type(returncode) is not int or returncode != 0:
            raise RuntimeError("offline tests did not exit successfully")
