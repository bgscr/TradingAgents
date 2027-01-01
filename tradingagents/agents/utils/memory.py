"""TradingAgents decision memory, with an opt-in local decision archive."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import tempfile
import weakref
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import date
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from typing import Any

from tradingagents.agents.utils.rating import RATINGS_5_TIER
from tradingagents.dataflows.utils import safe_ticker_component


class MemoryFormatError(ValueError):
    """The selected memory format cannot represent or accept this input."""


class TradingMemoryLog:
    """Markdown log shared by cooperating processes on one local filesystem.

    Every writer must use this protocol. Network filesystems and older writers
    are not supported. The Markdown format still identifies pending decisions
    by date and ticker, not by a unique generation.

    Only create_archive opts into manual archival. The ordinary constructor
    always retains Markdown or disabled behavior, including for graph callers.
    """

    _LOCK_TIMEOUT_SECONDS = 10.0
    _archive = False
    _NO_ENTRY_ID = object()
    _UNCONFIRMED = object()
    _ARCHIVE_FORMAT = "archive-v1"
    _ARCHIVE_FIELDS = frozenset({
        "entry_id", "decision_audit_sha256", "date", "ticker", "rating", "decision",
        "pending", "raw", "alpha", "holding", "reflection",
    })
    _UPDATE_FIELDS = frozenset({
        "trade_date", "ticker", "raw_return", "alpha_return", "holding_days",
        "reflection",
    })
    # Legacy Markdown framing. Keep the exact bytes of untouched entries.
    _END_MARKER = "<!-- ENTRY_END -->"
    _SEPARATOR = f"\n\n{_END_MARKER}\n\n"
    # Match one framing newline style per block. Otherwise the separator
    # can absorb a final prose CR and silently drop it during resolution.
    _BLOCK_END = re.compile(rf"(\r?\n)\1{re.escape(_END_MARKER)}\1\1")
    _ADVISORY_REFLECTION_HEADER = "ADVISORY COMMENTARY (REFLECTION)"
    _ENTRY_START = re.compile(r"\[([^\r\n]+)\](\r?\n)\2DECISION:\2")
    _REFLECTION_START = re.compile(
        rf"(\r?\n)\1(?:{re.escape(_ADVISORY_REFLECTION_HEADER)}|REFLECTION):\1"
    )
    _OUTCOME = re.compile(r"[+-][0-9]+\.[0-9]% \| [+-][0-9]+\.[0-9]% \| [1-9][0-9]*d")

    def __init__(self, config: dict = None):
        cfg = config or {}
        self._log_path = None
        path = cfg.get("memory_log_path")
        if path:
            target = Path(path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            self._log_path = target.parent.resolve() / target.name
            self._lock_path = self._log_path.with_name(f"{target.name}.lock.sqlite3")
        # Optional cap on resolved entries. None disables rotation.
        self._max_entries = cfg.get("memory_log_max_entries")

    @classmethod
    def create_archive(
        cls, config: Mapping[str, Any], *, archive_format: str, path: str | Path
    ) -> TradingMemoryLog:
        """Create a manual, single-instance archive without changing graph configuration.

        Keep memory_log_path enabled and pass archive_format="archive-v1" and
        a fresh absolute path in an existing directory. Use store_trading_decision
        with an audited state, load_entries for inspection and entry_id for updates.
        Archives never supply automatic reflection candidates or prompt context.
        After restart or an unconfirmed publication, inspect bytes separately
        with decode_archive_v1. No writer takeover is supported.
        """
        if type(archive_format) is not str or archive_format != cls._ARCHIVE_FORMAT:
            raise MemoryFormatError("unknown memory archive format")
        if not isinstance(config, Mapping):
            raise MemoryFormatError("memory archive requires an enabled configuration")
        log = cls()
        log._max_entries = config.get("memory_log_max_entries")
        target = log._archive_target(config.get("memory_log_path"), path)
        log._log_path = target
        log._lock_path = target.with_name(f"{target.name}.lock.sqlite3")
        log._archive = True
        log._archive_owner = weakref.ref(log), os.getpid()
        log._archive_receipt = None
        log._issued_ids: set[str] = set()
        return log

    # --- Write path (Phase A) ---

    def store_decision(
        self,
        ticker: str,
        trade_date: str,
        final_trade_decision: str,
    ) -> None:
        """Reject legacy prose-only writes at the public memory boundary."""

        raise ValueError(
            "decision memory requires an authorized final state; rendered prose "
            "cannot authorize a write"
        )

    def store_trading_decision(
        self,
        ticker: str,
        trade_date: str,
        final_state: Mapping[str, Any],
    ) -> str | None:
        """Append an audited decision. Only archive-v1 returns a record ID."""
        from tradingagents.agents.managers.direction_selector import (
            render_trading_decision,
        )
        from tradingagents.terminal_contract import (
            authorized_trading_decision_from_state,
        )

        validated = authorized_trading_decision_from_state(final_state)
        if self._archive:
            return self._append_archive(
                ticker, trade_date, validated, render_trading_decision(validated),
                final_state["decision_audit_sha256"],
            )
        self._store_rendered_decision(
            ticker=ticker,
            trade_date=trade_date,
            final_trade_decision=render_trading_decision(validated),
            rating=validated.rating.value,
        )
        return None

    def _store_rendered_decision(
        self,
        *,
        ticker: str,
        trade_date: str,
        final_trade_decision: str,
        rating: str,
    ) -> None:
        """Append one deterministic pending decision without model calls."""
        if self._archive:
            raise MemoryFormatError("memory archive requires an audited decision")
        if not self._log_path:
            return

        self._validate_key(trade_date, ticker)
        if type(rating) is not str or rating not in RATINGS_5_TIER:
            raise MemoryFormatError("invalid memory rating")
        self._validate_text(final_trade_decision)

        def append(blocks: list[str]) -> str | None:
            prefix = f"[{trade_date} | {ticker} |"
            for block in blocks:
                tag = block.lstrip().partition("\n")[0].rstrip()
                if tag.startswith(prefix) and tag.endswith("| pending]"):
                    return None
            tag = f"[{trade_date} | {ticker} | {rating} | pending]"
            header = f"{tag}\n\nDECISION:\n".replace("\n", os.linesep)
            separator = self._SEPARATOR.replace("\n", os.linesep)
            return "".join(blocks) + header + final_trade_decision + separator

        self._mutate(append)

    # --- Read path (Phase A) ---

    def load_entries(self) -> list[dict]:
        """Read complete, recognized blocks only. Legacy framing cannot prove origin."""
        if self._archive:
            if self._archive_receipt is None and self._file_info(self._log_path) is None:
                return []
            with self._archive_entries(write=False) as entries:
                return entries
        if not self._log_path or self._file_info(self._log_path) is None:
            return []
        # On Windows an open reader can prevent replacement. Avoid creating
        # lock files on read-only paths that have never used this protocol.
        lock = self._locked() if os.name == "nt" and self._lock_path.exists() else nullcontext()
        with lock:
            text = self._read_log(self._log_path)
        entries = []
        start = 0
        for match in self._BLOCK_END.finditer(text):
            # Never feed a malformed block to reflection or past context.
            with suppress(MemoryFormatError):
                entries.append(self._parse_entry(text[start : match.start()], match[1]))
            start = match.end()
        return entries

    def get_pending_entries(self) -> list[dict]:
        """Return automatic reflection candidates. Archives are manual only."""
        if self._archive:
            return []
        return [e for e in self.load_entries() if e.get("pending")]

    def get_past_context(self, ticker: str, n_same: int = 5, n_cross: int = 3) -> str:
        """Return formatted past context string for agent prompt injection."""
        if self._archive:
            return ""
        entries = [e for e in self.load_entries() if not e.get("pending")]
        if not entries:
            return ""

        same, cross = [], []
        for e in reversed(entries):
            if len(same) >= n_same and len(cross) >= n_cross:
                break
            if e["ticker"] == ticker and len(same) < n_same:
                same.append(e)
            elif e["ticker"] != ticker and len(cross) < n_cross:
                cross.append(e)

        if not same and not cross:
            return ""

        parts = []
        if same:
            parts.append(f"Past analyses of {ticker} (most recent first):")
            parts.extend(self._format_full(e) for e in same)
        if cross:
            parts.append("Recent cross-ticker lessons:")
            parts.extend(self._format_reflection_only(e) for e in cross)
        return "\n\n".join(parts)

    # --- Update path (Phase B) ---

    def update_with_outcome(
        self,
        ticker: str,
        trade_date: str,
        raw_return: float,
        alpha_return: float,
        holding_days: int,
        reflection: str,
        *,
        entry_id: str | object = _NO_ENTRY_ID,
    ) -> None:
        """In archive-v1 the record ID is mandatory in addition to the key."""
        if entry_id is not self._NO_ENTRY_ID and not self._archive:
            raise MemoryFormatError("Markdown memory has no record IDs")
        outcome = {
            "ticker": ticker,
            "trade_date": trade_date,
            "raw_return": raw_return,
            "alpha_return": alpha_return,
            "holding_days": holding_days,
            "reflection": reflection,
        }
        if self._archive:
            self.batch_update_with_outcomes([{"entry_id": entry_id, "outcome": outcome}])
        else:
            self.batch_update_with_outcomes([outcome])

    def batch_update_with_outcomes(self, updates: list[dict]) -> None:
        """Apply outcomes atomically. Archive batches wrap each ordinary outcome
        in {"entry_id": id, "outcome": outcome} so a Markdown writer cannot
        silently ignore the ID and resolve an unrelated decision by key.
        """
        if self._archive:
            self._resolve_archive(updates)
            return
        if not updates:
            return
        updates = list(updates)
        if any(isinstance(item, Mapping) and "entry_id" in item for item in updates):
            raise MemoryFormatError("cannot apply archive IDs to Markdown memory")
        if not self._log_path or not self._log_path.exists():
            return

        prepared = {}
        for update in updates:
            key = (update["trade_date"], update["ticker"])
            self._validate_key(*key)
            reflection = update["reflection"]
            self._validate_text(reflection)
            raw, alpha, days = update["raw_return"], update["alpha_return"], update["holding_days"]
            if type(raw) not in (float, int) or type(alpha) not in (float, int) or type(days) is not int:
                raise MemoryFormatError("invalid memory outcome")
            try:
                result = f"{raw:+.1%} | {alpha:+.1%} | {days}d"
            except (OverflowError, ValueError):
                raise MemoryFormatError("invalid memory outcome") from None
            if not self._OUTCOME.fullmatch(result):
                raise MemoryFormatError("invalid memory outcome")
            prepared[key] = (result, reflection)

        def resolve(blocks: list[str]) -> str | None:
            changed = False
            for i, block in enumerate(blocks):
                tag, _, body = block.partition("\n")
                fields = tag.strip()[1:-1].split(" | ")
                if len(fields) != 4 or fields[3] != "pending":
                    continue
                date, ticker, rating, _ = fields
                outcome = prepared.pop((date, ticker), None)
                if outcome is None:
                    continue
                result, reflection = outcome
                newline = "\r\n" if tag.endswith("\r") else "\n"
                separator = self._SEPARATOR.replace("\n", newline)
                decision = self._BLOCK_END.sub("", body, count=1)
                header = f"\n\n{self._ADVISORY_REFLECTION_HEADER}:\n".replace("\n", newline)
                blocks[i] = (
                    f"[{date} | {ticker} | {rating} | {result}]{newline}"
                    f"{decision}{header}{reflection}{separator}"
                )
                changed = True
            if not changed:
                return None
            return "".join(self._apply_rotation(blocks))

        self._mutate(resolve)

    # --- Explicit archive. No automatic consumers, migration or writer takeover. ---

    def _archive_target(self, legacy, requested) -> Path:
        from tradingagents.default_config import DEFAULT_CONFIG, _DEFAULT_MEMORY_LOG_PATH

        if (
            not isinstance(legacy, (str, Path)) or not str(legacy).strip()
            or not isinstance(requested, (str, Path))
        ):
            raise MemoryFormatError("memory archive requires both paths and enabled memory")
        if self._max_entries is not None and (
            type(self._max_entries) is not int or self._max_entries < 0
        ):
            raise MemoryFormatError("invalid memory archive retention limit")
        path = Path(requested)
        if (
            not path.is_absolute() or ".." in path.parts or not path.name.strip()
            or not str(requested).endswith(path.name)
            or path.name.endswith((" ", ".")) or ":" in path.name or "\x00" in str(path)
        ):
            raise MemoryFormatError("invalid memory archive path")
        target = path.parent.resolve(strict=True) / path.name

        def locations(file: Path) -> set[Path]:
            lock = file.with_name(f"{file.name}.lock.sqlite3")
            return {file, *(lock.with_name(lock.name + s) for s in ("", "-journal", "-wal", "-shm"))}

        reserved = locations(target)
        for old in (legacy, DEFAULT_CONFIG.get("memory_log_path"), _DEFAULT_MEMORY_LOG_PATH):
            if old:
                path = Path(old).expanduser()
                source = path.parent.resolve() / path.name
                resolved = source.resolve()
                if reserved.intersection(locations(source) | {resolved, *source.parents, *resolved.parents}):
                    raise MemoryFormatError("memory archive overlaps Markdown storage")
        if any(self._file_info(item) is not None for item in reserved):
            raise FileExistsError("memory archive requires an unused path and lock")
        return target

    @staticmethod
    def _archive_text(value: str) -> None:
        # JSON separates fields structurally. Never strip or normalize prose.
        if type(value) is not str or not value.strip() or re.search(r"[\x00\ud800-\udfff]", value):
            raise MemoryFormatError("invalid memory archive text")

    @classmethod
    def _encode_archive(cls, entries: list[dict]) -> bytes:
        if type(entries) is not list or not entries:
            raise MemoryFormatError("invalid memory archive entries")
        ids, audits = set(), set()
        for entry in entries:
            if type(entry) is not dict or entry.keys() != cls._ARCHIVE_FIELDS:
                raise MemoryFormatError("invalid memory archive fields")
            uid, audit = entry["entry_id"], entry["decision_audit_sha256"]
            if (
                type(uid) is not str or not re.fullmatch("[0-9a-f]{32}", uid) or uid in ids
                or type(audit) is not str or not re.fullmatch("[0-9a-f]{64}", audit)
                or audit in audits
            ):
                raise MemoryFormatError("invalid or duplicate memory archive identity")
            ids.add(uid)
            audits.add(audit)
            cls._validate_key(entry["date"], entry["ticker"])
            if entry["ticker"] != entry["ticker"].upper():
                raise MemoryFormatError("noncanonical memory archive ticker")
            if type(entry["rating"]) is not str or entry["rating"] not in RATINGS_5_TIER:
                raise MemoryFormatError("invalid memory archive rating")
            cls._archive_text(entry["decision"])
            parts = (entry["raw"], entry["alpha"], entry["holding"])
            if entry["pending"] is True:
                if parts != (None, None, None) or entry["reflection"] != "":
                    raise MemoryFormatError("inconsistent pending memory entry")
            elif entry["pending"] is False:
                cls._archive_text(entry["reflection"])
                if not all(type(p) is str for p in parts) or not cls._OUTCOME.fullmatch(" | ".join(parts)):
                    raise MemoryFormatError("invalid memory archive outcome")
            else:
                raise MemoryFormatError("invalid memory archive status")
        document = {"format": cls._ARCHIVE_FORMAT, "entries": entries}
        return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")

    @classmethod
    def decode_archive_v1(cls, data: bytes) -> list[dict]:
        """Inspect untrusted archive bytes without acquiring any writer or model authority."""
        if type(data) is not bytes:
            raise MemoryFormatError("expected memory archive bytes")
        try:
            document = json.loads(data.decode("ascii"))
        except (ValueError, RecursionError):
            raise MemoryFormatError("invalid memory archive encoding") from None
        # Exact re-encoding also rejects duplicate fields, extra data and other versions.
        if type(document) is not dict or cls._encode_archive(document.get("entries")) != data:
            raise MemoryFormatError("unrecognized or noncanonical memory archive")
        return document["entries"]

    @contextmanager
    def _archive_entries(self, *, write: bool) -> Iterator[list[dict]]:
        # Recheck first-use exclusivity inside the shared mutex. A disappearing,
        # replaced or edited snapshot never authorizes adoption of another file.
        owner, pid = self._archive_owner
        if owner() is not self or pid != os.getpid():
            raise MemoryFormatError("memory archive belongs to another writer")

        def begin_publication() -> None:
            # The filesystem may commit even if a later operation raises.
            self._archive_receipt = self._UNCONFIRMED

        def require_confirmed() -> None:
            if self._archive_receipt is self._UNCONFIRMED:
                raise MemoryFormatError("unconfirmed memory publication; inspect archive bytes separately")

        receipt = None
        require_confirmed()
        with self._locked():
            require_confirmed()
            original = self._file_info(self._log_path)
            if self._archive_receipt is None:
                if original is not None:
                    raise FileExistsError("memory archive path became occupied")
                data, entries = b"", []
            else:
                previous, digest = self._archive_receipt
                if original is None or not os.path.samestat(previous, original):
                    raise MemoryFormatError("memory archive disappeared or was replaced")
                data = self._log_path.read_bytes()
                if sha256(data).digest() != digest:
                    raise MemoryFormatError("memory archive changed outside this writer")
                entries = self.decode_archive_v1(data)
            yield entries
            if write:
                updated = self._encode_archive(entries)
                if updated != data:
                    self._publish(self._log_path, original, updated, before_commit=begin_publication)
                    published = self._file_info(self._log_path)
                    if published is None:
                        raise OSError("memory archive publication missing")
                    receipt = published, sha256(updated).digest()
        # A staging cleanup, identity lookup or lock close failure leaves the
        # writer unconfirmed. Never infer rollback or retry a publication.
        if receipt is not None:
            self._archive_receipt = receipt

    def _append_archive(self, ticker, trade_date, decision, rendered, audit) -> str:
        from tradingagents.dataflows.crypto_universe import canonical_supported_crypto_symbol
        from tradingagents.evidence import InstrumentKind

        self._validate_key(trade_date, ticker)
        instrument = decision.instrument
        symbol = (
            canonical_supported_crypto_symbol(ticker)
            if instrument.instrument_kind is InstrumentKind.CRYPTO else ticker.upper()
        )
        if symbol != instrument.symbol or trade_date != decision.as_of_date.isoformat():
            raise MemoryFormatError("memory key differs from audited decision")
        publication = {
            "decision_audit_sha256": audit, "date": trade_date, "ticker": symbol,
            "rating": decision.rating.value, "decision": rendered,
        }
        with self._archive_entries(write=True) as entries:
            for entry in entries:
                if entry["decision_audit_sha256"] == audit:
                    if any(entry[k] != v for k, v in publication.items()):
                        raise MemoryFormatError("inconsistent memory audit binding")
                    return entry["entry_id"]
            uid = token_hex(16)
            if uid in self._issued_ids:
                raise MemoryFormatError("reused memory archive ID")
            self._issued_ids.add(uid)
            entries.append({
                **publication, "entry_id": uid, "pending": True,
                "raw": None, "alpha": None, "holding": None, "reflection": "",
            })
            return uid

    def _resolve_archive(self, updates: list[dict]) -> None:
        if type(updates) is not list:
            raise MemoryFormatError("expected a memory archive update list")
        if not updates:
            return
        with self._archive_entries(write=True) as entries:
            pending = {e["entry_id"]: e for e in entries if e["pending"]}
            for item in updates:
                if type(item) is not dict or item.keys() != {"entry_id", "outcome"}:
                    raise MemoryFormatError("memory archive requires an ID-bound outcome")
                uid, update = item["entry_id"], item["outcome"]
                if type(update) is not dict or update.keys() != self._UPDATE_FIELDS:
                    raise MemoryFormatError("invalid memory archive update fields")
                entry = pending.pop(uid, None) if type(uid) is str else None
                self._validate_key(update["trade_date"], update["ticker"])
                if entry is None or (entry["date"], entry["ticker"]) != (
                    update["trade_date"], update["ticker"]
                ):
                    raise MemoryFormatError("memory archive pending ID and key required")
                raw, alpha, days = update["raw_return"], update["alpha_return"], update["holding_days"]
                if type(raw) not in (float, int) or type(alpha) not in (float, int) or type(days) is not int:
                    raise MemoryFormatError("invalid memory outcome")
                try:
                    entry.update(
                        pending=False, raw=f"{raw:+.1%}", alpha=f"{alpha:+.1%}",
                        holding=f"{days}d", reflection=update["reflection"],
                    )
                except (OverflowError, ValueError):
                    raise MemoryFormatError("invalid memory outcome") from None
            # Validate the whole batch before rotation can drop even one bad member.
            if self._max_entries:
                self._encode_archive(entries)
                resolved = [e["entry_id"] for e in entries if not e["pending"]]
                drop = set(resolved[:-self._max_entries])
                entries[:] = [e for e in entries if e["entry_id"] not in drop]

    # --- Local publication ---

    @staticmethod
    def _read_log(path: Path) -> str:
        try:
            return path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise MemoryFormatError("invalid UTF-8 memory log") from None

    @staticmethod
    def _file_info(path: Path) -> os.stat_result | None:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError("memory path must be an ordinary file")
        return info

    @contextmanager
    def _locked(self) -> Iterator[None]:
        # A separate, stable SQLite file survives replacement of the log.
        # Each operation owns its connection. Closing releases BEGIN IMMEDIATE
        # even on failure. The database never stores application data.
        info = self._file_info(self._lock_path)
        if info is not None and info.st_size:
            raise OSError("unexpected memory lock file contents")
        # SQLite can remove an existing journal or WAL during recovery,
        # even when the database is empty. This mutex never owns such files.
        for suffix in ("-journal", "-wal", "-shm"):
            auxiliary = self._lock_path.with_name(self._lock_path.name + suffix)
            if self._file_info(auxiliary) is not None:
                raise OSError("unexpected memory lock auxiliary file")
        database = sqlite3.connect(
            self._lock_path, isolation_level=None, timeout=self._LOCK_TIMEOUT_SECONDS
        )
        with closing(database) as connection:
            # Keep SQLite's rollback journal in memory so an active writer
            # or a crashed process cannot leave a file matching the guard above.
            mode = connection.execute("PRAGMA journal_mode=MEMORY").fetchone()
            if mode != ("memory",):
                raise OSError("memory lock journal mode unavailable")
            connection.execute("BEGIN IMMEDIATE")
            yield

    def _mutate(self, edit: Callable[[list[str]], str | None]) -> None:
        with self._locked():
            path = self._log_path
            original = self._file_info(path)
            text = self._read_log(path) if original is not None else ""
            blocks = []
            start = 0
            for match in self._BLOCK_END.finditer(text):
                # Validate the entire block before even a rotation can discard it.
                self._parse_entry(text[start : match.start()], match[1])
                blocks.append(text[start : match.end()])
                start = match.end()
            if start != len(text):
                raise MemoryFormatError("incomplete or unrecognized memory log")
            updated = edit(blocks)
            if updated is not None:
                self._publish(path, original, updated.encode("utf-8"))

    @classmethod
    def _publish(
        cls, path: Path, original: os.stat_result | None, data: bytes,
        *, before_commit: Callable[[], None] | None = None,
    ) -> None:
        owned = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".memory-", suffix=".tmp", delete=False
            ) as stream:
                temporary = Path(stream.name)
                owned = os.fstat(stream.fileno())
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if not os.path.samestat(temporary.lstat(), owned):
                raise OSError("memory staging file changed during update")
            if original is None:
                # First publication must fail if another file appeared.
                if before_commit is not None:
                    before_commit()
                if os.name == "nt":
                    os.rename(temporary, path)
                else:
                    os.link(temporary, path)
            else:
                current = cls._file_info(path)
                if (
                    current is None
                    or not os.path.samestat(current, original)
                    or current.st_size != original.st_size
                    or current.st_mtime_ns != original.st_mtime_ns
                ):
                    raise OSError("memory log changed during update")
                if before_commit is not None:
                    before_commit()
                os.replace(temporary, path)
        finally:
            if owned is not None:
                try:
                    current = temporary.lstat()
                except FileNotFoundError:
                    current = None
                if current is not None and os.path.samestat(current, owned):
                    temporary.unlink()

    def _apply_rotation(self, blocks: list[str]) -> list[str]:
        """Drop oldest resolved blocks when their count exceeds max_entries.

        Pending blocks are always kept (they represent unprocessed work).
        Returns ``blocks`` unchanged when rotation is disabled or under cap.
        """
        if not self._max_entries or self._max_entries <= 0:
            return blocks

        # Tag each block with (kept, is_resolved) by parsing tag-line markers.
        decisions = []
        for block in blocks:
            stripped = block.strip()
            if not stripped:
                decisions.append((block, False))
                continue
            tag_line = stripped.splitlines()[0].strip()
            is_resolved = (
                tag_line.startswith("[")
                and tag_line.endswith("]")
                and not tag_line.endswith("| pending]")
            )
            decisions.append((block, is_resolved))

        resolved_count = sum(1 for _, r in decisions if r)
        if resolved_count <= self._max_entries:
            return blocks

        to_drop = resolved_count - self._max_entries
        kept: list[str] = []
        for block, is_resolved in decisions:
            if is_resolved and to_drop > 0:
                to_drop -= 1
                continue
            kept.append(block)
        return kept

    @staticmethod
    def _validate_key(trade_date: str, ticker: str) -> None:
        if type(trade_date) is str and type(ticker) is str:
            try:
                safe_ticker_component(ticker)
                if date.fromisoformat(trade_date).isoformat() == trade_date:
                    return
            except ValueError:
                pass
        raise MemoryFormatError("invalid memory date or ticker")

    @classmethod
    def _validate_text(cls, text: str) -> None:
        # Older readers use universal newlines, splitlines() and unanchored
        # reflection searches. A final CR could merge with the framing LF.
        if (
            type(text) is not str
            or not text.strip()
            or text.endswith("\r")
            or cls._END_MARKER in text
            or re.search(r"[\x00\ud800-\udfff]", text)
        ):
            raise MemoryFormatError("empty or ambiguous memory text")
        headings = ("REFLECTION:", f"{cls._ADVISORY_REFLECTION_HEADER}:")
        for line in text.splitlines():
            line = line.strip()
            if (
                line.startswith(("DECISION:", *headings))
                or line.endswith(headings)
                or (line.startswith("[") and line.endswith("]") and line.count("|") >= 3)
            ):
                raise MemoryFormatError("reserved memory heading or tag in text")

    @classmethod
    def _parse_entry(cls, raw: str, newline: str) -> dict:
        """Parse one complete block without normalizing either prose field."""
        header = cls._ENTRY_START.match(raw)
        if not header or header[2] != newline:
            raise MemoryFormatError("unrecognized memory entry")
        fields = header[1].split(" | ", 3)
        if len(fields) != 4 or fields[2] not in RATINGS_5_TIER:
            raise MemoryFormatError("invalid memory tag")
        day, ticker, rating, outcome = fields
        cls._validate_key(day, ticker)
        decision = raw[header.end() :]
        pending = outcome == "pending"
        raw_return = alpha = holding = None
        reflection = ""
        if not pending:
            boundary = cls._REFLECTION_START.search(decision)
            if not cls._OUTCOME.fullmatch(outcome) or not boundary or boundary[1] != newline:
                raise MemoryFormatError("invalid resolved memory entry")
            raw_return, alpha, holding = outcome.split(" | ")
            decision, reflection = decision[: boundary.start()], decision[boundary.end() :]
            cls._validate_text(reflection)
        cls._validate_text(decision)
        return {
            "date": day,
            "ticker": ticker,
            "rating": rating,
            "pending": pending,
            "raw": raw_return,
            "alpha": alpha,
            "holding": holding,
            "decision": decision,
            "reflection": reflection,
        }

    def _format_full(self, e: dict) -> str:
        raw = e["raw"] or "n/a"
        alpha = e["alpha"] or "n/a"
        holding = e["holding"] or "n/a"
        tag = f"[{e['date']} | {e['ticker']} | {e['rating']} | {raw} | {alpha} | {holding}]"
        parts = [tag, f"DECISION:\n{e['decision']}"]
        if e["reflection"]:
            parts.append(
                f"{self._ADVISORY_REFLECTION_HEADER}:\n{e['reflection']}"
            )
        return "\n\n".join(parts)

    def _format_reflection_only(self, e: dict) -> str:
        tag = f"[{e['date']} | {e['ticker']} | {e['rating']} | {e['raw'] or 'n/a'}]"
        if e["reflection"]:
            return (
                f"{tag}\n{self._ADVISORY_REFLECTION_HEADER}:\n"
                f"{e['reflection']}"
            )
        text = e["decision"][:300]
        suffix = "..." if len(e["decision"]) > 300 else ""
        return f"{tag}\n{text}{suffix}"
