# vn-invest-harness

Harness đề xuất đầu tư chứng khoán Việt Nam. Bản này là **giai đoạn 1: tầng dữ liệu (`timemachine`)**:
mọi dữ liệu và mọi lần gọi TCBS MCP được lưu vào Postgres, cùng loại dữ liệu của cùng một mã chỉ gọi TCBS một lần
trong khoảng hiệu lực, và mọi lần đọc đều đi qua lớp `as_of` để không lẫn dữ liệu tương lai.

## Chạy

```bash
# Yêu cầu: uv, Docker, Claude Code đã đăng nhập tài khoản claude.ai có connector TCBS
docker compose up -d postgres   # Postgres 16 ở cổng 54320
uv sync                         # tự cài Python 3.13 (.python-version)
uv run harness db upgrade       # tạo schema

# Luồng chính: lấy dữ liệu qua connector TCBS của Claude (xem mục bên dưới)
scripts/daily_ingest.sh                                # một lượt: plan -> claude -p -> hook ghi Postgres
uv run harness plan                                    # lời gọi còn thiếu cho watchlist.txt (JSON)
uv run harness stats                                   # số lần trúng cache / gọi TCBS
uv run harness asof FPT 2026-11-30                     # xem dữ liệu như đang ở ngày đó

# Gọi TCBS trực tiếp: chỉ chạy được nếu có token tĩnh (TCBS_MCP_URL, TCBS_MCP_TOKEN trong .env)
uv run harness tools                                   # kiểm tra kết nối TCBS MCP
uv run harness fetch getVolumeAndForeign -p ticker=FPT # gọi 1 tool qua cache
uv run harness candles FPT --count 20                  # nến, chỉ gọi bù phần thiếu
uv run harness snapshot --tickers FPT,VCB,HPG          # snapshot phiên hiện tại

# Test (Postgres test ở cổng 54330, bị xoá sạch mỗi lần chạy)
docker compose up -d postgres-test
uv run pytest
```

## Lấy dữ liệu qua connector Claude

TCBS không cấp client OAuth cho app tự viết: trang đăng ký client `https://mcp.tcbs.com.vn/tcinvest/register`
trả 403 (tường lửa Cloudflare), nên harness không tự đăng nhập TCBS được. Connector TCBS trong tài khoản claude.ai
thì gọi được, kể cả khi chạy `claude -p` không giao diện. Vì vậy mỗi lượt cron:

1. `harness plan --prompt` tính các lời gọi còn thiếu theo chính sách cache (watchlist + VNINDEX/VN30, cùng bộ dữ
   liệu với `snapshot`), không gọi mạng.
2. `claude -p --model haiku` gọi đúng các tool đó qua connector (chỉ được phép dùng tool `mcp__claude_ai_Tcbs__*`).
3. Hook PostToolUse/PostToolUseFailure trong `scripts/claude-ingest-settings.json` (chỉ nạp qua `--settings` trong
   lượt cron, không ảnh hưởng khi anh chat) chuyển nguyên JSON gốc cho `harness ingest`, ghi vào `tcbs_calls`,
   `data_requests`, các bảng chuẩn hoá và `snapshot_items`. Claude không bao giờ tự chép dữ liệu.
4. Lặp tối đa 3 vòng tới khi plan rỗng (nến cần nhiều bước), rồi `harness run-report` in số lời gọi đã ghi, còn
   thiếu, và lời gọi lệch kế hoạch (model đổi tham số). Thoát 1 nếu vẫn còn thiếu.

```bash
# cron, 17:15 các ngày làm việc (sau giờ chốt dữ liệu 17:00)
15 17 * * 1-5  /đường/dẫn/vn-invest-harness/scripts/daily_ingest.sh >> ~/.local/state/vn-invest-harness/cron.log 2>&1
```

- Danh mục: `watchlist.txt` (mỗi dòng một mã, `#` là chú thích) hoặc biến `WATCHLIST_FILE`.
- Model: `HARNESS_CLAUDE_MODEL` (mặc định `haiku`); số vòng: `HARNESS_MAX_ROUNDS`; log: `HARNESS_LOG_DIR`
  (mặc định `~/.local/state/vn-invest-harness/runs/<run_id>/`, gồm plan từng vòng và output của claude).
- `harness ingest` chỉ ghi khi có `HARNESS_RUN_ID` (script tự đặt) và luôn thoát 0. Postgres tắt thì payload được
  cất vào `~/.local/state/vn-invest-harness/ingest_spool.jsonl`; script (hoặc `harness ingest --replay`) ghi lại sau.
- Nến: ingest suy ra bước init/forward/backward từ `to`/`countBack`; phát hiện giá quá khứ bị điều chỉnh thì không
  gọi lại mà đặt `candle_sync.needs_reload`, vòng plan sau tải lại 250 phiên.
- Mỗi lượt tính vào hạn mức gói Claude của anh.

