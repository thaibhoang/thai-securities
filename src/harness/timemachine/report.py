"""Báo cáo một lượt cron qua connector Claude: đã ghi gì, còn thiếu gì, lời gọi nào lệch kế hoạch."""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text

from harness.timemachine.service import cache_key


@dataclass
class RunReport:
    run_id: str
    ok: int = 0
    errors: int = 0
    off_plan: list[dict[str, Any]] = field(default_factory=list)
    remaining: list[dict[str, Any]] = field(default_factory=list)


def run_report(engine: Engine, run_id: str, planned: list[dict[str, Any]],
               remaining: list[dict[str, Any]]) -> RunReport:
    """planned: mọi lời gọi các vòng plan đã giao cho Claude; remaining: plan tính lại sau lượt chạy."""
    keys = {cache_key(c["tool"], c["params"]) for c in planned}
    rep = RunReport(run_id, remaining=remaining)
    with engine.connect() as c:
        rows = c.execute(
            text("SELECT tool, params, cache_key, status FROM tcbs_calls WHERE run_id = :r ORDER BY id"),
            {"r": run_id},
        ).all()
    for r in rows:
        if r.status == "ok":
            rep.ok += 1
        else:
            rep.errors += 1
        if r.cache_key not in keys:
            rep.off_plan.append({"tool": r.tool, "params": r.params})
    return rep
