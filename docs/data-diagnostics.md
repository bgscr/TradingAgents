# Isolated data diagnostics

The standalone examples below do not load the operator's local profile, `.env`,
production databases, reports or checkpoints. Use a fresh output directory
outside the checkout for each invocation. Keep failed runs and never resume them.
Python must be the existing project virtual environment with `-I -S -B`; no
installation is performed. The checked-in instrument registry and its checksum
are the authority source; the operator's runtime identity configuration is not read.

## Financial statements

From the checkout, an entirely offline example is:

```powershell
$diagnosticParent = (Get-Item -LiteralPath .).Parent.FullName
$offlineOutput = Join-Path $diagnosticParent 'EXAMPLE-NEW-OFFLINE-RUN'
& ./.venv/Scripts/python.exe -I -S -B scripts/accept_financial_statements.py --output $offlineOutput --destination https://api.tushare.pro --account synthetic-offline --as-of 2026-10-15 --ticker 600895.SH
```

Use an approved, writable parent and a new directory name. The example builds
an absolute sibling path without `..` components. Avoid links and reparse
points. The example ticker selects synthetic inputs for this offline check.

`contract.json` binds the request and sources. Each worker exclusively creates
`<phase>-started.json` before work. The first phase is `synthetic` or `live`.
The `reuse` worker must match all six outcomes and their original timestamps
with zero client creation attempts and zero physical requests.

Without `--authorize-live`, the first worker substitutes only the HTTPS connection
with synthetic statement responses. It exercises the production HTTPS JSON parser,
configured FinancialToolDispatcher, CURRENT adapter, coordinator, normalizer and
SQLite cache. The second worker is a new interpreter after the first has exited.
It repeats the same window's quarterly and annual views for all three tables,
compares hashes and `retrieved_at`/`observed_at`, and forbids client creation.
Its environment excludes inherited credentials. Before application imports, audit
guards deny sockets, credential environment/file access, subprocesses, native
security discovery and writes outside the output. Native curl HTTP is also blocked.
Guard self-probes and import-time blocked operations are reported separately from
application access. These are defense-in-depth guards, not an OS sandbox or native
qualification. `result.json` must report `passed: true`; setup failure is not a pass.

Live acceptance requires fresh authorization for the exact `--ticker`,
`--destination` and account. Use a non-secret `--account` label, an explicit
`--as-of` date and a new `--output` directory. Only an authorized live run
uses `--authorize-live`. The standalone live worker prompts once for the
token with input hidden. It does not accept a token argument, discover it
in the environment or save it. The offline example grants no live access.

The selected destination is mandatory and has no default:

| Destination | Physical POST shape | Evidence limit |
| --- | --- | --- |
| `https://api.tushare.pro` | `/`, body `api_name=balancesheet/income/cashflow` | Supported HTTPS implementation; account entitlement/live success not established |
| `https://api.waditu.com/dataapi` | `/dataapi/balancesheet`, `/dataapi/income`, `/dataapi/cashflow`, with `ts_type_name` | Existing market-client protocol precedent; not evidence that credentials or entitlement are interchangeable |

The two destinations remain separate cache identities. Neither the SDK's HTTP
default nor either HTTPS host is chosen on the user's behalf. A synthetic example
does not establish a live destination preference. See [CURRENT statements](current-financial-statements.md).

The standalone worker requires an authoritative mainland equity denominated
in CNY. The three statements share an announcement window from January 1
of the year six years before `--as-of` through the specified date, inclusive.
For example, `2026-10-15` selects `2020-01-01` through `2026-10-15`.
Live mode permits at most three physical POST attempts, one per endpoint.
TLS verification stays enabled. The client neither redirects nor retries.
The first unavailable or degraded view stops the whole acceptance, including empty,
permission, rate limit, malformed response, timeout or persistence failure. It does
not call a model or ordinary analysis CLI. Only a fully successful acquisition
starts the offline worker. All config, cache, coordinator state and receipts remain
in the new output directory. No runtime configuration is adopted automatically.

## News response diagnosis

The original one-shot GET returned HTTP 200 and 706 bytes but parsing failed. Its
raw body was not retained. That exhausted attempt cannot be replayed or treated as
production recovery. These successor tools do not renew its request budget.

