"""Chụp snapshot hằng ngày cho một danh sách mã.

Snapshot = tập lời gọi (đa số trúng cache) tạo thành đầu vào của một lượt chạy, ghi trong snapshot_items.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import Engine, text

from harness.timemachine.service import TcbsData

log = logging.getLogger(__name__)

# Mã ngân hàng dùng bộ BCTC riêng của TCBS (…ForBank).
BANKS = frozenset(
    "VCB BID CTG TCB MBB VPB ACB HDB STB TPB VIB SHB LPB MSB OCB EIB SSB NAB BAB KLB VAB ABB BVB PGB SGB NVB VBB"
    .split()
)
INDICES = ("VNINDEX", "VN30")


@dataclass
class SnapshotResult:
    snapshot_id: str
    as_of: date
    ok: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def create_snapshot(
    engine: Engine, as_of: date, run_id: str | None = None, note: str | None = None, sid: str | None = None
) -> str:
    sid = sid or f"snap-{as_of:%Y%m%d}"
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO snapshots (id, as_of, run_id, note) VALUES (:id, :d, :r, :n) "
                 "ON CONFLICT (id) DO NOTHING"),
            {"id": sid, "d": as_of, "r": run_id, "n": note},
        )
    return sid


CANDLE_COUNT = 250


def ticker_requests(ticker: str) -> list[tuple[str, dict]]:
    """Bộ dữ liệu chuẩn (ngoài nến) cho một mã. Thêm tool ở đây khi analyst cần; plan dùng chung danh sách này."""
    kind = "Bank" if ticker in BANKS else "NonBank"
    return [
        ("getVolumeAndForeign", {"ticker": ticker}),
        ("getTickerEventNews", {"ticker": ticker, "page": 0, "size": 20}),
        (f"getFinancialRatioFor{kind}", {"ticker": ticker, "yearly": 0}),
    ]


def collect_ticker(tm: TcbsData, ticker: str) -> None:
    """Bộ dữ liệu chuẩn cho một mã: nến + ticker_requests."""
    tm.get_candles(ticker, "stock", count=CANDLE_COUNT)
    for tool, params in ticker_requests(ticker):
        tm.get(tool, params)


def run_snapshot(tm_factory, engine: Engine, as_of: date, tickers: list[str], workers: int = 4) -> SnapshotResult:
    """tm_factory(snapshot_id) -> TcbsData. Mỗi luồng một TcbsData, dùng chung transport."""
    sid = create_snapshot(engine, as_of)
    res = SnapshotResult(sid, as_of)
    tm = tm_factory(sid)
    for idx in INDICES:
        tm.get_candles(idx, "index", count=CANDLE_COUNT)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(collect_ticker, tm, t): t for t in tickers}
        for f in as_completed(futs):
            t = futs[f]
            try:
                f.result()
                res.ok.append(t)
            except Exception as e:  # một mã lỗi không làm hỏng cả snapshot
                log.warning("snapshot %s lỗi: %s", t, e)
                res.failed[t] = str(e)
    return res
