"""`claude` giả cho test scripts/daily_ingest.sh.

Đọc prompt của `harness plan --prompt`, với mỗi dòng lời gọi thì dựng payload PostToolUse giống hệt hình dạng thật
(tests/fixtures/hook_payload_*.json, tool_response là chuỗi JSON), trả lời bằng FakeMarket, rồi chạy đúng lệnh hook
trong file --settings. FAKE_CLAUDE_MUTATE=1: đổi kiểu tham số yearly 0 -> "0" (mô phỏng model rẻ làm lệch).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from conftest import FakeMarket  # noqa: E402

LINE = re.compile(r"^\d+\. (mcp__claude_ai_Tcbs__tcinvest-(\w+)) (\{.*\})$")


def main(argv: list[str]) -> int:
    prompt = argv[argv.index("-p") + 1]
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
    cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    market = FakeMarket()
    for line in prompt.splitlines():
        m = LINE.match(line.strip())
        if not m:
            continue
        name, tool, params = m.group(1), m.group(2), json.loads(m.group(3))
        if os.environ.get("FAKE_CLAUDE_MUTATE") == "1" and "yearly" in params:
            params["yearly"] = str(params["yearly"])
        payload = {"hook_event_name": "PostToolUse", "tool_name": name, "tool_input": params,
                   "tool_response": json.dumps(market.handler(tool, params), ensure_ascii=False),
                   "duration_ms": 10, "mcp_server": {"name": "claude.ai Tcbs", "source": "claudeai"}}
        subprocess.run(cmd, shell=True, input=json.dumps(payload), text=True, check=False)
    print("FAKE-CLAUDE DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
