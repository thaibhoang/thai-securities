"""Chuyển JSON của TCBS thành dòng chuẩn hoá. Hàm thuần, không đụng DB."""

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

_NULL_DATE = date(1753, 1, 1)  # TCBS dùng 1753-01-01 cho "không áp dụng"


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode()).hexdigest()


_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_DMY = re.compile(r"^(\d{2})/(\d{2})/(\d{4})")


def parse_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if not isinstance(v, str):
        return None
    s = v.strip()
    try:
        if m := _ISO.match(s):
            d = date(int(m[1]), int(m[2]), int(m[3]))
        elif m := _DMY.match(s):
            d = date(int(m[3]), int(m[2]), int(m[1]))
        else:
            return None
    except ValueError:
        return None
    return None if d == _NULL_DATE else d


def find_list(payload: Any, *preferred_keys: str) -> list[dict]:
    """Tìm mảng bản ghi chính trong payload (TCBS bọc dưới nhiều tên khác nhau)."""
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for k in preferred_keys:
            if isinstance(payload.get(k), list):
                return [x for x in payload[k] if isinstance(x, dict)]
        for v in payload.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


# ---------- Nến ----------


@dataclass(frozen=True)
class Bar:
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


def candles(payload: Any) -> list[Bar]:
    out = []
    for r in find_list(payload, "data"):
        d = parse_date(r.get("tradingDate"))
        if d is None or r.get("close") is None:
            continue
        out.append(
            Bar(d, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), int(r.get("volume") or 0))
        )
    return sorted(out, key=lambda b: b.trade_date)


# ---------- Khối ngoại ----------


def foreign_flow(payload: Any) -> Iterator[dict]:
    for r in find_list(payload, "listVolumeForeignInfoDto"):
        d = parse_date(r.get("dateReport"))
        if d is None:
            continue
        yield {
            "ticker": r.get("ticker"),
            "trade_date": d,
            "foreign_buy": r.get("foreignBuy"),
            "foreign_sell": r.get("foreignSell"),
            "net_foreign_vol": r.get("netForeignVol"),
            "total_volume": r.get("totalVolume"),
            "rs_rank": r.get("rsRank"),
        }


# ---------- BCTC / chỉ số theo kỳ ----------


def financial_periods(payload: Any, yearly_param: Any) -> Iterator[dict]:
    for r in find_list(payload, "result", "data"):
        year = r.get("year")
        if year is None:
            continue
        q = r.get("quarter")
        is_year = str(yearly_param) == "1" or q in (None, 0, 5)
        yield {
            "period_type": "Y" if is_year else "Q",
            "year": int(year),
            "quarter": 0 if is_year else int(q),
            "data": r,
        }


# ---------- Sự kiện / tin / nội bộ / khuyến nghị ----------

_ID_KEYS = ("id", "eventId", "newsId", "articleId")
_DATE_KEYS = (
    "notifyDate", "publishDate", "publishedDate", "reportDate", "date", "dateReport",
    "dealingDate", "startDate", "tradingDate", "exerDate",
)
_TITLE_KEYS = ("eventName", "title", "headline", "recommend", "type", "anDate")


def events(payload: Any) -> Iterator[dict]:
    for r in find_list(payload, "listEventNews", "listActivityNews", "listInsiderDealing", "data", "result"):
        ext = next((str(r[k]) for k in _ID_KEYS if r.get(k) is not None), None) or sha256(r)[:24]
        ev_date = next((d for k in _DATE_KEYS if (d := parse_date(r.get(k)))), None)
        title = next((str(r[k]) for k in _TITLE_KEYS if r.get(k)), None)
        yield {"external_id": ext, "event_date": ev_date, "title": title, "data": r}


# ---------- Dò dữ liệu tương lai ----------


# Trường vốn dĩ chỉ ngày trong tương lai (lịch chốt quyền, ngày thanh toán) — không phải rò rỉ.
FORWARD_LOOKING_KEYS = frozenset(
    {"exerDate", "regFinalDate", "exRigthDate", "exRightDate", "paymentDate", "issueDate", "expectedDate", "endDate"}
)


def future_dates(
    obj: Any, as_of: date, path: str = "$", ignore_keys: frozenset[str] = FORWARD_LOOKING_KEYS
) -> list[tuple[str, date]]:
    """Mọi chuỗi ngày trong obj lớn hơn as_of. Dùng để chặn rò rỉ thông tin tương lai."""
    found: list[tuple[str, date]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ignore_keys:
                continue
            found += future_dates(v, as_of, f"{path}.{k}", ignore_keys)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found += future_dates(v, as_of, f"{path}[{i}]", ignore_keys)
    elif isinstance(obj, str):
        d = parse_date(obj)
        if d and d > as_of:
            found.append((path, d))
    return found
