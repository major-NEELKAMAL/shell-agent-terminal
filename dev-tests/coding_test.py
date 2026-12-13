"""Play the user in the real app: type requests, answer prompts, print the screen."""
import os
import re
import select
import sys
import time

app_bin, home, proj = sys.argv[1:4]
requests = ["/undo"]
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\r|\x1b[=>]")
ANSWERS = [  # (prompt text, reply)
    ("Apply? [y]es / [n]o / [a]ll", "a"),
    ("Run it? [y]es / [n]o / [e]dit", "y"),
    ("Type 'yes' to run", "no"),
    ("Allow reading it?", "n"),
    ("Tell the agent why", ""),
    ("[y/N] >", "y"),
]

pid, fd = os.forkpty()
if pid == 0:
    os.chdir(proj)
    env = dict(os.environ, HOME=home, SHELL_AGENT_TOKEN="dev", TERM="xterm", COLUMNS="110")
    os.execve(app_bin, [app_bin, "--url", "http://127.0.0.1:8767", "--provider", "local"], env)

raw = ""
pos = 0  # how far in the plain text we have reacted


def plain() -> str:
    return ANSI.sub("", raw)


def pump(timeout=1.0) -> None:
    global raw
    if select.select([fd], [], [], timeout)[0]:
        try:
            raw += os.read(fd, 65536).decode(errors="replace")
        except OSError:
            pass


def type_(text: str) -> None:
    time.sleep(0.4)
    os.write(fd, (text + "\r").encode())


deadline = time.time() + 120
queue = list(requests)
last_len, last_change = 0, time.time()
t0 = time.time()
while time.time() < deadline:
    pump(0.3)
    text = plain()
    if len(text) != last_len:
        last_len, last_change = len(text), time.time()
        continue
    if time.time() - last_change < 2.0:
        continue
    tail = text.rstrip()[-200:]
    last_line = tail.splitlines()[-1] if tail else ""
    replied = False
    for prompt, reply in ANSWERS:
        if prompt in last_line:
            raw += f"\n[[test answers: {reply!r}]]\n"
            type_(reply)
            replied = True
            break
    if replied:
        last_change = time.time()
        continue
    if last_line.endswith("proj ❯"):
        if not queue:
            type_("/exit")
            time.sleep(2)
            break
        req = queue.pop(0)
        raw += f"\n[[test types request after {time.time() - t0:.0f}s: {req}]]\n"
        type_(req)
        last_change = time.time()
pump(1)
out = plain()
out = re.sub(r"(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] Thinking\.\.\.)+", "", out)
print(out)
print(f"[[total {time.time() - t0:.0f}s]]")
