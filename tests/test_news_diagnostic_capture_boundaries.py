"""Synthetic GET boundaries for the scoped production news route."""

import hashlib
import json
from pathlib import Path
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


def article_body(date="2026-10-10 12:00:00", *, content="Content\u3000fixture", metadata=None):
    row = {
        "date": date,
        "mediaName": "Synthetic public fixture",
        "code": "202610101234",
        "title": "600895 <em>Title</em>",
        "content": content,
        "image": "",
    }
    payload = {"result": {"cmsArticleWebOld": [row]}, **(metadata or {})}
    return f"{CALLBACK}({json.dumps(payload, ensure_ascii=False)})".encode()


@pytest.fixture
def guarded_transport(monkeypatch):
    forbidden = Mock(side_effect=pytest.fail.Exception("unexpected transport"))
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(curl_requests, "get", forbidden)
    monkeypatch.setattr(diagnostic.akshare_data.ak, "stock_news_em", forbidden)
    yield
    forbidden.assert_not_called()


@pytest.fixture
def supplied_get(guarded_transport):
    """Supply just one response. Check the actual call even if the route catches exceptions."""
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
        return get

    yield run
    get.assert_called_once()
    if get.side_effect is None:
        close.assert_called_once_with()
    else:
        close.assert_not_called()


@pytest.fixture
def capture(tmp_path, supplied_get):
    def run(body=b"", **response_options):
        get = supplied_get(body, **response_options)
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

    return run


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
    # Valid trailing whitespace counts towards the byte limit and must survive replay.
    body = article_body().ljust(diagnostic.LIMIT, b" ")
    result = capture(body)
    assert result["response_bytes"] == diagnostic.LIMIT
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


@pytest.fixture
def cli_capture(tmp_path, monkeypatch, supplied_get, capsys):
    from tests.test_news_diagnostic import _news_cli

    def run(mode, body, **options):
        root = tmp_path / "capture"
        get = supplied_get(body, **options)
        with monkeypatch.context() as patch:
            patch.setattr(curl_requests, "get", get)
            code, result = _news_cli(monkeypatch, root, mode=mode)
        get.assert_called_once()
        assert get.call_args.kwargs["allow_redirects"] is False
        assert get.call_args.kwargs["timeout"] == 15
        assert result["request_count"] == 1
        assert result["contract"] == "news-production-diagnostic-v4"
        assert result["mode"] == "capture"
        assert result["qualification_authority"] is False
        assert result["projection_saved"] is False
        assert not (root / "public-projection.txt").exists()
        assert not (root / "public-response.txt").exists()
        assert_cli_budget(root, mode, live=True)
        streams = capsys.readouterr()
        assert PRIVATE not in streams.out + streams.err
        assert PRIVATE not in (root / "result.json").read_text(encoding="utf-8")
        if result["checks"]["receipt"]["status"] == "passed":
            receipt = (root / "capture.json").read_bytes()
            assert PRIVATE.encode() not in receipt
            assert json.loads(receipt) == {
                k: v for k, v in result.items() if k not in {"guard_counts", "blocked_network", "acceptance"}
            }
        else:
            assert not (root / "capture.json").exists()
        saved = root / "public-response.bin"
        if result["body_saved"]:
            assert saved.read_bytes() == body
            assert result["saved_body_sha256"] == result["response_sha256"] == hashlib.sha256(body).hexdigest()
        else:
            assert not saved.exists()
            assert "saved_body_sha256" not in result
        return code, result

    return run


def assert_cli_budget(root, mode, *, live):
    reservation = json.loads((root / "reservation.json").read_bytes())
    assert reservation["acceptance_mode"] == (mode or "original-text")
    assert reservation["live"] is live
    assert reservation["physical_request_limit"] == int(live)
    assert reservation["redirects"] == reservation["retries"] == 0
    assert reservation["ticker"] == SCOPE["ticker"]
    assert reservation["transport"] == SCOPE["transport"]
    assert reservation["window"] == {"start": SCOPE["start"], "end": SCOPE["end"]}


@pytest.mark.parametrize("mode", [None, "original-text", "news-content"])
def test_cli_acceptance_modes(tmp_path, monkeypatch, cli_capture, mode):
    from tests.test_news_diagnostic import _news_cli
    from tests.test_news_diagnostic_scoped_capture import _assert_offline_recomputation

    body = article_body()
    code, captured = cli_capture(mode, body)
    expected = {
        "mode": mode or "original-text", "passed": True,
        "goals": {"original-text": True, "news-content": True},
        "content_source_passed": True,
    }
    assert code == 0
    assert captured["capture_passed"] is captured["body_saved"] is True
    assert captured["acceptance"] == expected
    source = tmp_path / "capture"
    receipt = (source / "capture.json").read_bytes()
    output = tmp_path / "replay"
    code, replay = _news_cli(monkeypatch, output, replay=source, mode=mode)
    assert_cli_budget(output, mode, live=False)
    assert code == 0
    assert replay["contract"] == "news-production-diagnostic-v4"
    assert replay["mode"] == "replay"
    assert replay["acceptance"] == expected
    assert replay["acceptance_passed"] is replay["source_capture_passed"] is True
    assert replay["qualification_authority"] is False
    assert replay["projection_replay_passed"] is False
    assert replay["replay_kind"] == "exact_bytes"
    assert replay["checks"]["replay"]["reason"] == "production_replayed"
    _assert_offline_recomputation(replay, captured, body)
    assert (source / "capture.json").read_bytes() == receipt
    assert (source / "public-response.bin").read_bytes() == body
    assert (output / "public-response.bin").read_bytes() == body
    assert not (output / "public-projection.txt").exists()


