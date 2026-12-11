"""F-003: harness ingest nhận payload PostToolUse của connector TCBS và ghi vào Postgres."""

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

from conftest import FIX, load
from harness.timemachine import FakeTransport, TcbsData
from harness.timemachine.ingest import handle_hook, parse_hook, replay_spool

EVIDENCE = Path(__file__).resolve().parents[1] / "docs" / "notes" / "F-001-evidence"


def hook_payload(tool: str, params: dict, response, event: str = "PostToolUse") -> dict:
    """Payload giống hệt hình dạng thật (tests/fixtures/hook_payload_*.json): tool_response là chuỗi JSON."""
    d = {"hook_event_name": event, "tool_name": f"mcp__claude_ai_Tcbs__tcinvest-{tool}", "tool_input": params,
         "mcp_server": {"name": "claude.ai Tcbs", "source": "claudeai"}, "duration_ms": 900}
    if event == "PostToolUseFailure":
        d["error"] = response
    else:
        d["tool_response"] = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
    return d


@pytest.fixture
def env():
    return {"HARNESS_RUN_ID": "cron-test"}


@pytest.fixture
def spool(tmp_path):
    return tmp_path / "spool.jsonl"


def run(engine, settings, clock, spool, data, env):
    return handle_hook(json.dumps(data, ensure_ascii=False), env, engine, settings, spool, clock)


def rows(engine, sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).mappings().all()


# ------------------------------------------------------------------ parse


@pytest.mark.parametrize("path", [FIX / "hook_payload_getTickerOverview.json",
                                  EVIDENCE / "hook_getTickerOverview.json"])
def test_parse_real_hook_payload(path):
    call = parse_hook(json.loads(path.read_text()), "tcinvest-")
    assert call.tool == "getTickerOverview"
    assert call.params == {"ticker": "FPT"}
    assert call.payload["ticker"] == "FPT" and call.payload["foreignPercent"] == 0.255
    assert call.error is None


def test_parse_content_block_list():
    data = hook_payload("getTickerOverview", {"ticker": "FPT"}, "x")
    data["tool_response"] = [{"type": "text", "text": '{"ticker":'}, {"type": "text", "text": '"FPT"}'}]
    assert parse_hook(data, "tcinvest-").payload == {"ticker": "FPT"}


def test_parse_ignores_other_tools():
    assert parse_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {}}, "tcinvest-") is None


# ------------------------------------------------------------------ AC3


def test_ingest_records_call_request_and_raw_response(engine, settings, clock, spool, env):
    data = json.loads((FIX / "hook_payload_getTickerOverview.json").read_text())
    assert run(engine, settings, clock, spool, data, env) == "ok"

    calls = rows(engine, "SELECT * FROM tcbs_calls")
    assert len(calls) == 1
    c = calls[0]
    assert (c["tool"], c["status"], c["run_id"]) == ("getTickerOverview", "ok", "cron-test")
    assert c["params"] == {"ticker": "FPT"}
    assert c["response"] == json.loads(data["tool_response"])
    assert c["cache_key"] == 'getTickerOverview|{"ticker":"FPT"}'
    assert c["duration_ms"] == 956

    reqs = rows(engine, "SELECT * FROM data_requests")
    assert [(r["tool"], r["hit"], r["call_id"], r["run_id"]) for r in reqs] == [
        ("getTickerOverview", False, c["id"], "cron-test")]
    assert not spool.exists()


def test_ingested_call_serves_later_cache_reads(engine, settings, clock, spool, env):
    run(engine, settings, clock, spool, hook_payload("getVolumeAndForeign", {"ticker": "FPT"},
                                                     load("foreign_FPT.json")), env)
    transport = FakeTransport(lambda t, p: pytest.fail("không được gọi TCBS khi cache còn hiệu lực"))
    tm = TcbsData(engine, transport, settings, clock=clock)
    assert tm.get("getVolumeAndForeign", {"ticker": "FPT"}) == load("foreign_FPT.json")


