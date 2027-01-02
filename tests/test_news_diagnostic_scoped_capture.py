import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from tradingagents import news_diagnostic as diagnostic

SCOPE = {
    "ticker": "600895.SH",
    "transport": "direct",
    "start": "2026-10-05",
    "end": "2026-10-12",
}


@pytest.fixture
def bounded_page(monkeypatch):
    """Replace only the GET and forbid SDK or default network fallback."""
    attempts = []
    bodies = []

    def forbidden(*args, **kwargs):
        attempts.append("unexpected transport")
        pytest.fail("Unexpected SDK or network transport")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(diagnostic.akshare_data.ak, "stock_news_em", forbidden)

    def page(visible_symbol, *, dates=("2026-10-10 12:00:00",), metadata=None, mutate=None):
        def get(url, *, params, headers, allow_redirects, timeout):
            assert not bodies
            assert url == "https://search-api-web.eastmoney.com/search/jsonp"
            query = json.loads(params["param"])
            assert query["keyword"] == "600895"
            pagination = query["param"]["cmsArticleWebOld"]
            assert (pagination["pageIndex"], pagination["pageSize"]) == (1, 10)
            assert allow_redirects is False and timeout == 15
            rows = [
                {
                    "date": date,
                    "mediaName": "Synthetic publisher",
                    "code": f"20261010000{index}",
                    "title": f"{visible_symbol} synthetic article",
                    "content": "Synthetic fixture.",
                }
                for index, date in enumerate(dates)
            ]
            payload = {"result": {"cmsArticleWebOld": rows}, **(metadata or {})}
            if mutate is not None:
                mutate(payload)
            body = f"{params['cb']}({json.dumps(payload)})".encode()
            bodies.append(body)
            return SimpleNamespace(status_code=200, content=body, headers={}, close=lambda: None)

        return get

    yield page, bodies
    assert not attempts
    assert len(bodies) == 1


def test_public_metadata_capture_keeps_production_counts_and_replays(tmp_path, bounded_page):
    page, bodies = bounded_page
    dates = ("2026-10-01 12:00:00", "2026-10-10 12:00:00", "invalid-date")
    capture = diagnostic.capture(tmp_path, get=page("600895", dates=dates, metadata={"hits": 3}), **SCOPE)
    assert capture["request_count"] == 1
    assert capture["raw_count"] == 3
    assert capture["selection"]["excluded_counts"] == {
        "outside_window": 1, "undated": 1, "malformed": 0, "wrong_stock": 0,
    }
    assert capture["selection"]["accepted_count"] == 1
    assert capture["selection"]["coverage"] == "unknown"
    assert capture["checks"]["parser"]["reason"] == "associated_in_window_articles"
    assert capture["checks"]["adapter"]["reason"] == "dataframe_returned"
    assert capture["checks"]["production"]["reason"] == "artifact_available"
    assert capture["capture_passed"] is True
    assert (tmp_path / "public-response.bin").read_bytes() == bodies[0]
    assert capture["saved_body_sha256"] == hashlib.sha256(bodies[0]).hexdigest()
    for key, module in (("parser", diagnostic.eastmoney_news), ("adapter", diagnostic.akshare_data)):
        assert capture["source_bindings"][key] == hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    replay = diagnostic.replay(tmp_path, **SCOPE)
    assert replay["checks"]["replay"]["reason"] == "production_replayed"
    assert replay["acceptance_passed"] is True
    assert replay["artifact_sha256"] == capture["artifact_sha256"]
    assert replay["adapter_frame_sha256"] == capture["adapter_frame_sha256"]

    for change, reason in (
        ({"ticker": "600919.SH"}, "ticker_mismatch"),
        ({"transport": "other"}, "request_invalid"),
        ({"end": "2026-10-04"}, "request_invalid"),
    ):
        rejected = diagnostic.replay(tmp_path, **(SCOPE | change))
        assert rejected["checks"]["replay"]["reason"] == reason, change
        assert rejected["request_count"] == 0
        assert rejected["acceptance_passed"] is False


def test_bounded_wrong_stock_is_rejected(tmp_path, bounded_page):
    page, _ = bounded_page
    capture = diagnostic.capture(tmp_path, get=page("601328"), **SCOPE)
    assert capture["request_count"] == capture["raw_count"] == 1
    assert capture["checks"]["http"]["reason"] == "http_200"
    assert capture["checks"]["retention"]["reason"] == "exact_public_bytes_saved"
    assert capture["selection"]["excluded_counts"]["wrong_stock"] == 1
    assert capture["selection"]["accepted_count"] == 0
    assert capture["checks"]["parser"]["reason"] == "no_usable_articles"
    assert capture["checks"]["production"]["reason"] == "artifact_unavailable"
    assert capture["capture_passed"] is False


