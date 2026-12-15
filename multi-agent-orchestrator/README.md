# multi-agent-orchestrator — hướng dẫn ngắn

Claude Code, Codex, OpenCode và DeepSeek Harness đều có thể làm Lead, Worker,
Reviewer hoặc coding agent độc lập. Vai trò theo task và cấu hình project;
model/routing mặc định không đổi. Lead lập plan và nghiệm thu, Worker thực thi
trong phạm vi, Reviewer chỉ đọc. Có skill không có nghĩa là tự kích hoạt nó.
Cấu hình theo từng project nằm trong một file
JSON; việc dispatch và kiểm tra do `scripts/orch.py` làm, không gõ tay.

## Cài đặt (một lần mỗi máy)

Magpie quản lý một bản portable trong Library và phân phối qua Skill Router
cho các harness có khả năng đọc skill. Không thêm skill manager hoặc folder
source phụ thuộc máy. Đưa `routing-snippet.md` vào shared instructions khi phù hợp;
giữ nguyên các skill do Orca quản lý.

V1.2: `references/harness-assignments.json` giữ baseline **43** skill professional
portable (V1.2 common; Library tổng **72** skill), các ngoại lệ explicit-only/native
và loại trừ Hermes, không có danh sách harness nhận skill. Sau khi onboard
harness mới, chạy từ thư mục skill:

```text
<py> scripts/reconcile-skills.py          # xem thay đổi, không ghi assignment
<py> scripts/reconcile-skills.py --apply  # chỉ sau khi diff được Human authorization
```

Mọi thay đổi assignment của Magpie — thêm, bỏ, re-expose hay `--apply` — đều cần
Human authorization. Một thay đổi chính xác đã được Human cho phép có thể tiếp
tục, nhưng Lead, contract hay bản thân skill không tạo quyền authorization.

Lệnh đọc inventory và capability skill từ API native của Magpie, không dùng
danh sách Orca để quyết định capability skill. Mỗi lần chạy dùng một tiến trình
`magpie web` local tạm thời rồi đóng; không có daemon, lịch chạy hoặc key gateway
mới. Giữ assignment có sẵn, bỏ qua agent hidden/remote/unavailable và các ngoại
lệ trong policy (`excluded_agents`, `excluded_assignments`). Harness mới tương
thích nhận baseline ở lần chạy tiếp theo, không cần sửa source, policy hay KB.
Đây là **command-driven reconciliation**, không phải automatic inheritance.
Nút All của Magpie 0.1.5998 chỉ ghi danh sách agent hiện có.

Giữ **26** skill unassigned, `magpie-setup` explicit-only, các flag explicit-only,
skill native/project khác và loại trừ Hermes như cũ. Không tự đổi model, provider,
permission hay GitHub Sync.

Session PO/BA độc lập dùng native Magpie skill discovery sẵn có; MAO dành cho
task contract trong orchestration. Native Magpie Skill Router giữ nguyên — không
thêm router thứ hai, wrapper, custom skill hay quy tắc load bắt buộc toàn cục.

Yêu cầu: Orca có CLI `orca`, Python 3.10+, Git, Bash (cho `task-brief`).

## V1.2 baseline đã được Human chấp nhận (PR chờ review)

`references/harness-assignments.json` là policy **V1.2** đã được chấp nhận: đúng **43
skill portable**, `version: "1.2"`, `excluded_agents: ["hermes"]`,
`excluded_assignments: {}`, không có danh sách harness tích cực. Sáu leaf
import (`product-strategy`, `competitor-analysis`, `opportunity-solution-tree`,
`prioritization-frameworks`, `outcome-roadmap`, `north-star-metric`) chia sẻ
nguồn `phuryn/pm-skills@9af7bfd0bc47fdad43c2eaa7a43cd13918e7aaef`;
`to-spec` và `to-tickets` là hai manual exposure explicit-only; bốn skill
`diagnosing-bugs`, `tdd`, `grill-me`, `grill-with-docs` vẫn unassigned trong
Library. Các lựa chọn thay thế chỉ được contract yêu cầu sau khi được re-expose
tường minh qua Magpie; `implement`, `implement-spec`, `ask-matt` không active
sẽ cần re-expose skill tùy chọn khi được chọn tường minh.

Assignment của Magpie là phân phối skill cho harness, không phải kích hoạt
trong session: có assignment không có nghĩa là REQUIRED. Native reconcile
(`reconcile-skills.py`) không import skill, không kích hoạt skill
fully-unassigned và không xóa assignment. Human cho phép native GitHub Sync chỉ
Skill Library và skill assignments; provider/model/auth/gateway/MCP/permission và
các settings khác nằm ngoài phạm vi. Không bật automatic sync hoặc merge PR tự động.
Commit và kết quả publish chính xác được ghi trong PR; các máy khác **UNKNOWN**.

Runtime acceptance là **PARTIAL, được Human chấp nhận**. Linux giữ native Skill
Router ON, default Links, shared placement OFF; riêng OpenCode V2.5.1 dùng native
Copies. Đây là distribution settings local-only, không giả định Sync chuyển chúng.
**OpenCode Known Limitation:** skill bodies load được, nhưng supporting-reference
Read vẫn bị permission hiện có chặn. Human chấp nhận và defer giới hạn này; không
đổi permission hay thử distribution khác. Codex/Pi runtime checks cũng deferred.
Compatibility improvements được defer riêng; không tuyên bố full runtime acceptance.

### Onboard Windows và máy khác

1. Kiểm tra Magpie version, đúng private native sync destination và snapshot local.
2. Trong native Sync form, chọn Library/Skills; tắt Providers, Settings, Profiles,
   Agents' models, MCP, Memory, Usage, Sign-ins và Agents' settings. Preview trước
   **Save and sync**; chỉ tiếp tục nếu Library chỉ có skill changes đã được duyệt,
   không có local/remote conflict hay thay đổi instructions/hooks/plugins ngoài scope.
3. Preview phải là pull baseline đã publish; không dùng full Restore hoặc đẩy local
   Library cũ đè remote. Giữ nguyên mọi machine-specific settings và automatic sync OFF.
4. Chạy reconcile dry-run ở trên rồi apply diff baseline 43 trong phạm vi Human cho
   phép; giữ exceptions, Hermes exclusion và explicit-only flags. Native sync không
   tự cấp baseline cho một harness vừa onboard.
5. Kiểm tra router/placement local; dùng native OpenCode Copies chỉ khi runtime local
   cần. Không giả định Linux override được chuyển sang Windows qua Sync.
6. Verify 72 entries, exact content/assets/pins, common 43 cho eligible harnesses,
   discovery, explicit-only/on-demand/NONE và runtime behavior phù hợp. Ghi kết quả
   PARTIAL/DEFERRED thật; không suy ra acceptance của máy khác từ Linux.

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
