"""Thời gian theo giờ Việt Nam: ngày dữ liệu, tạm/chốt, ngày làm việc."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from harness.config import VN_TZ, Settings


@dataclass(frozen=True)
class DataDay:
    """Phiên mà một lời gọi 'hôm nay' đại diện, và đã chốt hay chưa."""

    day: date
    provisional: bool


def now_vn() -> datetime:
    return datetime.now(VN_TZ)


def current_data_day(settings: Settings, now: datetime | None = None) -> DataDay:
    now = (now or now_vn()).astimezone(VN_TZ)
    d = now.date()
    if d.weekday() >= 5:  # T7, CN -> phiên thứ Sáu, đã chốt
        return DataDay(d - timedelta(days=d.weekday() - 4), False)
    return DataDay(d, now.time() < settings.data_final_cutoff)


def business_days_between(start: date, end: date) -> int:
    """Số ngày thứ 2–6 trong (start, end]. Không trừ ngày lễ, nên luôn >= số phiên thật."""
    if end <= start:
        return 0
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def to_unix_day(d: date) -> int:
    """TCBS dùng mốc 00:00 UTC của ngày (vd 1777939200 = 05-05-2026)."""
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def quarter_end(year: int, quarter: int) -> date:
    if quarter in (0, None):
        return date(year, 12, 31)
    month = quarter * 3
    nxt = date(year + (month == 12), (month % 12) + 1, 1)
    return nxt - timedelta(days=1)


def in_reporting_season(d: date) -> bool:
    """Mùa công bố BCTC: tháng 1, 4, 7, 10 và nửa đầu tháng kế tiếp (hạn 30–45 ngày + BCTC năm 90 ngày)."""
    return d.month in (1, 4, 7, 10) or (d.month in (2, 5, 8, 11) and d.day <= 20) or d.month == 3
