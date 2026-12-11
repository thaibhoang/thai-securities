import json
import os
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from harness.config import VN_TZ, Settings

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"
TEST_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://postgres@localhost:54330/harness_test")

TABLES = (
    "snapshot_items, snapshots, ticker_events, financial_period_revisions, financial_periods, "
    "foreign_flow_daily, price_revisions, candle_sync, prices_daily, data_requests, tcbs_calls"
)


@pytest.fixture(scope="session")
def engine():
    eng = create_engine(TEST_URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean(engine):
    with engine.begin() as c:
        c.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))


@pytest.fixture
def settings():
    return Settings(database_url=TEST_URL, tcbs_mcp_url="fake", data_final_cutoff=time(17, 0))


class Clock:
    """Đồng hồ giả, giờ VN."""

    def __init__(self, dt: datetime):
        self.dt = dt

    def __call__(self) -> datetime:
        return self.dt

    def set(self, d: date, h: int = 18, m: int = 0):
        self.dt = datetime(d.year, d.month, d.day, h, m, tzinfo=VN_TZ)

    def advance(self, **kw):
        self.dt += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock(datetime(2026, 12, 11, 18, 0, tzinfo=VN_TZ))


def load(name: str):
    return json.loads((FIX / name).read_text())


def business_days(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class FakeMarket:
    """Sàn giả trả nến theo tham số to/countBack giống TCBS; có thể 'chia cổ tức' để đổi giá quá khứ."""

    def __init__(self, listed: date = date(2024, 1, 2), last: date = date(2026, 12, 31)):
        self.days = business_days(listed, last)
        self.factor = 1.0
        self.today = last

    def price(self, i: int) -> float:
        return round((10000 + i * 10) * self.factor, 2)

    def handler(self, tool, params):
        if tool == "getLongTermCandleChart":
            to = datetime.fromtimestamp(params["to"], UTC).date()
            to = min(to, self.today)
            idx = [i for i, d in enumerate(self.days) if d <= to][-params["countBack"]:]
            return {
                "ticker": params["ticker"],
                "data": [
                    {"open": self.price(i), "high": self.price(i) + 5, "low": self.price(i) - 5,
                     "close": self.price(i), "volume": 1000 + i, "tradingDate": f"{self.days[i]}T00:00:00.000Z"}
                    for i in idx
                ],
            }
        if tool == "getVolumeAndForeign":
            return load("foreign_FPT.json")
        if tool.startswith("getFinancialRatio"):
            return load("ratio_FPT.json")
        if tool == "getTickerEventNews":
            return load("events_FPT.json")
        return {"tool": tool, "params": params}