def test_public_schema_rejection_prevents_production_admission(tmp_path, bounded_page):
    page, _ = bounded_page
    marker = "SYNTHETIC-DO-NOT-RETAIN"
    capture = diagnostic.capture(tmp_path, get=page("600895", metadata={"private_token": marker}), **SCOPE)
    assert capture["checks"]["retention"]["reason"] == "unknown_envelope_fields"
    assert capture["stage"] == "retention"
    assert capture["checks"]["parser"]["status"] == "not_started"
    assert capture["checks"]["production"]["reason"] == "artifact_unavailable"
    assert not capture.get("artifact_sha256")
    assert capture["body_saved"] is capture["capture_passed"] is False
    assert not (tmp_path / "public-response.bin").exists()
    assert marker not in (tmp_path / "capture.json").read_text(encoding="utf-8")


def test_old_status_metadata_is_retained_but_unverified(tmp_path, bounded_page):
    page, _ = bounded_page
    dates = ("2026-10-01 12:00:00", "2026-10-10 12:00:00", "invalid-date")
    capture = diagnostic.capture(
        tmp_path, get=page("600895", dates=dates, metadata={"code": 0, "hits": 3, "success": True}), **SCOPE
    )
    assert capture["checks"]["retention"]["reason"] == "exact_public_bytes_saved"
    assert capture["checks"]["parser"]["reason"] == "business_status_unverified"
    assert capture["checks"]["production"]["reason"] == "artifact_unavailable"
    assert capture["capture_passed"] is False


def assert_replay_rejected(result, reason):
    assert result["checks"]["replay"]["status"] == "failed"
    assert result["checks"]["replay"]["reason"] == reason
    assert result["stage"] == "replay"
    assert result["request_count"] == 0
    for stage in ("network", "http", "decode", "retention", "parser", "adapter", "production"):
        assert result["checks"][stage]["status"] == "not_started", stage
    assert "artifact_sha256" not in result
    assert result["acceptance_passed"] is False


def test_replay_missing_body_is_a_reported_failure(tmp_path, bounded_page):
    page, _ = bounded_page
    # Preserve the original empty-directory case as well as a receipt with missing bytes.
    assert_replay_rejected(diagnostic.replay(tmp_path, **SCOPE), "replay_input_error")
    captured = diagnostic.capture(tmp_path, get=page("600895"), **SCOPE)
    assert captured["capture_passed"] is True
    receipt = tmp_path / "capture.json"
    original_receipt = receipt.read_bytes()
    (tmp_path / "public-response.bin").rename(tmp_path / "set-aside.bin")
    assert_replay_rejected(diagnostic.replay(tmp_path, **SCOPE), "replay_input_error")
    assert receipt.read_bytes() == original_receipt


def test_replay_rejects_changed_retained_bytes(tmp_path, monkeypatch, bounded_page):
    page, bodies = bounded_page
    dates = ("2026-10-01 12:00:00", "2026-10-10 12:00:00")
    captured = diagnostic.capture(tmp_path, get=page("600895", dates=dates), **SCOPE)
    assert captured["capture_passed"] is True
    assert captured["selection"]["excluded_counts"]["outside_window"] == 1
    assert captured["selection"]["accepted_count"] == 1
    body = tmp_path / "public-response.bin"
    original = body.read_bytes()
    assert original == bodies[0]
    assert hashlib.sha256(original).hexdigest() == captured["saved_body_sha256"] == captured["response_sha256"]
    receipt = tmp_path / "capture.json"
    original_receipt = receipt.read_bytes()
    # Only the second row reaches the adapter frame. The body digest covers both.
    assert original.count(b"Synthetic fixture.") == 2
    changed = original.replace(b"Synthetic fixture.", b"Synthetic fixture!", 1)
    assert len(changed) == len(original)
    assert hashlib.sha256(changed).hexdigest() != captured["saved_body_sha256"]
    body.write_bytes(changed)
    assert_replay_rejected(diagnostic.replay(tmp_path, **SCOPE), "retained_body_digest_mismatch")
    assert body.read_bytes() == changed
    assert receipt.read_bytes() == original_receipt
    # The receipt's two digests still agree with each other, but the body changed.
    replay = _rejected_cli_replay(
        tmp_path, monkeypatch, "news-content", "retained_body_digest_mismatch", content_source_passed=True,
    )
    assert_replay_rejected(replay, "retained_body_digest_mismatch")


