"""Runs approved commands on this machine and captures their output."""

import os
import selectors
import subprocess
import time
from dataclasses import dataclass

MARKER = "__SHELL_AGENT_PWD__"


@dataclass
class RunResult:
    exit_code: int | None
    output: str
    cwd: str
    timed_out: bool


def user_shell() -> str:
    shell = os.environ.get("SHELL", "/bin/bash")
    return shell if os.path.basename(shell) in ("bash", "zsh") else "/bin/bash"


def run(command: str, cwd: str, timeout: int = 120, echo=print) -> RunResult:
    """Run one command in the user's shell, starting in `cwd`.

    The working directory is reported back afterwards, so a `cd` carries over to
    the next command. Output is printed live through `echo` and also returned.
    """
    wrapped = f'{command}\n__sa_ec=$?\nprintf "\\n{MARKER}%s\\n" "$PWD"\nexit $__sa_ec'
    proc = subprocess.Popen(
        [user_shell(), "-c", wrapped],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    timed_out = False
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                proc.kill()
                break
            if not sel.select(timeout=min(remaining, 0.5)):
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                break
            lines.append(line)
            if not line.startswith(MARKER):
                echo(line.rstrip("\n"))
    except KeyboardInterrupt:
        proc.kill()
        lines.append("\n[stopped by the user with Ctrl+C]\n")
    finally:
        sel.close()
        proc.wait()

    new_cwd = cwd
    out_lines = []
    for line in lines:
        if line.startswith(MARKER):
            new_cwd = line[len(MARKER):].strip() or cwd
        else:
            out_lines.append(line)
    output = "".join(out_lines).rstrip("\n")
    return RunResult(None if timed_out else proc.returncode, output, new_cwd, timed_out)
