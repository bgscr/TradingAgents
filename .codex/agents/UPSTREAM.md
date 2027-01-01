# Locally adapted Codex subagents

These project-local custom agents are selectively vendored from
[VoltAgent/awesome-codex-subagents](https://github.com/VoltAgent/awesome-codex-subagents)
at commit `5605c9c18b3687993919d6cc467af4a34898fee2`.

## Selected definitions

| Local agent | Upstream source |
|---|---|
| `python-pro` | `categories/02-language-specialists/python-pro.toml` |
| `data-engineer` | `categories/05-data-ai/data-engineer.toml` |
| `cli-developer` | `categories/06-developer-experience/cli-developer.toml` |
| `llm-architect` | `categories/05-data-ai/llm-architect.toml` |
| `quant-analyst` | `categories/07-specialized-domains/quant-analyst.toml` |
| `reviewer` | `categories/04-quality-security/reviewer.toml` |
| `debugger` | `categories/04-quality-security/debugger.toml` |
| `security-auditor` | `categories/04-quality-security/security-auditor.toml` |
| `model-risk-manager` | `categories/11-ai-governance-safety/model-risk-manager.toml` |
| `test-automator` | `categories/04-quality-security/test-automator.toml` |
| `prompt-regression-tester` | `categories/13-llmops-evals-observability/prompt-regression-tester.toml` |
| `docs-researcher` | `categories/10-research-analysis/docs-researcher.toml` |

## Local adaptations

The pinned source records provenance, not an instruction to overwrite local changes.
Descriptions and prompts are locally maintained for narrow roles, bounded verification,
evidence integrity and an unambiguous read-only/writing split. The upstream license is retained.

The committed migration `d50d7434f7fea4b5877014dd2aeb60d2f156ddd4` changed the primary
roles to Astra. The current role TOMLs require `gpt-6.3-astra` with at least
`high` reasoning effort; `reviewer` requires `xhigh`. This refresh changes only
the intended model and effort fields of affected roles, not sandbox mode,
MCP settings, responsibilities or permissions.

The 2026-09-12 tooling review checked the then-current identifiers and efforts
against Codex CLI 0.153.4. That historical validation does not establish current
account availability or the effective settings of a new session. Verify the
loaded role, model, effort and permissions before dispatch. Choose Fast mode
case by case; speed never lowers review or execution requirements.

Coordination, single-writer ownership, handoff and publication requirements live
in [AGENTS.md](../../AGENTS.md). The 2026-09-12 review checked standalone agent
files and `max_depth = 1` with CLI 0.153.4. The 2026-10-10 integration reviewed
`max_concurrent_threads_per_session` with CLI 0.159.2, at the then-configured
ceiling of 2. The current [project configuration](../config.toml) declares 16
concurrent subagents (excluding the primary) and depth 1. Neither the historical
review nor the declared ceiling guarantees that a current session has loaded
these settings. Apply the lower effective client or session limit.

Verify loaded configuration and effective permissions in each actual working
directory; neither a sibling worktree nor an external diagnostic directory
inherits these files by assumption.

## Updating

1. Choose and record a new immutable upstream commit.
2. Fetch only the selected source paths above into a temporary location.
3. Review every prompt and configuration diff; do not wholesale-sync the catalog.
4. Apply only accepted changes, preserving local safety/evidence boundaries and reviewed model/effort choices.
5. Update the pinned commit here and refresh the included upstream license if it changed.
6. Re-run the TOML schema/model checks plus the routing-policy and diff-scope checks.

The upstream license is included as `LICENSE.awesome-codex-subagents`.
