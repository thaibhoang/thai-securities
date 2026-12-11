"""Chính sách cache cho từng tool TCBS.

Mục tiêu: cùng loại dữ liệu của cùng một mã thì chỉ gọi TCBS một lần trong khoảng hiệu lực.

- DAILY      : dữ liệu theo phiên. Một lần/phiên đã chốt; trước giờ chốt thì dùng lại trong TTL ngắn.
- PERIODIC   : BCTC, chỉ số theo quý. Ngoài mùa công bố: 7 ngày; trong mùa: 1 ngày.
- STATIC     : hồ sơ công ty, ban lãnh đạo, ngành... 30 ngày.
- IMMUTABLE  : chi tiết một tin theo id. Gọi một lần là đủ.
- CANDLES    : nến giá — xử lý riêng, gọi bù phần thiếu (xem service.get_candles).
"""

from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    DAILY = "daily"
    PERIODIC = "periodic"
    STATIC = "static"
    IMMUTABLE = "immutable"
    CANDLES = "candles"


class Normalizer(StrEnum):
    NONE = "none"
    FOREIGN = "foreign"
    FINANCIAL = "financial"
    EVENT = "event"


@dataclass(frozen=True)
class Policy:
    kind: Kind
    normalizer: Normalizer = Normalizer.NONE
    ttl_days: int = 0  # cho PERIODIC/STATIC (PERIODIC tự rút về 1 ngày trong mùa BCTC)
    event_kind: str | None = None  # cho Normalizer.EVENT


_FIN = Policy(Kind.PERIODIC, Normalizer.FINANCIAL, ttl_days=7)
_PERIODIC_RAW = Policy(Kind.PERIODIC, ttl_days=7)
_DAILY = Policy(Kind.DAILY)
_STATIC = Policy(Kind.STATIC, ttl_days=30)

POLICIES: dict[str, Policy] = {
    # Giá
    "getLongTermCandleChart": Policy(Kind.CANDLES),
    "getPriceVolatility": _DAILY,
    "getRsRating": _DAILY,
    "getTechnicalIndicator": _DAILY,
    "getStockRatio": _DAILY,
    "getTickerOverview": _DAILY,
    "getGaugeChart": _DAILY,
    # Dòng tiền
    "getVolumeAndForeign": Policy(Kind.DAILY, Normalizer.FOREIGN),
    "getMarketForeignVal": _DAILY,
    "getInvestorClassify": _DAILY,
    "getFlowMarketValuePercentTrading": _DAILY,
    # Thị trường
    "getMarketBreadth": _DAILY,
    "getMarketVolatility": _DAILY,
    "getMarketLeader": _DAILY,
    "getIndustryIndex": _DAILY,
    # Khuyến nghị CTCK
    "getGeneralRating": _DAILY,
    "getStockRecommend": _DAILY,
    "getHistoryRecommendation": Policy(Kind.DAILY, Normalizer.EVENT, event_kind="recommendation"),
    # Sự kiện, sở hữu
    "getTickerEventNews": Policy(Kind.DAILY, Normalizer.EVENT, event_kind="event"),
    "getTickerActivityNews": Policy(Kind.DAILY, Normalizer.EVENT, event_kind="activity"),
    "getInsiderDealing": Policy(Kind.DAILY, Normalizer.EVENT, event_kind="insider"),
    "getDividendPaymentHistories": Policy(Kind.PERIODIC, Normalizer.EVENT, ttl_days=7, event_kind="dividend"),
    "getLargeShareHolders": Policy(Kind.STATIC, ttl_days=7),
    "getEventNewsDetail": Policy(Kind.IMMUTABLE),
    "getActivityNewsDetail": Policy(Kind.IMMUTABLE),
    # BCTC và chỉ số
    "getIncomeStatementForBank": _FIN,
    "getIncomeStatementForNonBank": _FIN,
    "getBalanceSheetForBank": _FIN,
    "getBalanceSheetForNonBank": _FIN,
    "getCashFlowForBank": _FIN,
    "getCashFlowForNonBank": _FIN,
    "getFinancialRatioForBank": _FIN,
    "getFinancialRatioForNonBank": _FIN,
    "getBusinessResults": _PERIODIC_RAW,
    "getProjectionRatio": _PERIODIC_RAW,
    "getCashFlowAnalyze": _PERIODIC_RAW,
    "getFinancialdata": _PERIODIC_RAW,
    "getAssetProPortion": _PERIODIC_RAW,
    "getFiTimeSeries": _DAILY,
    "getIncomeStatementIndustryForBank": _PERIODIC_RAW,
    "getIncomeStatementIndustryForNonBank": _PERIODIC_RAW,
    "getBalanceSheetIndustryForBank": _PERIODIC_RAW,
    "getBalanceSheetIndustryForNonBank": _PERIODIC_RAW,
    "getCashFlowIndustryForBank": _PERIODIC_RAW,
    "getCashFlowIndustryForNonBank": _PERIODIC_RAW,
    "getFinancialRatioIndustryForBank": _PERIODIC_RAW,
    "getFinancialRatioIndustryForNonBank": _PERIODIC_RAW,
    # Hồ sơ
    "getCompanyOverview": _STATIC,
    "getKeyOfficers": _STATIC,
    "getSubCompany": _STATIC,
    "getListAuditFirm": _STATIC,
    "getIndustries": _STATIC,
    "getStockSameIndustry": _STATIC,
    "getTooltip": _STATIC,
}

DEFAULT_POLICY = _DAILY  # tool chưa phân loại: an toàn nhất là mỗi phiên một lần


def policy_for(tool: str) -> Policy:
    return POLICIES.get(tool, DEFAULT_POLICY)
