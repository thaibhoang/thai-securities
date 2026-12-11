# Architecture

Bản đồ ngắn của hệ thống cho người và agent. Giữ cho đúng; drift report sẽ kiểm tra.

## Layout
- `src/harness/`: package Python (`config.py` đọc `.env`/biến môi trường, `db.py` engine SQLAlchemy, `cli.py` lệnh `harness`).
- `src/harness/timemachine/`: tầng dữ liệu TCBS.
  - `service.py`: `TcbsData` là cổng duy nhất ghi dữ liệu TCBS: cache theo `policies.py`, log `tcbs_calls`,
    chuẩn hoá (`normalize.py`), nến gọi bù, `record()` cho lời gọi đến từ connector Claude.
  - `ingest.py`: nhận payload hook PostToolUse của `claude -p`, gọi `TcbsData.record`, spool khi DB lỗi.
  - `plan.py`: lời gọi còn thiếu (chỉ đọc) và prompt cho `claude -p`; `report.py`: báo cáo lượt cron.
  - `snapshot.py`: bộ dữ liệu chuẩn mỗi mã (`ticker_requests`), snapshot; `asof.py`: đọc theo ngày, chống look-ahead.
  - `transport.py`: MCP client gọi TCBS trực tiếp (chỉ khi có token tĩnh) và `FakeTransport` cho test.
- `scripts/daily_ingest.sh` + `scripts/claude-ingest-settings.json`: lượt cron qua connector Claude.
- `migrations/`: Alembic. `tests/`: pytest trên Postgres thật; `tests/fake_claude.py` thay `claude` khi test script.

## Entry points
- CLI `harness` (`src/harness/cli.py`): `db upgrade`, `plan`, `ingest [--replay]`, `run-report`, `snapshot-id`,
  `stats`, `asof`; `tools`/`fetch`/`candles`/`snapshot` gọi TCBS trực tiếp (cần token tĩnh).
- Cron: `scripts/daily_ingest.sh` (plan → `claude -p --model haiku` → hook `harness ingest`).

## Data
- Postgres 16 (docker compose: `postgres` cổng 54320, `postgres-test` cổng 54330).
- Bảng: `tcbs_calls` (chỉ thêm), `data_requests`, `prices_daily`, `candle_sync` (+ `needs_reload`), `price_revisions`,
  `foreign_flow_daily`, `financial_periods`(+`_revisions`), `ticker_events`, `snapshots`, `snapshot_items`.
- API ngoài: TCBS MCP `https://mcp.tcbs.com.vn/mcp/tcinvest`. App không tự đăng nhập được (đăng ký client OAuth bị 403);
  luồng chính đi qua connector TCBS trong tài khoản claude.ai.
- File ngoài repo: spool `~/.local/state/vn-invest-harness/ingest_spool.jsonl`, log lượt cron `~/.local/state/vn-invest-harness/runs/`.

## Run and test
- Run: `docker compose up -d postgres && uv run harness db upgrade && scripts/daily_ingest.sh`
- Test: `docker compose up -d postgres-test && uv run pytest`

## Boundaries and rules
- Mọi ghi dữ liệu TCBS đi qua `TcbsData` (`get`/`get_candles`/`record`); không INSERT thẳng vào bảng TCBS ở chỗ khác.
- `tcbs_calls` chỉ thêm (trigger chặn UPDATE/DELETE).
- Claude không bao giờ chép dữ liệu TCBS bằng chữ: dữ liệu đi từ hook vào `harness ingest`.
- `harness ingest` luôn thoát 0 và không được làm hỏng lượt chạy của Claude.
- `plan` chỉ đọc DB, không gọi mạng.
