#!/usr/bin/env bash
# Spike F-001: chạy claude -p (haiku) gọi tool TCBS qua connector claude.ai, hook ghi payload ra $SPIKE_OUT.
# Dùng: scripts/spike/run_hook_spike.sh <thư mục kết quả>
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
export SPIKE_OUT="$(mkdir -p "$1" && cd "$1" && pwd)"
settings=$(cat <<JSON
{"hooks":{
 "PostToolUse":[{"matcher":"mcp__claude_ai_Tcbs__.*","hooks":[{"type":"command","command":"$here/dump_hook.sh"}]}],
 "PostToolUseFailure":[{"matcher":"mcp__claude_ai_Tcbs__.*","hooks":[{"type":"command","command":"$here/dump_hook.sh"}]}]}}
JSON
)
HARNESS_RUN_ID=spike claude -p "Thực hiện đúng 2 lời gọi tool TCBS, mỗi cái một lần, không gọi lại kể cả khi lỗi:
1) getTickerOverview với {\"ticker\":\"FPT\"}
2) getLongTermCandleChart với {\"type\":\"stock\",\"ticker\":\"FPT\",\"resolution\":\"D\",\"countBack\":\"abc\"}
Chỉ trả lời OK." \
  --model haiku --settings "$settings" --allowedTools "mcp__claude_ai_Tcbs__*" < /dev/null
