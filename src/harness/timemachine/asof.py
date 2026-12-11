"""Đọc dữ liệu đã lưu như thể đang đứng ở ngày as_of. Không gọi mạng.

Agent và backtest chỉ đọc qua lớp này, nên không thể thấy dữ liệu sau as_of.
"""

from datetime import date
from typing import Any

from sqlalchemy import Engine, text

from harness.timemachine import normalize as N
from harness.timemachine.policies import Kind, policy_for
from harness.timemachine.service import cache_key


class LookAheadError(RuntimeError):
    """Dữ liệu chứa ngày lớn hơn as_of: dừng lượt chạy."""


class AsOfReader:
    def __init__(self, engine: Engine, as_of: date):
        self.engine = engine
        self.as_of = as_of

    def prices(self, ticker: str, count: int = 250) -> list[N.Bar]:
        with self.engine.connect() as c:
            rows = c.execute(
                text("SELECT trade_date, open, high, low, close, volume FROM prices_daily "
                     "WHERE ticker=:t AND trade_date <= :d ORDER BY trade_date DESC LIMIT :n"),
                {"t": ticker, "d": self.as_of, "n": count},
            ).all()
        return [N.Bar(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), int(r[5])) for r in reversed(rows)]

    def foreign_flow(self, ticker: str, days: int = 60) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(
                text("SELECT trade_date, foreign_buy, foreign_sell, net_foreign_vol, total_volume, rs_rank "
                     "FROM foreign_flow_daily WHERE ticker=:t AND trade_date <= :d "
                     "ORDER BY trade_date DESC LIMIT :n"),
                {"t": ticker, "d": self.as_of, "n": days},
            ).mappings().all()
        return [dict(r) for r in reversed(rows)]

    def financials(self, ticker: str, tool: str, period_type: str = "Q") -> list[dict]:
        """Chỉ các kỳ đã 'được biết' tại as_of (knowledge_date <= as_of)."""
        with self.engine.connect() as c:
            rows = c.execute(
                text("SELECT year, quarter, period_end, knowledge_date, backfilled, data FROM financial_periods "
                     "WHERE ticker=:t AND tool=:tool AND period_type=:pt AND knowledge_date <= :d "
                     "ORDER BY year DESC, quarter DESC"),
                {"t": ticker, "tool": tool, "pt": period_type, "d": self.as_of},
            ).mappings().all()
        return [dict(r) for r in rows]

    def events(self, ticker: str, kind: str, limit: int = 50) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(
                text("SELECT external_id, event_date, title, data FROM ticker_events "
                     "WHERE ticker=:t AND kind=:k AND event_date IS NOT NULL AND event_date <= :d "
                     "ORDER BY event_date DESC LIMIT :n"),
                {"t": ticker, "k": kind, "d": self.as_of, "n": limit},
            ).mappings().all()
        return [dict(r) for r in rows]

    def raw(self, tool: str, params: dict[str, Any]) -> Any | None:
        """Phản hồi gốc của tool tại đúng phiên as_of (với tool theo phiên) hoặc gần nhất trước đó.

        Tool chỉ có 'trạng thái hôm nay' mà không có bản lưu tại as_of thì trả None:
        lượt chạy quá khứ phải bỏ qua tool đó thay vì dùng số liệu hiện tại.
        """
        pol = policy_for(tool)
        same_day = pol.kind is Kind.DAILY
        with self.engine.connect() as c:
            row = c.execute(
                text("SELECT response FROM tcbs_calls WHERE cache_key=:k AND status='ok' AND NOT provisional "
                     f"AND data_date {'=' if same_day else '<='} :d ORDER BY called_at DESC LIMIT 1"),
                {"k": cache_key(tool, params), "d": self.as_of},
            ).first()
        if row is None:
            return None
        self.check(row.response, f"{tool} {params}")
        return row.response

    def check(self, payload: Any, label: str = "") -> None:
        leaks = N.future_dates(payload, self.as_of)
        if leaks:
            sample = ", ".join(f"{p}={d}" for p, d in leaks[:3])
            raise LookAheadError(f"{label}: {len(leaks)} ngày sau as_of {self.as_of} ({sample})")
