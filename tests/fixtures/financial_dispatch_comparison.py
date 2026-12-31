"""Compare legacy and shadow dispatch without random LangChain message defaults."""

import json

import pytest

from tradingagents.dataflows import financial_dispatch


def fix_default_tool_message_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply only omitted IDs at the dispatch constructor, before serialization."""
    tool_message = financial_dispatch.ToolMessage

    def with_default_id(*args, **kwargs):
        if "id" not in kwargs:
            kwargs["id"] = f"test-message-{kwargs['tool_call_id']}"
        return tool_message(*args, **kwargs)

    monkeypatch.setattr(financial_dispatch, "ToolMessage", with_default_id)


def authoritative_result_bytes(result: dict[str, object]) -> bytes:
    return json.dumps(
        {
            "messages": [
                message.model_dump(mode="json") for message in result["messages"]
            ],
            "evidence_state": result["evidence_state"],
            "financial_dispatch_ledger": result["financial_dispatch_ledger"],
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
