# Product workspace skill: rollout and acceptance

This standalone skill fills the discovery/context layer before existing
BA/Dev/Test or project-local delivery workflows. It is not a new SDLC kit,
issue tracker, permission system or model router.

## Reuse before adding

| Capability | Existing skill or owner |
|---|---|
| Research | research |
| Requirement clarification | grill-me / grill-with-docs / grilling (choose one) |
| Domain analysis | domain-modeling |
| Prototype | prototype |
| Formal requirements and approval | Existing BA Kit / project Spec Kit |
| Session handoff | handoff |
| Task breakdown and triage | Existing upstream to-spec, to-tickets, triage (candidates; audit before activation) |
| Product discovery, prioritization, shared issue context | product-workspace-management |

Upstream candidates are documented at
https://github.com/mattpocock/skills/tree/main/docs/engineering .
The current upstream documents tracker configuration prerequisites for
to-spec, to-tickets and triage. Inspect the installed versions, invocation
metadata, dependencies, license and authorization behavior before enabling
them. Do not blindly activate all inactive skills. Avoid duplicate BA
authority, duplicate publication and auto-dispatch. No upstream bytes
are changed or imported by this proposal.

## Magpie rollout (after Human review)

1. Record current inventory, skill hashes, assignment exclusions, sync
   settings and unrelated pending differences; do not expose secrets.
2. Install the exact approved skill folder through Magpie's native Library.
   No second skill manager. Verify its name, contents and compatibility.
3. Explicitly activate the new skill on an eligible harness under the
   approved scope. Existing reconciliation deliberately skips entirely
   unassigned/disabled skills. Run the existing reconciliation dry run
   against the approved policy, inspect additions, then apply if authorized.
   Keep existing exclusions (including Hermes), project/native skills,
   admin invocation restrictions and unrelated assignments.
4. Compare eligible harness inventories against the approved common
   baseline. Availability never means implicit activation or permissions.
5. Preview GitHub Sync; publish only reviewed Library changes using existing
   native sync. Stop on unrelated differences. On each target machine,
   verify exact content and assignments; report per-machine differences.
   Do not enable automatic sync or modify credentials/provider/routing
   or project settings just to distribute the skill.
6. If rollback is needed, revert only this skill and its assignments/policy
   through native tooling; preserve unrelated state.

## Acceptance scenarios (not executed by this change)

Use a private sandbox repo with scoped permission, not real production
records. Record client/harness, model identity, tool names, repository,
issue URL, returned result and revision/hash where relevant. Redact secrets.

| Scenario | Required result |
|---|---|
| Ordinary chat | No issue write |
| Existing discovery topic | Reuse existing issue; no duplicate |
| New topic, authorized | Create issue; verify and report URL |
| New topic, read-only | Return proposed content; no mutation |
| Cross-client resume | Read saved checkpoint and relevant sources, no manual copying |
| Concurrent/uncertain write | Preserve unrelated content, re-read before retry |
| Missing project tool | Report limitation; no fabricated update |
| Requirement approval absent | Draft handoff only; no readiness promotion |
| Dispatched read-only Reviewer | No writes or role escalation |
| LAB offline | Local client can use GitHub without LAB services |
| Sync | Same approved skill content on each eligible machine; exclusions preserved |

Test at least two different local harnesses and any cloud client intended
for PO/BA. Cloud client instructions/tool access are separate from Magpie
distribution; do not claim they inherit local skills automatically.
Measure cost and checkpoint quality on representative tasks before promoting
the workflow. Human approval and rollout evidence remain separate.
