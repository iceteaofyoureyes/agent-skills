# multi-agent-orchestrator — hướng dẫn ngắn

Lead (Claude Code hoặc Codex) nói chuyện với bạn, lập plan, nghiệm thu; worker rẻ hơn (ví dụ
DeepSeek qua `dsh` hoặc OpenCode) viết code qua Orca. Cấu hình theo từng project nằm trong một file
JSON; việc dispatch và kiểm tra do `scripts/orch.py` làm, không gõ tay.

## Cài đặt (một lần mỗi máy)

```text
~/.agents/skills/multi-agent-orchestrator/          # copy thư mục này
~/.claude/skills/multi-agent-orchestrator -> ^      # Claude Code
~/.codex/skills/multi-agent-orchestrator  -> ^      # Codex
~/.claude/CLAUDE.md, ~/.codex/AGENTS.md             # dán khối trong routing-snippet.md
```

Yêu cầu: Orca có CLI `orca`, Python 3.10+, Git, Bash (cho `task-brief`).

## Bật cho một project (một lần mỗi project)

1. `orca repo add --path <project>`.
2. Copy `references/orchestrator.example.json` thành `<project>/.agents/orchestrator.json`, sửa:
   - `roles.worker`: agent, model, effort của worker (ví dụ `dsh`, `magpie/group/deepseek`, `high`);
   - `roles.reviewer`: agent reviewer (để `model: null` nếu dùng mặc định của Orca);
   - `provider_policy`: provider nào được nhận source của project;
   - `isolation`: `in-place` (worker sửa ngay checkout hiện tại, không commit) hoặc `worktree`;
   - `checks`: lệnh build/test/lint mà `verify` sẽ chạy.
3. Kiểm tra (từ thư mục skill do Magpie cài; Linux/Docker dùng `python3`, Windows dùng `py -3`): `<py> scripts/orch.py config`. Trong `checks`, dùng `{python}` thay cho tên interpreter.
4. Thêm `.orch/` (hoặc `workspace_dir` bạn chọn) — script tự tạo `.gitignore` bên trong.

## Dùng hằng ngày

1. Mở Lead **từ Orca** trong workspace của project và giao việc như bình thường.
2. Lead tự chọn mức: việc nhỏ → một spec, một worker; việc vừa/lớn → plan có các mục
   `## Task N: ...`, mỗi task một worker.
3. Mỗi task: `orch.py dispatch` (truyền đúng model/effort, kiểm tra receipt) → worker ghi report →
   `orch.py verify` (file sửa nằm trong phạm vi, không đụng file cấm, test chạy) → Lead đọc diff →
   tối đa 3 vòng sửa → ghi ledger.
4. Bạn chỉ quyết: requirement, merge, push, deploy, secret, quyền. Mọi quyết định nhỏ khác Lead ghi
   vào `.orch/ledger.md` dưới dạng `Ruling: ...` để bạn xem lại.

Muốn tăng effort cho một task: nói với Lead "task này dùng max". Muốn đổi hẳn: sửa
`roles.worker.effort` trong config.

## Vì sao không dùng mặc định trong UI Orca

Orca nhớ model/effort đã chọn trong chat mới, nhưng không đều giữa các agent (ví dụ `dsh` không lưu
effort mặc định, worker chạy với effort rỗng). Ghi vào config và để `orch.py` truyền rõ, rồi đối
chiếu `launch.effective` trong receipt, là cách duy nhất chắc chắn.

## Giới hạn đã biết

- Chỉ chạy khi Lead ở trong Orca; ngoài Orca không có wake.
- Report của worker có thể sai; `verify` và git là nguồn kiểm chứng.
- Provider được kiểm trên receipt, tức sau khi spec đã gửi đi: cập nhật `provider_policy` trước khi
  đổi provider.
- Chế độ `in-place`: hai worker không được sửa cùng file; baseline chỉ chụp file chưa bị git-ignore.
- Quyền Orca theo agent, không theo vai trò; giới hạn trong spec là prompt-based. Xem
  `references/security.md`.

## Nguồn

Vòng task (brief → worker mới → report → review → fix loop → ledger) phỏng theo
[obra/superpowers](https://github.com/obra/superpowers) `subagent-driven-development` (MIT).
Các script gốc nằm nguyên vẹn trong `scripts/vendor/superpowers/` kèm LICENSE.
