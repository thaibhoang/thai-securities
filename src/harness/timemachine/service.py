"""TcbsData: cổng duy nhất lấy dữ liệu TCBS, có cache trên Postgres.

Quy tắc:
1. Mọi lời gọi thật được ghi vào tcbs_calls (kể cả lỗi), không bao giờ sửa/xoá.
2. Trước khi gọi, tra cache theo chính sách của tool; trúng thì không gọi TCBS.
3. Advisory lock theo cache_key: nhiều luồng cùng xin một dữ liệu thì chỉ một luồng gọi.
4. Kết quả được chuẩn hoá vào bảng riêng (giá, khối ngoại, BCTC, sự kiện) để truy vấn theo as_of.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, text

from harness.config import Settings, get_settings
from harness.timemachine import normalize as N
from harness.timemachine.clock import (
    DataDay,
    business_days_between,
    current_data_day,
    in_reporting_season,
    now_vn,
    quarter_end,
    to_unix_day,
)
from harness.timemachine.policies import Kind, Normalizer, Policy, policy_for
from harness.timemachine.transport import Transport

log = logging.getLogger(__name__)

CANDLE_TOOL = "getLongTermCandleChart"
MAX_BARS_PER_CALL = 250


def candle_params(instrument: str, ticker: str, to: date, n: int) -> dict[str, Any]:
    return {"type": instrument, "ticker": ticker, "resolution": "D", "to": to_unix_day(to), "countBack": n}


def cache_key(tool: str, params: dict[str, Any]) -> str:
    return f"{tool}|{N.canonical_json(params)}"


@dataclass
class Stats:
    hits: int = 0
    calls: int = 0
    errors: int = 0


class TcbsData:
    def __init__(
        self,
        engine: Engine,
        transport: Transport,
        settings: Settings | None = None,
        run_id: str | None = None,
        snapshot_id: str | None = None,
        clock: Callable[[], datetime] = now_vn,
    ):
        self.engine = engine
        self.transport = transport
        self.s = settings or get_settings()
        self.run_id = run_id
        self.snapshot_id = snapshot_id
        self.clock = clock
        self.stats = Stats()

    # ------------------------------------------------------------------ public

    def get(self, tool: str, params: dict[str, Any]) -> Any:
        """Lấy dữ liệu của một tool (trừ nến — dùng get_candles)."""
        pol = policy_for(tool)
        if pol.kind is Kind.CANDLES:
            raise ValueError("Dùng get_candles() cho nến")
        key = cache_key(tool, params)
        now = self.clock()
        dd = current_data_day(self.s, now)

        with self.engine.begin() as c:
            self._lock(c, key)
            row = c.execute(
                text(
                    "SELECT id, response, data_date, provisional, called_at FROM tcbs_calls "
                    "WHERE cache_key = :k AND status = 'ok' ORDER BY called_at DESC LIMIT 1"
                ),
                {"k": key},
            ).first()
            if row and self._valid(pol, row, dd, now):
                self._request(c, tool, key, hit=True, call_id=row.id)
                return row.response

            payload, call_id = self._fetch(c, tool, params, key, dd)
            self._normalize(c, tool, pol, params, payload, call_id, now)
            self._request(c, tool, key, hit=False, call_id=call_id)
            return payload

    def record(
        self, tool: str, params: dict[str, Any], payload: Any = None, error: str | None = None,
        duration_ms: int = 0,
    ) -> int:
        """Ghi một lời gọi TCBS đã xảy ra ở nơi khác (connector Claude, qua hook) như thể chính harness gọi.

        Luôn ghi vào tcbs_calls (mọi lời gọi thật đều được lưu, kể cả khi cache còn hiệu lực).
        error != None: chỉ ghi dòng lỗi, không chuẩn hoá. Trả về id trong tcbs_calls.
        """
        pol = policy_for(tool)
        key = cache_key(tool, params)
        candles = pol.kind is Kind.CANDLES
        # Nến: khoá và data_requests theo mã, giống get_candles.
        req_key = f"{CANDLE_TOOL}|{params.get('ticker')}" if candles else key
        now = self.clock()
        dd = current_data_day(self.s, now)
        t0 = time.monotonic()
        with self.engine.begin() as c:
            self._lock(c, req_key)
            if error is not None:
                self.stats.errors += 1
                return self._insert_call(c, tool, params, key, dd, "error", None, error, t0, duration_ms)
            self.stats.calls += 1
            call_id = self._insert_call(c, tool, params, key, dd, "ok", payload, None, t0, duration_ms)
            if candles:
                self._record_candles(c, params, payload, call_id, dd, now)
            else:
                self._normalize(c, tool, pol, params, payload, call_id, now)
            self._request(c, tool, req_key, hit=False, call_id=call_id)
            return call_id

    def _record_candles(self, c, params, payload, call_id, dd: DataDay, now: datetime) -> None:
        """Nến đến từ ngoài: suy ra bước init/forward/backward từ `to`, `countBack` và candle_sync hiện tại.

        Không được gọi TCBS ở đây: phát hiện điều chỉnh giá thì đánh dấu needs_reload để lượt sau tải lại 250 phiên.
        """
        ticker = params["ticker"]
        instrument = params.get("type", "stock")
        to = datetime.fromtimestamp(int(params["to"]), UTC).date()
        n = int(params["countBack"])
        bars = N.candles(payload)
        sync = c.execute(text("SELECT * FROM candle_sync WHERE ticker=:t"), {"t": ticker}).first()
        reload = False
        # Đủ cửa sổ tải lại, hoặc đã chạm phiên đầu tiên. Phản hồi rỗng không bao giờ được coi là tải lại.
        full = bool(bars) and (n >= MAX_BARS_PER_CALL or len(bars) < n)
        if sync is None or (sync.needs_reload and to >= sync.synced_to and full):
            mode = "init"
        elif to >= sync.synced_to:
            # Không chồng lên đoạn đã có -> không chắc liên tục, coi như bắt đầu đoạn mới.
            mode = "forward" if not bars or bars[0].trade_date <= sync.synced_to else "init"
            # Đang chờ tải lại mà lời gọi ngắn: vẫn giữ cờ (forward không bao giờ xoá cờ).
            reload = sync.needs_reload or (mode == "forward" and self._adjusted(c, ticker, bars, sync.synced_to))
            if reload:
                log.info("Phát hiện điều chỉnh giá %s khi ingest, đánh dấu tải lại", ticker)
        elif to < sync.synced_from:
            # TCBS trả n phiên mới nhất <= to, nên đoạn mới liền với đoạn cũ khi giữa `to` và synced_from không còn
            # ngày làm việc nào. Không liền thì chỉ cập nhật giá, không nới synced_from qua khoảng trống.
            adjacent = business_days_between(to, sync.synced_from - timedelta(days=1)) == 0
            mode = "backward" if adjacent else "patch"
        else:
            mode = "patch"  # nằm trong đoạn đã có: chỉ cập nhật giá
        self._apply_candles(c, ticker, instrument, mode, to, n, bars, call_id, dd, now, reload)

    def get_candles(
        self, ticker: str, instrument: str = "stock", to_date: date | None = None, count: int = 250
    ) -> list[N.Bar]:
        """Nến ngày kết thúc ở to_date (mặc định phiên hiện tại). Chỉ gọi TCBS cho phần DB còn thiếu."""
        now = self.clock()
        dd = current_data_day(self.s, now)
        to_date = min(to_date or dd.day, dd.day)
        key = f"{CANDLE_TOOL}|{ticker}"
        fetched_any = False
        last_call: int | None = None

        with self.engine.begin() as c:
            self._lock(c, key)
            for _ in range(40):
                action = self._candle_action(c, ticker, to_date, count, dd, now)
                if action is None:
                    break
                fetched_any = True
                last_call = self._candle_fetch(c, ticker, instrument, action, dd, now)

            if last_call is None:
                last_call = c.execute(
                    text("SELECT id FROM tcbs_calls WHERE tool=:t AND params->>'ticker'=:tk AND status='ok' "
                         "ORDER BY called_at DESC LIMIT 1"),
                    {"t": CANDLE_TOOL, "tk": ticker},
                ).scalar()
            self._request(c, CANDLE_TOOL, key, hit=not fetched_any, call_id=last_call)

            rows = c.execute(
                text(
                    "SELECT trade_date, open, high, low, close, volume FROM prices_daily "
                    "WHERE ticker=:t AND trade_date <= :d ORDER BY trade_date DESC LIMIT :n"
                ),
                {"t": ticker, "d": to_date, "n": count},
            ).all()
        return [N.Bar(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), int(r[5])) for r in reversed(rows)]

    # ------------------------------------------------------------ plan (chỉ đọc)

    def is_fresh(self, tool: str, params: dict[str, Any]) -> bool:
        """Cache của lời gọi này còn hiệu lực không. Chỉ đọc DB, không khoá, không ghi."""
        pol = policy_for(tool)
        now = self.clock()
        dd = current_data_day(self.s, now)
        with self.engine.connect() as c:
            row = c.execute(
                text("SELECT id, response, data_date, provisional, called_at FROM tcbs_calls "
                     "WHERE cache_key = :k AND status = 'ok' ORDER BY called_at DESC LIMIT 1"),
                {"k": cache_key(tool, params)},
            ).first()
        return bool(row and self._valid(pol, row, dd, now))

    def next_candle_call(self, ticker: str, instrument: str = "stock", count: int = 250) -> dict[str, Any] | None:
        """Tham số của bước nến tiếp theo get_candles sẽ gọi (init/forward/backward), None nếu đã đủ. Chỉ đọc."""
        now = self.clock()
        dd = current_data_day(self.s, now)
        with self.engine.connect() as c:
            action = self._candle_action(c, ticker, dd.day, count, dd, now)
        if action is None:
            return None
        _, to, n = action
        return candle_params(instrument, ticker, to, n)

    # --------------------------------------------------------------- cache

    def _valid(self, pol: Policy, row: Any, dd: DataDay, now: datetime) -> bool:
        age = now - row.called_at
        match pol.kind:
            case Kind.IMMUTABLE:
                return True
            case Kind.STATIC:
                return age < timedelta(days=pol.ttl_days)
            case Kind.PERIODIC:
                ttl = 1 if in_reporting_season(dd.day) else pol.ttl_days
                return age < timedelta(days=ttl)
            case Kind.DAILY:
                if row.data_date != dd.day:
                    return False
                if not row.provisional:
                    return True
                return dd.provisional and age < timedelta(minutes=self.s.provisional_ttl_min)
        return False

    @staticmethod
    def _lock(c: Connection, key: str) -> None:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})

    def _request(self, c: Connection, tool: str, key: str, hit: bool, call_id: int | None) -> None:
        if hit:
            self.stats.hits += 1
        c.execute(
            text("INSERT INTO data_requests (tool, cache_key, hit, call_id, run_id, requested_at) "
                 "VALUES (:t,:k,:h,:c,:r,:at)"),
            {"t": tool, "k": key, "h": hit, "c": call_id, "r": self.run_id, "at": self.clock()},
        )
        if self.snapshot_id and call_id is not None:
            c.execute(
                text(
                    "INSERT INTO snapshot_items (snapshot_id, call_id, tool, cache_key) VALUES (:s,:c,:t,:k) "
                    "ON CONFLICT (snapshot_id, cache_key) DO UPDATE SET call_id = EXCLUDED.call_id"
                ),
                {"s": self.snapshot_id, "c": call_id, "t": tool, "k": key},
            )

    def _fetch(self, c: Connection, tool: str, params: dict, key: str, dd: DataDay) -> tuple[Any, int]:
        t0 = time.monotonic()
        try:
            payload = self.transport.call(tool, params)
        except Exception as e:
            self.stats.errors += 1
            # Ghi lỗi bằng kết nối riêng để không mất khi transaction hiện tại rollback.
            with self.engine.begin() as c2:
                self._insert_call(c2, tool, params, key, dd, "error", None, str(e), t0)
            raise
        self.stats.calls += 1
        return payload, self._insert_call(c, tool, params, key, dd, "ok", payload, None, t0)

    def _insert_call(self, c, tool, params, key, dd, status, payload, error, t0, ms: int | None = None) -> int:
        body = N.canonical_json(payload) if payload is not None else None
        return c.execute(
            text(
                "INSERT INTO tcbs_calls (tool, params, cache_key, data_date, provisional, status, error, "
                "duration_ms, response, response_sha256, response_bytes, run_id, called_at) VALUES "
                "(:tool, CAST(:params AS jsonb), :key, :dd, :prov, :status, :error, :ms, CAST(:resp AS jsonb), "
                ":sha, :bytes, :run, :at) RETURNING id"
            ),
            {
                "tool": tool, "params": N.canonical_json(params), "key": key, "dd": dd.day,
                "prov": dd.provisional, "status": status, "error": error,
                "ms": ms if ms is not None else int((time.monotonic() - t0) * 1000), "resp": body,
                "sha": N.sha256(payload) if payload is not None else None,
                "bytes": len(body.encode()) if body else None, "run": self.run_id, "at": self.clock(),
            },
        ).scalar_one()

    # ----------------------------------------------------------- normalize

    def _normalize(self, c, tool, pol: Policy, params, payload, call_id, now: datetime) -> None:
        match pol.normalizer:
            case Normalizer.FOREIGN:
                for r in N.foreign_flow(payload):
                    r["ticker"] = r["ticker"] or params.get("ticker")
                    c.execute(
                        text(
                            "INSERT INTO foreign_flow_daily (ticker, trade_date, foreign_buy, foreign_sell, "
                            "net_foreign_vol, total_volume, rs_rank, source_call_id) VALUES (:ticker, :trade_date, "
                            ":foreign_buy, :foreign_sell, :net_foreign_vol, :total_volume, :rs_rank, :cid) "
                            "ON CONFLICT (ticker, trade_date) DO UPDATE SET foreign_buy=EXCLUDED.foreign_buy, "
                            "foreign_sell=EXCLUDED.foreign_sell, net_foreign_vol=EXCLUDED.net_foreign_vol, "
                            "total_volume=EXCLUDED.total_volume, rs_rank=EXCLUDED.rs_rank, "
                            "last_seen_at=now(), source_call_id=EXCLUDED.source_call_id"
                        ),
                        {**r, "cid": call_id},
                    )
            case Normalizer.FINANCIAL:
                self._normalize_financial(c, tool, params, payload, call_id, now)
            case Normalizer.EVENT:
                ticker = params.get("ticker", "")
                for e in N.events(payload):
                    c.execute(
                        text(
                            "INSERT INTO ticker_events (ticker, kind, external_id, event_date, title, data, "
                            "source_call_id) VALUES (:t, :k, :x, :d, :title, CAST(:data AS jsonb), :cid) "
                            "ON CONFLICT (ticker, kind, external_id) DO UPDATE SET data=EXCLUDED.data, "
                            "event_date=COALESCE(ticker_events.event_date, EXCLUDED.event_date), "
                            "last_seen_at=now(), source_call_id=EXCLUDED.source_call_id"
                        ),
                        {"t": e["data"].get("ticker") or ticker, "k": pol.event_kind, "x": e["external_id"],
                         "d": e["event_date"], "title": e["title"], "data": N.canonical_json(e["data"]),
                         "cid": call_id},
                    )

    def _normalize_financial(self, c, tool, params, payload, call_id, now: datetime) -> None:
        ticker = params["ticker"]
        today = now.date()
        had_any = c.execute(
            text("SELECT EXISTS (SELECT 1 FROM financial_periods WHERE ticker=:t AND tool=:tool)"),
            {"t": ticker, "tool": tool},
        ).scalar()
        for p in N.financial_periods(payload, params.get("yearly")):
            pend = quarter_end(p["year"], p["quarter"])
            ident = {"t": ticker, "tool": tool, "pt": p["period_type"], "y": p["year"], "q": p["quarter"]}
            old = c.execute(
                text("SELECT data FROM financial_periods WHERE ticker=:t AND tool=:tool AND period_type=:pt "
                     "AND year=:y AND quarter=:q"),
                ident,
            ).first()
            data_json = N.canonical_json(p["data"])
            if old is None:
                # Thấy lần đầu lúc nạp lịch sử (hoặc kỳ đã cũ) -> không biết ngày công bố thật,
                # dùng giả định hết kỳ + report_lag_days. Thấy lần đầu khi đang theo dõi -> ngày thấy là ngày biết.
                backfilled = (not had_any) or (today - pend).days > 120
                knowledge = pend + timedelta(days=self.s.report_lag_days) if backfilled else today
                c.execute(
                    text(
                        "INSERT INTO financial_periods (ticker, tool, period_type, year, quarter, period_end, data, "
                        "backfilled, knowledge_date, source_call_id) VALUES (:t, :tool, :pt, :y, :q, :pend, "
                        "CAST(:data AS jsonb), :bf, :kd, :cid)"
                    ),
                    {**ident, "pend": pend, "data": data_json, "bf": backfilled, "kd": knowledge, "cid": call_id},
                )
            elif N.canonical_json(old.data) != data_json:
                c.execute(
                    text("INSERT INTO financial_period_revisions (ticker, tool, period_type, year, quarter, old_data, "
                         "source_call_id) VALUES (:t, :tool, :pt, :y, :q, CAST(:old AS jsonb), :cid)"),
                    {**ident, "old": N.canonical_json(old.data), "cid": call_id},
                )
                c.execute(
                    text("UPDATE financial_periods SET data=CAST(:data AS jsonb), last_seen_at=now(), "
                         "last_changed_at=now(), source_call_id=:cid WHERE ticker=:t AND tool=:tool "
                         "AND period_type=:pt AND year=:y AND quarter=:q"),
                    {**ident, "data": data_json, "cid": call_id},
                )
            else:
                c.execute(
                    text("UPDATE financial_periods SET last_seen_at=now() WHERE ticker=:t AND tool=:tool "
                         "AND period_type=:pt AND year=:y AND quarter=:q"),
                    ident,
                )

    # -------------------------------------------------------------- candles

    def _candle_action(self, c, ticker, to_date, count, dd: DataDay, now) -> tuple[str, date, int] | None:
        sync = c.execute(text("SELECT * FROM candle_sync WHERE ticker=:t"), {"t": ticker}).first()
        if sync is None or sync.needs_reload:
            return ("init", to_date, MAX_BARS_PER_CALL)

        stale_today = (
            sync.synced_to == to_date
            and sync.to_provisional
            and not (dd.provisional and now - sync.synced_at < timedelta(minutes=self.s.provisional_ttl_min))
        )
        if sync.synced_to < to_date or stale_today:
            n = business_days_between(sync.synced_to, to_date) + 2
            return ("forward", to_date, n) if n <= MAX_BARS_PER_CALL else ("init", to_date, MAX_BARS_PER_CALL)

        have = c.execute(
            text("SELECT count(*) FROM prices_daily WHERE ticker=:t AND trade_date BETWEEN :a AND :b"),
            {"t": ticker, "a": sync.synced_from, "b": to_date},
        ).scalar()
        if have < count and not sync.history_complete:
            return ("backward", sync.synced_from - timedelta(days=1), min(MAX_BARS_PER_CALL, count - have + 1))
        return None

    def _candle_fetch(self, c, ticker, instrument, action, dd: DataDay, now) -> int:
        mode, to, n = action
        params = candle_params(instrument, ticker, to, n)
        payload, call_id = self._fetch(c, CANDLE_TOOL, params, cache_key(CANDLE_TOOL, params), dd)
        bars = N.candles(payload)
        sync = c.execute(text("SELECT * FROM candle_sync WHERE ticker=:t"), {"t": ticker}).first()

        if mode == "forward" and sync is not None and self._adjusted(c, ticker, bars, sync.synced_to):
            # Giá quá khứ bị điều chỉnh (chia cổ tức...) -> tải lại cả cửa sổ, lưu bản cũ vào price_revisions.
            log.info("Phát hiện điều chỉnh giá %s, tải lại 250 phiên", ticker)
            params = {**params, "countBack": MAX_BARS_PER_CALL}
            payload, call_id = self._fetch(c, CANDLE_TOOL, params, cache_key(CANDLE_TOOL, params), dd)
            bars = N.candles(payload)
            mode = "init"

        self._apply_candles(c, ticker, instrument, mode, to, n, bars, call_id, dd, now)
        return call_id

    def _apply_candles(self, c, ticker, instrument, mode, to: date, n: int, bars: list[N.Bar], call_id: int,
                       dd: DataDay, now: datetime, needs_reload: bool = False) -> None:
        self._upsert_bars(c, ticker, instrument, bars, dd, call_id)
        sync = c.execute(text("SELECT 1 FROM candle_sync WHERE ticker=:t"), {"t": ticker}).first()
        newest = bars[-1].trade_date if bars else to
        oldest = bars[0].trade_date if bars else to
        to_prov = dd.provisional and newest == dd.day
        hit_start = len(bars) < n  # TCBS trả ít hơn yêu cầu -> đã tới phiên đầu tiên của mã

        if sync is None or mode == "init":
            c.execute(
                text(
                    "INSERT INTO candle_sync (ticker, instrument, synced_from, synced_to, to_provisional, "
                    "history_complete, synced_at, needs_reload) VALUES (:t, :i, :f, :to, :p, :h, :now, :r) "
                    "ON CONFLICT (ticker) DO UPDATE SET synced_from=EXCLUDED.synced_from, "
                    "synced_to=EXCLUDED.synced_to, to_provisional=EXCLUDED.to_provisional, "
                    "history_complete=EXCLUDED.history_complete, synced_at=EXCLUDED.synced_at, "
                    "needs_reload=EXCLUDED.needs_reload"
                ),
                # Không có bar nào ở cuối (vd ngày nghỉ) vẫn coi là đã đồng bộ tới `to`.
                {"t": ticker, "i": instrument, "f": oldest, "to": max(to, newest), "p": to_prov, "h": hit_start,
                 "now": now, "r": needs_reload},
            )
        elif mode == "forward":
            c.execute(
                text("UPDATE candle_sync SET synced_to=:to, to_provisional=:p, synced_at=:now, "
                     "needs_reload = needs_reload OR :r WHERE ticker=:t"),
                {"t": ticker, "to": max(to, newest), "p": to_prov, "now": now, "r": needs_reload},
            )
        elif mode == "backward":
            c.execute(
                text("UPDATE candle_sync SET synced_from=LEAST(synced_from, :f), history_complete=:h, "
                     "synced_at=:now WHERE ticker=:t"),
                {"t": ticker, "f": oldest, "h": hit_start or not bars, "now": now},
            )

    @staticmethod
    def _adjusted(c, ticker: str, bars: list[N.Bar], synced_to: date) -> bool:
        overlap = [b for b in bars if b.trade_date <= synced_to]
        if not overlap:
            return False
        stored = dict(
            c.execute(
                text("SELECT trade_date, close FROM prices_daily WHERE ticker=:t AND NOT provisional "
                     "AND trade_date = ANY(:ds)"),
                {"t": ticker, "ds": [b.trade_date for b in overlap]},
            ).all()
        )
        return any(b.trade_date in stored and abs(float(stored[b.trade_date]) - b.close) > 1e-6 for b in overlap)

    @staticmethod
    def _upsert_bars(c, ticker, instrument, bars: list[N.Bar], dd: DataDay, call_id: int) -> None:
        if not bars:
            return
        old = {
            r.trade_date: r
            for r in c.execute(
                text("SELECT trade_date, open, high, low, close, volume, provisional FROM prices_daily "
                     "WHERE ticker=:t AND trade_date = ANY(:ds)"),
                {"t": ticker, "ds": [b.trade_date for b in bars]},
            )
        }
        for b in bars:
            prov = dd.provisional and b.trade_date == dd.day
            o = old.get(b.trade_date)
            new_vals = {"open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume}
            if o is not None and not o.provisional:
                old_vals = {"open": float(o.open), "high": float(o.high), "low": float(o.low),
                            "close": float(o.close), "volume": int(o.volume)}
                if old_vals != new_vals:
                    c.execute(
                        text("INSERT INTO price_revisions (ticker, trade_date, old_values, new_values, source_call_id) "
                             "VALUES (:t, :d, CAST(:o AS jsonb), CAST(:n AS jsonb), :cid)"),
                        {"t": ticker, "d": b.trade_date, "o": N.canonical_json(old_vals),
                         "n": N.canonical_json(new_vals), "cid": call_id},
                    )
            c.execute(
                text(
                    "INSERT INTO prices_daily (ticker, instrument, trade_date, open, high, low, close, volume, "
                    "provisional, source_call_id) VALUES (:t, :i, :d, :open, :high, :low, :close, :volume, :p, :cid) "
                    "ON CONFLICT (ticker, trade_date) DO UPDATE SET open=EXCLUDED.open, high=EXCLUDED.high, "
                    "low=EXCLUDED.low, close=EXCLUDED.close, volume=EXCLUDED.volume, "
                    "provisional=EXCLUDED.provisional, last_seen_at=now(), source_call_id=EXCLUDED.source_call_id"
                ),
                {"t": ticker, "i": instrument, "d": b.trade_date, **new_vals, "p": prov, "cid": call_id},
            )
