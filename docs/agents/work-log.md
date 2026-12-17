# Project work log

## Current handoff

**2026-12-17 · Personal Full analysis is blocked on market data.** The goal is a Chinese report for the latest completed trading session, with verified evidence, recorded coverage and reconciled usage. A previous daily-price request counted as an attempt locally. Delivery remains unknown. An overlapping request could count again, even with a different date range.

Use local evidence to check the latest completed exchange session, identity and calendar coverage, and the age and continuity of cached prices. **Reconcile the earlier attempt** before considering any overlapping fetch. Keep live analysis paused while the evidence is incomplete.

A fresh clone contains the shared code and this summary. Private receipts, local market data and uncommitted changes stay on the original machine. Missing local records on a new machine do not establish that a request was never sent.

## How to maintain this log

- **Current handoff.** Keep one short summary above. Replace it when the status, blocker or next action changes. Use the [task handoff template](task-handoff.md) for private session details.
- **Stage history.** Before changing code or logic, note the affected area, existing behavior and reason for the change. At a meaningful milestone, record what changed, how it was checked, the result, remaining gaps and the next action. Append one dated entry per stage. Skip command-by-command transcripts.
- **Decisions.** Link durable design choices to an [architecture decision record](../adr/). Keep open work in the [issue tracker](issue-tracker.md) and release notes in the [changelog](../../CHANGELOG.md).
- **Evidence.** Follow the [diagnostic guidance](diagnostics.md). State whether a check was synthetic or live and whether the change is local, committed or confirmed on the remote. Keep detailed receipts in ignored local storage such as `.scratch/build/`. Include only a public-safe summary here. Omit personal details, machine paths, credentials, approvals, account and run identifiers, and raw provider data.

## Stage history

### 2026-12-17 · Market data checks before Full analysis

- **Change.** The preflight check treated cached identity and calendar data as new requests, causing false duplicate warnings. The local candidate checks only missing items against request history and checks the entire proposed set before the first attempt.
- **Verification.** Eight offline PowerShell groups passed. A synthetic Full run produced one test report without fetching more market data. A live Full run with this candidate remains unverified.
- **Delivery.** The market-data candidate is uninstalled and uncommitted. The empty news feed fallback (`6bcc502`) and Windows test changes (`f8d473f`, `fa7fec2`) are separate commits. Check the target branch for those commits before relying on them. A local commit alone does not confirm publication.
- **Open work.** The daily-price attempt remains unresolved. Check for an existing verified local result or evidence that uniquely accounts for that attempt before planning another request.
