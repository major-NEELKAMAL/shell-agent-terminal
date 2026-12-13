"""Scripted end-to-end test: plays the user, auto-approving only normal-risk commands."""
import os
import sys
from pathlib import Path
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the shell-agent-terminal repo
from shellagent import runner  # noqa: E402
from shellagent.api import Backend  # noqa: E402
from shellagent.safety import classify, stricter  # noqa: E402

b = Backend("http://127.0.0.1:8765", "dev")
cwd = os.path.expanduser("~")
b.new_session("local", {"os": "Ubuntu (x86_64)", "shell": "/bin/bash", "cwd": cwd, "user": "test"})

for request in sys.argv[1:]:
    print(f"\n===== USER: {request}")
    t = time.time()
    step = b.send_message(request)
    while step["type"] == "command":
        risk = stricter((step["risk"], step["risk_reason"]), classify(step["command"]))
        print(f"--- proposed [{risk[0]}]: {step['command']}\n    why: {step['explanation']}")
        if risk[0] == "normal":
            r = runner.run(step["command"], cwd, timeout=60, echo=lambda _l: None)
            cwd = r.cwd
            print(f"    ran: exit={r.exit_code}, {len(r.output)} chars of output")
            body = {"declined": False, "command": step["command"], "exit_code": r.exit_code,
                    "output": r.output, "cwd": r.cwd, "timed_out": r.timed_out}
        else:
            print("    declined by test (not normal risk)")
            body = {"declined": True, "reason": "test run: only read-only commands allowed"}
        body["call_id"] = step["call_id"]
        step = b.send_result(body)
    print(f"--- ANSWER ({time.time() - t:.1f}s):\n{step['text']}")
b.end_session()
