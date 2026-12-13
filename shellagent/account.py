"""Sign-in: makes sure the app has a backend address and a valid personal token.

Runs on every start. Missing or rejected values are asked for (the token is typed
hidden) and saved in ~/.config/shell-agent/config.env, readable only by you.
"""

import getpass
import os
import sys
from pathlib import Path

import httpx
from rich.console import Console

console = Console()
CONFIG_DIR = Path.home() / ".config" / "shell-agent"
CONFIG_FILE = CONFIG_DIR / "config.env"
TRIES = 3

# Values from the example file count as "not set".
PLACEHOLDERS = ("yourdomain.com", "same-value-as", "your-token", "changeme")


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

    Returns ("ok", user) or ("bad_token" | "unreachable" | "error", message)."""
    try:
        r = httpx.get(url.rstrip("/") + "/v1/me", headers={"Authorization": f"Bearer {token}"}, timeout=15)
    except httpx.HTTPError as e:
        return "unreachable", f"Cannot reach {url}: {e}"
    if r.status_code == 401:
        return "bad_token", "The server did not accept this token."
    if r.status_code == 403:
        return "bad_token", "This account is disabled. Ask the administrator."
    if r.status_code >= 400:
        return "error", f"The server answered {r.status_code}: {r.text[:200]}"
    try:
        return "ok", r.json()
    except ValueError:
        return "error", f"{url} answered, but it is not a Shell Agent server."


def _ask_url(current: str | None) -> str:
    hint = f" [{current}]" if _is_set(current) else ""
    while True:
        url = input(f"Backend address{hint}: ").strip() or (current if _is_set(current) else "")
        if url.startswith(("http://", "https://")):
            return url.rstrip("/")
        console.print("[yellow]Give the full address, starting with https:// (or http:// for a local test).[/]")


def _ask_token() -> str:
    while True:
        token = getpass.getpass("Your personal token (typing is hidden): ").strip()
        if token:
            return token


def ensure(url: str | None, token: str | None, force: bool = False) -> tuple[str, str, dict]:
    """Return a working (url, token, user), asking for what is missing or wrong.

    force=True asks again even if the saved values work (the /login command)."""
    interactive = sys.stdin.isatty()
    changed: dict[str, str] = {}

    if force or not _is_set(url) or not _is_set(token):
        if not interactive:
            sys.exit(f"Not signed in. Run `shell-agent login`, or set SHELL_AGENT_URL and "
                     f"SHELL_AGENT_TOKEN in {CONFIG_FILE}.")
        console.print("[bold]Sign in to Shell Agent[/]  (your administrator gives you the address and token)")
        if force or not _is_set(url):
            url = changed["SHELL_AGENT_URL"] = _ask_url(url)
        if force or not _is_set(token):
            token = changed["SHELL_AGENT_TOKEN"] = _ask_token()

    for attempt in range(1, TRIES + 1):
        status, result = check(url, token)
        if status == "ok":
            if changed:
                save(changed)
                console.print(f"[dim]Saved to {CONFIG_FILE}[/]")
            return url, token, result
        console.print(f"[red]{result}[/]")
        if not interactive or attempt == TRIES:
            break
        if status == "bad_token":
            token = changed["SHELL_AGENT_TOKEN"] = _ask_token()
        else:  # unreachable or not our server
            choice = input("[r]etry, change the [a]ddress, or [q]uit? ").strip().lower()
            if choice.startswith("q"):
                break
            if choice.startswith("a"):
                url = changed["SHELL_AGENT_URL"] = _ask_url(url)
    sys.exit(f"Could not sign in. Fix it with `shell-agent login`, or edit {CONFIG_FILE}.")
