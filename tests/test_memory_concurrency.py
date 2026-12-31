"""Synthetic local-file tests. No agents, data feeds or model calls."""

import multiprocessing
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from tradingagents.agents.utils.memory import TradingMemoryLog

_DAY = "2026-01-10"
_WORKERS = 8


def _log(path):
    return TradingMemoryLog({"memory_log_path": path})


def _append(log, ticker):
    log._store_rendered_decision(
        ticker=ticker, trade_date=_DAY, final_trade_decision="Rating: Buy", rating="Buy"
    )


def _outcome(ticker):
    return {
        "ticker": ticker,
        "trade_date": _DAY,
        "raw_return": 0.04,
        "alpha_return": 0.02,
        "holding_days": 5,
        "reflection": f"Done {ticker}",
    }


def _write(path, index, ready):
    log = _log(path)
    ready.wait(timeout=90)
    _append(log, "SHARED")
    if index % 2:
        _append(log, f"NEW{index}")
    ticker = f"OLD{index}"
    if index % 2:
        log.batch_update_with_outcomes([_outcome(ticker), _outcome(f"EXTRA{index}")])
    else:
        log.update_with_outcome(**_outcome(ticker))
    if not index % 2:
        _append(log, f"NEW{index}")


def _join_workers(workers):
    try:
        for worker in workers:
            worker.join(timeout=120)
            assert worker.exitcode is not None, "test worker timed out"
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=10)


@pytest.mark.parametrize("mode", ["threads", "spawn"])
def test_concurrent_independent_writers(tmp_path, mode):
    path = tmp_path / "memory.md"
    log = _log(path)
    targets = [f"OLD{i}" for i in range(_WORKERS)]
    targets.extend(f"EXTRA{i}" for i in range(1, _WORKERS, 2))
    for ticker in targets:
        _append(log, ticker)

    if mode == "threads":
        ready = threading.Barrier(_WORKERS)
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            jobs = [pool.submit(_write, path, i, ready) for i in range(_WORKERS)]
            for job in jobs:
                job.result(timeout=120)
    else:
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Barrier(_WORKERS)
        workers = []
        try:
            for i in range(_WORKERS):
                worker = ctx.Process(target=_write, args=(path, i, ready))
                worker.start()
                workers.append(worker)
        finally:
            _join_workers(workers)
        assert [worker.exitcode for worker in workers] == [0] * _WORKERS

    entries = log.load_entries()
    assert len(entries) == len(targets) + _WORKERS + 1
    assert {e["ticker"] for e in entries if e["pending"]} == {
        "SHARED", *(f"NEW{i}" for i in range(_WORKERS))
    }
    assert {e["ticker"]: e["reflection"] for e in entries if not e["pending"]} == {
        ticker: f"Done {ticker}" for ticker in targets
    }


def test_interleaved_append_waits_for_publication(tmp_path, monkeypatch):
    path = tmp_path / "memory.md"
    first, second = _log(path), _log(path)
    _append(first, "AAPL")
    staged, attempting = threading.Event(), threading.Event()
    replace = os.replace

    def pause(source, target):
        if target == path and not staged.is_set():
            staged.set()
            assert attempting.wait(10)
        return replace(source, target)

    def append():
        assert staged.wait(10)
        attempting.set()
        _append(second, "NVDA")

    monkeypatch.setattr(os, "replace", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(append)
        first.update_with_outcome(**_outcome("AAPL"))
        job.result(timeout=15)
    assert [(e["ticker"], e["pending"]) for e in first.load_entries()] == [
        ("AAPL", False), ("NVDA", True)
    ]


def test_locked_log_does_not_fall_back_to_unlocked_writes(tmp_path, monkeypatch):
    path = tmp_path / "memory.md"
    log = _log(path)
    _append(log, "AAPL")
    before = path.read_bytes()
    monkeypatch.setattr(log, "_LOCK_TIMEOUT_SECONDS", 0)
    with closing(sqlite3.connect(log._lock_path)) as blocker:
        blocker.execute("PRAGMA journal_mode=MEMORY")
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            _append(log, "NVDA")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            log.update_with_outcome(**_outcome("AAPL"))
        assert path.read_bytes() == before
    _append(log, "NVDA")
    assert len(log.get_pending_entries()) == 2


@pytest.mark.parametrize("stage", ["fsync", "replace"])
@pytest.mark.parametrize("operation", ["append", "update"])
def test_publication_failure_keeps_original_and_releases_lock(
    tmp_path, monkeypatch, stage, operation
):
    path = tmp_path / "memory.tmp"
    log = _log(path)
    _append(log, "AAPL")
    before = path.read_bytes()
    existing = set(tmp_path.iterdir())

    def fail(*args):
        raise PermissionError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, stage, fail)
        with pytest.raises(PermissionError, match="synthetic failure"):
            if operation == "append":
                _append(log, "NVDA")
            else:
                log.update_with_outcome(**_outcome("AAPL"))
    assert set(tmp_path.iterdir()) == existing
    assert path.read_bytes() == before
    log.update_with_outcome(**_outcome("AAPL"))
    assert not log.get_pending_entries()