@pytest.fixture
def verified_capture(tmp_path, bounded_page):
    page, _ = bounded_page
    captured = diagnostic.capture(tmp_path, get=page("600895"), **SCOPE)
    assert captured["capture_passed"] is True
    receipt = json.loads((tmp_path / "capture.json").read_bytes())
    bindings = receipt["source_bindings"]
    required = {"adapter", "parser", "route", "acquisition", "diagnostics", "tool", "cli"}
    assert required <= bindings.keys()
    assert bindings == diagnostic._source_bindings()
    for key in required:
        assert len(bindings[key]) == 64
        assert all(char in "0123456789abcdef" for char in bindings[key])
    return receipt


def _write_synthetic_replay_input(root, captured, body):
    """Change only the synthetic body and its byte metadata, preserving production evidence."""
    digest = hashlib.sha256(body).hexdigest()
    assert digest != captured["saved_body_sha256"] == captured["response_sha256"]
    receipt = captured | {
        "saved_body_sha256": digest, "response_sha256": digest, "response_bytes": len(body),
    }
    evidence = json.dumps(receipt).encode("utf-8")
    (root / "public-response.bin").write_bytes(body)
    (root / "capture.json").write_bytes(evidence)
    return evidence


def test_replay_rejects_changed_in_window_time_with_matching_body_digests(tmp_path, verified_capture):
    # The selected frame carries the publication time. The rendered article omits it.
    path = tmp_path / "public-response.bin"
    original = path.read_bytes()
    assert original.count(b"2026-10-10 12:00:00") == 1
    changed = original.replace(b"2026-10-10 12:00:00", b"2026-10-10 12:00:01", 1)
    assert len(changed) == len(original)
    evidence = _write_synthetic_replay_input(tmp_path, verified_capture, changed)

    replay = diagnostic.replay(tmp_path, **SCOPE)
    assert path.read_bytes() == changed
    assert (tmp_path / "capture.json").read_bytes() == evidence
    assert replay["checks"]["network"]["reason"] == "offline_fixture"
    assert replay["request_count"] == 1
    assert replay["response_sha256"] == hashlib.sha256(changed).hexdigest()
    assert replay["source_capture_passed"] is True
    for stage in ("parser", "adapter", "production"):
        assert replay["checks"][stage]["status"] == "passed", stage
    assert replay["selection"] == verified_capture["selection"]
    assert replay["selection"]["accepted_count"] == 1
    assert replay["same_artifact_sha256"] is True
    assert replay["artifact_sha256"] == verified_capture["artifact_sha256"]
    assert replay["same_adapter_frame_sha256"] is False
    assert len(replay["adapter_frame_sha256"]) == len(verified_capture["adapter_frame_sha256"]) == 64
    assert replay["adapter_frame_sha256"] != verified_capture["adapter_frame_sha256"]
    assert replay["stage"] == "replay"
    assert replay["checks"]["replay"]["status"] == "failed"
    assert replay["checks"]["replay"]["reason"] == "adapter_frame_sha256_mismatch"
    assert replay["acceptance_passed"] is False


def test_replay_rejects_oversized_body_before_recomputation(tmp_path, verified_capture):
    path = tmp_path / "public-response.bin"
    # Valid JSONP with trailing whitespace. Matching byte metadata isolates the replay read limit.
    oversized = path.read_bytes().ljust(diagnostic.LIMIT + 1, b" ")
    evidence = _write_synthetic_replay_input(tmp_path, verified_capture, oversized)

    assert_replay_rejected(diagnostic.replay(tmp_path, **SCOPE), "replay_input_error")
    assert path.read_bytes() == oversized
    assert (tmp_path / "capture.json").read_bytes() == evidence


@pytest.mark.parametrize("field", [
    "source_bindings", "request_fingerprint", "artifact_sha256", "adapter_frame_sha256", "window",
])
def test_replay_rejects_changed_evidence_or_bindings(tmp_path, verified_capture, field):
    from scripts.diagnose_public_news import _acceptance

    receipt = verified_capture
    if field == "source_bindings":
        receipt[field]["parser"] = "0" * 64
    elif field == "window":
        receipt[field]["start"] = "2026-10-06"
    else:
        receipt[field] = "0" * 64
    (tmp_path / "capture.json").write_text(json.dumps(receipt), encoding="utf-8")

    replay = diagnostic.replay(tmp_path, **SCOPE)
    assert replay["checks"]["production"]["status"] == "passed"
    assert replay["source_capture_passed"] is True
    assert replay[f"same_{field}"] is False
    assert replay["checks"]["replay"]["reason"] == f"{field}_mismatch"
    assert not _acceptance(replay, "news-content", receipt)["passed"]
    assert replay["acceptance_passed"] is False


