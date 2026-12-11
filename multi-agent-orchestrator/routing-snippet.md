# Global routing snippet

Distribute through Magpie shared instructions to Claude Code, Codex, OpenCode
and DeepSeek Harness. Keep it short; project rules win.

```markdown
## Multi-agent orchestration — default for coding work in Orca

Lead, Worker, Reviewer and standalone are task/project roles, available on all
four primary harnesses. A dispatched role takes precedence over skill availability.

When ALL of these hold, use the `multi-agent-orchestrator` skill without being asked:
- you run inside Orca (`ORCA_CLI_COMMAND` is set);
- your prompt is NOT an Orca worker dispatch (no Task/Dispatch ID preamble). Dispatched workers and reviewers never orchestrate; they follow their preamble;
- the Human asks for code changes: implement, fix, refactor, write tests, migrate. For larger exploration, use it only when the Human asks for workers.
- the project allows sending its source code to the provider of the configured worker model (recorded in project instructions; if not recorded, ask the Human once and record the answer there).

Do not orchestrate for discussion, business analysis, explanations, reviews of a plan or simple questions.
Do it directly only when the change is trivial: ≤ ~10 changed lines in existing files, no new function/class, no new tests, or the Human says to do it yourself. A new function, new tests or more than one file → delegate to the execution worker configured in the project's `.agents/orchestrator.json`; the Lead owns planning, verification and acceptance. Project `AGENTS.md`/`CLAUDE.md` rules take precedence over this file and over the skill.

Data confidentiality applies to every provider, premium included: never send credentials, secrets, `.env` values, personal or production data to a model.
```
