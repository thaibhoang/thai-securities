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

## 2026-12-11 F-004 ingest nến
- `TcbsData._record_candles` suy ra bước từ `to`/`countBack` và candle_sync: chưa có hoặc đang cần tải lại (to >= synced_to) → init; to >= synced_to và có chồng lên đoạn cũ → forward; không chồng → init (đoạn mới, không giả định liên tục); to < synced_from → backward; nằm trong đoạn → chỉ cập nhật giá (patch).
- Tách `_apply_candles` khỏi `_candle_fetch` để đường gọi trực tiếp và đường ingest dùng chung phần cập nhật prices_daily/candle_sync/price_revisions.
- Migration 0002: `candle_sync.needs_reload`. Ingest forward phát hiện điều chỉnh giá → ghi price_revisions + đặt cờ, không gọi lại; `_candle_action` thấy cờ → init 250 (plan F-005 sẽ dùng); init xoá cờ.
- Nến: khoá advisory và data_requests theo `getLongTermCandleChart|<mã>` giống get_candles (sửa nhận xét review F-003).
- Bằng chứng: `uv run pytest -q` → 47 passed; smoke ingest fixture nến thật FPT (3 phiên) vào DB chính → candle_sync + 3 dòng prices_daily.
- Sau review (PASS, minor): mã đang `needs_reload` chỉ được coi là tải lại khi countBack >= 250 hoặc đã chạm phiên đầu; lời gọi ngắn giữ nguyên cờ. Thêm test cho trường hợp này và nhánh patch. `uv run pytest -q` → 49 passed.
- Để sau: backward chưa kiểm tra khoảng trống giữa bar mới nhất trả về và synced_from (plan luôn sinh lời gọi backward liền kề nên rủi ro thấp).
- Evaluator NEEDS_WORK [blocking]: backward không liền đoạn vẫn nới synced_from → get_candles trả dữ liệu thủng. Sửa: chỉ coi là backward khi không còn ngày làm việc nào giữa `to` và synced_from (TCBS trả n phiên mới nhất <= to); ngược lại chỉ cập nhật giá. Red-green: bỏ sửa → test_backward_with_gap_does_not_extend_range FAIL; khôi phục → 51 passed. Thêm test với fixture nến hook thật.
- Sau review vòng 2 (PASS): lời gọi ngắn không chồng khi đang needs_reload vẫn giữ cờ (test_short_gap_call_keeps_reload_flag). 52 passed.
- Evaluator vòng 2 NEEDS_WORK [blocking]: phản hồi nến rỗng khi đang needs_reload bị coi là tải lại (xoá cờ, history_complete=True). Sửa: `full` yêu cầu có bar. Red-green: bỏ sửa → test_empty_response_keeps_reload_flag_and_range FAIL; khôi phục → 53 passed.
- Để sau: tham số nến hỏng (thiếu to/countBack) làm record ném lỗi → lời gọi bị rollback và nằm mãi trong spool; patch phát hiện giá đổi nhưng không đặt needs_reload.

## 2026-12-11 F-005 harness plan
- Mới: src/harness/timemachine/plan.py (`read_watchlist`, `build_plan`, `render_prompt`), `TcbsData.is_fresh` và `TcbsData.next_candle_call` (chỉ đọc, dùng chung `_valid`/`_candle_action` với đường gọi trực tiếp), `candle_params()`, lệnh `harness plan [--watchlist] [--prompt] [--count]`, setting `watchlist_file`, file watchlist.txt mẫu (FPT, VCB, HPG).
- Tách `snapshot.ticker_requests()` để snapshot và plan dùng chung một bộ dữ liệu.
- Nến cần nhiều bước (count > 250) thì mỗi vòng plan chỉ trả một bước; script lặp vòng (AC10). Mã có needs_reload → init 250 (kiểm tra AC8 phần plan).
- Bằng chứng: `uv run pytest -q` → 62 passed; `uv run harness plan` trên DB chính → 14 lời gọi cho 3 mã (FPT backward 248 vì smoke F-004 đã có 3 phiên).

## 2026-12-11 F-006 hook + script cron + README
- Hook đặt trong scripts/claude-ingest-settings.json, nạp bằng `claude -p --settings` (Ruling: spec ghi `.claude/settings.json` — đó là protected path của thai-harness và anh chọn hook chỉ cho lượt cron — nếu sai thì chỉ cần chép khối hooks sang .claude/settings.json). Đã sửa spec.
- scripts/daily_ingest.sh: run_id cron-<thời gian>, snapshot `harness snapshot-id`, replay spool, tối đa HARNESS_MAX_ROUNDS vòng plan → claude -p (haiku, chỉ tool TCBS), replay, `harness run-report` (thoát 1 nếu còn thiếu).
- Lệnh mới: `harness snapshot-id`, `harness run-report`, `harness plan --save`; plan báo lỗi gọn khi thiếu watchlist; HOOK_TOOL_PREFIX chỉ định nghĩa ở ingest.py (nhận xét review F-005).
- tests/fake_claude.py + tests/test_daily_ingest.py chạy trọn script với claude giả. Sự cố: bản đầu script đặt ~/.local/bin lên ĐẦU PATH nên test chạy claude THẬT (haiku, TCBS thật, ghi vào DB test) — kết quả đúng (6 lời gọi, plan rỗng) nhưng tốn hạn mức. Sửa: thêm vào cuối PATH, và test kiểm tra log mọi vòng phải có dấu "FAKE-CLAUDE DONE".
- Bằng chứng: `uv run pytest -q` → 66 passed. Chạy thật `scripts/daily_ingest.sh` trên DB chính (watchlist FPT, VCB, HPG): vòng 1 14 lời gọi, vòng 2 0; "đã ghi 14 lời gọi ok, 0 lỗi; còn thiếu 0; lệch kế hoạch 0"; 38 giây; `harness plan` sau đó `[]`; candle_sync 5 mã tới 2026-12-11; 14 snapshot_items cho snap-20261211.
