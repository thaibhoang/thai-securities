"""Cấu hình đọc từ biến môi trường / file .env."""

from datetime import time
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DEFAULT_INGEST_SPOOL = Path.home() / ".local" / "state" / "vn-invest-harness" / "ingest_spool.jsonl"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://harness:harness@localhost:54320/harness"

    # TCBS MCP gọi trực tiếp (streamable HTTP, Bearer token tĩnh). TCBS hiện không cấp token cho app;
    # luồng chính lấy dữ liệu qua connector Claude (xem README, `harness ingest`).
    tcbs_mcp_url: str = ""
    tcbs_mcp_token: str = ""
    tcbs_tool_prefix: str = "tcinvest-"

    # Giới hạn gọi TCBS: số lời gọi song song và khoảng nghỉ tối thiểu giữa 2 lời gọi.
    tcbs_max_concurrency: int = 4
    tcbs_min_interval_ms: int = 150
    tcbs_timeout_s: float = 30.0

    # Sau giờ này (giờ VN), dữ liệu phiên hôm nay coi là chốt; trước giờ này chỉ là tạm.
    data_final_cutoff: time = time(17, 0)
    # Dữ liệu tạm (trong phiên / trước cutoff) được dùng lại trong bao nhiêu phút.
    provisional_ttl_min: int = 30

    # Danh sách mã cho lượt cron (`harness plan`): mỗi dòng một mã, `#` là chú thích.
    watchlist_file: Path = Path("watchlist.txt")

    # Payload hook chưa ghi được vào DB (Postgres tắt...) được cất ở đây; ghi lại bằng `harness ingest --replay`.
    ingest_spool_file: Path = DEFAULT_INGEST_SPOOL

    # Giả định độ trễ công bố BCTC khi chạy lại quá khứ (ngày sau khi hết quý).
    report_lag_days: int = 45


@lru_cache
def get_settings() -> Settings:
    return Settings()
