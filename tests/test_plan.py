"""F-005: harness plan — danh sách lời gọi TCBS còn thiếu, không gọi mạng, không ghi DB."""

import json
from datetime import date

import pytest
from sqlalchemy import text
from typer.testing import CliRunner

from conftest import FakeMarket
from harness.timemachine import FakeTransport, TcbsData
from harness.timemachine.clock import to_unix_day
from harness.timemachine.plan import build_plan, read_watchlist, render_prompt

CANDLE = "getLongTermCandleChart"


@pytest.fixture
def market(clock):
    m = FakeMarket()
    m.today = clock().date()
    return m


@pytest.fixture
def tm(engine, settings, clock):
    return TcbsData(engine, FakeTransport(lambda t, p: pytest.fail(f"plan không được gọi TCBS: {t}")), settings,
                    run_id="cron-test", clock=clock)


def table_counts(engine):
    with engine.connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar()
                for t in ("tcbs_calls", "data_requests", "candle_sync", "snapshots")}


def ingest_all(tm, market, plan):
    for call in plan:
        tm.record(call["tool"], call["params"], market.handler(call["tool"], call["params"]))


def test_read_watchlist(tmp_path):
    f = tmp_path / "watchlist.txt"
    f.write_text("# danh mục\nfpt\nVCB  # ngân hàng\n\nhpg\nFPT\n")
    assert read_watchlist(f) == ["FPT", "VCB", "HPG"]


def test_empty_db_plan_is_full_snapshot_set(tm, engine):
    plan = build_plan(tm, ["FPT", "VCB"])
    today = to_unix_day(date(2026, 12, 11))
    candles = [c for c in plan if c["tool"] == CANDLE]
    assert [(c["params"]["ticker"], c["params"]["type"]) for c in candles] == [
        ("VNINDEX", "index"), ("VN30", "index"), ("FPT", "stock"), ("VCB", "stock")]
    assert all(c["params"]["countBack"] == 250 and c["params"]["to"] == today for c in candles)
    others = [(c["tool"], c["params"]) for c in plan if c["tool"] != CANDLE]
    assert others == [
        ("getVolumeAndForeign", {"ticker": "FPT"}),
        ("getTickerEventNews", {"ticker": "FPT", "page": 0, "size": 20}),
        ("getFinancialRatioForNonBank", {"ticker": "FPT", "yearly": 0}),
        ("getVolumeAndForeign", {"ticker": "VCB"}),
        ("getTickerEventNews", {"ticker": "VCB", "page": 0, "size": 20}),
        ("getFinancialRatioForBank", {"ticker": "VCB", "yearly": 0}),
    ]


def test_plan_does_not_write(tm, engine):
    before = table_counts(engine)
    build_plan(tm, ["FPT"])
    assert table_counts(engine) == before


def test_plan_empty_after_ingesting_everything(tm, engine, market):
    plan = build_plan(tm, ["FPT", "VCB"])
    ingest_all(tm, market, plan)
    assert build_plan(tm, ["FPT", "VCB"]) == []


def test_next_session_only_daily_and_forward_candles(tm, market, clock):
    ingest_all(tm, market, build_plan(tm, ["FPT"]))
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    plan = build_plan(tm, ["FPT"])
    assert {c["tool"] for c in plan} == {CANDLE, "getVolumeAndForeign", "getTickerEventNews"}
    fpt = next(c for c in plan if c["tool"] == CANDLE and c["params"]["ticker"] == "FPT")
    assert fpt["params"]["countBack"] == 3 and fpt["params"]["to"] == to_unix_day(date(2026, 12, 14))
    ingest_all(tm, market, plan)
    assert build_plan(tm, ["FPT"]) == []


def test_needs_reload_gives_250_candle_call(tm, engine, market, clock):
    ingest_all(tm, market, build_plan(tm, ["FPT"]))
    market.factor = 0.95
    clock.set(date(2026, 12, 14))
    market.today = date(2026, 12, 14)
    fwd = next(c for c in build_plan(tm, ["FPT"]) if c["tool"] == CANDLE and c["params"]["ticker"] == "FPT")
    ingest_all(tm, market, [fwd])  # phát hiện điều chỉnh giá -> cờ tải lại
    plan = build_plan(tm, ["FPT"])
    fpt = next(c for c in plan if c["tool"] == CANDLE and c["params"]["ticker"] == "FPT")
    assert fpt["params"]["countBack"] == 250


def test_multi_step_candles_shrink(tm, market, settings, clock, engine):
    """Cần hơn 250 phiên: mỗi vòng plan một bước, giảm dần tới rỗng (AC10)."""
    tm2 = TcbsData(engine, tm.transport, settings, clock=clock)
    rounds = []
    for _ in range(4):
        plan = [c for c in build_plan(tm2, ["FPT"], count=400) if c["params"].get("ticker") == "FPT"]
        rounds.append([c["params"].get("countBack") for c in plan if c["tool"] == CANDLE])
        if not plan:
            break
        ingest_all(tm2, market, plan)
    assert rounds == [[250], [151], []]


def test_render_prompt_lists_calls_verbatim(tm):
    plan = build_plan(tm, ["FPT"])
    prompt = render_prompt(plan)
    assert "mcp__claude_ai_Tcbs__tcinvest-getVolumeAndForeign" in prompt
    for c in plan:
        assert json.dumps(c["params"], ensure_ascii=False, separators=(",", ":")) in prompt
    assert prompt.strip().endswith("DONE.")


def test_cli_plan_json(tm, settings, monkeypatch, tmp_path):
    from harness import cli

    wl = tmp_path / "watchlist.txt"
    wl.write_text("FPT\n")
    monkeypatch.setattr(cli, "_tm_offline", lambda: tm)
    res = CliRunner().invoke(cli.app, ["plan", "--watchlist", str(wl)])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout) == build_plan(tm, ["FPT"])
