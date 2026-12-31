# Project work log

## Current handoff

**2026-12-31 · Personal Full remains blocked.** [C1](https://github.com/bgscr/TradingAgents/pull/48) merged at [`a32fc7c`](https://github.com/bgscr/TradingAgents/commit/a32fc7cf749e4f54309b3ea6c6002dcc76084e12). [C2a](https://github.com/bgscr/TradingAgents/pulls?q=is%3Apr+head%3Afeature%2Fpersonal-astra-attempt-receipts) exercises synchronous and asynchronous attempt accounting with synthetic senders only. Review this slice before C2b connects the shared HTTPX guards. Offline SDK integration belongs to C3, graph and launcher work to D.

The December 31 close alone does not qualify the data. Verify source identity, calendar coverage, price freshness and continuity. Keep stale or unreviewed caches out of personal runs. Reconcile the daily-price attempt (counted locally, delivery unknown) and the earlier OpenAI contract conflict from retained evidence only. Missing receipts do not rule out delivery. **Do not repeat either request, fetch overlapping data or launch live Full.**

Start the next window with the [stage history](#stage-history) and the relevant private [task handoff](task-handoff.md). Load only the evidence needed for the next check.

## How to maintain this log

- **Current handoff.** Keep one short summary above. Replace it when the status, blocker or next action changes. Use the [task handoff template](task-handoff.md) for private session details.
- **Stage history.** Before changing code or logic, note the affected area, existing behavior and reason for the change. Append one entry per deliverable stage with date, goal, verified HEAD and PR links where available, scope, synthetic and live results (including checks not run), blockers, unfinished work, next step and responsible role. Skip transcripts.
- **Decisions.** Link durable design choices to an [architecture decision record](../adr/). Keep open work in the [issue tracker](issue-tracker.md) and release notes in the [changelog](../../CHANGELOG.md).
- **Evidence.** Follow the [diagnostic guidance](diagnostics.md). State whether a check was synthetic or live and whether the change is local, committed or confirmed on the remote. Keep detailed receipts in ignored local storage such as `.scratch/build/`. Include only a public-safe summary here. Omit personal details, machine paths, credentials, approvals, account and run identifiers, billing details, private settings and raw provider data.

## Stage history

### 2026-12-17 · Market data checks before Full analysis

- **Change.** The preflight check treated cached identity and calendar data as new requests, causing false duplicate warnings. The local candidate checks only missing items against request history and checks the entire proposed set before the first attempt.
- **Verification.** Eight offline PowerShell groups passed. A synthetic Full run produced one test report without fetching more market data. A live Full run with this candidate remains unverified.
- **Delivery.** The market-data candidate is uninstalled and uncommitted. The empty news feed fallback (`6bcc502`) and Windows test changes (`f8d473f`, `fa7fec2`) are separate commits. Check the target branch for those commits before relying on them. A local commit alone does not confirm publication.
- **Open work.** The daily-price attempt remains unresolved. Check for an existing verified local result or evidence that uniquely accounts for that attempt before planning another request.

### 2026-12-17 · General OpenAI defaults and response handling

- **Change.** The first candidate broke standalone configuration loading, accepted incomplete text in a completed response and copied structured tool metadata into a draft after report validation failed. The revision keeps configuration self-contained, checks message status before text conversion and extracts only visible text for drafts. Tool history retains structured data needed for subsequent calls.
- **Verification.** Isolated tests exercise both minimal preflight fixtures, normal and incomplete replies, invalid reports with and without visible text, and the PowerShell and CLI defaults. These checks use synthetic responses. Live provider behavior and a fresh installation remain unverified.
- **Delivery.** Compare the reviewed patch with the target branch before treating the update as published. Keep the personal Full changes and release lock separate. Recheck market preflight against the exact installed revision before live use.

### 2026-12-31 · Cross-window handoff

- **Goal and baseline.** Preserve open work across sessions. Reviewed `main` at [`fdedd2b`](https://github.com/bgscr/TradingAgents/commit/fdedd2b12b181e6ac9a1f89643f97e9ab2620e66) includes [#39](https://github.com/bgscr/TradingAgents/pull/39) (`45215ae`, up to 16 subagents per session and one writer per worktree), [#40](https://github.com/bgscr/TradingAgents/pull/40) (`b313c38`, personal OpenAI profile selection, 25 offline tests reported passing) and [#31](https://github.com/bgscr/TradingAgents/pull/31) (configuration and hardcoding guidance).
- **Integration.** [#29](https://github.com/bgscr/TradingAgents/pull/29) (`ea70c15`, draft) still needs [synchronization with main](https://github.com/bgscr/TradingAgents/pull/29#issuecomment-8253110454), including #39, and a [minimum LangGraph compatibility fix](https://github.com/bgscr/TradingAgents/pull/29#issuecomment-7947961126). [MyAgentSearch #9](https://github.com/bgscr/MyAgentSearch/pull/9) (`2f92a42`) remains unmerged. Match the exact snapshot to prior verification records. File transfer limits prevented a full test run for this snapshot. [Issue #36](https://github.com/bgscr/TradingAgents/issues/36) remains open for SDK test isolation.
- **Live evidence.** One earlier OpenAI probe returned HTTP 200 but failed the application contract. The cause and usage remain unknown. This was not a live Full run. [#41](https://github.com/bgscr/TradingAgents/pull/41) is a draft. Independent review found that the classifier can drop an explicit conflict. The proposed fix remains unverified.
- **Synthetic evidence.** Prior checks reported 41 passes for the second group of database path safeguards. The existing cache compatibility manifest has a source digest mismatch. Publication remains blocked.
- **Owner and next step.** The coordinating primary should reconcile retained evidence and verify each candidate at its actual HEAD. This documentation update involved no business tests or live model or data requests.

### 2026-12-31 · Personal OpenAI routing and transport diagnostics (stage B)

- **Baseline.** [#42](https://github.com/bgscr/TradingAgents/pull/42) (`e2083b7`) recorded the previous handoff. [#41](https://github.com/bgscr/TradingAgents/pull/41) then merged at [`d451e24`](https://github.com/bgscr/TradingAgents/commit/d451e249d9d02a50ae71ce3e9cac2f95c2fca34b), retaining explicit conflicts in the Astra classifier. That snapshot has profile selection and envelope checks but no independent personal route check or HTTP receipt. The earlier live conflict and usage remain unexplained.
- **Scope.** Check explicit personal Full profiles against the fixed official HTTPS base, classify structured limit errors and project foreground Astra observations into content-free receipts. HTTP status, envelope findings and usage observations have separate meanings. No budget, client, graph or launcher integration.
- **Verification.** On Python 3.13.5, 12 new tests and 18 existing Astra response tests passed with synthetic inputs. The isolated runner checked seven dependency and test files against the base Git blobs and blocked network, file access and child processes during execution. No live requests or full CI run. [Issue #36](https://github.com/bgscr/TradingAgents/issues/36) remains open.
- **Handoff.** The coordinating primary should check the [stage B review](https://github.com/bgscr/TradingAgents/pulls?q=is%3Apr+head%3Afeature%2Fpersonal-openai-route-receipts) before integration. Keep strict JSON handling for duplicate fields and invalid numbers when changing the shared decoder. The data checks, unresolved delivery and live Full blockers above still apply.

### 2026-12-31 · Personal Astra Full budget and single-use permits (C1)

- **Baseline.** After [#44](https://github.com/bgscr/TradingAgents/pull/44), [#45](https://github.com/bgscr/TradingAgents/pull/45) and [#47](https://github.com/bgscr/TradingAgents/pull/47), [`1a1f90b`](https://github.com/bgscr/TradingAgents/commit/1a1f90bb51807d057a76e072da8c679e6fe77e18) still restricts the general analysis budget to DeepSeek. Its local counter can advance before the Full ledger rejects a reservation. A counter alone cannot prove a physical send.
- **Scope.** Give the explicit personal Astra route a separate, offline budget contract. Keep the original preparation allowance and deadlines, the personal output ceiling, and the existing transport and evidence restrictions. Bind one reservation to each logical operation and trusted client.
- **Verification.** On Python 3.12.16 and 3.13.5, each interpreter passed 22 new budget tests and 30 existing response and route tests with synthetic inputs. The personal graph configuration entry still rejected Astra before constructing a client. The in-memory runner disabled network access and child processes. Independent reviewers identified missing validation of the core market source and a shallow-copy lifecycle bug. Both were reproduced, fixed and rechecked.
- **Handoff.** The coordinating primary owns [C1 review](https://github.com/bgscr/TradingAgents/pulls?q=is%3Apr+head%3Afeature%2Fpersonal-astra-budget-permits). No SDK integration, live calls, launcher run, full CI or release qualification. The existing release lock already differed from the baseline budget source and remains unchanged. [Issue #36](https://github.com/bgscr/TradingAgents/issues/36), the data checks and both unresolved requests above still apply. C2 must keep reservation, physical send, HTTP observation and usage separate.

### 2026-12-31 · Personal Astra attempt receipts (C2a)

- **Baseline.** [#48](https://github.com/bgscr/TradingAgents/pull/48) merged at [`a32fc7c`](https://github.com/bgscr/TradingAgents/commit/a32fc7cf749e4f54309b3ea6c6002dcc76084e12). A consumed reservation has no transport observation. The general SDK observer retains provider identifiers, defers failure settlement and does not cover cancellation.
- **Scope.** Exercise the run-local send boundary with prebound synthetic clients. Keep reservations, physical starts, observed status, complete bodies and application decisions separate. Settle a content-free receipt and the existing physical telemetry before stopping or checking a returned result. No network admission, SDK wiring or graph changes.
- **Verification.** On Python 3.12.16, 23 new tests and 52 existing personal budget, route and response tests passed with synthetic inputs. The in-memory runner used the project telemetry ledger and Pydantic 2.13.4 with stand-ins for unrelated LangChain and evidence imports. A system call filter denied network, child processes and file opens during tests. The personal graph configuration gate rejected Astra before client creation. In isolation, the existing message check rejected an incomplete message even though its envelope passed.
- **Review.** Reproduced and corrected snapshot tampering, unusable sender registration, reentry through saved contexts, response reuse, loss of status on an untrackable response and telemetry errors obscuring cancellation. These observations do not identify the historical cause.
- **Handoff.** The coordinating primary owns [C2a review](https://github.com/bgscr/TradingAgents/pulls?q=is%3Apr+head%3Afeature%2Fpersonal-astra-attempt-receipts). C2b must bind both HTTPX families to verified requests and clients, enforce exclusive process ownership and settle before low-level guard stops. No SDK or live requests, full CI, launcher or release checks. [#36](https://github.com/bgscr/TradingAgents/issues/36), data qualification and both unresolved requests remain open.
