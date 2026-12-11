# Lấy dữ liệu TCBS qua connector Claude (`claude -p` + hook ghi Postgres)

Status: approved
Owner: Thái
Related: TCBS chặn đăng ký client OAuth của app (403 Cloudflare ở `https://mcp.tcbs.com.vn/tcinvest/register`, 2026-12-11)

## Goal
App không tự gọi được TCBS MCP. Connector TCBS trong tài khoản claude.ai của anh thì gọi được, kể cả khi chạy
`claude -p` không giao diện. Mỗi ngày cron chạy `claude -p` (model rẻ) gọi đúng những tool còn thiếu; một
PostToolUse hook chuyển nguyên kết quả gốc vào `harness ingest`, ghi vào Postgres qua logic cache/chuẩn hoá sẵn có.
Claude chỉ gọi tool, không bao giờ tự chép hay tự ghi dữ liệu.

## Scope
- In:
  - Kiểm chứng (spike) hook nhận đủ `tool_input` + `tool_response` gốc và biến môi trường khi chạy `claude -p --model haiku`.
  - `harness plan`: in danh sách lời gọi còn thiếu (JSON) cho các mã trong `watchlist.txt` + VNINDEX/VN30,
    cùng bộ dữ liệu với `collect_ticker` (`src/harness/timemachine/snapshot.py:46`), theo `policies.py`.
  - `harness ingest`: đọc JSON của hook từ stdin, ghi `tcbs_calls`, `data_requests`, các bảng chuẩn hoá, `snapshot_items`.
  - Nến: ingest cập nhật `candle_sync`; phát hiện điều chỉnh giá thì đánh dấu để lượt plan sau tải lại 250 phiên.
  - Hook trong `scripts/claude-ingest-settings.json`, chỉ nạp qua `claude -p --settings` của lượt cron (đổi so với bản
    đầu ghi `.claude/settings.json`: file đó là đường dẫn được bảo vệ, và hook chỉ cần cho lượt cron);
    script cron `scripts/daily_ingest.sh`; README.
  - Bỏ phần OAuth (auth.py, lệnh `harness auth`, test OAuth, cấu hình OAuth).
- Out (không làm):
  - Ghi các lần gọi TCBS khi anh chat bình thường (chỉ ghi lượt cron, nhận biết qua `HARNESS_RUN_ID`).
  - Chạy trên cloud (`/schedule`): không tới được Postgres local.
  - Bộ dữ liệu rộng hơn snapshot hiện tại.
  - Để Claude phân tích/đề xuất trong lượt cron.

## Acceptance criteria
- AC1: Chạy `claude -p --model haiku` gọi một tool `mcp__claude_ai_Tcbs__tcinvest-*` với `HARNESS_RUN_ID` được đặt,
  thì hook nhận được tên tool, `tool_input` và `tool_response` chứa đúng JSON TCBS trả (so khớp byte sau khi parse
  với lần gọi trực tiếp), và đọc được `HARNESS_RUN_ID`. Payload thật được lưu làm fixture cho test.
- AC2: Sau khi bỏ OAuth, không còn `auth.py`, lệnh `harness auth *`, test/fixture OAuth, cấu hình `tcbs_oauth_*`/
  `tcbs_token_file`; `uv run pytest` xanh; README không còn hướng dẫn `auth login`.
- AC3: Given payload hook của một tool không phải nến và `HARNESS_RUN_ID` có giá trị, when `harness ingest` chạy,
  then có đúng 1 dòng mới trong `tcbs_calls` (status `ok`, `params` = `tool_input`, `response` = JSON gốc, `run_id`),
  1 dòng `data_requests` (`hit=false`), dữ liệu chuẩn hoá giống hệt khi đi qua `TcbsData.get` với cùng payload.
- AC4: Payload có `HARNESS_SNAPSHOT_ID` thì thêm/cập nhật `snapshot_items` như `TcbsData._request`.
- AC5: Tool TCBS trả lỗi (tool_response báo lỗi hoặc không phải JSON) thì ghi `tcbs_calls` status `error` kèm thông báo,
  không chuẩn hoá gì.
