# PROGRESS

## 2026-12-11 F-001 spike hook trong `claude -p`
- Đã chạy thật với haiku: hook nhận `tool_input` + `tool_response` (chuỗi JSON gốc) và `HARNESS_RUN_ID`. Chi tiết: docs/notes/F-001-hook-spike.md.
- Fixture payload thật lưu ở tests/fixtures/hook_payload_*.json.
- Quyết định: ingest xử lý cả `PostToolUseFailure` (trường `error`) làm lời gọi lỗi.
- Phần OAuth chưa commit được cất vào `git stash` ("backup: OAuth TCBS ...") trước khi làm F-002.
- Review vòng 1 (NEEDS_WORK): thêm script spike chạy lại được (scripts/spike/), bằng chứng + compare.py trong docs/notes/F-001-evidence/.
- Ruling: chưa có fixture `PostToolUseFailure` thật — không gây được lỗi tool thật qua connector (lỗi tham số bị chặn trước khi gọi, tham số sai thì TCBS trả rỗng chứ không lỗi) — nếu định dạng khác tài liệu thì lỗi tool sẽ bị ingest ghi là lỗi parse thay vì thông báo gốc, không mất dữ liệu đúng.