`scripts/diagnose_public_news.py` accepts either `--replay CAPTURE_DIRECTORY` or
the explicit future authorization flag `--authorize-one-public-get-and-save`.
Both require `--output NEW_DIRECTORY`, an explicit `--ticker` of `600895.SH` or
`600919.SH`, and `--transport direct`. Supply inclusive, ordered calendar dates
as `--start YYYY-MM-DD --end YYYY-MM-DD`. The diagnostic validates this scope
before creating output. The standard Personal Full entry selects its ticker independently.
Select the exit-status goal with `--acceptance-mode news-content|original-text`.
The default is `original-text` under the v4 contract.
Offline regression uses synthetic captures and replay. Live mode requires its own
explicit authorization; neither this tool nor an offline pass grants one.

Authorized ordinary capture makes at most one GET to
`https://search-api-web.eastmoney.com/search/jsonp` for the selected six-digit
symbol. It requests page 1 with 10 results and a 15-second timeout, with zero
redirects or retries. The retained response is limited to 1 MiB. Article pages
are outside this diagnostic's request scope.

For `news-production-diagnostic-v4`, `physical_request_limit` is 1 for capture
and 0 for replay. Replay supplies the retained bytes as a local HTTP 200 fixture.
Its `network` check can pass with `offline_fixture` and `request_count=1`
because the counter includes the call to the supplied transport.

`reservation.json` records the ticker, transport, window, page, acceptance mode
and request limit. Replay checks the capture scope before writing this file.
An invalid capture can leave a new output directory without a reservation.

The shared `checks` are `network`, `http`, `decode`, `retention`, `parser`,
`adapter` and `production`. Capture adds `receipt` for writing `capture.json`
and marks `replay` as `not_requested`. Offline replay checks `replay` separately.
`stage` reports the first failed check in check order. Failures use safe reasons
and optional exception types. Capture alone leaves `acceptance_passed=false`.
Import/dependency or guard failure remains a setup failure and can stop
before a normal receipt. HTTP 200 alone never means recovery.

On a transport exception, `checks.network.transport_detail` may record a
`news-transport-error-v1` chain of up to eight nodes with fixed labels and
allowlisted error numbers. Missing detail never clears the failure or allows a retry.

The CLI records `acceptance.mode`, `acceptance.passed` and both independent
`acceptance.goals` in its new `result.json` and stdout. The reservation records
`acceptance_mode`. Exit 0 means the selected goal passed for this invocation's
capture/replay phase; exit 1 means it failed. Invalid arguments exit 2. Failure
reasons and original-text flags are never rewritten to match the selected goal.
`acceptance.content_source_passed` checks the source capture in either mode.
It requires v4, a supported ticker and direct transport, `body_saved=true`,
all seven shared checks and `receipt` passed, `mode=capture`, `capture_passed=true`,
`projection_saved=false` and `qualification_authority=false`. The response,
request, artifact and adapter frame digests must each be 64 lowercase hex
digits, with `saved_body_sha256` equal to `response_sha256`. On replay this
source check also requires `replay_kind=exact_bytes`.

| Mode | Capture phase | Offline replay phase |
| --- | --- | --- |
| `original-text` | `capture_passed` (v4 scope, saved bytes, seven shared checks and receipt passed) | `acceptance_passed` (exact-byte replay checks below) |
| `news-content` | Capture goal above plus `content_source_passed` | Replay goal above plus `content_source_passed` and `same_adapter_frame_sha256=true` |

After HTTP 200, `public_news_payload` checks the bounded JSONP response.
Duplicate JSON keys and nonfinite numbers fail decode. Before production
parsing, capture writes validated `response.content` bytes unchanged to
`public-response.bin`. These bytes may already be decompressed. There is no
wire capture or text re-encoding. A failed write fails retention.

Retention allows two closed shapes for `result.cmsArticleWebOld`.

- The basic shape allows up to ten rows with string `date`, `mediaName`, `code`,
  `title`, `content` and optional `image`. Root and result may include integer
  `code/hits/total/count` from 0 through 2^53. Root may include `success: true`.
- The locally observed shape must pass the complete `observed_public_news_envelope`
  check, including a matching callback, exact metadata and one to ten rows
  with empty `image` and an allowed URL matching each article ID.

Unknown envelope, result or row fields and sensitive text flagged by the policy
fail retention. Screening cannot guarantee detection of every secret. Decode
or retention failure stops the response before production parsing. The transport
parser's in-memory handling of extensions cannot rescue rejected bytes. Retention
alone does not establish business status or usable articles. For example, the
basic shape can retain an empty list.

