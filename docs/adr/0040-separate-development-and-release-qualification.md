---
status: accepted
---

# Separate development merges from frozen release qualification

Development on `main` and installation of a formally qualified, frozen product
revision are separate lifecycle events. A development PR may merge after its
applicable verification and required independent review pass, within the
repository owner's authorized scope; a new formal release is not a universal
prerequisite to merging changes in paths named by an older release recipe.

## Development and active runtime contracts

- Verify changed behavior, affected regression tests, compatibility, and evidence
  contracts on the exact reviewed candidate. Record what was actually executed
  and what remains unverified. An applicable failed or uncompleted required
  check is not a pass.
- Preserve the sole writer, unrelated work, authorization, protected state,
  and existing execution, data, budget, and credential boundaries.
- If a change invalidates a compatibility manifest or other evidence required
  by a currently supported development or personal runtime route, regenerate and
  validate the required evidence through its existing reviewed procedure before
  merging. For example, the CURRENT cache compatibility matrix and its generated
  evidence must agree with the actual runtime source. A frozen release exception
  does not waive a runtime check.
- A development merge does not establish live data entitlement, model transport
  authorization, report correctness, or installation/release qualification.

## Frozen release and successor qualification

- Preserve the exact historical recipes, release locks, reviewed source and
  inventories, signatures, evidence, and blocked outcomes. Never alter historical
  hashes or evidence to make changed bytes appear qualified.
- To publish or install a successor formally qualified release, select its exact
  revision and apply the separately authorized, version-appropriate review,
  build, evidence generation, target validation and signing process. Changes in
  a frozen release's covered source trigger review of the successor's scope;
  the older release remains bound to its original bytes.
- If a successor's applicable procedure or authority has not been established,
  report that release as not qualified. Do not conflate a development merge,
  a draft, an offline test, or a passing general CI job with formal release or
  installed-target acceptance.

This decision does not modify previous approvals or change the requirements in
[the ordinary first-install review](../ordinary-first-install-review.md),
[ADR 0021](0021-prioritize-mainland-analysis-compatibility.md), or
[ADR 0039](0039-cache-explicit-current-financial-statements.md).
