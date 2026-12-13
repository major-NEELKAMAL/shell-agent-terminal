"""Backups for /undo: a copy of each file is saved before the agent changes it."""

import json
import os
import shutil
import time
from pathlib import Path

BACKUP_DIR = Path.home() / ".cache" / "shell-agent" / "backups"
LOG = BACKUP_DIR / "log.jsonl"
KEEP = 200  # how many changes to remember


def save(path: Path) -> None:
    """Record the state of `path` before it is changed."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"path": str(path), "time": time.time(), "existed": path.exists(), "copy": None}
    if path.exists():
        copy = BACKUP_DIR / f"{time.time_ns()}-{path.name}"
        shutil.copy2(path, copy)
        entry["copy"] = str(copy)
    with LOG.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    _trim()


def record_result(path: Path) -> None:
    """Remember the file's state right after the change, to detect later edits by others."""
    entries = _entries()
    if entries and entries[-1]["path"] == str(path):
        entries[-1]["after_mtime"] = path.stat().st_mtime_ns if path.exists() else None
        _write(entries)


def last() -> dict | None:
    entries = _entries()
    return entries[-1] if entries else None


def changed_since(entry: dict) -> bool:
    """True if the file was modified after the agent's change."""
    path = Path(entry["path"])
    after = entry.get("after_mtime")
    current = path.stat().st_mtime_ns if path.exists() else None
    return after is not None and current != after


def undo() -> str:
    """Restore the most recent change. Returns a description of what was done."""
    entries = _entries()
    if not entries:
        return "Nothing to undo."
    entry = entries.pop()
    path = Path(entry["path"])
    if entry["existed"]:
        shutil.copy2(entry["copy"], path)
        os.remove(entry["copy"])
        message = f"Restored {path} to how it was before the change."
    else:
        if path.exists():
            path.unlink()
        message = f"Deleted {path} (the agent had created it)."
    _write(entries)
    return message


def _entries() -> list[dict]:
    if not LOG.exists():
        return []
    return [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]


def _write(entries: list[dict]) -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    LOG.write_text("".join(json.dumps(e) + "\n" for e in entries))


def _trim() -> None:
    entries = _entries()
    if len(entries) <= KEEP:
        return
    for old in entries[:-KEEP]:
        if old.get("copy") and os.path.exists(old["copy"]):
            os.remove(old["copy"])
    _write(entries[-KEEP:])