@pytest.mark.parametrize("change", [
    "capture_failed", "missing_receipt_check", "invalid_adapter_check", "extra_receipt_metadata",
])
def test_replay_requires_successful_source_evidence(tmp_path, verified_capture, change):
    receipt = verified_capture
    # Additive receipt metadata cannot replace any of the required stage checks.
    receipt["synthetic_annotation"] = True
    receipt["checks"]["parser"]["synthetic_annotation"] = True
    if change == "capture_failed":
        receipt["capture_passed"] = False
    elif change == "missing_receipt_check":
        del receipt["checks"]["receipt"]
    elif change == "invalid_adapter_check":
        receipt["checks"]["adapter"] = "passed"
    (tmp_path / "capture.json").write_text(json.dumps(receipt), encoding="utf-8")

    replay = diagnostic.replay(tmp_path, **SCOPE)
    passed = change == "extra_receipt_metadata"
    assert replay["checks"]["production"]["status"] == "passed"
    assert replay["same_source_bindings"] is True
    assert replay["source_capture_passed"] is passed
    assert replay["checks"]["replay"]["reason"] == ("production_replayed" if passed else "source_capture_failed")
    assert replay["acceptance_passed"] is passed


def assert_retention_rejected(root, result, reason, marker):
    assert result["request_count"] == 1
    assert result["stage"] == "retention"
    assert result["checks"]["decode"]["status"] == "passed"
    assert result["checks"]["retention"]["status"] == "failed"
    assert result["checks"]["retention"]["reason"] == reason
    assert result["checks"]["parser"]["status"] == "not_started"
    assert result["checks"]["production"]["reason"] == "artifact_unavailable"
    assert not result.get("artifact_sha256")
    assert result["body_saved"] is result["projection_saved"] is result["capture_passed"] is False
    assert not (root / "public-response.bin").exists()
    assert not (root / "public-projection.txt").exists()
    assert marker not in (root / "capture.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("mutate,reason", [
    (lambda v: v.update(hits="SYNTHETIC-SECRET"), "invalid_public_metadata"),
    (lambda v: v.update(success=False), "unsuccessful_envelope"),
    (lambda v: v["result"].update(private_token="SYNTHETIC-SECRET"), "unknown_result_fields"),
    (lambda v: v["result"].update(opaque_future_data={"password": "SYNTHETIC-SECRET"}), "unknown_result_fields"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(token="SYNTHETIC-SECRET"), "unknown_or_missing_article_fields"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].pop("title"), "unknown_or_missing_article_fields"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(content={"secret": "SYNTHETIC-SECRET"}), "non_string_article_field"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(content=None), "non_string_article_field"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(image=["SYNTHETIC-SECRET"]), "non_string_article_field"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(url=None), "unknown_or_missing_article_fields"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(url={"Authorization": "SYNTHETIC-SECRET"}),
     "unknown_or_missing_article_fields"),
    (lambda v: v["result"]["cmsArticleWebOld"][0].update(content="api_key=SYNTHETIC-SECRET"), "sensitive_article_text"),
    (lambda v: v["result"].update(cmsArticleWebOld={}), "articles_not_list"),
    (lambda v: v.update(result=[]), "invalid_envelope"),
])
def test_unrecognized_or_sensitive_response_is_never_saved(tmp_path, bounded_page, mutate, reason):
    page, _ = bounded_page
    result = diagnostic.capture(tmp_path, get=page("600895", mutate=mutate), **SCOPE)
    assert_retention_rejected(tmp_path, result, reason, "SYNTHETIC-SECRET")


@pytest.mark.parametrize("name,value", [
    ("url", "https://synthetic.invalid/?token=SYNTHETIC-SECRET"),
    ("关键词", {"secret": "SYNTHETIC-SECRET"}),
    ("opaque", "SYNTHETIC-SECRET"),
    ("-", "SYNTHETIC-SECRET"),
    ("新闻标题", "SYNTHETIC-SECRET"),
    ("新闻内容", "SYNTHETIC-SECRET"),
    ("发布时间", "SYNTHETIC-SECRET"),
    ("文章来源", "SYNTHETIC-SECRET"),
    ("新闻链接", "SYNTHETIC-SECRET"),
])
def test_extra_article_column_alone_prevents_retention(tmp_path, bounded_page, name, value):
    page, _ = bounded_page

    def add_column(payload):
        # No second unknown column or envelope field can mask the one under test.
        payload["result"]["cmsArticleWebOld"][0][name] = value

    result = diagnostic.capture(tmp_path, get=page("600895", mutate=add_column), **SCOPE)
    assert_retention_rejected(tmp_path, result, "unknown_or_missing_article_fields", "SYNTHETIC-SECRET")