@pytest.mark.parametrize("tool,fixture,table", [
    ("getVolumeAndForeign", "foreign_FPT.json", "foreign_flow_daily"),
    ("getTickerEventNews", "events_FPT.json", "ticker_events"),
    ("getFinancialRatioForNonBank", "ratio_FPT.json", "financial_periods"),
])
def test_normalized_rows_match_direct_get(engine, settings, clock, spool, env, tool, fixture, table):
    params = {"ticker": "FPT", "page": 0, "size": 20} if tool == "getTickerEventNews" else {"ticker": "FPT"}
    if tool.startswith("getFinancialRatio"):
        params = {"ticker": "FPT", "yearly": 0}
    cols = {"foreign_flow_daily": "ticker, trade_date, foreign_buy, foreign_sell, net_foreign_vol, rs_rank",
            "ticker_events": "ticker, kind, external_id, event_date, title, data",
            "financial_periods": "ticker, tool, period_type, year, quarter, data, backfilled, knowledge_date"}[table]
    order = cols.split(",")[0] + ", " + cols.split(",")[1] + ", " + cols.split(",")[2]

    TcbsData(engine, FakeTransport(lambda t, p: load(fixture)), settings, clock=clock).get(tool, params)
    direct = rows(engine, f"SELECT {cols} FROM {table} ORDER BY {order}")
    assert direct
    with engine.begin() as c:
        c.execute(text(f"TRUNCATE {table}, data_requests, tcbs_calls RESTART IDENTITY CASCADE"))

    assert run(engine, settings, clock, spool, hook_payload(tool, params, load(fixture)), env) == "ok"
    assert rows(engine, f"SELECT {cols} FROM {table} ORDER BY {order}") == direct


# ------------------------------------------------------------------ AC4


def test_snapshot_items_recorded(engine, settings, clock, spool):
    env = {"HARNESS_RUN_ID": "cron-test", "HARNESS_SNAPSHOT_ID": "snap-20261211"}
    run(engine, settings, clock, spool, hook_payload("getVolumeAndForeign", {"ticker": "FPT"},
                                                     load("foreign_FPT.json")), env)
    run(engine, settings, clock, spool, hook_payload("getVolumeAndForeign", {"ticker": "FPT"},
                                                     load("foreign_FPT.json")), env)
    snaps = rows(engine, "SELECT id, as_of, run_id FROM snapshots")
    assert [(s["id"], str(s["as_of"]), s["run_id"]) for s in snaps] == [("snap-20261211", "2026-12-11", "cron-test")]
    items = rows(engine, "SELECT snapshot_id, call_id, tool FROM snapshot_items")
    last = rows(engine, "SELECT max(id) AS id FROM tcbs_calls")[0]["id"]
    assert [(i["snapshot_id"], i["call_id"], i["tool"]) for i in items] == [
        ("snap-20261211", last, "getVolumeAndForeign")]


# ------------------------------------------------------------------ AC5


def test_tool_failure_logged_as_error(engine, settings, clock, spool, env):
    data = hook_payload("getVolumeAndForeign", {"ticker": "FPT"}, "MCP error -32603: upstream timeout",
                        event="PostToolUseFailure")
    assert run(engine, settings, clock, spool, data, env) == "error"
    c = rows(engine, "SELECT status, error, response FROM tcbs_calls")
    assert [(r["status"], r["response"]) for r in c] == [("error", None)]
    assert "upstream timeout" in c[0]["error"]
    assert rows(engine, "SELECT * FROM foreign_flow_daily") == []
    assert rows(engine, "SELECT * FROM data_requests") == []


def test_non_json_response_logged_as_error(engine, settings, clock, spool, env):
    data = hook_payload("getVolumeAndForeign", {"ticker": "FPT"}, "Internal Server Error")
    assert run(engine, settings, clock, spool, data, env) == "error"
    c = rows(engine, "SELECT status, error FROM tcbs_calls")
    assert c[0]["status"] == "error" and "Internal Server Error" in c[0]["error"]
    assert rows(engine, "SELECT * FROM foreign_flow_daily") == []


# ------------------------------------------------------------------ AC6


