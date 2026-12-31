"""Synthetic GET boundaries for the scoped production news route."""

import hashlib
import json
from unittest.mock import Mock, PropertyMock

import pytest
import requests
from curl_cffi import requests as curl_requests

from tradingagents import news_diagnostic as diagnostic

SCOPE = {
    "ticker": "600895.SH",
    "transport": "direct",
    "start": "2026-10-05",
    "end": "2026-10-12",
}
CALLBACK = "jQuery35101792940631092459_1764599530165"
PRIVATE = "SYNTHETIC-SECRET"


def article_body(date="2026-10-10 12:00:00"):
    row = {
        "date": date,
        "mediaName": "Synthetic public fixture",
        "code": "202610101234",
        "title": "600895 <em>Title</em>",
        "content": "Content\u3000fixture",
        "image": "",
    }
    payload = {"result": {"cmsArticleWebOld": [row]}}
    return f"{CALLBACK}({json.dumps(payload, ensure_ascii=False)})".encode()


@pytest.fixture
def capture(tmp_path, monkeypatch):
    """Supply just one response. Check the actual call even if the route catches exceptions."""
    forbidden = Mock(side_effect=pytest.fail.Exception("unexpected transport"))
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(curl_requests, "get", forbidden)
    monkeypatch.setattr(diagnostic.akshare_data.ak, "stock_news_em", forbidden)
    get = Mock()
    close = Mock()

    def run(body=b"", *, status=200, timeout=False, read_error=False):
        if timeout:
            get.side_effect = TimeoutError(PRIVATE)
        else:
            response = Mock(
                status_code=status, content=body, close=close,
                headers={"Content-Type": "application/javascript", "Content-Encoding": "gzip"},
            )
            if read_error:
                type(response).content = PropertyMock(side_effect=UnicodeError(PRIVATE))
            get.return_value = response

        result = diagnostic.capture(tmp_path, get=get, **SCOPE)
        get.assert_called_once()
        args, options = get.call_args
        assert args == ("https://search-api-web.eastmoney.com/search/jsonp",)
        assert options["allow_redirects"] is False and options["timeout"] == 15
        headers, params = options["headers"], options["params"]
        assert headers["referer"] == "https://so.eastmoney.com/news/s?keyword=600895"
        assert "cookie" not in {name.lower() for name in headers}
        assert params["cb"] == CALLBACK and params["_"] == "1764599530176"
        query = json.loads(params["param"])
        assert query["keyword"] == "600895" and query["type"] == ["cmsArticleWebOld"]
        page = query["param"]["cmsArticleWebOld"]
        assert (page["pageIndex"], page["pageSize"], page["sort"]) == (1, 10, "default")
        assert result["request_count"] == 1
        assert result["ticker"] == SCOPE["ticker"] and result["transport"] == SCOPE["transport"]
        assert result["window"] == {"start": SCOPE["start"], "end": SCOPE["end"]}
        receipt = (tmp_path / "capture.json").read_text(encoding="utf-8")
        assert json.loads(receipt) == result
        assert PRIVATE not in receipt
        assert result["projection_saved"] is False
        assert not (tmp_path / "public-projection.txt").exists()
        saved = tmp_path / "public-response.bin"
        if result["body_saved"]:
            assert saved.read_bytes() == body
            assert result["saved_body_sha256"] == result["response_sha256"] == hashlib.sha256(body).hexdigest()
            assert result["checks"]["retention"]["reason"] == "exact_public_bytes_saved"
        else:
            assert not saved.exists()
            assert "saved_body_sha256" not in result
        return result

    yield run
    forbidden.assert_not_called()
    get.assert_called_once()
    if get.side_effect is None:
        close.assert_called_once_with()
    else:
        close.assert_not_called()


def assert_rejected(result, stage, *, saved=False):
    assert result["stage"] == stage
    assert result["body_saved"] is saved
    assert result["capture_passed"] is False
    assert result["checks"]["production"]["reason"] == "artifact_unavailable"
    assert "artifact_sha256" not in result
    if not saved:
        assert result["checks"]["parser"]["status"] == "not_started"
        assert "adapter_frame_sha256" not in result


@pytest.mark.parametrize("status", [302, 403, 500])
def test_http_failure_stops_before_decode(capture, status):
    result = capture(article_body(), status=status)
    assert_rejected(result, "http")
    assert result["checks"]["network"]["status"] == "passed"
    assert result["http_status"] == status
    assert result["checks"]["http"]["reason"] == "http_failure_or_redirect"
    assert result["checks"]["decode"]["status"] == "not_started"
    assert result.get("raw_count") is None