@pytest.mark.parametrize("field", ["date", "mediaName", "code", "title", "content", "image"])
def test_sensitive_article_fields_block_retention_before_selection(tmp_path, bounded_page, field):
    page, _ = bounded_page
    dates = ("2026-10-01 12:00:00", "2026-10-10 12:00:00")

    def mark_article(payload):
        # Mark only the older row. A marked date itself becomes invalid before selection.
        first = payload["result"]["cmsArticleWebOld"][0]
        first[field] = f"{first.get(field, '')} Authorization: Basic SYNTHETIC-SECRET"

    result = diagnostic.capture(tmp_path, get=page("600895", dates=dates, mutate=mark_article), **SCOPE)
    assert result["raw_count"] == 2
    assert result["selection"]["status"] == "not_observed"
    assert_retention_rejected(tmp_path, result, "sensitive_article_text", "SYNTHETIC-SECRET")


@pytest.mark.parametrize("extra", [None, {"message": "unknown envelope"}], ids=["exact", "unknown-envelope"])
@pytest.mark.parametrize("content", [
    'Authorization: Basic SYNTHETIC-CREDENTIAL',
    '{"Authorization": "Basic SYNTHETIC-CREDENTIAL"}',
    "{'aUtHoRiZaTiOn' : 'Basic SYNTHETIC-CREDENTIAL'}",
], ids=["header", "json", "single-quoted"])
def test_authorization_markers_never_enter_retained_text(tmp_path, bounded_page, extra, content):
    page, _ = bounded_page

    def set_article_content(payload):
        payload["result"]["cmsArticleWebOld"][0]["content"] = content

    result = diagnostic.capture(tmp_path, get=page("600895", metadata=extra, mutate=set_article_content), **SCOPE)
    reason = "unknown_envelope_fields" if extra else "sensitive_article_text"
    assert_retention_rejected(tmp_path, result, reason, "SYNTHETIC-CREDENTIAL")


@pytest.mark.parametrize("name,check,reason", [
    ("public-response.bin", "retention", "body_write_failed"),
    ("capture.json", "receipt", "capture_receipt_write_failed"),
])
def test_persistence_failure_does_not_overwrite_existing_evidence(tmp_path, bounded_page, name, check, reason):
    page, bodies = bounded_page
    path = tmp_path / name
    previous = b"existing synthetic evidence"
    path.write_bytes(previous)
    result = diagnostic.capture(tmp_path, get=page("600895"), **SCOPE)
    assert path.read_bytes() == previous
    assert result["request_count"] == 1
    assert result["stage"] == check
    assert result["checks"][check]["reason"] == reason
    assert result["checks"][check]["exception_type"] == "FileExistsError"
    assert result["capture_passed"] is False
    if check == "retention":
        assert result["body_saved"] is False
        assert result["checks"]["parser"]["status"] == "not_started"
        assert result["checks"]["production"]["reason"] == "artifact_unavailable"
    else:
        assert result["body_saved"] is True
        assert result["checks"]["production"]["reason"] == "artifact_available"
        assert (tmp_path / "public-response.bin").read_bytes() == bodies[0]
        assert result["saved_body_sha256"] == hashlib.sha256(bodies[0]).hexdigest()


def test_unrecognized_headers_are_not_copied_into_receipts(tmp_path, bounded_page):
    page, bodies = bounded_page
    base_get = page("600895")

    def get(*args, **kwargs):
        response = base_get(*args, **kwargs)
        response.headers = {
            "Content-Type": "application/javascript; token=SYNTHETIC-SECRET",
            "Content-Encoding": "SYNTHETIC-SECRET",
        }
        return response

    result = diagnostic.capture(tmp_path, get=get, **SCOPE)
    assert result["capture_passed"] is True
    assert result["checks"]["production"]["reason"] == "artifact_available"
    assert (tmp_path / "public-response.bin").read_bytes() == bodies[0]
    assert result["saved_body_sha256"] == hashlib.sha256(bodies[0]).hexdigest()
    receipt = (tmp_path / "capture.json").read_text(encoding="utf-8")
    assert "SYNTHETIC-SECRET" not in receipt
    assert {"content_type", "content_encoding"}.isdisjoint(json.loads(receipt))


def test_raw_count_is_observed_even_when_response_exceeds_requested_page_size(tmp_path, bounded_page):
    page, _ = bounded_page
    dates = ["2026-10-10 12:00:00"] * 11
    result = diagnostic.capture(tmp_path, get=page("600895", dates=dates), **SCOPE)

    assert result["request_count"] == 1
    assert result["raw_count"] == 11
    assert result["raw_count_saturated"] is False
    assert result["checks"]["retention"]["reason"] == "article_limit"
    assert result["checks"]["parser"]["status"] == "not_started"
    assert result["selection"]["status"] == "not_observed"
    assert result["checks"]["production"]["reason"] == "artifact_unavailable"
    assert "artifact_sha256" not in result
    assert result["capture_passed"] is result["body_saved"] is False
    assert not (tmp_path / "public-response.bin").exists()


