"""F-006: scripts/daily_ingest.sh chạy trọn lượt cron với `claude` giả (không tốn hạn mức, không gọi TCBS)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from conftest import ROOT, TEST_URL

SCRIPT = ROOT / "scripts" / "daily_ingest.sh"


@pytest.fixture
def env(tmp_path):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "claude").write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" '
                                    f'"{ROOT / "tests" / "fake_claude.py"}" "$@"\n')
    (fakebin / "claude").chmod(0o755)
    wl = tmp_path / "watchlist.txt"
    wl.write_text("FPT\n")
    e = {**os.environ, "PATH": f"{fakebin}:{os.environ['PATH']}", "DATABASE_URL": TEST_URL,
         "WATCHLIST_FILE": str(wl), "INGEST_SPOOL_FILE": str(tmp_path / "spool.jsonl"),
         "HARNESS_LOG_DIR": str(tmp_path / "runs")}
    e.pop("HARNESS_RUN_ID", None)
    e.pop("HARNESS_SNAPSHOT_ID", None)
    return e


def run(env):
    r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=300)
    # Chốt chặn: mọi vòng phải chạy claude giả, không bao giờ claude thật (tốn hạn mức, gọi TCBS thật).
    for log in Path(env["HARNESS_LOG_DIR"]).glob("*/claude-*.log"):
        assert "FAKE-CLAUDE DONE" in log.read_text(), f"{log} không phải claude giả"
    return r


def q(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).all()


def test_settings_hook_targets_tcbs_tools():
    s = json.loads((ROOT / "scripts" / "claude-ingest-settings.json").read_text())
    for event in ("PostToolUse", "PostToolUseFailure"):
        h = s["hooks"][event][0]
        assert h["matcher"] == "mcp__claude_ai_Tcbs__.*"
        assert h["hooks"][0]["command"] == "uv run --quiet harness ingest"


def test_script_syntax():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_full_run_fills_db_and_plan_empty(engine, env):
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "vòng 1: 6 lời gọi" in r.stdout
    assert "vòng 2: 0 lời gọi" in r.stdout
    assert "còn thiếu 0; lệch kế hoạch 0" in r.stdout
    run_ids = {x[0] for x in q(engine, "SELECT DISTINCT run_id FROM tcbs_calls")}
    assert len(run_ids) == 1 and next(iter(run_ids)).startswith("cron-")
    assert q(engine, "SELECT count(*) FROM tcbs_calls WHERE status='ok'")[0][0] == 6
    assert q(engine, "SELECT count(*) FROM snapshot_items")[0][0] == 6
    assert q(engine, "SELECT count(*) FROM prices_daily WHERE ticker='FPT'")[0][0] == 250

    # lượt sau cùng phiên: không còn gì để gọi
    r2 = run(env)
    assert r2.returncode == 0 and "vòng 1: 0 lời gọi" in r2.stdout


def test_off_plan_params_reported_and_exit_nonzero(engine, env):
    env = {**env, "FAKE_CLAUDE_MUTATE": "1", "HARNESS_MAX_ROUNDS": "2"}
    r = run(env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "vòng 2: 1 lời gọi" in r.stdout
    assert 'lệch kế hoạch: getFinancialRatioForNonBank {"ticker": "FPT", "yearly": "0"}' in r.stdout
    assert 'còn thiếu: getFinancialRatioForNonBank {"ticker": "FPT", "yearly": 0}' in r.stdout