def assert_cli_failure(code, result, mode):
    assert code == 1
    assert result["capture_passed"] is False
    assert result["acceptance"] == {
        "mode": mode or "original-text", "passed": False,
        "goals": {"original-text": False, "news-content": False},
        "content_source_passed": False,
    }


@pytest.mark.parametrize("mode", [None, "original-text", "news-content"])
def test_cli_rejects_discarded_metadata_and_projection_replay(tmp_path, monkeypatch, cli_capture, capsys, mode):
    from tests.test_news_diagnostic import _news_cli

    # v4 rejects the envelope before any legacy projection write.
    original_open = Path.open

    def reject_projection(path, *args, **kwargs):
        if path == tmp_path / "capture" / "public-projection.txt":
            pytest.fail("unexpected projection access")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", reject_projection)
    body = article_body(metadata={"message": PRIVATE})
    code, result = cli_capture(mode, body)
    assert_cli_failure(code, result, mode)
    assert_rejected(result, "retention")
    assert result["checks"]["receipt"]["status"] == "passed"
    assert result["checks"]["retention"]["status"] == "failed"
    assert result["checks"]["retention"]["reason"] == "unknown_envelope_fields"

    # Even a receipt claiming a saved projection cannot replace the original bytes.
    source = tmp_path / "legacy"
    source.mkdir()
    original = json.loads((tmp_path / "capture/capture.json").read_bytes())
    receipt = json.dumps(original | {"projection_saved": True}).encode()
    (source / "capture.json").write_bytes(receipt)
    projection = article_body()
    (source / "public-projection.txt").write_bytes(projection)
    forbidden = Mock(side_effect=pytest.fail.Exception("unexpected replay"))
    monkeypatch.setattr(diagnostic, "_replay", forbidden)
    output = tmp_path / "replay"
    with pytest.raises(SystemExit) as exc:
        _news_cli(monkeypatch, output, replay=source, mode=mode)
    assert exc.value.code == 2
    assert "capture has no retained original response bytes" in capsys.readouterr().err
    forbidden.assert_not_called()
    assert not output.exists() or not any(output.iterdir())
    assert (source / "capture.json").read_bytes() == receipt
    assert (source / "public-projection.txt").read_bytes() == projection
    assert not (source / "public-response.bin").exists()


@pytest.mark.parametrize("mode", ["original-text", "news-content"])
@pytest.mark.parametrize("failure,check,reason", [
    ("transport", "network", "transport_exception"),
    ("http", "http", "http_failure_or_redirect"),
    ("empty", "parser", "no_usable_articles"),
    ("outside", "parser", "no_usable_articles"),
    ("sensitive", "retention", "sensitive_article_text"),
    ("body-write", "retention", "body_write_failed"),
    ("receipt-write", "receipt", "capture_receipt_write_failed"),
])
def test_cli_modes_keep_capture_failures(tmp_path, monkeypatch, cli_capture, mode, failure, check, reason):
    body = article_body()
    if failure == "empty":
        body = CALLBACK.encode() + b'({"result":{"cmsArticleWebOld":[]}})'
    elif failure == "outside":
        body = article_body("2026-09-01 12:00:00")
    elif failure == "sensitive":
        body = article_body(content=f"token={PRIVATE}")
    elif failure in {"body-write", "receipt-write"}:
        name, access = ("public-response.bin", "xb") if failure == "body-write" else ("capture.json", "x")
        original_open = Path.open

        def fail_write(path, mode="r", *args, **kwargs):
            if path == tmp_path / "capture" / name and mode == access:
                raise PermissionError(PRIVATE)
            return original_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", fail_write)
    code, result = cli_capture(mode, body, timeout=failure == "transport", status=500 if failure == "http" else 200)
    assert_cli_failure(code, result, mode)
    assert result["checks"][check]["status"] == "failed"
    assert result["checks"][check]["reason"] == reason
    assert result["checks"]["receipt"]["status"] == ("failed" if failure == "receipt-write" else "passed")
    if failure in {"body-write", "receipt-write"}:
        assert result["checks"][check]["exception_type"] == "PermissionError"
    if failure == "receipt-write":
        assert result["stage"] == "receipt"
        assert result["body_saved"] is True
        assert result["checks"]["production"]["reason"] == "artifact_available"
    elif check == "parser":
        assert_rejected(result, "response_parse", saved=True)
        count = int(failure == "outside")
        assert result["raw_count"] == result["selection"]["excluded_counts"]["outside_window"] == count
        assert result["selection"]["accepted_count"] == 0
    else:
        assert_rejected(result, "retention" if check == "retention" else failure)


def test_cli_invalid_acceptance_mode_fails_before_output_or_transport(tmp_path, monkeypatch, guarded_transport, capsys):
    from tests.test_news_diagnostic import _news_cli

    forbidden = Mock(side_effect=pytest.fail.Exception("unexpected capture"))
    monkeypatch.setattr(diagnostic, "capture", forbidden)
    output = tmp_path / "output"
    with pytest.raises(SystemExit) as exc:
        _news_cli(monkeypatch, output, mode="all-success")
    assert exc.value.code == 2
    assert "--acceptance-mode" in capsys.readouterr().err
    forbidden.assert_not_called()
    assert not output.exists()