def test_full_page_of_ten_in_window_rows_is_admitted(tmp_path, bounded_page):
    page, bodies = bounded_page
    dates = ["2026-10-10 12:00:00"] * 10
    result = diagnostic.capture(tmp_path, get=page("600895", dates=dates), **SCOPE)

    assert result["request_count"] == 1
    assert result["raw_count"] == result["selection"]["accepted_count"] == 10
    assert result["selection"]["counts_saturated"] is False
    assert result["checks"]["production"]["reason"] == "artifact_available"
    assert result["capture_passed"] is True
    assert (tmp_path / "public-response.bin").read_bytes() == bodies[0]


@pytest.mark.parametrize("dates,filtered,invalid", [
    (["2026-10-05 00:00:00", "2026-10-12 23:59:59", "2026-10-13 00:00:00"], 2, 0),
    (["2026-10-01 00:00:00"], 0, 0),
    (["", "invalid-date"], 0, 2),
])
def test_counts_observe_actual_production_window(tmp_path, bounded_page, dates, filtered, invalid):
    page, bodies = bounded_page
    result = diagnostic.capture(tmp_path, get=page("600895", dates=dates), **SCOPE)

    assert result["request_count"] == 1
    assert result["raw_count"] == len(dates)
    assert result["selection"] == {
        "status": "observed",
        "excluded_counts": {
            "undated": invalid, "outside_window": len(dates) - filtered - invalid,
            "malformed": 0, "wrong_stock": 0,
        },
        "accepted_count": filtered, "coverage": "unknown", "counts_saturated": False,
    }
    assert result["body_saved"] is True
    assert (tmp_path / "public-response.bin").read_bytes() == bodies[0]
    assert result["capture_passed"] == bool(filtered)
    assert result["acceptance_passed"] is False
    if filtered:
        assert result["checks"]["parser"]["reason"] == "associated_in_window_articles"
        assert result["checks"]["production"]["reason"] == "artifact_available"
        assert result["artifact_sha256"]
    else:
        assert result["checks"]["parser"]["reason"] == "no_usable_articles"
        assert result["checks"]["production"]["reason"] == "artifact_unavailable"
        assert "artifact_sha256" not in result


def test_cli_news_content_accepts_current_capture_and_exact_replay(tmp_path, verified_capture):
    from scripts.diagnose_public_news import _acceptance

    receipt = verified_capture
    expected = {
        "mode": "news-content", "passed": True,
        "goals": {"original-text": True, "news-content": True},
        "content_source_passed": True,
    }
    assert _acceptance(receipt, "news-content") == expected
    replay = diagnostic.replay(tmp_path, **SCOPE)
    assert _acceptance(replay, "news-content", receipt) == expected
    assert receipt["qualification_authority"] is replay["qualification_authority"] is False
    assert receipt["selection"]["coverage"] == "unknown"


def _rejected_cli_replay(tmp_path, monkeypatch, mode, reason, *, content_source_passed):
    from curl_cffi import requests as curl_requests

    from tests.test_news_diagnostic import _news_cli

    path = tmp_path / "capture.json"
    evidence = path.read_bytes()
    body = (tmp_path / "public-response.bin").read_bytes()
    transport = Mock(side_effect=pytest.fail.Exception("unexpected replay transport"))
    monkeypatch.setattr(curl_requests, "get", transport)
    output = tmp_path / "replay"
    code, replay = _news_cli(monkeypatch, output, replay=tmp_path, mode=mode)
    transport.assert_not_called()
    reservation = json.loads((output / "reservation.json").read_bytes())
    assert reservation["live"] is False
    assert reservation["physical_request_limit"] == 0
    assert reservation["acceptance_mode"] == mode
    assert reservation["ticker"] == SCOPE["ticker"]
    assert reservation["transport"] == SCOPE["transport"]
    assert reservation["window"] == {"start": SCOPE["start"], "end": SCOPE["end"]}
    assert replay["contract"] == "news-production-diagnostic-v4"
    assert replay["replay_kind"] == "exact_bytes"
    assert replay["qualification_authority"] is False
    assert replay["checks"]["replay"]["status"] == "failed"
    assert replay["checks"]["replay"]["reason"] == reason
    assert replay["acceptance_passed"] is False
    assert code == 1
    assert replay["acceptance"] == {
        "mode": mode, "passed": False,
        "goals": {"original-text": False, "news-content": False},
        "content_source_passed": content_source_passed,
    }
    assert path.read_bytes() == evidence
    assert (tmp_path / "public-response.bin").read_bytes() == body
    assert not (output / "capture.json").exists()
    assert not (output / "public-response.bin").exists()
    assert not (output / "public-projection.txt").exists()
    return replay


