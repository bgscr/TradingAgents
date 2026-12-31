# Project work log

## Current handoff

**2026-12-31 · Personal Full remains blocked.** The coordinating primary should first verify the branch against the reviewed `main` snapshot [`fdedd2b`](https://github.com/bgscr/TradingAgents/commit/fdedd2b12b181e6ac9a1f89643f97e9ab2620e66). The December 31 close alone does not qualify the data. Check source identity, calendar coverage and price freshness and continuity. Reconcile the prior daily-price attempt (counted locally, delivery unknown) and OpenAI call against retained records. Missing receipts do not rule out delivery. **Do not repeat either request, fetch overlapping data or launch live Full.**

The [December 31 entry in the stage history](#stage-history) lists open reviews and evidence gaps. Start a new window with this summary and the private handoff based on the [task template](task-handoff.md) for the active task. Load only the evidence needed for the next check.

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
