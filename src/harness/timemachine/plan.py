"""Kế hoạch lời gọi TCBS còn thiếu cho lượt cron qua connector Claude.

Cùng bộ dữ liệu với snapshot (`snapshot.ticker_requests`, nến 250 phiên, VNINDEX/VN30), cùng chính sách cache
(`TcbsData.is_fresh`, `TcbsData.next_candle_call`). Chỉ đọc DB, không gọi mạng.
"""

import json
import re
from pathlib import Path
from typing import Any

from harness.timemachine.ingest import HOOK_TOOL_PREFIX
from harness.timemachine.service import CANDLE_TOOL, TcbsData
from harness.timemachine.snapshot import CANDLE_COUNT, INDICES, ticker_requests


def read_watchlist(path: Path) -> list[str]:
    """Mỗi dòng một mã; `#` là chú thích; không phân biệt hoa thường; bỏ trùng, giữ thứ tự."""
    out: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        t = line.split("#", 1)[0].strip().upper()
        if t and re.fullmatch(r"[A-Z0-9]{1,10}", t) and t not in out:
            out.append(t)
    return out


def build_plan(tm: TcbsData, tickers: list[str], count: int = CANDLE_COUNT) -> list[dict[str, Any]]:
    """Danh sách {tool, params} còn thiếu, theo thứ tự: nến chỉ số, rồi từng mã (nến, các tool khác)."""
    plan: list[dict[str, Any]] = []

    def candle(ticker: str, instrument: str) -> None:
        p = tm.next_candle_call(ticker, instrument, count)
        if p is not None:
            plan.append({"tool": CANDLE_TOOL, "params": p})

    for idx in INDICES:
        candle(idx, "index")
    for t in tickers:
        candle(t, "stock")
        for tool, params in ticker_requests(t):
            if not tm.is_fresh(tool, params):
                plan.append({"tool": tool, "params": params})
    return plan


def render_prompt(plan: list[dict[str, Any]], tool_prefix: str = "tcinvest-") -> str:
    """Prompt cho `claude -p`: gọi đúng từng lời gọi, tham số nguyên văn, không làm gì khác."""
    lines = [
        "Bạn là bộ nạp dữ liệu. Gọi lần lượt từng lời gọi dưới đây, mỗi lời gọi đúng một lần, bằng tool có tên ghi ở",
        "đầu dòng, với tham số đúng nguyên văn JSON sau tên tool (giữ nguyên kiểu số và chuỗi, không thêm bớt tham số).",
        "Có thể gọi song song nhiều tool một lúc. Không gọi tool nào khác. Không phân tích, không tóm tắt kết quả.",
        "Lời gọi nào lỗi thì bỏ qua, không thử lại.",
        "",
    ]
    for i, c in enumerate(plan, 1):
        params = json.dumps(c["params"], ensure_ascii=False, separators=(",", ":"))
        lines.append(f"{i}. {HOOK_TOOL_PREFIX}{tool_prefix}{c['tool']} {params}")
    lines += ["", "Gọi xong tất cả thì trả lời đúng một chữ: DONE."]
    return "\n".join(lines)