def test_cli_window_mismatch_stops_before_replay(tmp_path, monkeypatch, verified_capture, capsys):
    from curl_cffi import requests as curl_requests

    from tests.test_news_diagnostic import _news_cli

    verified_capture["window"]["start"] = "2026-10-06"
    evidence = json.dumps(verified_capture).encode()
    (tmp_path / "capture.json").write_bytes(evidence)
    body = (tmp_path / "public-response.bin").read_bytes()
    forbidden = Mock(side_effect=pytest.fail.Exception("unexpected replay or transport"))
    monkeypatch.setattr(diagnostic, "_replay", forbidden)
    monkeypatch.setattr(curl_requests, "get", forbidden)
    output = tmp_path / "replay"
    with pytest.raises(SystemExit) as exc:
        _news_cli(monkeypatch, output, replay=tmp_path, mode="news-content")
    assert exc.value.code == 2
    assert "capture window does not match replay" in capsys.readouterr().err
    forbidden.assert_not_called()
    assert not output.exists() or not any(output.iterdir())
    assert (tmp_path / "capture.json").read_bytes() == evidence
    assert (tmp_path / "public-response.bin").read_bytes() == body


@pytest.mark.parametrize("field", ["saved_body_sha256", "response_sha256"])
def test_cli_rejects_inconsistent_body_digests_before_parsing(tmp_path, monkeypatch, verified_capture, field):
    receipt = verified_capture | {field: "0" * 64}
    (tmp_path / "capture.json").write_bytes(json.dumps(receipt).encode())
    replay = _rejected_cli_replay(
        tmp_path, monkeypatch, "news-content", "retained_body_digest_mismatch", content_source_passed=False,
    )
    assert_replay_rejected(replay, "retained_body_digest_mismatch")


def _assert_offline_recomputation(replay, original, body, *, changed=None):
    assert replay["checks"]["network"]["reason"] == "offline_fixture"
    assert replay["request_count"] == 1  # One fixture read, no physical requests.
    for name in ("network", "http", "decode", "retention", "parser", "adapter", "production"):
        assert replay["checks"][name]["status"] == "passed", name
    for field in (
        "ticker", "transport", "source_bindings", "request_fingerprint", "window",
        "artifact_sha256", "adapter_frame_sha256",
    ):
        assert replay[f"same_{field}"] is (field != changed), field
        assert replay[field] == original[field], field
    assert replay["response_sha256"] == original["saved_body_sha256"] == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize("mode", ["original-text", "news-content"])
@pytest.mark.parametrize("field", ["adapter_frame_sha256", "artifact_sha256"])
def test_cli_rejects_changed_replay_evidence(tmp_path, monkeypatch, verified_capture, mode, field):
    # A well-formed digest passes the source check. Only recomputation exposes the change.
    receipt = verified_capture | {field: "0" * 64}
    assert receipt[field] != verified_capture[field]
    (tmp_path / "capture.json").write_bytes(json.dumps(receipt).encode())
    body = (tmp_path / "public-response.bin").read_bytes()
    replay = _rejected_cli_replay(tmp_path, monkeypatch, mode, f"{field}_mismatch", content_source_passed=True)
    _assert_offline_recomputation(replay, verified_capture, body, changed=field)
    assert replay["source_capture_passed"] is True


@pytest.mark.parametrize("change", ["missing", "failed"])
@pytest.mark.parametrize("stage", [
    "network", "http", "decode", "retention", "parser", "adapter", "production", "receipt",
])
def test_cli_content_requires_every_capture_stage(tmp_path, monkeypatch, verified_capture, stage, change):
    from scripts.diagnose_public_news import _acceptance

    receipt = verified_capture
    assert _acceptance(receipt, "news-content")["passed"] is True
    # Keep the positive capture flag and all digests intact. Only the source stage changes.
    if change == "missing":
        del receipt["checks"][stage]
    else:
        receipt["checks"][stage] = {"status": "failed"}
    assert _acceptance(receipt, "news-content")["passed"] is False
    (tmp_path / "capture.json").write_bytes(json.dumps(receipt).encode())
    body = (tmp_path / "public-response.bin").read_bytes()
    replay = _rejected_cli_replay(
        tmp_path, monkeypatch, "news-content", "source_capture_failed", content_source_passed=False,
    )
    _assert_offline_recomputation(replay, receipt, body)
    assert replay["source_capture_passed"] is False


@pytest.mark.parametrize("change", [
    {"contract": "news-production-diagnostic-v3"},
    {"mode": "unknown"}, {"qualification_authority": True},
    {"capture_passed": False}, {"body_saved": False}, {"projection_saved": True},
    {"transport": "other"}, {"ticker": "601328.SH"},
    {"saved_body_sha256": "0" * 64}, {"response_sha256": None},
    {"request_fingerprint": ""}, {"artifact_sha256": False},
    {"adapter_frame_sha256": "z" * 64},
])
def test_cli_content_rejects_invalid_capture_evidence(verified_capture, change):
    from scripts.diagnose_public_news import _acceptance

    assert not _acceptance(verified_capture | change, "news-content")["passed"]