## Cache: khi nào gọi TCBS

| Loại | Tool | Gọi lại khi |
|---|---|---|
| `DAILY` | khối ngoại, RS, chỉ báo, độ rộng, khuyến nghị, tin, sự kiện… | Sang phiên mới. Trước 17:00 dữ liệu là *tạm*, dùng lại trong 30 phút; sau 17:00 lấy bản chốt một lần |
| `PERIODIC` | BCTC, chỉ số tài chính, cổ tức | Sau 7 ngày; trong mùa BCTC (tháng 1, 3, 4, 7, 10 và đầu tháng kế) sau 1 ngày |
| `STATIC` | hồ sơ công ty, ban lãnh đạo, ngành | Sau 30 ngày (cổ đông lớn: 7 ngày) |
| `IMMUTABLE` | chi tiết tin theo id | Không bao giờ |
| `CANDLES` | `getLongTermCandleChart` | Chỉ gọi phần thiếu: lần đầu 250 phiên, mỗi ngày sau chỉ `countBack` = số phiên mới + 2 phiên chồng |

Chính sách nằm ở `src/harness/timemachine/policies.py`. Tool chưa phân loại mặc định là `DAILY`.
Khóa cache là tên tool + tham số đã sắp xếp, nên thứ tự tham số không ảnh hưởng.
Nhiều luồng cùng xin một dữ liệu thì advisory lock của Postgres đảm bảo chỉ một luồng gọi TCBS.

## Bảng dữ liệu

| Bảng | Nội dung |
|---|---|
| `tcbs_calls` | Mọi lời gọi thật ra TCBS (kể cả lỗi): tool, tham số, phản hồi JSON gốc, hash, thời gian. **Chỉ thêm** (trigger chặn UPDATE/DELETE) |
| `data_requests` | Mọi yêu cầu dữ liệu, trúng cache hay không → đo lượt gọi tiết kiệm |
| `prices_daily`, `candle_sync` | Nến ngày và đoạn đã đồng bộ của mỗi mã |
| `price_revisions` | Giá cũ khi TCBS điều chỉnh giá quá khứ (chia cổ tức…) |
| `foreign_flow_daily` | Khối ngoại và RS theo ngày |
| `financial_periods`, `financial_period_revisions` | BCTC/chỉ số theo kỳ, có `knowledge_date`; bản cũ khi số liệu bị sửa |
| `ticker_events` | Sự kiện, tin, giao dịch nội bộ, khuyến nghị CTCK, cổ tức; có `event_date` để lọc `as_of` |
| `snapshots`, `snapshot_items` | Snapshot của một lượt chạy = tập lời gọi đã dùng |

### Chống rò rỉ dữ liệu tương lai

- `AsOfReader(as_of)` chỉ trả dữ liệu có ngày `<= as_of`.
- BCTC: `knowledge_date` = ngày harness thấy kỳ đó lần đầu khi đang theo dõi; nếu thấy lúc nạp lịch sử thì
  = hết kỳ + `REPORT_LAG_DAYS` (45 ngày).
- Tool theo phiên mà không có bản lưu đúng ngày `as_of` thì trả `None` (lượt chạy quá khứ tự tắt tool đó).
- `AsOfReader.check()` dò mọi chuỗi ngày trong payload; thấy ngày > `as_of` thì ném `LookAheadError`
  (trừ các trường vốn chỉ tương lai như `exerDate`, `regFinalDate`).

## Cấu trúc

```
src/harness/
  config.py, db.py, cli.py
  timemachine/
    transport.py   # MCP client (streamable HTTP), giới hạn tần suất; FakeTransport cho test
    policies.py    # chính sách cache từng tool
    service.py     # TcbsData: cache, ghi log, chuẩn hoá, nến gọi bù
    normalize.py   # JSON TCBS -> dòng chuẩn hoá; dò ngày tương lai
    asof.py        # AsOfReader
    snapshot.py    # bộ dữ liệu chuẩn mỗi mã, chạy song song
    plan.py        # lời gọi còn thiếu cho lượt cron qua Claude, prompt cho claude -p
    ingest.py      # nhận payload hook PostToolUse, ghi Postgres, spool khi DB lỗi
    report.py      # báo cáo lượt cron
    clock.py       # giờ VN, phiên dữ liệu, mùa BCTC
scripts/
  daily_ingest.sh               # lượt cron qua connector Claude
  claude-ingest-settings.json   # hook PostToolUse -> harness ingest (nạp bằng --settings)
  spike/                        # spike F-001 (kiểm chứng hook trong claude -p)
migrations/        # Alembic
tests/             # pytest với Postgres thật; fake_claude.py thay claude khi test script
```

## Tiếp theo (theo lộ trình)

`universe` → `broker_sim` → `portfolio` → `ledger` → `scorer` và mốc 1/N, rồi mới tới `agents`.
