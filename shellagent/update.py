"""Updates and uninstall.

On start the app asks the Shell Agent server for the newest version (in the background;
nothing about you is sent) and, if there is a newer one, asks
whether to update. Updating runs the same one-line installer (get.sh), which keeps your
settings and token. Turn the check off with SHELL_AGENT_UPDATE_CHECK=false.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
from rich.console import Console

from . import __version__

console = Console()
REPO_RAW = "https://raw.githubusercontent.com/major-NEELKAMAL/shell-agent-terminal/main"

GET_SH_URL = os.environ.get("SHELL_AGENT_GET_URL", f"{REPO_RAW}/get.sh")
STATE = Path.home() / ".cache" / "shell-agent" / "update-check.json"
DAY = 24 * 3600


def parse(version: str) -> tuple:
    parts = []
    for p in version.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def newer(latest: str, current: str = __version__) -> bool:
    return parse(latest) > parse(current)


def version_url() -> str:
    """The Shell Agent server keeps the list of versions (the admin edits it on the website)."""
    from .account import server_url
    return os.environ.get("SHELL_AGENT_VERSION_URL") or server_url(os.environ.get("SHELL_AGENT_URL")).rstrip("/") + "/v1/versions/terminal"


def fetch_latest(timeout: float = 3) -> tuple[str, list[str]] | None:
    """(version, release notes) from the server, or None if it can't be read."""
    try:
        r = httpx.get(version_url(), timeout=timeout, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    lines = [line.rstrip() for line in r.text.splitlines() if line.strip()]
    if not lines or not lines[0][0].isdigit():
        return None
    return lines[0].strip(), [line.lstrip("- ").strip() for line in lines[1:]][:8]


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state))
    except OSError:
        pass


def enabled() -> bool:
    return os.environ.get("SHELL_AGENT_UPDATE_CHECK", "true").strip().lower() not in ("false", "0", "no", "off")


class Check:
    """Looks up the newest version in the background at every start (a 3-second request that
    never delays starting). While the app runs, the server tells it about newer versions."""

    def __init__(self) -> None:
        self.found: tuple[str, list[str]] | None = None
        self.thread: threading.Thread | None = None
        self.start()

    def start(self) -> None:
        if not enabled() or (self.thread and self.thread.is_alive()):
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        found = fetch_latest()
        if found:
            self.found = found
            _save({**_load(), "checked_at": time.time(), "latest": found[0]})

    def newer_version(self) -> tuple[str, list[str]] | None:
        return self.found if self.found and newer(self.found[0]) else None

    def result(self, wait: float = 1.5) -> tuple[str, list[str]] | None:
        """At start: wait a moment for the answer."""
        if self.thread:
            self.thread.join(wait)
        return self.newer_version()


def should_ask(version: str) -> bool:
    """Ask "Update now?" at start at most once a day per version; otherwise just the notice line."""
    asked = _load().get("asked", {})
    return not (asked.get("version") == version and time.time() - asked.get("at", 0) < DAY)


def offer(found: tuple[str, list[str]]) -> None:
    """Show what's new and ask. Never updates without a typed yes."""
    version, notes = found
    console.print(f"\n[bold green]Shell Agent {version} is available[/] (you have {__version__}):")
    for note in notes:
        console.print(f"  • {note}")
    if not sys.stdin.isatty():
        console.print("Update with: [bold]shell-agent update[/]\n")
        return
    _save({**_load(), "asked": {"version": version, "at": time.time()}})
    try:
        answer = input("Update now? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer in ("y", "yes"):
        sys.exit(run_update())
    console.print("[dim]Not now. Type /update any time.[/]\n")


def run_update() -> int:
    """Download get.sh and run it: it shows the plan and asks before installing."""
    console.print("Downloading the installer ...")
    try:
        r = httpx.get(GET_SH_URL, timeout=30, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        console.print(f"[red]Could not download the installer: {e}[/]")
        return 1
    with tempfile.TemporaryDirectory(prefix="shell-agent-update.") as tmp:
        script = Path(tmp) / "get.sh"
        script.write_text(r.text)
        code = subprocess.call(["bash", str(script)])
    now = installed_version()
    if code == 0 and now and now != __version__:
        _save({**_load(), "checked_at": time.time(), "latest": now})
        console.print(f"[green]Updated to {now}. Start [bold]shell-agent[/] again to use it.[/]")
    elif code == 0:
        console.print("[dim]Nothing changed.[/]")
    return code


def installed_version() -> str | None:
    """The version now in the install folder (after an update it differs from the running one)."""
    app_home, _ = _install_paths()
    python = app_home / "venv" / "bin" / "python"
    if not python.exists():
        return None
    try:
        out = subprocess.run([str(python), "-I", "-c", "import shellagent; print(shellagent.__version__)"],
                             capture_output=True, text=True, timeout=20)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


# --------------------------------------------------------------- uninstall --

def _install_paths() -> tuple[Path, Path]:
    app_home = Path(os.environ.get("SHELL_AGENT_HOME", Path.home() / ".local" / "share" / "shell-agent"))
    command = Path(os.environ.get("SHELL_AGENT_BIN", Path.home() / ".local" / "bin")) / "shell-agent"
    return app_home, command


def _size(path: Path) -> str:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += (Path(root) / f).lstat().st_size
            except OSError:
                pass
    return f"{total / 1e6:.0f} MB" if total >= 1e6 else f"{total / 1e3:.0f} KB"


def uninstall() -> int:
    """Remove the app, asking first; settings, backups and the speech model are asked separately."""
    app_home, command = _install_paths()
    config = Path.home() / ".config" / "shell-agent"
    cache = Path.home() / ".cache" / "shell-agent"
    models = sorted((Path.home() / ".cache" / "huggingface" / "hub").glob("models--Systran--faster-whisper-*"))

    if not sys.stdin.isatty():
        console.print("Run `shell-agent uninstall` in a terminal: it asks before removing anything.")
        return 1
    console.print("[bold]Uninstall Shell Agent[/]")
    app_parts = [p for p in (app_home, command) if p.exists() or p.is_symlink()]
    if not app_parts:
        console.print(f"Shell Agent is not installed in {app_home}.")
    else:
        console.print("This removes the app:")
        if app_home.exists():
            console.print(f"  {app_home}  ({_size(app_home)}, its own Python environment)")
        if command.exists() or command.is_symlink():
            console.print(f"  {command}  (the command)")
    remove = list(app_parts)

    def ask(question: str) -> bool:
        try:
            return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False

    if app_parts and not ask("Remove the app?"):
        console.print("Nothing was removed.")
        return 0
    if config.exists() and ask(f"Also remove your settings and token ({config})?"):
        remove.append(config)
    if cache.exists() and ask(f"Also remove file backups made before the agent's edits ({cache}, {_size(cache)})?"):
        remove.append(cache)
    for m in models:
        if ask(f"Also remove the speech model {m.name.split('--')[-1]} ({_size(m)})?"):
            remove.append(m)

    for path in remove:
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            else:
                shutil.rmtree(path)
            console.print(f"  removed {path}")
        except OSError as e:
            console.print(f"  [red]could not remove {path}: {e}[/]")
    kept = [p for p in (config, cache) if p.exists()]
    console.print("[green]Shell Agent is uninstalled.[/]" if app_parts else "Done.")
    if kept:
        console.print("[dim]Kept: " + ", ".join(str(p) for p in kept) + "[/]")
    console.print("[dim]Your account and tokens stay at https://www.astelverse.com/shell-agent "
                  "(delete tokens there if you like).[/]")
    return 0
