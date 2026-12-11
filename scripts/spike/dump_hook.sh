#!/usr/bin/env bash
# Hook tạm của spike F-001: ghi nguyên stdin của hook và $HARNESS_RUN_ID vào thư mục $SPIKE_OUT.
set -u
n=$(date +%s%N)
cat > "$SPIKE_OUT/hook-$n.json"
printf '%s' "${HARNESS_RUN_ID:-}" > "$SPIKE_OUT/hook-$n.run_id"
exit 0
