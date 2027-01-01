# TradingAgents agent guide

## Scope and authority

Work from the actual branch, HEAD, working tree, and applicable instruction/configuration sources. Preserve unrelated changes. Implement and finish validation within the user's authorized scope, including attributable local helper fixes and reruns of affected safe tests, without seeking approval for each step.

That permission never renews an exhausted attempt/time budget, overrides no-retry/no-launch limits, or crosses installation, privilege, network, protected-state, exact-source, packet, session, thread, or authorization bindings. Old context is evidence, not fresh execution authority. At a real boundary, report the exact missing authority and its source once; revisit only after relevant authority or evidence changes. Report unclear authority or conflicts with specifications/ADRs rather than silently overriding them.

Preserve reviewed snapshots, historical evidence, sealed inventories and packets. New diagnostic notes belong outside sealed inventory scopes unless their contract permits them. Never alter inventory rules or omit inconvenient evidence to make a check pass. Prospective workflow/model changes cannot authorize past actions, erase BLOCKED outcomes, or relax the `0x10000000` comparison.

## Context and tools

- Before changing domain behavior or evidence contracts, read the relevant sections of [CONTEXT.md](CONTEXT.md) and applicable [ADRs](docs/adr/); [domain guidance](docs/agents/domain.md) explains their use.
- For issue/spec work, use the [local tracker](docs/agents/issue-tracker.md) and [triage labels](docs/agents/triage-labels.md). These conventions do not authorize writes to protected records.
- When `.codegraph/` exists, use CodeGraph first for code symbols, callers and dependencies. Direct reads/search are appropriate for docs, config, exact text, unindexed files, or unavailable/missing graph results. Do not create an index unless requested.
- The primary agent inspects affected behavior before editing. Follow [RTK.md](RTK.md) for shell output handling. Generated state such as `.venv/`, `build/`, `dist/`, `reports/`, caches and `.worktrees/` is outside ordinary source-edit scope; being generated or ignored does not authorize cleanup.
- Select skills by the current task, not historical mentions. Skill recipes cannot expand the task's permissions or override project contracts. For diagnosis or experimental claims, read [diagnostic guidance](docs/agents/diagnostics.md). For a pause/session transition, use one [current-task handoff](docs/agents/task-handoff.md) linking retained evidence.

## Delegation and review

Use Astra 6.3 (`gpt-6.3-astra`) with at least `high` reasoning effort. Keep the independent reviewer at `xhigh`. Choose Fast mode case by case; never lower review or execution requirements for speed. Verify the effective model and effort before delegation, and report mismatches rather than assigning affected work under unverified settings.

Only the primary agent delegates. Each primary session may run **up to 16 concurrent subagents**, counting any writing subagent and excluding the primary. Use only as many as independent tasks warrant, subject to the effective client and session limits. Subagents never spawn subagents. The primary retains synthesis, conflict resolution and final communication.

Select the single most-specific role for each assignment from `.codex/agents/*.toml`. Verify the loaded role and effective permissions in the actual session, including configuration in any separate worktree or external directory. Identify the shared worktree, scope, limits and evidence paths for each delegate. Model and effort choices do not change execution or review requirements.

### Shared worktree and write access

- **Share the original project checkout on `main` across all windows by default.** Never create worktrees, extra clones, separate repositories or per-agent branches just to run agents in parallel. Subagents must not create their own workspaces or branches. Existing remote topic branches and explicitly authorized PR branches need no extra local worktree.
- All windows sharing a worktree must agree on one coordinating primary and **at most one active writer**. The coordinator names the writer and scope. When a primary writes, no subagent may write. Everyone else stays read-only, even for different files. Before naming a successor, confirm the writer has stopped and reconcile outstanding changes against the current HEAD and diff. If ownership is unclear, pause writes.
- Readers may analyze a stable revision in parallel using `git show`, read-only GitHub content or a frozen diff, and return text suggestions or test plans. Never edit, run tests or workloads, invoke mutating tools, update generated state, caches or indexes, or trigger external side effects in a read-only role.
- The coordinator plans tests and publication across all windows, including jobs triggered by pushes and PRs. Only the designated writer may launch tests, modify Git state, push, update PRs or publish releases within the authorized scope. Serialize conflicting access to shared caches, databases, outputs, branches and publication targets, even across worktrees. All data, network, paid access, budget, diagnostic and authorization limits still apply across agents.
- After the required checks and reviews pass, the authorized writer should commit and push only the stage's changes. Skip empty commits.
- Review the staged diff before committing. Before pushing, verify the intended remote, branch and all outgoing changes. After pushing, verify that the remote branch tip matches the intended commit. Rule-only publication requires separate explicit user authorization.

### Worktree exceptions and closeout

- Obtain explicit user authorization for any extra worktree, clone, repository or per-agent branch. Before creation, record the purpose, sole owner, absolute path, branch, base SHA, acceptance and exit conditions, whether a PR is needed and the cleanup plan in the existing discussion or handoff.
- At each stage the coordinator checks the worktree list and reports each extra worktree's path, branch, owner, status and next step. At closeout, check for uncommitted, untracked and unpushed work and verify remote commits and PR status. If verification is unavailable, report the gap and retain the work. Keep a named owner until the coordinator reports the final disposition.
- Arrange authorized cleanup only after merge or confirmed abandonment and verification that no work would be lost. Never force cleanup or infer permission to delete a branch. Track the owner and disposition of temporary non-Git test output directories too. Existing permissions still govern their creation and removal.

### Independent review

Small localized edits may be self-reviewed. High-risk or cross-module changes require an independent read-only `reviewer` to check Spec compliance, then code quality, evidence/security boundaries and relevant regression coverage.

When a task or skill requires independent Standards and Spec reviews, assign separate read-only reviewers with separate contexts to the same frozen commit or diff. They may run in parallel when capacity and the governing contract allow. Identify the snapshot in both reports and retain each separately. Neither review replaces the other. If the writer changes the reviewed material, recheck affected conclusions against the updated snapshot before relying on them.

Findings are `Critical`, `Important` or `Minor`, with file/evidence references. Delegates return files analyzed/modified, findings or changes, and verification/limitations.

## Configuration and constants

- Never commit credentials. Read them through the project's approved credential mechanism and keep them out of logs, examples, and test fixtures. Use synthetic values in tests.
- Do not embed deployment-specific paths, endpoints, or operator-tunable defaults in business logic. Use the existing configuration layer with named, validated defaults and an explicit precedence. Keep fixtures local to tests; do not promote sample values to production defaults.
- Keep protocol versions, trust boundaries, security allowlists, and enforced budget ceilings as named policy constants in the owning module or contract. Do not make them operator-overridable just to remove a literal. Policy changes require positive and negative regression tests.
- Document intentionally limited pilots. When a policy spans repositories, keep the supported scope and versions explicit and test both sides before widening it. Do not generalize a pilot by accepting arbitrary inputs.

## Verification

Distinguish development merges from qualification of a frozen installation or release. Apply [ADR 0040](docs/adr/0040-separate-development-and-release-qualification.md), including its requirement for active runtime evidence to remain valid.

Choose checks that exercise the changed behavior within the authorized environment. A documentation/configuration edit normally needs parsing, links and scope checks. Broad code changes warrant targeted tests followed by `rtk pytest -q` and `rtk ruff check .` only where the task's execution and isolation contracts allow them. Do not assume repository tests have no production/native access. After relevant checks pass, repeat or broaden only for new changes, failures or unresolved concerns. Preserve the distinction between test setup, executed results, reproduced mechanisms, historical causation and qualification authority.
