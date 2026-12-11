"""CLI: harness <lệnh>. Chạy `uv run harness --help`."""

import json
import logging
from datetime import date
from pathlib import Path

import typer
from sqlalchemy import text

from harness.config import get_settings
from harness.db import get_engine

app = typer.Typer(help="Harness đầu tư — tầng dữ liệu TCBS", no_args_is_help=True)
db_app = typer.Typer(help="Quản lý database", no_args_is_help=True)
app.add_typer(db_app, name="db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpx2", "mcp"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


def _tm(snapshot_id: str | None = None, run_id: str | None = None):
    from harness.timemachine import McpTransport, TcbsData

    s = get_settings()
    return TcbsData(get_engine(), McpTransport(s), s, run_id=run_id, snapshot_id=snapshot_id)


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Tạo/cập nhật schema (alembic upgrade head)."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    command.upgrade(cfg, "head")
    typer.echo("Schema đã cập nhật.")


@app.command()
def tools() -> None:
    """Liệt kê tool mà TCBS MCP đang cung cấp (kiểm tra kết nối + prefix)."""
    from harness.timemachine import McpTransport

    t = McpTransport(get_settings())
    try:
        for name in sorted(t.list_tools()):
            typer.echo(name)
    finally:
        t.close()


@app.command()
def fetch(tool: str, param: list[str] = typer.Option([], "--param", "-p", help="key=value, lặp lại được")) -> None:
    """Gọi một tool qua cache. Ví dụ: harness fetch getVolumeAndForeign -p ticker=FPT"""
    params: dict = {}
    for kv in param:
        k, v = kv.split("=", 1)
        params[k] = int(v) if v.lstrip("-").isdigit() else v
    tm = _tm()
    try:
        out = tm.get(tool, params)
    finally:
        tm.transport.close()
    typer.echo(json.dumps(out, ensure_ascii=False, indent=2)[:4000])
    typer.echo(f"\nTCBS calls: {tm.stats.calls}, cache hits: {tm.stats.hits}", err=True)


def _tm_offline():
    """TcbsData chỉ để đọc cache (plan): transport giả, gọi TCBS là lỗi."""
    from harness.timemachine import FakeTransport, TcbsData

    def refuse(tool, params):
        raise RuntimeError("plan không gọi TCBS")

    s = get_settings()
    return TcbsData(get_engine(), FakeTransport(refuse), s)


@app.command()
def plan(
    watchlist: Path = typer.Option(None, help="File danh sách mã (mặc định WATCHLIST_FILE / watchlist.txt)"),
    prompt: bool = typer.Option(False, "--prompt", help="In prompt cho claude -p thay vì JSON"),
    save: Path = typer.Option(None, help="Ghi thêm danh sách lời gọi (JSON) vào file này"),
    count: int = typer.Option(250, help="Số phiên nến cần có cho mỗi mã"),
) -> None:
    """In các lời gọi TCBS còn thiếu (JSON) cho watchlist + VNINDEX/VN30. Không gọi mạng, không ghi DB."""
    from harness.timemachine.plan import build_plan, read_watchlist, render_prompt

    tm = _tm_offline()
    wl = watchlist or tm.s.watchlist_file
    if not Path(wl).is_file():
        typer.echo(f"Không thấy file watchlist: {wl}", err=True)
        raise typer.Exit(2)
    tickers = read_watchlist(wl)
    calls = build_plan(tm, tickers, count)
    if save:
        Path(save).write_text(json.dumps(calls, ensure_ascii=False), encoding="utf-8")
    if prompt:
        typer.echo(render_prompt(calls, tm.s.tcbs_tool_prefix))
    else:
        typer.echo(json.dumps(calls, ensure_ascii=False))
    typer.echo(f"plan: {len(calls)} lời gọi cho {len(tickers)} mã", err=True)


@app.command("snapshot-id")
def snapshot_id() -> None:
    """In id snapshot của phiên dữ liệu hiện tại (snap-YYYYMMDD), dùng cho lượt cron."""
    from harness.timemachine.clock import current_data_day

    typer.echo(f"snap-{current_data_day(get_settings()).day:%Y%m%d}")


@app.command("run-report")
def run_report_cmd(
    run_id: str = typer.Option(..., help="HARNESS_RUN_ID của lượt chạy"),
    plans: Path = typer.Option(..., help="Thư mục chứa plan-*.json của lượt chạy"),
    watchlist: Path = typer.Option(None, help="File danh sách mã (mặc định WATCHLIST_FILE)"),
) -> None:
    """Báo cáo lượt cron: số lời gọi đã ghi, còn thiếu, lệch kế hoạch. Thoát 1 nếu vẫn còn lời gọi thiếu."""
    from harness.timemachine.plan import build_plan, read_watchlist
    from harness.timemachine.report import run_report

    planned = [c for f in sorted(Path(plans).glob("plan-*.json")) for c in json.loads(f.read_text())]
    tm = _tm_offline()
    remaining = build_plan(tm, read_watchlist(watchlist or tm.s.watchlist_file))
    rep = run_report(tm.engine, run_id, planned, remaining)
    typer.echo(f"[{run_id}] đã ghi {rep.ok} lời gọi ok, {rep.errors} lỗi; còn thiếu {len(rep.remaining)}; "
               f"lệch kế hoạch {len(rep.off_plan)}")
    for c in rep.off_plan:
        typer.echo(f"  lệch kế hoạch: {c['tool']} {json.dumps(c['params'], ensure_ascii=False)}")
    for c in rep.remaining:
        typer.echo(f"  còn thiếu: {c['tool']} {json.dumps(c['params'], ensure_ascii=False)}")
    if rep.remaining:
        raise typer.Exit(1)


@app.command()
def ingest(replay: bool = typer.Option(False, "--replay", help="Ghi lại các payload đã cất trong spool")) -> None:
    """Hook PostToolUse: đọc payload của connector TCBS từ stdin và ghi vào Postgres. Luôn thoát 0.

    Chỉ ghi khi có biến HARNESS_RUN_ID (lượt cron); HARNESS_SNAPSHOT_ID gắn lời gọi vào snapshot.
    """
    import os
    import sys

    from harness.timemachine.ingest import handle_hook, replay_spool, spool_raw

    if replay:
        s = get_settings()
        done, left = replay_spool(s.ingest_spool_file, get_engine(), s)
        typer.echo(f"Đã ghi lại {done} payload, còn {left} trong {s.ingest_spool_file}")
        return
    raw = sys.stdin.read()
    if not os.environ.get("HARNESS_RUN_ID"):
        return
    try:
        s = get_settings()
        engine = get_engine()
    except Exception as e:  # cấu hình hỏng: vẫn không được làm hỏng lượt chạy của Claude, cất payload lại
        from harness import config

        typer.echo(f"ingest: {e}", err=True)
        spool_raw(config.DEFAULT_INGEST_SPOOL, raw, os.environ, str(e))
        return
    status = handle_hook(raw, os.environ, engine, s, s.ingest_spool_file)
    if status in ("spooled", "error"):
        typer.echo(f"ingest: {status}", err=True)


@app.command()
def candles(ticker: str, count: int = 30, index: bool = False) -> None:
    """Nến ngày (tự gọi bù phần còn thiếu)."""
    tm = _tm()
    try:
        bars = tm.get_candles(ticker.upper(), "index" if index else "stock", count=count)
    finally:
        tm.transport.close()
    for b in bars[-count:]:
        typer.echo(f"{b.trade_date}  O {b.open:>10,.0f}  H {b.high:>10,.0f}  L {b.low:>10,.0f}  "
                   f"C {b.close:>10,.0f}  V {b.volume:>12,}")
    typer.echo(f"TCBS calls: {tm.stats.calls}, cache hits: {tm.stats.hits}", err=True)


@app.command()
def snapshot(
    tickers: str = typer.Option(..., help="Danh sách mã, cách nhau dấu phẩy"),
    workers: int = 4,
) -> None:
    """Chụp snapshot phiên hiện tại cho các mã."""
    from harness.timemachine import McpTransport, TcbsData
    from harness.timemachine.clock import current_data_day
    from harness.timemachine.snapshot import run_snapshot

    s = get_settings()
    transport = McpTransport(s)
    dd = current_data_day(s)
    holder: dict = {}

    def factory(sid):
        holder["tm"] = TcbsData(get_engine(), transport, s, snapshot_id=sid)
        return holder["tm"]

    try:
        res = run_snapshot(factory, get_engine(), dd.day, [t.strip().upper() for t in tickers.split(",")], workers)
    finally:
        transport.close()
    st = holder["tm"].stats
    typer.echo(f"{res.snapshot_id} (as_of {res.as_of}{', TẠM' if dd.provisional else ''}): "
               f"{len(res.ok)} mã ok, {len(res.failed)} lỗi; TCBS calls {st.calls}, cache hits {st.hits}")
    for t, e in res.failed.items():
        typer.echo(f"  {t}: {e}", err=True)


@app.command()
def stats(days: int = 7) -> None:
    """Thống kê lượt gọi TCBS và tỷ lệ trúng cache."""
    with get_engine().connect() as c:
        rows = c.execute(
            text("SELECT tool, count(*) FILTER (WHERE hit) hits, count(*) FILTER (WHERE NOT hit) misses "
                 "FROM data_requests WHERE requested_at > now() - make_interval(days => :d) "
                 "GROUP BY tool ORDER BY misses DESC"),
            {"d": days},
        ).all()
        size = c.execute(text("SELECT pg_size_pretty(pg_database_size(current_database()))")).scalar()
    typer.echo(f"{'tool':40} {'hit':>8} {'gọi TCBS':>10}")
    for r in rows:
        typer.echo(f"{r.tool:40} {r.hits:>8} {r.misses:>10}")
    typer.echo(f"Dung lượng DB: {size}")


@app.command()
def asof(ticker: str, day: str, count: int = 5) -> None:
    """Xem dữ liệu một mã như thể đang ở ngày DAY (YYYY-MM-DD). Không gọi mạng."""
    from harness.timemachine import AsOfReader

    r = AsOfReader(get_engine(), date.fromisoformat(day))
    for b in r.prices(ticker.upper(), count):
        typer.echo(f"{b.trade_date} close {b.close:,.0f}")
    for f in r.financials(ticker.upper(), "getFinancialRatioForNonBank")[:2]:
        typer.echo(f"Q{f['quarter']}/{f['year']} biết từ {f['knowledge_date']} "
                   f"(EPS {f['data'].get('earningPerShare')})")
