"""Classify one personal Astra Responses envelope without I/O.

A complete envelope alone cannot establish a successful HTTP exchange, a
published report, retry permission or a settled charge. Only the closed
projection returned by assess() belongs in diagnostics.
"""

import json
import re
from dataclasses import dataclass
from typing import Literal

from .personal_openai_profiles import ASTRA

OPTIONS = "prompt_cache_options"
DEFAULT_CACHE_TTL = "30m"
SHORT_INPUT_LIMIT = 1024
COUNT_LIMIT = 1_000_000  # Exclusive, as in the personal usage contract.
MAX_OUTPUT_LIMIT = 12_288
PROVIDER_STATES = frozenset({"queued", "in_progress", "completed", "incomplete", "failed", "cancelled"})
COMMON_REASONS = frozenset({
    "object", "model", "service_tier", "store", "background", "stream", "effort",
    "mode", "prewarm", "ttl", "comparison_response_id", "completion_window",
    "background_options", "cached_tokens", "cache_write_tokens",
})
CONFLICT_REASONS = COMMON_REASONS | {"refusal", "lookup_id", "unexpected_state"}
UNKNOWN_REASONS = COMMON_REASONS | {
    "invalid_json", "completion", "id", "options", "options_shape",
    "prompt_cache_retention", "previous_response_id", "conversation", "prompt_cache_key",
    "pending_shape", "tool_envelope", "usage", "usage_shape", "usage_counts",
}
RESERVED = frozenset({
    "ttl",
    "prewarm",
    "comparison_response_id",
    "previous_response_id",
    "conversation",
    "conversation_id",
    "session",
    "session_id",
    "persistent",
    "background_options",
    "completion_window",
    "retention",
    "expires_at",
    "expires_after",
    "store",
    "background",
})
ZERO = frozenset({"cached_tokens", "cache_write_tokens"})


