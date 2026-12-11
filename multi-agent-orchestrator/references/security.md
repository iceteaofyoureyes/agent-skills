# Security: enforced vs prompt-based limits

Status labels: VERIFIED (observed on the author's setup, Orca 1.4.271, 2026-12), INFERRED, PROPOSED.
The harness/role pairings below are historical observations, not role
eligibility restrictions. Any primary harness may fill any assigned role;
this reference does not change its permissions or provider policy.

## What Orca 1.4.271 can configure

Settings → agent permissions (`agentPermissionDefault`, per-agent
`agentPermissionOverrides`). Scope is **per agent, not per role or per
dispatch**: Codex as Lead and Codex as reviewer get the same mode. No per-dispatch
permission flag exists on `worker-start`.

| Choice | Claude Code | Codex (chat) | OpenCode (ACP chat) |
|---|---|---|---|
| `own` | agent's own config | `~/.codex/config.toml` | own `opencode.json` |
| `ask` | `--permission-mode default` | on-request, approvals by user, sandbox read-only | Human answers each request |
| `accept-edits` | `acceptEdits` | — | — |
| `auto` | `--permission-mode auto` (classifier) | on-request, approvals by Codex auto-review, sandbox workspace-write | — |
| `full-access` (current default) | `--dangerously-skip-permissions` | approval never, `danger-full-access` | Orca auto-allows every ACP permission request |

## Observed (VERIFIED)

- Current: `agentPermissionDefault=full-access`, no overrides; Codex rollouts
  show `approval=never sandbox=danger-full-access`; Lead Claude ran in bypass.
- Codex sandbox (`read-only` and `workspace-write`): blocks the Orca socket
  (`orca status` → EPERM), blocks writes outside the worktree, and blocks
  writes to the main repo's `.git/worktrees/<name>` (so `git commit` in a linked
  worktree needs escalation). A sandboxed Codex can only report `worker_done`
  through an approved escalation.
- OpenCode built-in rules: allow everything except `.env` reads (ask), browser
  (deny). No `external_directory` restriction by default. Under Orca
  `full-access`, `ask` becomes allow → `.env` readable by workers unless denied.
- OpenCode honours project `opencode.json` `permission` deny rules
  (`opencode debug agents` shows them); see PoC T2 for runtime enforcement.
- Inherited MCP: OpenCode/Codex workers inherit `codegraph`, `chrome-devtools`
  and the IntelliJ `idea` MCP (terminal commands, SQL on IDE DB connections).
  Claude Lead/reviewer also inherits Chrome attached to the Human's browser
  profile and Supabase connectors. Spec text does not remove these tools.

## Prompt-based vs enforced

| Restriction | Enforced by | Strength |
|---|---|---|
| Allowed files, no requirement changes, report format | spec only | prompt-based; Lead checks with git afterwards |
| Reviewer read-only (any harness under full-access) | spec + Lead post-check HEAD/status | prompt-based |
| Separate worktree per writer | Orca/Git | enforced isolation of working copies, not of the filesystem |
| OpenCode deny rules (`external_directory`, `.env`, `git push`, MCP prefixes) | OpenCode tool layer | enforced for tools; shell commands can still touch paths unless denied by pattern; no OS sandbox |
| Codex sandbox (`auto`/`ask`) | Codex Linux sandbox | OS-enforced |

## Decisions to record per machine/project

Record these as explicit Human decisions (date + scope) in the project's
instructions or your own notes; the skill never changes them:

- Permission mode per agent (`full-access` vs `auto`/`ask`) and any backup of
  the previous config.
- Deny rules for OpenCode sessions in any role (`external_directory`, `.env`/key
  reads, `git push`, destructive git, `sudo`, IDE/browser MCP tools).
- Provider policy per project (`provider_policy` in `.agents/orchestrator.json`).
  Changing a model or provider in Orca never grants a policy.

## Residual risks (accepted with the decisions above)

- **Not an OS sandbox.** OpenCode deny rules act on tools and command patterns. Shell can still
  read files outside the worktree (VERIFIED: `wc -l` on a file outside the worktree succeeded while
  the read tool was denied) and can evade patterns (e.g. `cd x && git push`, scripts, aliases).
- Under `full-access`, a Reviewer role alone creates no sandbox; read-only
  remains prompt-based plus Lead post-check (HEAD unchanged, `git status` clean).
- Lead sessions keep the Human's MCP connectors (Chrome on the Human profile, Supabase, IDE).
- Upstream behind a local model proxy is not observable.
- OpenCode deny rules live in the shared OpenCode config, so they cover both `opencode` and `opencode2` (same binary, config and session DB; VERIFIED 2026-12-03 on `opencode2`: read outside worktree and `git push` rejected at the tool layer).
