from functools import lru_cache

from sqlalchemy import Engine, create_engine

from harness.config import get_settings


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    return create_engine(url or get_settings().database_url, pool_size=10, max_overflow=5, future=True)