def _decode(raw):
    def unique(pairs):
        doc = dict(pairs)
        if len(doc) != len(pairs):
            raise ValueError("duplicate_field")
        return doc

    def reject(_):
        raise ValueError("invalid_number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


def _marker(value):
    if type(value) is list:
        return any(map(_marker, value))
    if type(value) is not dict:
        return False
    kind = value.get("type")
    if isinstance(kind, str) and re.search(
        "cache|breakpoint|prewarm|retention|item_reference|conversation_reference", kind.lower()
    ):
        return True
    for k, v in value.items():
        key = k.lower()
        if key in RESERVED or re.search("cache|breakpoint|prewarm|retention", key) or _marker(v):
            return True
    return False


@dataclass(frozen=True)
class Contract:
    """Expected settings supplied by the trusted caller, never taken from the response."""

    effort: str
    limit: int
    background: bool = False
    required_calls: tuple[str, ...] = ()
    supervised_business: bool = False

    def __post_init__(self):
        if (
            self.effort not in (ASTRA.quick, ASTRA.deep)
            or type(self.limit) is not int
            or not 0 < self.limit <= MAX_OUTPUT_LIMIT
            or type(self.background) is not bool
            or type(self.supervised_business) is not bool
            or type(self.required_calls) is not tuple
            or not all(type(name) is str and name.strip() for name in self.required_calls)
            or len(set(self.required_calls)) != len(self.required_calls)
        ):
            raise ValueError("invalid_response_contract")


@dataclass(frozen=True)
class SafeUsage:
    """Observed counts, including explicit zeros. Missing or invalid counts stay absent."""

    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    reasoning_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None


def _usage(usage):
    if type(usage) is not dict:
        return None

    def count(source, key):
        n = source.get(key) if type(source) is dict else None
        return n if type(n) is int and 0 <= n < COUNT_LIMIT else None

    inputs = usage.get("input_tokens_details")
    return SafeUsage(
        input_tokens=count(usage, "input_tokens"),
        output_tokens=count(usage, "output_tokens"),
        total_tokens=count(usage, "total_tokens"),
        reasoning_tokens=count(usage.get("output_tokens_details"), "reasoning_tokens"),
        cached_tokens=count(inputs, "cached_tokens"),
        cache_write_tokens=count(inputs, "cache_write_tokens"),
    )


@dataclass(frozen=True)
class Assessment:
    status: Literal["unknown", "conflict", "pending", "complete"]
    conflicts: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    provider_status: str | None = None
    usage: SafeUsage | None = None

    @property
    def reasons(self) -> tuple[str, ...]:
        return self.conflicts + self.unknowns


def _encrypted(item):
    return (
        type(item) is dict
        and item.get("type") == "reasoning"
        and set(item) <= {"type", "id", "status", "summary", "encrypted_content"}
        and item.get("status") in (None, "completed")
        and item.get("summary") == []
        and type(item.get("id")) is str
        and bool(item["id"].strip())
        and type(item.get("encrypted_content")) is str
        and bool(item["encrypted_content"].strip())
    )


def _tool_output(output):
    if output and _encrypted(output[0]):
        return output[1:]
    return output


def _valid_tool_call(item):
    """Keep malformed nested arguments local to the tool check."""
    if not (
        type(item) is dict
        and item.get("type") == "function_call"
        and item.get("status") == "completed"
        and set(item) <= {"id", "type", "name", "arguments", "status", "call_id"}
        and type(item.get("name")) is str
        and item["name"].strip()
        and type(item.get("call_id")) is str
        and item["call_id"].strip()
        and type(item.get("arguments")) is str
    ):
        return False
    try:
        return type(_decode(item["arguments"])) is dict
    except (TypeError, ValueError, RecursionError, OverflowError):
        return False


def assess(raw: bytes, expect: Contract, lookup: bytes | None = None) -> Assessment:
    """Project a strict JSON body into bounded categories without retaining text or IDs."""
    try:
        obj = _decode(raw)
        if type(obj) is not dict:
            raise ValueError("shape")
    except (TypeError, ValueError, RecursionError, OverflowError):
        return Assessment("unknown", unknowns=("invalid_json",))

    status = obj.get("status")
    provider = status if type(status) is str and status in PROVIDER_STATES else None
    counts = _usage(obj.get("usage"))
    try:
        conflicts, unknowns, pending = _classify(obj, expect, lookup)
    except (TypeError, ValueError, RecursionError, AttributeError, KeyError, OverflowError):
        return Assessment("unknown", (), ("invalid_json",), provider, counts)

    # Only fixed labels can leave this boundary, even if future rules add new reasons.
    if not CONFLICT_REASONS.issuperset(conflicts) or not UNKNOWN_REASONS.issuperset(unknowns):
        return Assessment("unknown", (), ("invalid_json",), provider, counts)
    if conflicts:
        return Assessment("conflict", tuple(conflicts), tuple(unknowns), provider, counts)
    if unknowns:
        return Assessment("unknown", (), tuple(unknowns), provider, counts)
    return Assessment("pending" if pending else "complete", (), (), provider, counts)


def _classify(obj, expect, lookup):
    unknown, conflict = [], []

    def equal(parent, key, target):
        value = parent.get(key)
        if type(value) is not type(target) or (type(value) is str and not value.strip()):
            unknown.append(key)
        elif value != target:
            if key == "model" and re.fullmatch(
                re.escape(ASTRA.model) + r"-\d{4}-\d{2}-\d{2}", value
            ):
                unknown.append(key)
            else:
                conflict.append(key)

    equal(obj, "object", "response")
    equal(obj, "model", ASTRA.model)
    equal(obj, "service_tier", ASTRA.service_tier)
    equal(obj, "store", False)
    equal(obj, "background", expect.background)
    if "stream" in obj:
        equal(obj, "stream", False)
    if obj.get("refusal") is not None:
        conflict.append("refusal")
    if obj.get("error") is not None or obj.get("incomplete_details") is not None:
        unknown.append("completion")
    rid = obj.get("id")
    if type(rid) is not str or not re.fullmatch("resp_[A-Za-z0-9]{8,160}", rid):
        unknown.append("id")
    elif lookup is not None and (
        not expect.background or lookup != b"/v1/responses/" + rid.encode("ascii")
    ):
        conflict.append("lookup_id")
    if type(obj.get("reasoning")) is dict:
        equal(obj["reasoning"], "effort", expect.effort)
    else:
        unknown.append("effort")
    options = obj.get(OPTIONS)
    if type(options) is not dict:
        unknown.append("options")
    else:
        equal(options, "mode", "explicit")
        if options.keys() - {"mode", "ttl", "prewarm", "comparison_response_id"}:
            unknown.append("options_shape")
        if options.get("prewarm") is not None:
            equal(options, "prewarm", False)
        for key in ("ttl", "comparison_response_id"):
            if options.get(key) is not None:
                explicit = type(options[key]) is str and options[key] and options[key] != DEFAULT_CACHE_TTL
                (conflict if explicit else unknown).append(key)
    for key in ("completion_window", "background_options"):
        if key in obj:
            w = obj[key]
            if key == "background_options":
                w = w.get("completion_window") if type(w) is dict else None
            (
                conflict if type(w) is str and re.fullmatch(r"[1-9][0-9]*[mhd]", w) else unknown
            ).append(key)
    for key in (
        "prompt_cache_retention",
        "previous_response_id",
        "conversation",
        "prompt_cache_key",
    ):
        if key in obj and obj[key] is None:
            unknown.append(key)
            del obj[key]
    if _marker(
        {
            k: v
            for k, v in obj.items()
            if k
            not in (
                OPTIONS,
                "store",
                "background",
                "usage",
                "completion_window",
                "background_options",
            )
        }
    ):
        conflict.append("unexpected_state")
    status = obj.get("status")
    pending = expect.background and status in ("queued", "in_progress")
    usage = obj.get("usage")
    output = obj.get("output")
    if not pending and type(output) is list and expect.required_calls:
        output = _tool_output(output)
    if pending:
        if output != [] or usage is not None:
            unknown.append("pending_shape")
    elif status != "completed" or type(output) is not list or not output:
        unknown.append("completion")
    elif expect.required_calls and (
        len(output) != len(expect.required_calls)
        or not all(_valid_tool_call(item) for item in output)
        or {x["name"] for x in output} != set(expect.required_calls)
        or len({x["call_id"] for x in output}) != len(output)
    ):
        unknown.append("tool_envelope")
    if not pending:
        if type(usage) is not dict:
            unknown.append("usage")
        else:
            details = usage.get("input_tokens_details")
            for key in sorted(ZERO):
                n = details.get(key) if type(details) is dict else None
                if type(n) is not int or n < 0:
                    unknown.append(key)
                elif n:
                    conflict.append(key)
            if _marker({k: v for k, v in usage.items() if k != "input_tokens_details"}) or (
                type(details) is dict
                and _marker({k: v for k, v in details.items() if k not in ZERO})
            ):
                unknown.append("usage_shape")
            a, b, c = (usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens"))
            output_details = usage.get("output_tokens_details")
            reasoning = output_details.get("reasoning_tokens") if type(output_details) is dict else None
            if (
                not all(type(n) is int and 0 < n < COUNT_LIMIT for n in (a, b, c))
                # Preserve the existing unsupervised check even for a small diagnostic request.
                or (expect.supervised_business is not True and a <= SHORT_INPUT_LIMIT)
                or b > expect.limit
                or a + b != c
                or type(output_details) not in (dict, type(None))
                or (reasoning is not None and (type(reasoning) is not int or not 0 <= reasoning <= b))
            ):
                unknown.append("usage_counts")
    return conflict, unknown, pending