def test_transport_failure_retains_safe_reason_without_exception_text(capture):
    result = capture(timeout=True)
    assert_rejected(result, "transport")
    assert result["checks"]["network"]["exception_type"] == "TimeoutError"
    assert result["checks"]["network"]["reason"] == "transport_exception"
    assert result["checks"]["http"]["status"] == "not_started"


def test_response_size_limit_precedes_parsing(capture):
    result = capture(b"x" * (diagnostic.LIMIT + 1))
    assert_rejected(result, "decode")
    assert result["checks"]["decode"]["reason"] == "response_limit_or_type"
    assert "response_sha256" not in result


def test_duplicate_json_keys_cannot_hide_unretained_data(capture):
    body = article_body().replace(b'"content":', f'"content": "token={PRIVATE}", "content":'.encode())
    assert body.count(b'"content":') == 2
    result = capture(body)
    assert_rejected(result, "decode")
    assert result["checks"]["decode"]["reason"] == "duplicate_json_key"
    assert result["checks"]["retention"]["status"] == "not_started"


def test_body_read_error_preserves_type_without_exception_text(capture):
    result = capture(read_error=True)
    assert_rejected(result, "body_read")
    assert result["checks"]["decode"]["reason"] == "body_read_exception"
    assert result["checks"]["decode"]["exception_type"] == "UnicodeError"


@pytest.mark.parametrize(("body", "reason"), [
    (b"\xff" + PRIVATE.encode(), "encoding_invalid"),
    (b"<html>not news</html>", "callback_invalid"),
    (f"{CALLBACK}(not json)".encode(), "json_invalid"),
], ids=["invalid-utf8", "html", "invalid-json"])
def test_decode_failure_never_reaches_production_parser(capture, body, reason):
    result = capture(body)
    assert_rejected(result, "decode")
    assert result["checks"]["decode"]["reason"] == reason
    assert result["checks"]["retention"]["status"] == "not_started"
    assert result["response_sha256"] == hashlib.sha256(body).hexdigest()


def test_empty_list_retains_public_bytes_without_news(capture):
    result = capture(CALLBACK.encode() + b'({"result":{"cmsArticleWebOld":[]}})')
    assert_rejected(result, "response_parse", saved=True)
    assert result["raw_count"] == result["selection"]["accepted_count"] == 0
    assert result["checks"]["parser"]["reason"] == "no_usable_articles"


def test_offset_date_is_normalized_before_production_filter(capture):
    # Midnight in Shanghai on the first included day.
    result = capture(article_body("2026-10-04 16:00:00+00:00"))
    assert result["capture_passed"] is True
    assert result["selection"]["accepted_count"] == 1


def test_production_filter_exception_preserves_reason(capture, monkeypatch):
    # Offset timestamps no longer raise on their own. Fail only the downstream filter.
    window = Mock(side_effect=TypeError(PRIVATE))
    monkeypatch.setattr(diagnostic.akshare_data, "_news_in_window", window)
    result = capture(article_body("2026-10-10 12:00:00+08:00"))
    assert_rejected(result, "admission", saved=True)
    window.assert_called_once()
    frame, start, end = window.call_args.args
    assert (start, end) == (SCOPE["start"], SCOPE["end"])
    assert frame["发布时间"].tolist() == ["2026-10-10 12:00:00"]
    assert result["checks"]["parser"]["status"] == result["checks"]["adapter"]["status"] == "passed"
    errors = [event["payload"] for event in result["diagnostics"] if event["kind"] == "news_exception"]
    assert [(error["stage"], error["error_type"]) for error in errors] == [("provider_call", "TypeError")]


def test_capture_replays_exact_bytes_through_production_path(tmp_path, capture):
    body = article_body()
    result = capture(body)
    assert result["stage"] == "available"
    assert result["body_saved"] is result["capture_passed"] is True
    assert b"202610101234" in body and b"cookie" not in body
    assert result["checks"]["parser"]["reason"] == "associated_in_window_articles"
    assert result["checks"]["adapter"]["reason"] == "dataframe_returned"
    assert result["checks"]["production"]["reason"] == "artifact_available"
    replay = diagnostic.replay(tmp_path, **SCOPE)
    assert replay["stage"] == "available"
    assert replay["acceptance_passed"] is True
    assert replay["replay_kind"] == "exact_bytes"
    for key in ("artifact_sha256", "adapter_frame_sha256", "request_fingerprint", "response_sha256"):
        assert len(result[key]) == 64
        assert replay[key] == result[key]
    assert (tmp_path / "public-response.bin").read_bytes() == body
