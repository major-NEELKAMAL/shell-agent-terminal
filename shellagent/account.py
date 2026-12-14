"""Sign-in: makes sure the app has a valid personal token for the Shell Agent server.

The server address is fixed (https://api.astelverse.com). The token comes from your
account page on www.astelverse.com. Runs on every start: a missing or rejected token
is asked for (typed hidden) and saved in ~/.config/shell-agent/config.env, readable
only by you.
"""

import getpass
import os
import sys
from pathlib import Path

import httpx

from . import __version__
from rich.console import Console

console = Console()
CONFIG_DIR = Path.home() / ".config" / "shell-agent"
CONFIG_FILE = CONFIG_DIR / "config.env"
TRIES = 3

SERVER_URL = "https://api.astelverse.com"
TOKEN_PAGE = "https://www.astelverse.com/shell-agent"

# Values from the example file count as "not set".
PLACEHOLDERS = ("yourdomain.com", "same-value-as", "your-token", "changeme")
# Addresses the app used before; a saved one is ignored.
OLD_URLS = ("agent.caraimechanic.com", "127.0.0.1:6070")

def _is_set(value: str | None) -> bool:
    return bool(value) and not any(p in value for p in PLACEHOLDERS)


def save(values: dict[str, str]) -> None:
    """Set keys in config.env, keeping every other line. The file is mode 600."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = CONFIG_FILE.read_text().splitlines() if CONFIG_FILE.exists() else []
    todo = dict(values)
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if not line.lstrip().startswith("#") and key in todo:
            out.append(f"{key}={todo.pop(key)}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in todo.items()]
    tmp = CONFIG_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, CONFIG_FILE)
    os.chmod(CONFIG_FILE, 0o600)
    for k, v in values.items():
        os.environ[k] = v


def check(url: str, token: str) -> tuple[str, dict | str]:
    """Ask the server who this token belongs to.

    Returns ("ok", user) or ("bad_token" | "pending" | "outdated" | "unreachable" | "error", message)."""
    try:
        r = httpx.get(url.rstrip("/") + "/v1/me", timeout=15,
                      headers={"Authorization": f"Bearer {token}", "X-Shell-Agent-Version": __version__})
    except httpx.HTTPError as e:
        return "unreachable", f"Cannot reach {url}: {e}"
    if r.status_code == 401:
        return "bad_token", "The server did not accept this token."
    if r.status_code == 426:      # token fine, but this app is too old
        try:
            return "outdated", r.json().get("detail") or "Please update Shell Agent first."
        except ValueError:
            return "outdated", "Please update Shell Agent first."
    if r.status_code == 403:
        try:
            detail = r.json().get("detail") or ""
        except ValueError:
            detail = ""
        if "approval" in detail:
            return "pending", detail
        return "bad_token", detail or "This account is disabled. Ask the administrator."
    if r.status_code >= 400:
        return "error", f"The server answered {r.status_code}: {r.text[:200]}"
    try:
        return "ok", r.json()
    except ValueError:
        return "error", f"{url} answered, but it is not a Shell Agent server."


def server_url(override: str | None = None) -> str:
    """The fixed server, unless a developer sets SHELL_AGENT_URL / --url to test another."""
    if _is_set(override) and not any(o in override for o in OLD_URLS):
        return override.rstrip("/")
    return SERVER_URL


def _ask_token() -> str:
    console.print(f"Get your token at [bold cyan]{TOKEN_PAGE}[/] (sign in, then [bold]Create token[/]).\n"
                  "[dim]A token is shown only once. Lost it? Delete it there and create a new one.[/]")
    while True:
        token = getpass.getpass("Paste your token (typing is hidden): ").strip()
        if token:
            return token


def ensure(url: str | None, token: str | None, force: bool = False) -> tuple[str, str, dict]:
    """Return a working (url, token, user), asking for the token if missing or wrong.

    force=True asks again even if the saved token works (the /login command)."""
    interactive = sys.stdin.isatty()
    url = server_url(url)
    changed: dict[str, str] = {}

    if force or not _is_set(token):
        if not interactive:
            sys.exit(f"Not signed in. Get a token at {TOKEN_PAGE}, then run `shell-agent login`.")
        console.print("[bold]Sign in to Shell Agent[/]")
        token = changed["SHELL_AGENT_TOKEN"] = _ask_token()

    for attempt in range(1, TRIES + 1):
        status, result = check(url, token)
        if status == "ok":
            if changed:
                save(changed)
                console.print(f"[dim]Saved to {CONFIG_FILE}[/]")
            return url, token, result
        if status == "outdated":
            if changed:
                save(changed)
            console.print(f"[yellow]{result}[/]")
            if interactive and input("Update now? [y/N] ").strip().lower() in ("y", "yes"):
                from . import update
                sys.exit(update.run_update())
            sys.exit("Shell Agent needs an update before it can be used: run `shell-agent update`.")
        if status == "pending":
            # The token is right; the account just isn't approved yet. Keep it for later.
            if changed:
                save(changed)
            console.print(f"[yellow]{result}[/]")
            sys.exit("Start shell-agent again once your account is approved.")
        console.print(f"[red]{result}[/]")
        if not interactive or attempt == TRIES:
            break
        if status == "bad_token":
            token = changed["SHELL_AGENT_TOKEN"] = _ask_token()
        elif input("[r]etry or [q]uit? ").strip().lower().startswith("q"):
            break
    sys.exit(f"Could not sign in. Get a token at {TOKEN_PAGE}, then run `shell-agent login`.")
