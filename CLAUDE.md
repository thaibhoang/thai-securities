# vn-invest-harness

Harness đề xuất đầu tư chứng khoán Việt Nam; giai đoạn 1 là tầng dữ liệu TCBS (`timemachine`) trên Postgres.

## Map
- Cách chạy, cache, bảng dữ liệu: README.md
- Architecture: docs/ARCHITECTURE.md
- Specs: docs/specs/
- Features and status: features.json (passes is set only by the harness)
- Session log: PROGRESS.md

## Commands
- Run: `docker compose up -d postgres && uv run harness db upgrade && scripts/daily_ingest.sh`
- Test: `docker compose up -d postgres-test && uv run pytest`
- Lint/format: run automatically by hooks after each edit

## Workflow (thai-harness)
- New work: `/thai-harness:spec <idea>` then `/thai-harness:feature`
- One feature per session; tests first; evidence before claiming done
- Review: `/thai-harness:review <id>`; bug fixes also `/thai-harness:red-green-check`
- `tests/**` bị khoá: test sai thì dừng và báo anh, không tự sửa.

## Project rules
- Dữ liệu TCBS lấy qua connector Claude (`claude -p` + hook `harness ingest`); app không tự đăng nhập TCBS được.
- Không tự chạy `scripts/daily_ingest.sh` hay `claude -p` thật trong test: dùng `tests/fake_claude.py` (tốn hạn mức, gọi TCBS thật).
- Mọi ghi dữ liệu TCBS đi qua `TcbsData`; `tcbs_calls` chỉ thêm.
- Trả lời anh bằng tiếng Việt.
