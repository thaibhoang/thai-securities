#!/usr/bin/env bash
# Lượt cron: lấy dữ liệu TCBS qua connector Claude (claude -p) và ghi Postgres bằng hook `harness ingest`.
# Mỗi vòng: harness plan -> claude -p gọi đúng các tool còn thiếu -> hook ghi DB. Tối đa HARNESS_MAX_ROUNDS vòng.
#
# Biến môi trường (tuỳ chọn):
#   HARNESS_CLAUDE_MODEL  model cho claude -p (mặc định haiku)
#   HARNESS_MAX_ROUNDS    số vòng tối đa (mặc định 3)
#   HARNESS_LOG_DIR       thư mục log (mặc định ~/.local/state/vn-invest-harness/runs)
# Thoát 0 khi plan rỗng sau lượt chạy; 1 khi vẫn còn lời gọi thiếu; 2 khi lỗi chuẩn bị.
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$PATH:$HOME/.local/bin"  # cron có PATH tối giản; thêm vào cuối để PATH sẵn có được ưu tiên

MODEL="${HARNESS_CLAUDE_MODEL:-haiku}"
MAX_ROUNDS="${HARNESS_MAX_ROUNDS:-3}"
export HARNESS_RUN_ID="cron-$(date +%Y%m%d-%H%M%S)"
LOG_DIR="${HARNESS_LOG_DIR:-$HOME/.local/state/vn-invest-harness/runs}/$HARNESS_RUN_ID"
mkdir -p "$LOG_DIR"

h() { uv run --quiet harness "$@"; }

HARNESS_SNAPSHOT_ID="$(h snapshot-id)" || { echo "Không lấy được snapshot id" >&2; exit 2; }
export HARNESS_SNAPSHOT_ID
echo "[$HARNESS_RUN_ID] snapshot $HARNESS_SNAPSHOT_ID, model $MODEL, log $LOG_DIR"

h ingest --replay  # payload còn sót từ lần trước (Postgres tắt...)

for round in $(seq 1 "$MAX_ROUNDS"); do
  plan="$LOG_DIR/plan-$round.json"
  prompt="$(h plan --prompt --save "$plan")" || { echo "harness plan lỗi" >&2; exit 2; }
  n="$(uv run --quiet python -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$plan")"
  echo "[$HARNESS_RUN_ID] vòng $round: $n lời gọi"
  [ "$n" -eq 0 ] && break
  claude -p "$prompt" \
    --model "$MODEL" \
    --settings scripts/claude-ingest-settings.json \
    --allowedTools "mcp__claude_ai_Tcbs__*" \
    < /dev/null > "$LOG_DIR/claude-$round.log" 2>&1 \
    || echo "[$HARNESS_RUN_ID] claude -p vòng $round thoát lỗi, xem $LOG_DIR/claude-$round.log" >&2
done

h ingest --replay
h run-report --run-id "$HARNESS_RUN_ID" --plans "$LOG_DIR"
