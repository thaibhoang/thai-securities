"""So khớp tool_response trong hook với lần gọi trực tiếp và kiểm tra HARNESS_RUN_ID. Chạy: python3 docs/notes/F-001-evidence/compare.py"""
import json
from pathlib import Path

d = Path(__file__).parent
hook = json.loads((d / "hook_getTickerOverview.json").read_text())
direct = json.loads((d / "direct_getTickerOverview_FPT.json").read_text())
assert json.loads(hook["tool_response"]) == direct, "tool_response khác lần gọi trực tiếp"
assert hook["model"].startswith("claude-haiku"), hook["model"]
assert (d / "hook_getTickerOverview.run_id").read_text() == "spike", "hook không nhận HARNESS_RUN_ID"
print("OK: tool_response == gọi trực tiếp; HARNESS_RUN_ID=spike tới được hook; model", hook["model"])