- AC6: Không có `HARNESS_RUN_ID`, hoặc tool không thuộc TCBS, thì ingest không ghi gì và thoát 0.
- AC7: Không kết nối được Postgres thì ingest ghi nguyên payload vào file spool (jsonl) và thoát 0;
  `harness ingest --replay` ghi lại các payload đó đúng một lần rồi xoá khỏi spool.
- AC8: Nến: ingest `getLongTermCandleChart` upsert `prices_daily`, cập nhật `candle_sync` (init/forward/backward suy ra
  từ `to`, `countBack` và trạng thái hiện tại), lưu `price_revisions` khi giá cũ đổi. Phát hiện điều chỉnh giá ở lượt
  forward thì không tự gọi lại mà đánh dấu mã cần tải lại; `harness plan` lượt sau trả lời gọi 250 phiên cho mã đó.
- AC9: `harness plan` với đồng hồ cố định trả đúng các lời gọi còn thiếu: dữ liệu còn hiệu lực trong cache thì không
  xuất hiện; nến trả đúng một bước (`init`/`forward`/`backward`) với `to`, `countBack` cụ thể; mã ngân hàng dùng
  `getFinancialRatioForBank`. Plan không gọi mạng.
- AC10: Chạy ingest cho mọi lời gọi trong plan rồi chạy lại plan thì plan rỗng (trừ nến cần nhiều bước, giảm dần).
- AC11: `scripts/daily_ingest.sh`: đặt `HARNESS_RUN_ID`/`HARNESS_SNAPSHOT_ID`, lặp tối đa 3 vòng plan → `claude -p
  --model haiku --allowedTools "mcp__claude_ai_Tcbs__*"` (chỉ cho tool TCBS) cho tới khi plan rỗng; cuối cùng in số lời
  gọi đã ghi, số lời gọi còn thiếu, và các lời gọi Claude làm nhưng không có trong plan (tham số sai lệch). Thoát khác 0
  nếu plan vẫn còn sau vòng 3.

## Constraints
- Python 3.13, uv, Postgres hiện có; không đổi schema bảng nếu không cần (đánh dấu tải lại nến được thêm migration).
- `tcbs_calls` chỉ thêm: ingest không bao giờ UPDATE/DELETE.
- Ingest tái dùng `TcbsData` (cache key, `_insert_call`, `_normalize`, `_upsert_bars`), không viết lại logic chuẩn hoá.
- Hook không bao giờ làm hỏng lượt chạy của Claude: mọi lỗi đều thoát 0, ghi log + spool.
- Model mặc định của script: `haiku`, cho phép đổi bằng biến `HARNESS_CLAUDE_MODEL`.
- Không đọc `.env` trong hook ngoài cấu hình app (`Settings`).

## Verify
- Commands: `uv run pytest`; `uv run harness plan`; `echo '<payload>' | HARNESS_RUN_ID=t uv run harness ingest`.
- Manual (cần anh, dùng hạn mức Claude): chạy spike F-001; chạy `scripts/daily_ingest.sh` với watchlist 2 mã,
  rồi `uv run harness stats` và `uv run harness plan` (phải rỗng).

## Notes
- Tên tool trong hook: `mcp__claude_ai_Tcbs__tcinvest-<tool>`; bỏ tiền tố để ra tên trong `policies.py`.
- Lời gọi thật vẫn được ghi kể cả khi cache còn hiệu lực (mọi lời gọi thật đều vào `tcbs_calls`).
- Model rẻ có thể đổi kiểu tham số (vd `"0"` thay `0`) làm lệch cache key; AC11 phát hiện qua plan lượt sau.
- Rủi ro chính: định dạng `tool_response` của MCP tool trong hook (chuỗi hay mảng content). F-001 chốt trước khi làm ingest.
- Code liên quan: `src/harness/timemachine/service.py`, `snapshot.py`, `policies.py`, `cli.py`.
