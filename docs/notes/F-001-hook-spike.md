# F-001: hook PostToolUse khi chạy `claude -p --model haiku` (2026-12-11)

Chạy lại được bằng `scripts/spike/run_hook_spike.sh <thư mục>` (Claude Code 2.1.345). Hook tạm
`scripts/spike/dump_hook.sh` ghi nguyên stdin và `$HARNESS_RUN_ID` ra thư mục đó.

Bằng chứng (`docs/notes/F-001-evidence/`, kiểm tra bằng `python3 docs/notes/F-001-evidence/compare.py`):
- `hook_getTickerOverview.json`: stdin hook thật (bỏ `transcript_path`, `prompt_id`).
- `hook_getTickerOverview.run_id`: giá trị `$HARNESS_RUN_ID` hook đọc được (`spike`).
- `direct_getTickerOverview_FPT.json`: kết quả gọi trực tiếp cùng tool cùng ngày; `compare.py` so khớp sau khi parse.

Kết quả:
- Connector claude.ai chạy được khi không có giao diện; model `claude-haiku-5-5` gọi đúng tool và đúng kiểu tham số
  (`to`, `countBack` là số).
- Hook nhận JSON trên stdin với `hook_event_name`, `tool_name` (`mcp__claude_ai_Tcbs__tcinvest-<tool>`),
  `tool_input` (dict tham số), `tool_response` (**chuỗi** chứa JSON gốc của TCBS), `mcp_server`.
- `tool_response` của `getTickerOverview` FPT trùng khớp với lần gọi trực tiếp cùng ngày trong phiên chat.
- Biến môi trường của tiến trình `claude` (`HARNESS_RUN_ID`) truyền xuống hook.
- Tham số sai (mã không tồn tại, id = -1) TCBS không báo lỗi mà trả `{"result":[]}` hoặc object toàn `null`.
  Lỗi thật của tool theo tài liệu hook đến qua sự kiện `PostToolUseFailure` (trường `error`). Spike thử gây lỗi
  (`countBack:"abc"`) nhưng lời gọi bị chặn trước khi tới tool nên không sinh sự kiện; chưa có payload lỗi thật.
  Ingest xử lý `PostToolUseFailure` theo tài liệu và coi mọi `tool_response` không đọc được JSON là lỗi.

Payload thật: `tests/fixtures/hook_payload_getTickerOverview.json`, `tests/fixtures/hook_payload_getLongTermCandleChart.json`
(bỏ `transcript_path`, `prompt_id`; giữ nguyên `tool_input`/`tool_response`).