For `result.cmsArticleWebOld`, `articles_missing` means absent, `articles_null`
means JSON null, and `articles_not_list` means another non-list type. None
establishes zero articles or a completed selection.

There is no `public-projection.txt` fallback. Both `projection_saved` and
`projection_replay_passed` stay false. Old contracts and projection-only
captures cannot be replayed by this CLI.

When the diagnostic inspects a bounded byte response, `structure` summarizes
known labels, JSON types, counts, sizes and hashes/lengths of unknown names.
It omits unknown literal names and field values, limits each object to 32
fields and the list to ten row shapes, and marks truncation. Arbitrary nested
metadata is not traversed. Earlier receipts without this summary cannot
be retroactively supplemented.

`callback_matches` and `raw_count` describe the decoded response when available.
`selection` records the accepted count and exclusions (`malformed`, `undated`,
`outside_window`, `wrong_stock`) when observed. The parser uses inclusive
Shanghai dates and checks the symbol or supplied alias in the title or content.
One search page leaves coverage unknown. Neither goal verifies article bodies,
authenticity or historical availability.

Unobserved selection counts are null. Counts stop at 65535. If a count exceeds
that limit, `selection.counts_saturated` is true. The CLI prints
`callback_matches` only during replay.

`--replay` reads only `capture.json` and `public-response.bin` from the source.
The CLI requires v4, matching ticker, transport and window, and `body_saved=true`.
The body SHA-256 must match both `saved_body_sha256` and `response_sha256`.
Replay rechecks the source's seven shared checks and `receipt` alongside
`capture_passed=true`. All seven shared checks must also pass offline. Replay
requires nonempty matches for `ticker`, `transport`, `window` and the following
bindings.

- `source_bindings` hashes the files for `tool`, `cli`, `adapter`, `parser`,
  `route`, `acquisition` and `diagnostics` with SHA-256. A CLI change alone
  can invalidate replay of an earlier v4 capture.
- `request_fingerprint` covers URL, parameters, headers, redirect flag and timeout.
- `adapter_frame_sha256` covers the adapter's selected rows (split JSON with
  index, columns and data, plus dtypes). `artifact_sha256` covers the UTF-8
  bytes of the production artifact's `raw_text`.

The body digests cover the whole response. If both are recomputed after a
change to an excluded row, the selected frame and artifact can still match.
Replay has no independent full-page frame check and runs no SDK parser.
It does not prove an identical environment or qualify native isolation.

### Historical captures before v4

Two earlier distinct live captures on 2026-10-15 each returned 4,881 bytes. The
earlier receipt lacks article counts and date ranges. The later separately
authorized receipt records raw/SDK counts of 10, dates from 2026-08-20 09:29:18 to
2026-10-14 17:47:00, and one filtered row dated 2026-10-14 17:47:00 for the October
9–15 window. Those source timestamps have no timezone offset. Its retained failure
is `unknown_envelope_fields`; the unknown field names, types and structure were
not recorded. Both original bodies are absent. Neither capture nor the older
706-byte response can be replayed from synthetic fixtures. A later v3 capture also
returned 4,881 bytes but retained a complete safe shape: ten rows each had the six
original known fields plus a name hash matching the SDK's `url` literal. The v3
projection rejected that extra column. Its body and projection were not saved,
so later field policies cannot retroactively replay or pass that attempt either.
Structural synthetic fixtures use invented contents, not reconstructed live text.
Old failed evidence is never overwritten, and this repair grants no further GETs.

### Example replay of an already approved v4 capture

```powershell
$diagnosticParent = (Get-Item -LiteralPath .).Parent.FullName
$captureRoot = Join-Path $diagnosticParent 'approved-capture'
$replayOutput = Join-Path $diagnosticParent 'NEW-replay'
& ./.venv/Scripts/python.exe -I -S -B scripts/diagnose_public_news.py --replay $captureRoot --output $replayOutput --start 2026-10-05 --end 2026-10-12 --ticker 600895.SH --transport direct --acceptance-mode news-content
```

Use an existing, permitted v4 capture with the same ticker, transport and
window. Replay reads it locally. Choose a fresh output path in an approved
external directory. Use ordinary paths without links or `..` components.
