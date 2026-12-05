# Spec templates

Fill every `<...>`. Write the spec to a file and pass it to
`orch.py dispatch --spec-file`. The worker has no memory of the Lead's
conversation: hand it files (brief, report path), not pasted history.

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
1. Implement within the allowed files; focused test while iterating.
2. Run once at the end: `<exact test command>`.
3. Write the full report to `<report path>`: what changed and why, test
   command + real output summary, deviations, concerns.
4. Finish with `worker_done` containing only:

    STATUS: DONE | DONE_WITH_CONCERNS | NEEDS_CONTEXT | BLOCKED
    FILES_CHANGED: <list>
    TEST: <command> → <real summary line incl. counts>
    REPORT: <report path>
    CONCERNS: <none | one line each>

Never claim PASS for a command you did not run. A failing test you could not
fix is DONE_WITH_CONCERNS or BLOCKED, not DONE.
```

## Reviewer (other premium agent)

```markdown
# Review: Task <N> <title>

Role: independent reviewer. READ-ONLY: do not edit, stage, commit, stash,
checkout, reset or delete anything. You may run tests.

## Inputs
- Brief (requirements): <brief path>
- Worker report (REPORTED, unverified): <report path>
- Review package (commits/files/diff): <package path>
- Global constraints: <copied verbatim from the plan/spec>

## Do
1. Spec compliance: each acceptance criterion and the allowed-file list.
2. Quality: correctness bugs, missing edge cases, weakened tests, security.
3. Re-run only what the verdict needs: `<command>`; quote the real result.

## Report with worker_done
    SPEC: PASS | FAIL (<criteria not met>)
    VERDICT: APPROVE | CHANGES_REQUESTED
    FINDINGS:
    - [critical|important|minor] <file:line> <problem> → <expected fix>
    CANNOT_VERIFY: <none | items the diff cannot show>
Only critical/important findings justify CHANGES_REQUESTED. The verdict holds
only for the exact state in the package.
```

## Fix round (send to the same dispatch)

```markdown
Fix round <1|2> for Task <N>. Fix only these findings; brief, acceptance
criteria and allowed files are unchanged:
- <finding, file:line, expected fix>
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
