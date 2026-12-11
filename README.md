# vn-invest-harness

Harness đề xuất đầu tư chứng khoán Việt Nam. Bản này là **giai đoạn 1: tầng dữ liệu (`timemachine`)**:
mọi dữ liệu và mọi lần gọi TCBS MCP được lưu vào Postgres, cùng loại dữ liệu của cùng một mã chỉ gọi TCBS một lần
trong khoảng hiệu lực, và mọi lần đọc đều đi qua lớp `as_of` để không lẫn dữ liệu tương lai.

## Chạy

```bash
# Yêu cầu: uv, Docker
cp .env.example .env            # điền TCBS_MCP_URL, TCBS_MCP_TOKEN
docker compose up -d postgres   # Postgres 16 ở cổng 54320
uv sync                         # tự cài Python 3.13 (.python-version)
uv run harness db upgrade       # tạo schema

uv run harness tools                                   # kiểm tra kết nối TCBS MCP
uv run harness fetch getVolumeAndForeign -p ticker=FPT # gọi 1 tool qua cache
uv run harness candles FPT --count 20                  # nến, chỉ gọi bù phần thiếu
uv run harness snapshot --tickers FPT,VCB,HPG          # snapshot phiên hiện tại
uv run harness stats                                   # số lần trúng cache / gọi TCBS
uv run harness asof FPT 2026-11-30                     # xem dữ liệu như đang ở ngày đó

# Test (Postgres test ở cổng 54330, bị xoá sạch mỗi lần chạy)
docker compose up -d postgres-test
uv run pytest
```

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
    clock.py       # giờ VN, phiên dữ liệu, mùa BCTC
migrations/        # Alembic
tests/             # pytest với Postgres thật
```

## Tiếp theo (theo lộ trình)

`universe` → `broker_sim` → `portfolio` → `ledger` → `scorer` và mốc 1/N, rồi mới tới `agents`.
