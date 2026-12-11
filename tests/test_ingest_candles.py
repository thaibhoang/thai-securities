"""F-004: ingest nến getLongTermCandleChart đến từ connector Claude (qua TcbsData.record)."""

from datetime import date, timedelta

import pytest
from sqlalchemy import text

from conftest import FakeMarket
from harness.timemachine import FakeTransport, TcbsData
from harness.timemachine.clock import to_unix_day

TOOL = "getLongTermCandleChart"


@pytest.fixture
def market(clock):
    m = FakeMarket()
    m.today = clock().date()
    return m


@pytest.fixture
def tm(engine, settings, clock):
    return TcbsData(engine, FakeTransport(lambda t, p: pytest.fail(f"không được gọi TCBS: {t} {p}")), settings,
                    run_id="cron-test", clock=clock)


def params(ticker: str, to: date, n: int) -> dict:
    return {"type": "stock", "ticker": ticker, "resolution": "D", "to": to_unix_day(to), "countBack": n}


def ingest(tm, market, ticker, to, n):
    p = params(ticker, to, n)
    return tm.record(TOOL, p, market.handler(TOOL, p), duration_ms=500)


def sync(engine, ticker="FPT"):
    with engine.connect() as c:
        return c.execute(text("SELECT * FROM candle_sync WHERE ticker=:t"), {"t": ticker}).mappings().first()


