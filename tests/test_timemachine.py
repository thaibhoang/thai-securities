import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from conftest import FakeMarket, load
from harness.timemachine import AsOfReader, FakeTransport, LookAheadError, TcbsData
from harness.timemachine.snapshot import run_snapshot


@pytest.fixture
def market(clock):
    m = FakeMarket()
    m.today = clock().date()
    return m


@pytest.fixture
def transport(market):
    return FakeTransport(market.handler)


@pytest.fixture
def tm(engine, transport, settings, clock):
    return TcbsData(engine, transport, settings, run_id="test", clock=clock)


def n_calls(transport, tool=None):
    return sum(1 for t, _ in transport.calls if tool is None or t == tool)


# ---------------------------------------------------------------- cache DAILY


def test_daily_called_once_per_final_session(tm, transport, clock):
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    clock.advance(hours=3)
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 1
    # Mã khác là dữ liệu khác
    tm.get("getVolumeAndForeign", {"ticker": "VNM"})
    assert n_calls(transport) == 2
    # Phiên sau thì gọi lại
    clock.set(date(2026, 12, 14))
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 3


def test_daily_provisional_ttl_then_final(tm, transport, clock):
    clock.set(date(2026, 12, 11), 10, 0)  # trong phiên -> tạm
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    clock.advance(minutes=10)
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 1
    clock.advance(minutes=40)  # quá TTL tạm
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 2
    clock.set(date(2026, 12, 11), 17, 30)  # sau giờ chốt: phải lấy bản chốt
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    clock.set(date(2026, 12, 11), 20, 0)
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 3


def test_weekend_uses_friday_session(tm, transport, clock):
    clock.set(date(2026, 12, 12), 10)  # thứ Bảy
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    clock.set(date(2026, 12, 13), 22)  # Chủ nhật
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    assert n_calls(transport) == 1


def test_param_order_does_not_matter(tm, transport):
    tm.get("getTickerEventNews", {"ticker": "FPT", "page": 0, "size": 20})
    tm.get("getTickerEventNews", {"size": 20, "page": 0, "ticker": "FPT"})
    assert n_calls(transport) == 1


def test_concurrent_requests_make_one_call(tm, transport):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: tm.get("getVolumeAndForeign", {"ticker": "FPT"}), range(16)))
    assert n_calls(transport) == 1


def test_errors_are_logged_and_not_cached(engine, settings, clock):
    def boom(tool, params):
        raise RuntimeError("TCBS 503")

    t = FakeTransport(boom)
    tm = TcbsData(engine, t, settings, clock=clock)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM tcbs_calls WHERE status='error'")).scalar() == 2


def test_calls_are_append_only(tm, engine):
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    with pytest.raises(DBAPIError, match="append-only"):
        with engine.begin() as c:
            c.execute(text("UPDATE tcbs_calls SET tool='x'"))


# ---------------------------------------------------------------- PERIODIC + BCTC


def test_periodic_ttl_outside_and_inside_season(tm, transport, clock):
    p = {"ticker": "FPT", "yearly": 0}
    tm.get("getFinancialRatioForNonBank", p)
    clock.advance(days=5)
    tm.get("getFinancialRatioForNonBank", p)
    assert n_calls(transport) == 1  # tháng 12: ngoài mùa, TTL 7 ngày
    clock.set(date(2027, 1, 20))
    tm.get("getFinancialRatioForNonBank", p)
    clock.set(date(2027, 1, 21, ), 19)
    tm.get("getFinancialRatioForNonBank", p)
    assert n_calls(transport) == 3  # tháng 1: trong mùa BCTC, TTL 1 ngày


def test_financial_knowledge_date(tm, engine, market, clock):
    tm.get("getFinancialRatioForNonBank", {"ticker": "FPT", "yearly": 0})
    with engine.connect() as c:
        rows = {r.quarter: r for r in c.execute(text("SELECT * FROM financial_periods ORDER BY quarter"))}
    assert all(r.backfilled for r in rows.values())
    assert rows[3].knowledge_date == date(2026, 9, 30) + timedelta(days=45)

    # Quý 4 xuất hiện khi đang theo dõi -> ngày biết là ngày thấy; Q3 bị sửa -> lưu bản cũ
    payload = load("ratio_FPT.json")
    payload["result"][0]["earningPerShare"] = 5460
    payload["result"].insert(0, {"ticker": "FPT", "quarter": 4, "year": 2026, "earningPerShare": 5600})
    old_handler = tm.transport._handler
    tm.transport._handler = lambda t, p: payload if t.startswith("getFinancialRatio") else old_handler(t, p)
    clock.set(date(2027, 1, 28))
    tm.get("getFinancialRatioForNonBank", {"ticker": "FPT", "yearly": 0})
    with engine.connect() as c:
        q4 = c.execute(text("SELECT backfilled, knowledge_date FROM financial_periods WHERE quarter=4")).one()
        revs = c.execute(text("SELECT old_data FROM financial_period_revisions")).all()
    assert q4 == (False, date(2027, 1, 28))
    assert len(revs) == 1 and revs[0].old_data["earningPerShare"] == 5455

    r = AsOfReader(engine, date(2027, 1, 27))
    assert [f["quarter"] for f in r.financials("FPT", "getFinancialRatioForNonBank")] == [3, 2, 1]
    r = AsOfReader(engine, date(2027, 1, 28))
    assert r.financials("FPT", "getFinancialRatioForNonBank")[0]["quarter"] == 4


