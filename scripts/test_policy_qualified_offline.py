"""Bounded offline regression entrypoint; never activate an editable environment.

Run with an existing compatible interpreter using -I -B -S. Dependencies are
read from an explicit existing directory without processing .pth/site hooks.
All writes and synthetic SQLite claims are confined to a fresh scratch root.
The caller must pre-review the exact bounded test list and provide external
isolation. Selector checks do not authorize tests or attest isolation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from contextlib import suppress
from pathlib import Path
from typing import NoReturn


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dependencies", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("tests", nargs="+")
    args = parser.parse_args()
    # argparse strips "--". Never forward pytest switches or argument files
    # disguised as selectors, even after that separator.
    if any(not item.strip() or item.startswith(("-", "@")) for item in args.tests):
        parser.error("expected test paths or node IDs only")
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise RuntimeError("offline runner requires -I -B -S")
    source = Path(__file__).resolve().parents[1]
    for item in args.tests:
        target = Path.cwd() / item.partition("::")[0]
        if (
            ".." in target.parts
            or not target.is_relative_to(source / "tests")
            or target.suffix != ".py"
            or target.resolve() != target
            or not target.is_file()
        ):
            parser.error("expected a pre-reviewed Python test file under tests/")
    dependencies = args.dependencies.resolve(strict=True)
    scratch = args.scratch_root.resolve(strict=False)
    if (
        scratch == source
        or scratch.is_relative_to(source)
        or not scratch.name.startswith("offline-")
    ):
        raise ValueError("a fresh external offline-* scratch directory is required")
    scratch.mkdir(exist_ok=False)
    for name in ("profile", "temp", "initial-runtime"):
        (scratch / name).mkdir()
    # This one-shot runner must not inherit SDK discovery, tracing or proxies.
    # Replace by name before importing pytest or any application dependencies.
    for name in tuple(os.environ):
        del os.environ[name]
    os.environ.update(
        {
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHON_DOTENV_DISABLED": "1",
            "RUN_LIVE_PROVIDER_TESTS": "0",
            "RUN_LIVE_DEEPSEEK_TESTS": "0",
            "RUN_LIVE_TUSHARE_TESTS": "0",
            "HOME": str(scratch / "profile"),
            "USERPROFILE": str(scratch / "profile"),
            "TMPDIR": str(scratch / "temp"),
            "TMP": str(scratch / "temp"),
            "TEMP": str(scratch / "temp"),
            "TRADINGAGENTS_PROJECT_ROOT": str(scratch / "initial-runtime"),
            "TRADINGAGENTS_RESULTS_DIR": str(scratch / "initial-runtime" / "results"),
            "TRADINGAGENTS_CACHE_DIR": str(scratch / "initial-runtime" / "cache"),
            "TRADINGAGENTS_MEMORY_LOG_PATH": str(scratch / "initial-runtime" / "memory.json"),
            "TRADINGAGENTS_MARKET_HISTORY_DATABASE_PATH": str(
                scratch / "initial-runtime" / "market.db"
            ),
            "TRADINGAGENTS_MARKET_HISTORY_PAYLOAD_ROOT": str(
                scratch / "initial-runtime" / "payloads"
            ),
            "TRADINGAGENTS_MARKET_HISTORY_BACKUP_ROOT": str(
                scratch / "initial-runtime" / "backups"
            ),
        }
    )
    denied: list[dict] = []

    def deny(event: str, reason: str) -> NoReturn:
        record = {"event": event, "disposition": "BLOCKED_BEFORE_OPERATION", "stack": []}
        denied.append(record)
        # Preserve the denial even if collecting optional diagnostics fails.
        with suppress(Exception):
            record["stack"] = [
                {"file": Path(frame.filename).name[:100], "line": frame.lineno,
                 "function": frame.name[:100]}
                for frame in traceback.extract_stack(limit=6)[:-1]
            ]
        raise RuntimeError("offline guard: " + reason) from None

    def writable(value: object) -> bool:
        if isinstance(value, int):
            return True
        path = Path(os.fsdecode(value)).resolve(strict=False)
        return path == scratch or path.is_relative_to(scratch)

    def write_permitted(event: str, values: tuple) -> bool:
        if event == "open":
            path, _mode, flags = values
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                return writable(path)
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.truncate", "os.utime"}:
            return writable(values[0])
        elif event in {"os.rename", "os.link", "os.symlink"}:
            return writable(values[0]) and writable(values[1])
        elif event == "sqlite3.connect":
            target = str(values[0])
            if target != ":memory:":
                from urllib.parse import unquote, urlparse

                if target.startswith("file:"):
                    target = unquote(urlparse(target).path).lstrip("/")
                return writable(target)
        return True

    def audit(event: str, values: tuple) -> None:
        if event in {
            "subprocess.Popen",
            "os.system",
            "os.startfile",
            "os.startfile/2",
            "socket.connect",
            "socket.bind",
            "socket.getaddrinfo",
            "socket.gethostbyname",
        }:
            deny(event, "forbidden process/network operation " + event)
        try:
            allowed = write_permitted(event, values)
        except Exception:
            deny(event, "unverified write target")
        if not allowed:
            deny(event, "write outside synthetic scratch")

    sys.addaudithook(audit)
    sys.path[:0] = [str(source), str(dependencies)]
    import pytest

    receipt = {
        "label": "SYNTHETIC_OFFLINE_TESTS_ONLY",
        "source": str(source),
        "python": sys.version,
        "interpreter": sys.executable,
        "site_disabled": bool(sys.flags.no_site),
        "editable_hooks_loaded": any("__editable__" in name for name in sys.modules),
        "dependencies": str(dependencies),
        "selectors": args.tests,
        "real_approval": False,
        "real_claim": False,
        "native_launch": False,
    }
    (scratch / "environment.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    code = pytest.main(
        [
            "-q",
            "-p",
            "no:cacheprovider",
            "-m",
            "not live and not installed_release",
            "--basetemp",
            str(scratch / "pytest-temp"),
            "--log-file",
            str(scratch / "pytest.log"),
            "--junitxml",
            str(scratch / "junit.xml"),
            *args.tests,
        ]
    )
    # A caught guard exception must still fail the run. Retain pytest's own result.
    exit_code = int(code) or int(bool(denied))
    result = {**receipt, "exit_code": exit_code, "pytest_exit_code": int(code), "guard_denials": denied}
    (scratch / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
