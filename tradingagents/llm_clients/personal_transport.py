"""Project one foreground Astra exchange without an HTTP client or request hooks."""

from dataclasses import dataclass
from http import HTTPStatus

from tradingagents.personal_astra_response import Assessment, Contract, _decode, assess
from tradingagents.personal_openai import limit_reason


@dataclass(frozen=True)
class AstraReceipt:
    """Local diagnostic fields only. Missing status says nothing about delivery."""

    http_status: int | None
    assessment: Assessment | None = None
    limit_reason: str | None = None


def _limit(body: bytes | None) -> str:
    # Use the same duplicate-key and invalid-number checks as the 200 classifier.
    if type(body) is bytes:
        try:
            doc = _decode(body)
        except (TypeError, ValueError, RecursionError, OverflowError):
            pass
        else:
            error = doc.get("error") if type(doc) is dict else None
            if type(error) is dict:
                return limit_reason(error.get("code"), error.get("type"))
    return "openai_limit_unknown"


def astra_receipt(http_status: object, body: bytes | None, expect: Contract) -> AstraReceipt:
    """Consume only supplied observations. Never infer success, billing or retryability."""
    if type(expect) is not Contract or expect.background:
        raise ValueError("foreground_astra_contract_required")
    if type(http_status) is not int or not 100 <= http_status <= 599:
        return AstraReceipt(None)
    if http_status == HTTPStatus.TOO_MANY_REQUESTS:
        return AstraReceipt(http_status, limit_reason=_limit(body))
    if http_status == HTTPStatus.OK and type(body) is bytes:
        return AstraReceipt(http_status, assessment=assess(body, expect))
    return AstraReceipt(http_status)
