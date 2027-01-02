---
status: proposed
---

# Targeted Windows Sandbox development regression

## Context

[ADR 0040](0040-separate-development-and-release-qualification.md)
separates development merges from frozen release qualification. Development
still needs actual regression evidence on the reviewed candidate.

The [Windows investigation](https://github.com/bgscr/TradingAgents/issues/36#issuecomment-8300044385)
established that five historical ISO-03 qualification roots were permanently
retired. The six original reports cannot be reconstructed as fresh evidence.
`OfflineTestSupervisor` defines an external monitoring contract without a
complete concrete controller. [PR #92](https://github.com/bgscr/TradingAgents/pull/92)
preserves that contract and its default FULL plan. Its seven reviewed groups
do not include the first target below.

A working protected host and a successful minimal Sandbox launch establish
neither offline execution nor complete process-tree supervision.

## Decision

Introduce one development evidence type,
`windows-sandbox-targeted-development-v1`. Its sole initial use is the
following reviewed regression.

| Binding | Required value |
| --- | --- |
| Candidate | [PR #98](https://github.com/bgscr/TradingAgents/pull/98) |
| Reviewed parent | `fb7728d0cc6372be9f2bb352107e822463424f40` |
| Candidate commit | `afec8ba15d14c0c2bb4acf9f5a97e8cd41d934c6` |
| Candidate tree | `5a067626c622460307135ef9e45e9e9172b04889` |
| `scripts/personal_supplement.py` blob | `05fcc8151482202b5f9ce7ff8b7ecc4bbe7aea0c` |
| `tests/test_personal_candidate_exchange.py` blob | `cbb3fad8abca368e84bf5c44ce3e365e2b961555` |
| Sole pytest selector | `tests/test_personal_candidate_exchange.py` |
| Expected collection | 68 cases across eight test functions |

The expectation comes from the reviewed parameter tables. In source order
the expected counts are 17, 1, 15, 1, 2, 14, 14 and 4. The two comparison
functions account for 16 cases. Freeze their complete expected node IDs with
the other cases in the implementation review, before execution. A collection
difference requires investigation. Never update expectations from a failing
run merely to accept its output.

A changed candidate, additional selector, different runtime or wider execution
class requires a separately reviewed binding. The pilot accepts no caller
command, path, selector, pytest arguments, environment overlay or adapter.

## Minimal implementation

Implement outside the product packages in a separate reviewed change.

| New path | Responsibility |
| --- | --- |
| `scripts/run_dev_pr98_wsb.py` | Fixed host plan, input verification, native Sandbox lifecycle, independent result checks and cleanup |
| `scripts/windows_sandbox/dev_pr98.py` | Fixed guest preparation, pytest observation and bounded result export |
| `tests/test_dev_pr98_wsb.py` | Binding, result interpretation and lifecycle regression cases |

The host runs the reviewed controller from a trusted location independent
of the candidate. Record the controller revision and guest helper digest
separately from the candidate. The host must never import candidate code.

Leave `scripts/offline_test_policy.py`, `scripts/offline_test_supervisor.py`,
the ISO runners and their locks, historical evidence, release recipes and
runtime compatibility manifests unchanged. Do not implement an
`IsolationMonitor` adapter for this evidence type or manufacture
`ready()` or `finished_cleanly()` success.

### Prepare exact inputs

Verify the commit, parent and complete Git tree from reviewed raw objects.
Materialize the reviewed source files from their blob bytes without hooks,
checkout filters, local settings or working-tree overlays. Verify file names,
modes, lengths and digests against the frozen inventory. Reject redirects,
aliases, unexpected files and sensitive input. Include the candidate's pytest
configuration, conftest, live guard, imported fixtures, application modules
and instrument registry. Never substitute the dirty development checkout.

Reuse the reviewed ISO-02 raw artifacts and the unchanged
[artifact lock](../../scripts/windows_sandbox/iso02-artifact-lock.json) and
[dependency lock](../../scripts/windows_sandbox/iso02-requirements-win-cp313.txt).
Verify the CPython 3.13.7 AMD64 installer, locked MinGit archive and all 135
wheel hashes. The dependency lock includes pytest 9.1.1. The pilot needs no
guest Git checkout or MinGit execution.

Historical bundle identities remain bound to their original source. Do not
relabel a sealed bundle, invoke its historical admission procedure for a
different candidate, or transfer its reports. Build a separate development
input inventory binding the raw artifacts and candidate. Missing or changed
inputs stop preparation. No download or host installation is part of this
run.

### Execute through native Windows Sandbox

Use the supported [Windows Sandbox CLI](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-cli)
and [configuration settings](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file).
The CLI supports instance IDs and command exit status. It does not return
guest process output. Consequently, exit observation and result collection
are separate operations.

1. Confirm the reviewed implementation, applicable platform permission,
   supported installed CLI and required capabilities before creating the
   authorized temporary acceptance root. Require an already provisioned
   Windows 11 24H2 or later AMD64 host with reviewed Sandbox app and CLI
   versions. Record the pre-launch inventory. An existing running instance,
   an upgrade requirement, ambiguous start outcome or unverified ownership
   blocks this run; never adopt or stop another instance. Record its sole owner, absolute
   path, expiry, allowed operations and cleanup plan. Use one fresh root
   outside the existing checkout. Preserve the checkout and all unrelated
   changes. Create no Git worktree.
2. Generate a new run identity. Use `wsb start --config` with fixed XML
   disabling networking, vGPU, clipboard, audio, video and printer
   redirection using the documented `Disable` values. Require explicit
   `<ProtectedClient>Enable</ProtectedClient>` and
   `<ReadOnly>true</ReadOnly>` on the sole prepared input mapping at a fixed
   guest location. Fix the trusted executable, arguments and configuration;
   prohibit interactive changes to mapping or redirection. The reviewed
   configuration must be compatible with installed app and host policy. No host profile,
   credentials, source checkout, virtual environment or general scratch
   directory may be shared. Bind the returned instance ID and verify it
   through `wsb list --raw`.
3. Use `wsb connect` for the active guest login and fixed `wsb exec`
   operations with `ExistingLogin`. Independently confirm a usable active
   guest login; an open Remote Desktop window is not proof of readiness.
   Never request System execution.
   Check guest network configuration without contacting an external
   endpoint, and verify the expected read-only input boundary before
   candidate import. Unknown or inconsistent observations stop the run.
4. Install the pinned interpreter inside the disposable guest only.
   Recheck staged hashes and provision the exact wheel set using isolated
   pip with `--no-index`, `--require-hashes`, `--only-binary=:all:` and
   the fixed local wheelhouse. Use a fresh guest dependency directory.
   No editable installation, project build, online resolver or host
   dependency fallback is permitted.
5. Start the fixed worker with the absolute guest interpreter and
   `-I -S -B`. Before any pytest or application import, replace the
   environment with the reviewed Windows essentials and synthetic home,
   temporary, project, cache, results and history paths. Disable dotenv,
   plugin autoload and live opt-ins. Exclude credentials, proxies, tracing,
   inherited Python options and SDK discovery settings. Add only the
   reviewed source and guest dependency directories to the import path.
6. Run pytest once with the candidate configuration, the sole selector,
   `-q`, `-p no:cacheprovider`, `-m "not live and not installed_release"`
   and a fresh guest-only `--basetemp`. Retain `tests/conftest.py` and
   `tests.live_test_guard`. The reviewed observer records collection and
   setup, call and teardown outcomes. Keep fixture writes and detailed
   diagnostics inside the guest. Preserve the raw pytest exit code and
   fail on any observed unexpected guard denial, including caught events.
   Record reviewed guard denials at their source before application exception
   handling; missing or interrupted observation yields `BLOCKED`. Preserve
   the actual `pytest.main` return code as the worker exit code.
7. Wait for the actual worker exit through the native operation. Only
   after worker completion may the controller use `wsb share` to expose
   one fixed empty result directory with write access. A fixed exporter
   copies one bounded structured result. This mapping is unavailable during
   pytest. No general-purpose export command or path is accepted. Late sharing grants
   the sandbox access to the entire dedicated export directory, not solely
   to the exporter. Worker exit alone does not establish all descendants
   finished. The result file size limit governs acceptance, not host disk
   exposure; require a separately reviewed host write-exposure bound.
   Reject unexpected guest activity, streams, aliases or uncertain ownership.
   An unavailable bound or incompatible Protected Client/mapping policy
   yields `BLOCKED`.
8. On every path, stop only the owned instance with `wsb stop --id`.
   Verify termination using the instance inventory and completion of
   owned host process handles. A timeout, uncertain identity, interrupted
   wait or failed shutdown remains adverse. Never infer termination from
   the appearance of a result file or an elapsed delay.

## Evidence and disposition

The host records the run and instance identities, candidate and controller
bindings, input and configuration digests, actual runtime versions, fixed
selector, observed native exit statuses, collection, per-case outcomes,
first failure and cleanup outcome. Keep diagnostics bounded and free of
credentials and arbitrary guest text.

After verified shutdown, accept only the expected regular result file,
at most 256 KiB, with a strict versioned schema and matching run identity.
Reject additional files, links, reparse points, duplicate fields, unknown
fields, duplicate node IDs and inconsistent counts. Treat guest output as
untrusted data. Never execute it.

A development pass requires all of the following.

- The exact reviewed collection was observed. All 68 cases completed with
  passing setup, call and teardown: exactly 204 unique passing stage reports,
  one per phase for each frozen node ID. Explicitly observe deselection,
  collection errors, `wasxfail` and reruns. There were no skips,
  deselections, expected failures, unexpected passes, collection errors or
  reruns. For a failure, retain only observed phases; never fabricate a
  missing call report after setup failed.
- The native worker exit, recorded pytest exit and exporter exit agree
  with success. No known boundary violation or guard denial occurred.
- The host verified instance shutdown, retained the permitted redacted
  summary and verified removal of the owned temporary acceptance root. Keep the
  permitted redacted evidence separately under the project's evidence
  retention policy; clean only the owned temporary objects, never traverse
  reparse points, cross trees or delete required failure evidence.

Use `DEVELOPMENT_PASS` only after these checks. Preserve real test failures
as `DEVELOPMENT_FAIL`. Record inadequate setup, authority, observation or
cleanup as `BLOCKED`, retaining any earlier adverse test result separately.
If uncertain ownership or protected evidence prevents cleanup, report the
residual state and owner. Never force deletion.

The result supports review of this candidate's offline file exchange,
publication, recovery and tamper-detection behavior on the recorded Windows
environment. It does not establish complete OS-level denial auditing,
continuous process-tree monitoring, resistance to a malicious guest forging
its own test report, or absence of every attempted operation.

No development result can satisfy formal supervisor admission, ISO-03,
Ticket 06, CURRENT compatibility, installed-wheel acceptance, real
producer/consumer integration, paid Full, provider authorization or release
qualification. Existing active runtime requirements still apply under
ADR 0040. No other PR inherits this result. A pass creates no automatic
merge authority and does not close issue #36.

## Implementation and acceptance order

Existing platform denials and exhausted budgets remain binding for both
lifecycle checks and candidate runs, including equivalent operations under
a different name. A harmless probe is not permission to replay a refusal.

1. Review this decision independently against ADR 0040, issue #36 and
   PR #92. This documentation change grants no execution permission.
2. Review the three-file implementation and frozen plan independently.
   Check exact source provenance, fixed arguments, capability failures,
   result validation and all-path cleanup. Exercise focused negative cases
   for a wrong tree, missing dependency, substituted result, nonzero exit,
   incomplete collection, a caught guard denial, teardown failure, mismatched
   exit status, duplicate stage reports and uncertain shutdown.
3. Establish native capability on the intended protected Windows host,
   only within applicable authorization. A separately reviewed harmless
   lifecycle check must demonstrate disabled networking, the read-only
   input mapping, actual zero and nonzero command exit propagation,
   late bounded export and verified instance disposal. No candidate code
   is needed for this check. Synthetic lifecycle tests cannot replace it.
4. With the supported path confirmed and the authorized temporary root
   available, perform the exact candidate regression in a fresh instance.
   Have an independent reviewer reconcile the frozen plan, observed exits,
   node outcomes and cleanup before using the evidence in PR #98.

Platform denial, missing native capability, incompatible protection settings,
unavailable reviewed inputs or an exhausted attempt budget stop the affected
operation. Retain the first failure and distinguish permission denial from
a technical failure. Do not retry a denied operation, switch tools or
locations to bypass it, weaken security settings, elevate privileges, or
fall back to ordinary host pytest, CI or cloud execution. Project approval
cannot confer platform permission.