# ---------------------------------------------------------------- normalize


def test_foreign_and_events_normalized(tm, engine):
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    tm.get("getTickerEventNews", {"ticker": "FPT", "page": 0, "size": 20})
    with engine.connect() as c:
        ff = c.execute(text("SELECT trade_date, net_foreign_vol FROM foreign_flow_daily ORDER BY 1")).all()
        ev = c.execute(text("SELECT external_id, event_date FROM ticker_events ORDER BY 2")).all()
    assert ff == [(date(2026, 12, 9), 2145679), (date(2026, 12, 10), 1700557)]
    assert ev == [("2621238", date(2026, 11, 4)), ("2621678", date(2026, 11, 19))]
    assert [e["external_id"] for e in AsOfReader(engine, date(2026, 11, 10)).events("FPT", "event")] == ["2621238"]


# ---------------------------------------------------------------- candles


def test_candles_init_then_incremental(tm, transport, clock, market):
    bars = tm.get_candles("FPT", count=100)
    assert len(bars) == 100 and bars[-1].trade_date == date(2026, 12, 11)
    assert transport.calls[-1][1]["countBack"] == 250

    tm.get_candles("FPT", count=250)  # đã có đủ 250 trong DB
    assert n_calls(transport) == 1

    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    bars = tm.get_candles("FPT", count=250)
    assert bars[-1].trade_date == date(2026, 12, 14)
    assert n_calls(transport) == 2
    assert transport.calls[-1][1]["countBack"] == 3  # chỉ gọi bù 1 phiên + 2 phiên chồng


def test_candles_backward_fill(tm, transport):
    bars = tm.get_candles("FPT", count=400)
    assert len(bars) == 400
    assert [p["countBack"] for _, p in transport.calls] == [250, 151]
    tm.get_candles("FPT", count=400)
    assert n_calls(transport) == 2


def test_candles_history_start(tm, transport, market):
    market.days = [d for d in market.days if d <= market.today][-100:]  # mã mới niêm yết 100 phiên
    assert len(tm.get_candles("NEW", count=250)) == 100
    tm.get_candles("NEW", count=250)
    assert n_calls(transport) == 1  # đã biết hết lịch sử, không gọi lại


def test_candles_detect_dividend_adjustment(tm, transport, engine, clock, market):
    tm.get_candles("FPT", count=250)
    market.factor = 0.95  # chia cổ tức: giá quá khứ đã điều chỉnh đổi
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    bars = tm.get_candles("FPT", count=250)
    assert [p["countBack"] for _, p in transport.calls] == [250, 3, 250]
    assert bars[0].close == market.price(market.days.index(bars[0].trade_date))
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM price_revisions")).scalar() >= 249


def test_candles_provisional_bar_replaced(tm, transport, clock, market, engine):
    clock.set(date(2026, 12, 11), 11)
    tm.get_candles("FPT", count=10)
    clock.set(date(2026, 12, 11), 18)
    tm.get_candles("FPT", count=10)
    assert n_calls(transport) == 2
    with engine.connect() as c:
        assert c.execute(text("SELECT bool_or(provisional) FROM prices_daily")).scalar() is False
        assert c.execute(text("SELECT count(*) FROM price_revisions")).scalar() == 0


# ---------------------------------------------------------------- as_of


def test_asof_reader(tm, engine, clock):
    tm.get_candles("FPT", count=250)
    tm.get("getVolumeAndForeign", {"ticker": "FPT"})
    r = AsOfReader(engine, date(2026, 11, 30))
    assert r.prices("FPT", 5)[-1].trade_date == date(2026, 11, 30)
    assert r.foreign_flow("FPT") == []  # mẫu chỉ có 9–10/12
    # Tool theo phiên: không có bản lưu đúng ngày 30/11 -> None, không dùng số hôm nay
    assert r.raw("getVolumeAndForeign", {"ticker": "FPT"}) is None
    assert AsOfReader(engine, date(2026, 12, 11)).raw("getVolumeAndForeign", {"ticker": "FPT"}) is not None


def test_lookahead_detected(engine):
    r = AsOfReader(engine, date(2026, 12, 1))
    with pytest.raises(LookAheadError):
        r.check({"x": [{"dateReport": "10/12/2026"}]})
    r.check({"exerDate": "2026-12-10 00:00:00", "notifyDate": "2026-11-19"})  # ngày thực hiện tương lai là hợp lệ


# ---------------------------------------------------------------- snapshot


def test_snapshot_records_items_and_reuses_cache(engine, transport, settings, clock):
    def factory(sid):
        return TcbsData(engine, transport, settings, snapshot_id=sid, clock=clock)

    res = run_snapshot(factory, engine, date(2026, 12, 11), ["FPT", "VCB"], workers=2)
    assert sorted(res.ok) == ["FPT", "VCB"] and not res.failed
    first = n_calls(transport)
    run_snapshot(factory, engine, date(2026, 12, 11), ["FPT", "VCB"], workers=2)
    assert n_calls(transport) == first  # lần 2 trúng cache hoàn toàn
    assert ("getFinancialRatioForBank", {"ticker": "VCB", "yearly": 0}) in transport.calls
    with engine.connect() as c:
        n = c.execute(text("SELECT count(*) FROM snapshot_items WHERE snapshot_id='snap-20261211'")).scalar()
    assert n == 2 + 2 * 4