def test_unknown_files_and_new_target_are_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "memory.md"
    log = _log(path)
    method = "rename" if os.name == "nt" else "link"
    publish = getattr(os, method)

    def collide(source, destination):
        assert Path(source).parent == path.parent
        path.write_bytes(b"independent file")
        return publish(source, destination)

    monkeypatch.setattr(os, method, collide)
    with pytest.raises(FileExistsError):
        _append(log, "AAPL")
    with pytest.raises(ValueError, match="unrecognized"):
        _append(log, "AAPL")
    assert path.read_bytes() == b"independent file"
    assert not list(tmp_path.glob("*.tmp"))


def test_unmatched_updates_never_rewrite_or_rotate(tmp_path, monkeypatch):
    path = tmp_path / "memory.md"
    log = _log(path)
    for ticker in ("AAPL", "NVDA"):
        _append(log, ticker)
        log.update_with_outcome(**_outcome(ticker))
    limited = TradingMemoryLog({"memory_log_path": path, "memory_log_max_entries": 1})
    monkeypatch.setattr(limited, "_publish", lambda *_: pytest.fail("unexpected rewrite"))
    limited.batch_update_with_outcomes([_outcome("AAPL"), _outcome("OTHER")])
    assert len(limited.load_entries()) == 2


def _exit_before_replace(path):
    def interrupt(source, target):
        os._exit(17)

    os.replace = interrupt
    _log(path).update_with_outcome(**_outcome("AAPL"))


def test_interrupted_publication_leaves_a_readable_log(tmp_path):
    path = tmp_path / "memory.md"
    log = _log(path)
    _append(log, "AAPL")
    before = path.read_bytes()
    ctx = multiprocessing.get_context("spawn")
    worker = ctx.Process(target=_exit_before_replace, args=(path,))
    worker.start()
    _join_workers([worker])
    assert worker.exitcode == 17
    assert path.read_bytes() == before
    assert len(log.get_pending_entries()) == 1
    [interrupted] = tmp_path.glob(".memory-*.tmp")
    staged = interrupted.read_bytes()
    _append(log, "NVDA")
    assert len(log.load_entries()) == 2
    assert interrupted.read_bytes() == staged


@pytest.mark.parametrize("suffix", ["", "-wal", "-journal", "-shm"])
def test_foreign_lock_files_are_preserved(tmp_path, suffix):
    path = tmp_path / "memory.md"
    log = _log(path)
    _append(log, "AAPL")
    original = path.read_bytes()
    occupied = Path(str(log._lock_path) + suffix)
    occupied.write_bytes(b"reserved")
    with pytest.raises(OSError, match="unexpected memory lock"):
        _append(log, "NVDA")
    assert occupied.read_bytes() == b"reserved"
    assert path.read_bytes() == original


def test_staging_collision_never_overwrites_another_file(tmp_path, monkeypatch):
    path = tmp_path / "memory.md"
    log = _log(path)
    _append(log, "AAPL")
    original_open = os.open
    occupied = None

    def reserve_once(name, flags, *args, **kwargs):
        nonlocal occupied
        if flags & os.O_EXCL and occupied is None and Path(name).suffix == ".tmp":
            occupied = Path(name)
            occupied.write_bytes(b"foreign")
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", reserve_once)
    log.update_with_outcome(**_outcome("AAPL"))
    assert occupied is not None and occupied.read_bytes() == b"foreign"
    assert not log.get_pending_entries()


def test_legacy_crlf_entry_survives_append_and_update_byte_for_byte(tmp_path):
    path = tmp_path / "memory.md"
    earlier = (
        "[2025-12-12 | MSFT | Hold | +2.0% | +1.0% | 5d]\r\n\r\n"
        "DECISION:\r\n保留原文  \r\n\r\nREFLECTION:\r\n旧记录\r\n\r\n<!-- ENTRY_END -->\r\n\r\n"
    ).encode()
    path.write_bytes(earlier)
    log = _log(path)
    _append(log, "AAPL")
    log.update_with_outcome(**_outcome("AAPL"))
    assert path.read_bytes().startswith(earlier)
    assert [e["reflection"] for e in log.load_entries()] == ["旧记录", "Done AAPL"]
