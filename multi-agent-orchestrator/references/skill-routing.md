# Skill routing for dispatched work

The Lead picks the **minimum** skills a Worker or Reviewer needs and writes
them into the spec's Skill contract. Magpie decides what each agent has; check
it with `orch.py skills --role <role>` (one line per skill, metadata only), not
by reading SKILL.md files. Never name a skill the target agent lacks:
`dispatch` refuses it. Adding an assignment is a Magpie change → Human.

## Levels

- **REQUIRED** — the agent loads it before starting and applies it. `verify
  --skills-from` FAILs without runtime evidence of the load.
- **ON_DEMAND** — load only when the stated condition occurs (name the
  condition). No penalty for not loading it.
- **NONE** — `Required: none`. The spec and the execution loop are enough.

Choose from task facts — is the cause known, does behaviour change, does an
external API version matter, what is the risk class — never from keywords in
the request. Trivial or mechanical tasks (rename, config value, doc fix, cause
and fix already pinned in the brief) are NONE. A skill costs roughly double the
tokens and time on a small task (pilot, 2026-12-10); spend it where it changes
the outcome.

## One skill per capability

| Capability | Use in contracts | Do not also name |
|---|---|---|
| Debugging | `systematic-debugging` | `diagnosing-bugs` (alternative method; choose one) |
| Test-first | `test-driven-development` | `tdd` (alternative method; choose one) |
| Completion claims | `verification-before-completion` | — (MAO `verify` stays the gate) |
| Code review | `code-review` (Reviewer) | harness built-in review commands |

`diagnosing-bugs` and `tdd` remain optional alternatives in Library. Optional
alternatives must be explicitly re-exposed through Magpie before any contract
requires them; when selected, the Lead assigns/authorizes through Magpie before
dispatch and names one method per capability. `grill-me` and `grill-with-docs`
remain unassigned convenience wrappers; the underlying `grilling` and
`domain-modeling` remain common.

## Routes

The active portable professional skills are reconciled to local skill-compatible
harnesses from Magpie's native inventory; see `harness-assignments.json` and
`../scripts/reconcile-skills.py`. Explicit exclusions remain in force. Skill
compatibility does not imply Orca orchestration compatibility, MCP access or
provider authorization. Check actual assignments at dispatch time.
Availability never implies REQUIRED activation.

| Task | REQUIRED | ON_DEMAND (condition) |
|---|---|---|
| Bug, cause unknown | `systematic-debugging` | `test-driven-development` (writing the regression test) |
| Bug, cause and fix given in the brief | none | `verification-before-completion` (claiming a fix) |
| Business-logic feature or behaviour change | `test-driven-development` | `property-based-testing` (parser, serializer, numeric invariant — only if the framework is already a project dependency) |
| Feature on a version-sensitive framework/API | `source-driven-development` | `test-driven-development` (business logic) |
| Framework/API research | `source-driven-development` | — |
| Refactoring, behaviour unchanged | `code-simplification` | `codebase-design` (moving a seam/interface) |
| Architecture / API design | `codebase-design` | `domain-modeling` (terminology/domain decisions), `writing-plans` (an agreed design needs a plan); `improve-codebase-architecture` only on explicit Human invocation |
| Review fix round (remediation) | `receiving-code-review` | `systematic-debugging` (finding is a bug with unknown cause) |
| Code review (Reviewer), Medium/High risk | `code-review` — give the fixed point (dispatch `base` commit; it diffs `--merge-base`, so in-place uncommitted work is included) and the spec path | `differential-review` (security-sensitive diff), `sharp-edges` (public API/config footguns) |
| Security-sensitive change | per task type and assigned role; `security-and-hardening` when assessing security | `differential-review` (security-sensitive diff); `supply-chain-risk-auditor` (dependency changes) |
| Performance regression | `systematic-debugging` | `observability-and-instrumentation` (collecting performance evidence) |
| Frontend implementation | per task type (TDD for logic) | `hallmark` (visual design quality) |
| Production engineering (CI/CD, release, migration, observability) | select the relevant `ci-cd-and-automation`, `shipping-and-launch`, `deprecation-and-migration` or `observability-and-instrumentation` | — |
| Completion verification | `verification-before-completion` for Medium/Large tasks or any "fixed/passing" claim; none for trivial | — |

### Product, research and planning routes