def scalar(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def test_init_fills_prices_and_sync_then_cache_serves(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    s = sync(engine)
    assert s["synced_to"] == date(2026, 12, 11) and not s["history_complete"] and not s["needs_reload"]
    assert scalar(engine, "SELECT count(*) FROM prices_daily WHERE ticker='FPT'") == 250
    assert s["synced_from"] == scalar(engine, "SELECT min(trade_date) FROM prices_daily")
    # lời gọi lưu đầy đủ, data_requests khoá theo mã giống get_candles
    assert scalar(engine, "SELECT count(*) FROM tcbs_calls WHERE tool=:t AND status='ok'", t=TOOL) == 1
    assert scalar(engine, "SELECT cache_key FROM data_requests") == f"{TOOL}|FPT"
    # get_candles dùng được ngay, không gọi TCBS (transport giả sẽ fail nếu bị gọi)
    bars = tm.get_candles("FPT", count=250)
    assert len(bars) == 250 and bars[-1].trade_date == date(2026, 12, 11)


def test_forward_extends_sync(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    ingest(tm, market, "FPT", date(2026, 12, 14), 3)
    assert sync(engine)["synced_to"] == date(2026, 12, 14)
    assert tm.get_candles("FPT", count=250)[-1].trade_date == date(2026, 12, 14)
    assert scalar(engine, "SELECT count(*) FROM price_revisions") == 0


def test_backward_extends_history(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    start = sync(engine)["synced_from"]
    ingest(tm, market, "FPT", start - timedelta(days=1), 151)
    s = sync(engine)
    assert s["synced_from"] < start and s["synced_to"] == date(2026, 12, 11)
    assert len(tm.get_candles("FPT", count=400)) == 400


def test_history_start_detected(tm, engine, market, clock):
    market.days = [d for d in market.days if d <= market.today][-100:]
    ingest(tm, market, "NEW", clock().date(), 250)
    assert sync(engine, "NEW")["history_complete"]
    assert len(tm.get_candles("NEW", count=250)) == 100


def test_adjustment_marks_reload_instead_of_calling(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    market.factor = 0.95
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    ingest(tm, market, "FPT", date(2026, 12, 14), 3)  # không được tự gọi lại (transport fail nếu gọi)
    s = sync(engine)
    assert s["needs_reload"]
    assert scalar(engine, "SELECT count(*) FROM price_revisions") >= 1

    # Đường gọi trực tiếp cũng tôn trọng cờ: bước tiếp theo là tải lại 250 phiên
    calls = []
    direct = TcbsData(engine, FakeTransport(lambda t, p: calls.append(p) or market.handler(t, p)), tm.s, clock=clock)
    direct.get_candles("FPT", count=10)
    assert [p["countBack"] for p in calls] == [250]
    assert not sync(engine)["needs_reload"]


def test_reload_ingest_clears_flag(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    market.factor = 0.95
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    ingest(tm, market, "FPT", date(2026, 12, 14), 3)
    ingest(tm, market, "FPT", date(2026, 12, 14), 250)
    s = sync(engine)
    assert not s["needs_reload"] and s["synced_to"] == date(2026, 12, 14)
    first = tm.get_candles("FPT", count=250)[0]
    assert first.close == market.price(market.days.index(first.trade_date))


def test_gap_without_overlap_resets_range(tm, engine, market, clock):
    ingest(tm, market, "FPT", date(2026, 10, 30), 250)
    ingest(tm, market, "FPT", clock().date(), 3)  # không chồng lên đoạn cũ
    s = sync(engine)
    assert s["synced_to"] == date(2026, 12, 11)
    assert s["synced_from"] == date(2026, 12, 9)  # đoạn liên tục chỉ còn 3 phiên mới


def test_provisional_bar_flagged(tm, engine, market, clock):
    clock.set(date(2026, 12, 11), 11)
    ingest(tm, market, "FPT", date(2026, 12, 11), 10)
    assert sync(engine)["to_provisional"]
    assert scalar(engine, "SELECT provisional FROM prices_daily WHERE trade_date='2026-12-11'") is True
    clock.advance(minutes=10)
    tm.get_candles("FPT", count=10)  # còn trong TTL tạm -> không gọi


def test_ingest_through_hook(engine, settings, clock, market, tmp_path):
    import json

    from harness.timemachine.ingest import handle_hook

    p = params("FPT", clock().date(), 250)
    data = {"hook_event_name": "PostToolUse", "tool_name": f"mcp__claude_ai_Tcbs__tcinvest-{TOOL}",
            "tool_input": p, "tool_response": json.dumps(market.handler(TOOL, p))}
    assert handle_hook(json.dumps(data), {"HARNESS_RUN_ID": "x"}, engine, settings, tmp_path / "s", clock) == "ok"
    assert scalar(engine, "SELECT count(*) FROM prices_daily") == 250


def test_short_call_keeps_reload_flag(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    market.factor = 0.95
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    ingest(tm, market, "FPT", date(2026, 12, 14), 3)
    start = sync(engine)["synced_from"]
    ingest(tm, market, "FPT", date(2026, 12, 14), 3)  # model gọi lại lời gọi ngắn
    s = sync(engine)
    assert s["needs_reload"] and s["synced_from"] == start


def test_patch_inside_range_updates_prices_only(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    before = dict(sync(engine))
    market.factor = 0.9
    ingest(tm, market, "FPT", date(2026, 12, 1), 5)
    after = dict(sync(engine))
    assert {k: after[k] for k in ("synced_from", "synced_to", "needs_reload")} == \
        {k: before[k] for k in ("synced_from", "synced_to", "needs_reload")}
    assert scalar(engine, "SELECT count(*) FROM price_revisions") == 5


def test_backward_with_gap_does_not_extend_range(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    start = sync(engine)["synced_from"]
    ingest(tm, market, "FPT", start - timedelta(days=200), 10)  # lời gọi ngoài kế hoạch, cách xa đoạn đã có
    assert sync(engine)["synced_from"] == start
    # get_candles phải tự lấp đúng phần thiếu, không trả dữ liệu thủng
    calls = []
    direct = TcbsData(engine, FakeTransport(lambda t, p: calls.append(p) or market.handler(t, p)), tm.s, clock=clock)
    bars = direct.get_candles("FPT", count=300)
    days = [b.trade_date for b in bars]
    assert len(bars) == 300 and days == [d for d in market.days if days[0] <= d <= days[-1]]


def test_real_hook_fixture_candles(engine, settings, clock, tmp_path):
    import json

    from conftest import FIX
    from harness.timemachine.ingest import handle_hook

    raw = (FIX / "hook_payload_getLongTermCandleChart.json").read_text()
    assert handle_hook(raw, {"HARNESS_RUN_ID": "x"}, engine, settings, tmp_path / "s", clock) == "ok"
    s = sync(engine)
    assert (s["synced_from"], s["synced_to"]) == (date(2026, 12, 9), date(2026, 12, 11))
    assert scalar(engine, "SELECT close FROM prices_daily WHERE trade_date='2026-12-10'") == 48300
    assert json.loads(raw)["tool_input"]["countBack"] == 3


def test_short_gap_call_keeps_reload_flag(tm, engine, market, clock):
    ingest(tm, market, "FPT", date(2026, 10, 30), 250)
    with engine.begin() as c:
        c.execute(text("UPDATE candle_sync SET needs_reload = TRUE"))
    ingest(tm, market, "FPT", clock().date(), 3)  # không chồng, không đủ 250 phiên
    assert sync(engine)["needs_reload"]


def test_empty_response_keeps_reload_flag_and_range(tm, engine, market, clock):
    ingest(tm, market, "FPT", clock().date(), 250)
    with engine.begin() as c:
        c.execute(text("UPDATE candle_sync SET needs_reload = TRUE"))
    before = sync(engine)
    tm.record(TOOL, params("FPT", clock().date(), 3), {"data": []})
    s = sync(engine)
    assert s["needs_reload"] and not s["history_complete"]
    assert (s["synced_from"], s["synced_to"]) == (before["synced_from"], before["synced_to"])
