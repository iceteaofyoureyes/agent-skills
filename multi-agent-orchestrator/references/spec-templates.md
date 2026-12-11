# Spec templates

Fill every `<...>`. Write the spec to a file and pass it to
`orch.py dispatch --spec-file`. The worker has no memory of the Lead's
conversation: hand it files (brief, report path), not pasted history.
Choose the harness/model from project config for either role. Access to MAO
or other professional skills does not change the assigned role or scope.

## Execution worker

```markdown
# Task <N>: <short title>

Role: execution worker. Implement exactly this task yourself (no subagents,
no reviewers of your own). You do not change requirements, architecture or
acceptance criteria. Unclear, contradictory, or needs a file outside the
allowed list → Orca `ask` and wait.

## Read first
- Brief (your requirements, exact values verbatim): <brief path>
- Global constraints: <bullets copied from the plan, or "see brief">
- Interfaces/decisions from earlier tasks the brief cannot know: <none | list>
- Lead's resolution of ambiguities: <none | list>

## Known evidence and navigation
- Relevant files/symbols and their responsibilities: <map or brief section>
- Source identity and confirmed baseline: <commit/local hash, result and raw-log path>
- Current failure: <test/assertion, evidence path and useful line/section>
- Acceptance criteria: <exact criteria or authoritative brief section>
- Reuse this evidence; repeat discovery/checks only for a concrete gap, changed
  inputs, contradictory evidence or required reproduction. Record that reason.

## Validated command contract
- Shared build/runtime ownership: <affected outputs and runtime readers, owner, agreed exclusive window or verified authorized isolation; UNKNOWN means no build>
- Working directory / toolchain: <exact cwd, executable/JDK/runtime versions>
- Modules/profiles and environment prerequisites: <names and safe provisioning;
  no secret values; distinguish validated facts from UNKNOWN>
- Smallest reproducer / debug strategy: <exact command, expected signal,
  relevant project guide, compiled-artifact freshness requirements if applicable>
- Broader regression checkpoints: <when and exact covering commands>
- Final acceptance: <exact command with all required tests and full lifecycle>
- Logs: <separate raw-log location per run; preserve actual exit code>

## Skill contract
- Required: <`skill-name` … | none>
- On demand: <`skill-name` when <condition>> (omit the line if none)
- Dependencies: <files or skills it cites that apply here, or "none">
- Execution: <skill-specific musts, e.g. "failing test before the fix">
- Load each Required skill before any other work, with your harness's skill
  mechanism (skill tool, or read its SKILL.md at the path your skill list
  gives). Do not search the catalog or load unnamed skills. A Required skill
  you cannot load → stop: STATUS NEEDS_CONTEXT (name/path wrong) or BLOCKED
  (not installed), naming the skill.

## Workspace
- Directory: <repo path>. Isolation: <in-place: do NOT commit, stash, reset,
  switch branch or touch files other workers own | worktree: commit on your
  branch>.
- Pre-existing uncommitted changes are not yours: leave them as they are.

## Allowed files
- `<path or glob>`
Anything else is read-only.

## Forbidden
- No push, merge, rebase, branch switch, history rewrite, force operations.
- No dependency installs/upgrades, no secrets or `.env` reads, no DB/remote
  server access, no deletion of files you did not create.
- Do not weaken, skip or delete existing tests/assertions to get green.

## Steps
1. Follow the skill's execution loop: reuse evidence, batch independent reads
   and probes, and stop dependent commands when a prerequisite or patch fails.
   Implement within allowed files; use the smallest focused test while iterating.
2. Run covering regression at the stated checkpoints and the final acceptance
   command on the stable result. Inspect exit code and actual test summaries;
   `BUILD SUCCESS` with ignored failures is not successful verification.
3. Write the full report to `<report path>`: what changed and why, test
   command + real output summary, deviations, concerns, and a `## Skills`
   section: each skill loaded (how), what it changed in your approach, any
   On-demand condition met or not. This is self-reported; the Lead checks
   the transcript.
4. Finish with `worker_done` containing only:

    STATUS: DONE | DONE_WITH_CONCERNS | NEEDS_CONTEXT | BLOCKED
    FILES_CHANGED: <list>
    TEST: <command> → <real summary line incl. counts>
    REPORT: <report path>
    CONCERNS: <none | one line each>

Never claim PASS for a command you did not run. A failing test you could not
fix is DONE_WITH_CONCERNS or BLOCKED, not DONE.
```

## Reviewer

```markdown
# Review: Task <N> <title>

Role: independent reviewer. READ-ONLY: do not edit, stage, commit, stash,
checkout, reset or delete anything. You may run tests. Do not assume Lead
authority or dispatch additional workers because an orchestration skill is available.

## Inputs
- Brief (requirements): <brief path>
- Worker report (REPORTED, unverified): <report path>
- Review package (commits/files/diff): <package path>
- Global constraints: <copied verbatim from the plan/spec>

## Skill contract
- Required: <`code-review` (commit-range dispatches) | `security-and-hardening` … | none>
- On demand: <`differential-review` when the diff touches auth/input/crypto; `sharp-edges` for public API/config>
- Dependencies: plugin agents these skills mention are not registered; apply the method inline.
- Load Required skills first; one you cannot load → report it under
  CANNOT_VERIFY and do not claim that review axis.

## Do
1. Spec compliance: each acceptance criterion and the allowed-file list,
   and the worker's Skill contract (`## Skills` in the report is REPORTED;
   judge application from the diff, e.g. test-first evidence).
2. Quality: correctness bugs, missing edge cases, weakened tests, security.
3. Re-run only what the verdict needs: `<command>`; quote the real result.

## Report with worker_done
    SPEC: PASS | FAIL (<criteria not met>)
    VERDICT: APPROVE | CHANGES_REQUESTED
    FINDINGS:
    - [critical|important|minor] <file:line> <problem> → <expected fix>
    CANNOT_VERIFY: <none | items the diff cannot show>
    SKILLS: <loaded skills, or none>
Only critical/important findings justify CHANGES_REQUESTED. The verdict holds
only for the exact state in the package.
```

## Fix round (send to the same dispatch)

```markdown
Fix round <1|2> for Task <N>. Fix only these findings; brief, acceptance
criteria and allowed files are unchanged:
- <finding, file:line, expected fix>

## Skill contract
- Required: `receiving-code-review` (verify each finding before changing code;
  push back with evidence on a wrong one)
- On demand: `systematic-debugging` when a finding is a bug with unknown cause

Re-run `<covering test command>`, append a fix section to <report path>, and
report with the same worker_done block.
```

Round 3 is a fresh dispatch: the execution template plus "A previous worker
attempted this task; read <report path> for what was tried. Open findings:
<list>."

## Integration (worktree isolation only)

```markdown
# Task: Integrate <tasks> into <integration branch>

Role: integration worker. Merge in order with `git merge --no-ff --no-edit`:
1. <branch A> (allowed files: <list>)
2. <branch B> (allowed files: <list>)
Resolve conflicts only inside the union of the allowed files, keeping both
behaviours; anything else → `git merge --abort`, STATUS: BLOCKED. Run
`<full test command>` once. Report with the execution worker_done block plus
MERGED and CONFLICTS lines.
```