These methods are selected by task facts and the task contract, never by
keywords; availability never implies REQUIRED activation. Mixed product
discussions or working Issues never grant BA baseline requirements approval.
Public web research uses authorized public sources only and cannot include
private context (roadmap, customer terms or private strategy); date and cite
claims. Native Orca owns orchestration and native tools; skills never replace
them.

| Task facts | REQUIRED if this method is selected by the task contract | ON_DEMAND / boundary |
|---|---|---|
| Product direction and strategic trade-offs are the deliverable | `product-strategy` | `competitor-analysis` for market evidence; `north-star-metric` for a dedicated metric decision. Do not load all three automatically. |
| Supplied customer evidence must become an opportunity/experiment map | `opportunity-solution-tree` | `research` only for authorized missing source facts; unknown customer evidence stays UNKNOWN. |
| A competitive landscape comparison is the deliverable | `competitor-analysis` | Authorized public web sources or supplied evidence; date/cite claims and never search private roadmap/customer terms. |
| A product investment/prioritization decision needs value, confidence and effort | `prioritization-frameworks` | Engineering supplies effort/feasibility estimates. Optional live-polls/templates are not required and must not trigger installs. |
| Existing initiatives need an outcome roadmap | `outcome-roadmap` | Use retrieved authorized project strategy; no private strategy in public search queries. Saving a draft does not approve it. |
| Choosing a customer-value metric is the deliverable | `north-star-metric` | `observability-and-instrumentation` only when implementing approved telemetry, not merely selecting a metric. |
| Human explicitly invokes conversation-to-working-spec synthesis | `to-spec`, with explicit invocation restriction preserved | Respect project issue publication/label authority; working Issue is not approved BA requirements. |
| Human explicitly invokes approved ticket breakdown/publication | `to-tickets`, with explicit invocation restriction preserved | Bind exact approved requirements and tracker repository; Human approves breakdown, native tools establish blockers where authorized. |
| Simple question, mechanical/trivial work, or native Issue read/checkpoint under a sufficient contract | none | Use native tools directly; availability does not require skill activation. |

`systematic-debugging` and `test-driven-development` remain defaults. No skill
changes roles, approvals, provider policy or project WHAT authority. A
dispatched Worker never spawns workers; a Reviewer remains read-only even if an
upstream skill says to delegate. Do not add global instructions to load this
table or multiple skills for every request.

Task scope still controls authority: a Worker may analyse an assigned design
but cannot change requirements, architecture or acceptance criteria; it does
not spawn workers. A Reviewer stays read-only. Standalone work follows the
Human's request and project constraints. Administrative explicit-invocation
rules, project-specific assignments and provider policies remain in force.

## Dependencies and constraints

- `systematic-debugging` cites `superpowers:test-driven-development` and
  `superpowers:verification-before-completion` = the library skills of those
  names. Its helpers (`root-cause-tracing.md`, `defense-in-depth.md`,
  `condition-based-waiting.md`, `find-polluter.sh`) are in its folder.
- `test-driven-development` uses its own `writing-good-tests.md`.
- `property-based-testing` must not add a dependency (spec forbids installs).
- `source-driven-development` points to `security-and-hardening` when relevant.
- `differential-review` / `sharp-edges` offer `adversarial-modeler` /
  `sharp-edges-analyzer` plugin agents; they are not registered here — apply
  the method inline.
- `code-review` runs two parallel sub-agent reviews; it asks for a missing
  fixed point or spec, so the Reviewer spec must give both. Without
  sub-agents, run the two axes in sequence.
- A skill referring to one not installed: follow the global instructions'
  mapping; never search for or install it.
- Explicit-invocation-only skills retain that restriction even when assigned
  to every harness. Name them in a contract only when the Human invoked them.

## Evidence

Skill use the worker reports is **REPORTED**. **VERIFIED** only from the
runtime record (`verify --skills-from`): a `skill` tool call naming it, or a
read/shell call that opens `<skill>/SKILL.md` — never written content. Only successful
calls count (Orca marks the call completed / its result is not an error; the
log's own result record agrees). Sources: Orca's transcript for that dispatch
(a recent window only), then the dispatched harness's own log for the one
session carrying the dispatch's Orca task id (`verify-models.py --tool
--marker`; OpenCode, Codex, Claude — DeepSeek Harness logs are not readable).
No evidence in a clipped window → `UNKNOWN`, which fails; the only way past it
is an explicit, logged `--skill-exception`, reported as
`ACCEPTED_WITH_EXCEPTION`, never PASS. Loading is not following: judge application from the diff
and report (e.g. a failing test before the fix under TDD).
