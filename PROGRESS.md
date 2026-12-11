# PROGRESS

## 2026-12-11 F-001 spike hook trong `claude -p`
- Đã chạy thật với haiku: hook nhận `tool_input` + `tool_response` (chuỗi JSON gốc) và `HARNESS_RUN_ID`. Chi tiết: docs/notes/F-001-hook-spike.md.
- Fixture payload thật lưu ở tests/fixtures/hook_payload_*.json.
- Quyết định: ingest xử lý cả `PostToolUseFailure` (trường `error`) làm lời gọi lỗi.
- Phần OAuth chưa commit được cất vào `git stash` ("backup: OAuth TCBS ...") trước khi làm F-002.
- Review vòng 1 (NEEDS_WORK): thêm script spike chạy lại được (scripts/spike/), bằng chứng + compare.py trong docs/notes/F-001-evidence/.
- Ruling: chưa có fixture `PostToolUseFailure` thật — không gây được lỗi tool thật qua connector (lỗi tham số bị chặn trước khi gọi, tham số sai thì TCBS trả rỗng chứ không lỗi) — nếu định dạng khác tài liệu thì lỗi tool sẽ bị ingest ghi là lỗi parse thay vì thông báo gốc, không mất dữ liệu đúng.

## 2026-12-11 F-002 bỏ OAuth
- Phần OAuth chưa từng được commit (auth.py, lệnh `harness auth`, tests/test_oauth.py, tests/fake_oauth_mcp.py, cấu hình tcbs_oauth_*/tcbs_token_file, dev-dep httpx) nên "bỏ" = cất vào `git stash` (stash@{0} "backup: OAuth TCBS ..."), cây làm việc trở về bản commit `init`.
- Sửa chú thích trong config.py: transport trực tiếp chỉ dùng khi có token tĩnh; luồng chính qua connector Claude.
- Bằng chứng: `uv run pytest -q` → 18 passed (trước đó 20, giảm 2 test OAuth); `grep -rni 'oauth\|auth login' src README.md .env.example` → không có kết quả.
- Verdict reviewer không được hook SubagentStop ghi lại (thư mục .harness/verdicts không được tạo) nên apply_verdict từ chối; F-001 vẫn passes:false dù 2 reviewer đều PASS. Cần anh xem lại cách chạy reviewer (vd loop.py).

## 2026-12-11 F-003 harness ingest (tool không phải nến)
- Mới: src/harness/timemachine/ingest.py (parse_hook, handle_hook, replay_spool), `TcbsData.record()` trong service.py, lệnh `harness ingest [--replay]`, setting `ingest_spool_file`.
- `record()` dùng lại `_insert_call`, `_normalize`, `_request` của TcbsData nên chuẩn hoá giống hệt `get()`; luôn ghi tcbs_calls kể cả khi cache còn hiệu lực.
- Quyết định: lời gọi lỗi chỉ ghi tcbs_calls (giống `get()`: lỗi không tạo data_requests). HARNESS_SNAPSHOT_ID chưa có trong bảng snapshots thì ingest tự tạo (as_of = phiên dữ liệu hiện tại) để không vướng FK.
- `tool_response` chấp nhận chuỗi JSON (dạng thật), mảng content block `{type,text}` hoặc dict.
- Nến: `record()` hiện chỉ lưu lời gọi gốc (`_record_candles` rỗng), F-004 làm tiếp.
- Bằng chứng: `uv run pytest -q` → 35 passed; smoke `HARNESS_RUN_ID=smoke-f003 uv run harness ingest < tests/fixtures/hook_payload_getTickerOverview.json` → exit 0, 1 dòng tcbs_calls ok trong DB chính; không có HARNESS_RUN_ID → exit 0, không ghi.
- Sau review (PASS, minor): duration_ms lấy đúng từ hook (tham số `ms` của `_insert_call`, hết flaky); CLI cấu hình hỏng thì cất stdin vào spool mặc định và thoát 0; thêm test CLI end-to-end, test cấu hình hỏng, test ratio ngân hàng. `uv run pytest -q` → 38 passed.
- Để sau: payload làm normalizer ném lỗi sẽ nằm mãi trong spool (replay lặp lại); replay không nguyên tử với DB (đã ghi chú trong docstring).
