"""Nhận lời gọi TCBS do Claude thực hiện qua connector claude.ai và ghi vào Postgres.

`claude -p` (cron) gọi tool `mcp__claude_ai_Tcbs__tcinvest-*`; hook PostToolUse/PostToolUseFailure chuyển nguyên stdin
cho `harness ingest`. Claude không bao giờ tự chép dữ liệu: JSON gốc đi thẳng từ hook vào đây.

- Chỉ ghi khi có HARNESS_RUN_ID (lượt cron); HARNESS_SNAPSHOT_ID (tuỳ chọn) gắn lời gọi vào snapshot.
- Hook không bao giờ được làm hỏng lượt chạy: mọi lỗi đều bị nuốt; không ghi được DB thì cất payload vào spool,
  `harness ingest --replay` ghi lại sau.
"""

import fcntl
import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from harness.config import Settings
from harness.timemachine.clock import current_data_day, now_vn
from harness.timemachine.service import TcbsData
from harness.timemachine.snapshot import create_snapshot
from harness.timemachine.transport import FakeTransport

log = logging.getLogger(__name__)

HOOK_TOOL_PREFIX = "mcp__claude_ai_Tcbs__"


@dataclass
class HookCall:
    tool: str
    params: dict[str, Any]
    payload: Any = None
    error: str | None = None
    duration_ms: int = 0


def _response_text(resp: Any) -> str | None:
    if isinstance(resp, str):
        return resp
    if isinstance(resp, list) and all(isinstance(b, dict) and "text" in b for b in resp):
        return "".join(b["text"] for b in resp)
    return None


def parse_hook(data: Mapping[str, Any], tool_prefix: str) -> HookCall | None:
    """Payload hook -> HookCall; None nếu không phải tool TCBS."""
    name = str(data.get("tool_name") or "")
    if not name.startswith(HOOK_TOOL_PREFIX):
        return None
    tool = name.removeprefix(HOOK_TOOL_PREFIX).removeprefix(tool_prefix)
    call = HookCall(tool, dict(data.get("tool_input") or {}), duration_ms=int(data.get("duration_ms") or 0))
    if data.get("hook_event_name") == "PostToolUseFailure":
        call.error = str(data.get("error") or "TCBS tool error")
        return call
    resp = data.get("tool_response")
    raw = _response_text(resp)
    if raw is None:
        if isinstance(resp, dict | list):
            call.payload = resp
        else:
            call.error = f"tool_response không đọc được: {str(resp)[:200]}"
        return call
    try:
        call.payload = json.loads(raw)
    except json.JSONDecodeError:
        call.error = f"Không đọc được JSON từ TCBS: {raw[:200]}"
    return call


def _no_network(tool: str, params: dict) -> Any:
    raise RuntimeError("ingest không được gọi TCBS")


def ingest_call(call: HookCall, engine: Engine, settings: Settings, run_id: str, snapshot_id: str | None,
                clock: Callable[[], datetime] = now_vn) -> int:
    if snapshot_id:
        create_snapshot(engine, current_data_day(settings, clock()).day, run_id=run_id, sid=snapshot_id)
    tm = TcbsData(engine, FakeTransport(_no_network), settings, run_id=run_id, snapshot_id=snapshot_id, clock=clock)
    return tm.record(call.tool, call.params, call.payload, call.error, call.duration_ms)


class _Locked:
    """Khoá độc quyền file spool (hook ghi thêm và --replay có thể chạy cùng lúc)."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self.fh

    def __exit__(self, *exc):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _spool(spool: Path, rec: dict) -> None:
    with _Locked(spool) as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def spool_raw(spool: Path, raw: str, env: Mapping[str, str], error: str) -> None:
    """Cất stdin hook khi chưa xử lý được (vd cấu hình lỗi). Không ném lỗi."""
    try:
        hook = json.loads(raw)
    except Exception:
        return
    try:
        _spool(spool, {"run_id": env.get("HARNESS_RUN_ID"), "snapshot_id": env.get("HARNESS_SNAPSHOT_ID") or None,
                       "hook": hook, "error": error[:500]})
    except Exception:
        log.exception("ingest: không ghi được spool")


def handle_hook(raw: str, env: Mapping[str, str], engine: Engine, settings: Settings, spool: Path,
                clock: Callable[[], datetime] = now_vn) -> str:
    """Xử lý stdin của hook. Trả 'ok' | 'error' (lời gọi lỗi đã ghi) | 'skipped' | 'spooled'. Không ném lỗi."""
    run_id = env.get("HARNESS_RUN_ID")
    if not run_id:
        return "skipped"
    try:
        data = json.loads(raw)
        call = parse_hook(data, settings.tcbs_tool_prefix)
    except Exception as e:  # stdin hỏng: không có gì để lưu
        log.warning("ingest: bỏ qua stdin không hợp lệ: %s", e)
        return "skipped"
    if call is None:
        return "skipped"
    snapshot_id = env.get("HARNESS_SNAPSHOT_ID") or None
    try:
        ingest_call(call, engine, settings, run_id, snapshot_id, clock)
    except Exception as e:
        log.warning("ingest: không ghi được DB (%s), cất vào %s", e, spool)
        try:
            _spool(spool, {"run_id": run_id, "snapshot_id": snapshot_id, "hook": data, "error": str(e)[:500]})
        except Exception:
            log.exception("ingest: không ghi được spool")
        return "spooled"
    return "error" if call.error is not None else "ok"


def replay_spool(spool: Path, engine: Engine, settings: Settings,
                 clock: Callable[[], datetime] = now_vn) -> tuple[int, int]:
    """Ghi lại các payload đã cất. Thành công thì xoá khỏi spool. Trả (số đã ghi, số còn lại).

    Lưu ý: nếu tiến trình chết sau khi ghi DB mà trước khi cắt spool, lần replay sau ghi trùng lời gọi đó
    (tcbs_calls chỉ thêm; dữ liệu chuẩn hoá vẫn đúng vì upsert).
    """
    if not spool.exists():
        return 0, 0
    with _Locked(spool) as fh:
        fh.seek(0)
        lines = [ln for ln in fh.read().splitlines() if ln.strip()]
        left: list[str] = []
        done = 0
        for ln in lines:
            try:
                rec = json.loads(ln)
                call = parse_hook(rec["hook"], settings.tcbs_tool_prefix)
                if call is not None:
                    ingest_call(call, engine, settings, rec["run_id"], rec.get("snapshot_id"), clock)
                done += 1
            except Exception as e:
                log.warning("replay: vẫn lỗi (%s)", e)
                left.append(ln)
        fh.seek(0)
        fh.truncate()
        fh.write("".join(x + "\n" for x in left))
        fh.flush()
        os.fsync(fh.fileno())
    return done, len(left)