def test_without_run_id_does_nothing(engine, settings, clock, spool):
    data = json.loads((FIX / "hook_payload_getTickerOverview.json").read_text())
    assert run(engine, settings, clock, spool, data, {}) == "skipped"
    assert rows(engine, "SELECT * FROM tcbs_calls") == []
    assert not spool.exists()


def test_other_tool_does_nothing(engine, settings, clock, spool, env):
    data = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"},
            "tool_response": "x"}
    assert run(engine, settings, clock, spool, data, env) == "skipped"
    assert rows(engine, "SELECT * FROM tcbs_calls") == []


def test_cli_exits_zero_without_run_id(monkeypatch):
    from harness.cli import app

    monkeypatch.delenv("HARNESS_RUN_ID", raising=False)
    res = CliRunner().invoke(app, ["ingest"], input=(FIX / "hook_payload_getTickerOverview.json").read_text())
    assert res.exit_code == 0, res.output


# ------------------------------------------------------------------ AC7


def test_db_down_spools_then_replay_once(engine, settings, clock, spool, env):
    down = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 2})
    data = json.loads((FIX / "hook_payload_getTickerOverview.json").read_text())
    env = {**env, "HARNESS_SNAPSHOT_ID": "snap-20261211"}
    assert run(down, settings, clock, spool, data, env) == "spooled"
    assert run(down, settings, clock, spool, data, env) == "spooled"
    assert len(spool.read_text().splitlines()) == 2

    # DB vẫn chết: không mất gì
    assert replay_spool(spool, down, settings, clock) == (0, 2)
    assert len(spool.read_text().splitlines()) == 2

    assert replay_spool(spool, engine, settings, clock) == (2, 0)
    calls = rows(engine, "SELECT run_id, status FROM tcbs_calls")
    assert [(c["run_id"], c["status"]) for c in calls] == [("cron-test", "ok"), ("cron-test", "ok")]
    assert len(rows(engine, "SELECT * FROM snapshot_items")) == 1
    assert spool.read_text() == ""
    # chạy lại không ghi trùng
    assert replay_spool(spool, engine, settings, clock) == (0, 0)
    assert len(rows(engine, "SELECT * FROM tcbs_calls")) == 2


def test_hook_never_raises_on_garbage(engine, settings, clock, spool, env):
    assert handle_hook("not json", env, engine, settings, spool, clock) == "skipped"


def test_cli_end_to_end_with_run_id(engine, settings, monkeypatch):
    from harness import cli

    monkeypatch.setenv("HARNESS_RUN_ID", "cron-cli")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "get_engine", lambda: engine)
    res = CliRunner().invoke(cli.app, ["ingest"], input=(FIX / "hook_payload_getTickerOverview.json").read_text())
    assert res.exit_code == 0, res.output
    assert [(r["tool"], r["run_id"]) for r in rows(engine, "SELECT tool, run_id FROM tcbs_calls")] == [
        ("getTickerOverview", "cron-cli")]


def test_cli_broken_config_spools_and_exits_zero(monkeypatch, tmp_path):
    from harness import cli, config

    spool = tmp_path / "s.jsonl"
    monkeypatch.setenv("HARNESS_RUN_ID", "cron-cli")
    monkeypatch.setattr(config, "DEFAULT_INGEST_SPOOL", spool)
    monkeypatch.setattr(cli, "get_settings", lambda: (_ for _ in ()).throw(ValueError("cấu hình hỏng")))
    res = CliRunner().invoke(cli.app, ["ingest"], input=(FIX / "hook_payload_getTickerOverview.json").read_text())
    assert res.exit_code == 0, res.output
    assert json.loads(spool.read_text())["run_id"] == "cron-cli"


def test_bank_ratio_normalized(engine, settings, clock, spool, env):
    params = {"ticker": "VCB", "yearly": 0}
    assert run(engine, settings, clock, spool, hook_payload("getFinancialRatioForBank", params,
                                                            load("ratio_FPT.json")), env) == "ok"
    assert rows(engine, "SELECT count(*) AS n FROM financial_periods WHERE ticker='VCB' "
                        "AND tool='getFinancialRatioForBank'")[0]["n"] > 0