def test_cli_missing_adapter_digest_preserves_only_original_goal(verified_capture):
    from scripts.diagnose_public_news import _acceptance

    del verified_capture["adapter_frame_sha256"]
    assert _acceptance(verified_capture, "original-text")["passed"]
    assert not _acceptance(verified_capture, "news-content")["passed"]


@pytest.mark.parametrize("mode", [None, "original-text", "news-content"])
def test_cli_adapter_digest_failure_keeps_original_capture_but_blocks_replay(
    tmp_path, monkeypatch, bounded_page, mode,
):
    from curl_cffi import requests as curl_requests

    from tests.test_news_diagnostic import _news_cli

    page, bodies = bounded_page
    synthetic = page("600895", dates=("2026-10-01 12:00:00", "2026-10-10 12:00:00", "invalid-date"))
    close = Mock()

    def get(*args, **kwargs):
        response = synthetic(*args, **kwargs)
        response.close = close
        return response

    transport = Mock(side_effect=get)
    monkeypatch.setattr(curl_requests, "get", transport)
    source = tmp_path / "source"
    digest = Mock(side_effect=ValueError("synthetic missing frame evidence"))
    with monkeypatch.context() as patch:
        patch.setattr(diagnostic, "_frame_digest", digest)
        code, capture = _news_cli(monkeypatch, source, mode=mode)

    digest.assert_called_once()
    assert digest.call_args.args[0]["发布时间"].tolist() == ["2026-10-10 12:00:00"]
    assert json.loads((source / "reservation.json").read_bytes())["physical_request_limit"] == 1
    assert capture["checks"]["parser"]["status"] == capture["checks"]["adapter"]["status"] == "passed"
    assert capture["request_count"] == capture["selection"]["accepted_count"] == 1
    assert capture["selection"]["coverage"] == "unknown"
    assert capture["qualification_authority"] is False
    assert capture["capture_passed"] is capture["body_saved"] is True
    assert capture["projection_saved"] is False
    assert not (source / "public-projection.txt").exists()
    assert capture["adapter_frame_sha256"] is None
    assert code == (1 if mode == "news-content" else 0)
    assert capture["acceptance"]["mode"] == (mode or "original-text")
    assert capture["acceptance"]["goals"] == {"original-text": True, "news-content": False}
    assert capture["acceptance"]["content_source_passed"] is False
    receipt = (source / "capture.json").read_bytes()
    assert json.loads(receipt)["adapter_frame_sha256"] is None
    assert (source / "public-response.bin").read_bytes() == bodies[0]
    assert capture["saved_body_sha256"] == capture["response_sha256"] == hashlib.sha256(bodies[0]).hexdigest()

    # Recomputing a digest cannot supply the missing evidence from capture.
    output = tmp_path / "replay"
    code, replay = _news_cli(monkeypatch, output, replay=source, mode=mode)
    transport.assert_called_once()
    close.assert_called_once_with()
    assert code == 1
    assert json.loads((output / "reservation.json").read_bytes())["physical_request_limit"] == 0
    assert replay["checks"]["network"]["reason"] == "offline_fixture"
    assert replay["checks"]["production"]["status"] == "passed"
    assert replay["same_source_bindings"] and replay["same_artifact_sha256"]
    assert replay["adapter_frame_sha256"] and not replay["same_adapter_frame_sha256"]
    assert replay["qualification_authority"] is False
    assert replay["source_capture_passed"] is True
    assert replay["checks"]["replay"]["status"] == "failed"
    assert replay["checks"]["replay"]["reason"] == "adapter_frame_sha256_mismatch"
    assert replay["acceptance_passed"] is False
    assert replay["acceptance"]["mode"] == (mode or "original-text")
    assert replay["acceptance"]["goals"] == {"original-text": False, "news-content": False}
    assert replay["acceptance"]["content_source_passed"] is False
    assert (source / "capture.json").read_bytes() == receipt
    assert (source / "public-response.bin").read_bytes() == bodies[0]
    assert not (output / "public-response.bin").exists()
    assert not (output / "public-projection.txt").exists()


def test_cli_metadata_only_cannot_supply_news_content(tmp_path, bounded_page):
    from scripts.diagnose_public_news import _acceptance

    page, _ = bounded_page
    receipt = diagnostic.capture(tmp_path, get=page("600895"), metadata_only=True, **SCOPE)
    assert receipt["metadata_passed"] is True
    assert not receipt["body_saved"]
    assert not _acceptance(receipt, "news-content")["passed"]
