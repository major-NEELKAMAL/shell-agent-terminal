"""File tools the agent uses on this machine: list, search, read, edit, write.

Reading tools run without asking (except for known secret files). Edits and
writes are prepared here (with a diff) and only applied after the user approves.
"""

import difflib
import fnmatch
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".idea", ".vscode", "dist", "build", "target", ".next",
    ".nuxt", ".gradle", ".dart_tool", ".cache", "coverage", ".terraform",
}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_READ_LINES = 400
MAX_MATCHES = 100
MAX_LIST_ENTRIES = 500
SEARCH_TIME_LIMIT_S = 15

# Files whose contents should not be sent to the LLM without asking.
SECRET_DIRS = [".ssh", ".gnupg", ".aws", ".kube", ".docker", ".config/gcloud", ".config/shell-agent"]
SECRET_NAMES = [".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
                "id_ecdsa*", "id_dsa*", ".netrc", ".pgpass", "credentials", "credentials.json",
                "config.env", "*secret*", "kubeconfig"]


class ToolError(Exception):
    """A problem the model should hear about (it can fix its call and retry)."""


def resolve(path: str | None, cwd: str) -> Path:
    p = Path(os.path.expanduser(path or "."))
    if not p.is_absolute():
        rel, alt = Path(cwd) / p, Path("/") / p
        # "home/neel/projects" usually means "/home/neel/projects" (voice often drops the
        # leading slash): use that when it exists and the relative path doesn't.
        if (p.parts and p.parts[0] not in (".", "..") and (Path("/") / p.parts[0]).is_dir()
                and not rel.exists() and not rel.parent.exists()
                and (alt.exists() or alt.parent.exists())):
            p = alt
        else:
            p = rel
    return Path(os.path.normpath(p))


def is_secret(path: Path) -> bool:
    home = Path.home()
    for d in SECRET_DIRS:
        base = home / d
        if path == base or base in path.parents:
            return True
    name = path.name
    if name in (".env.example", ".env.sample", ".env.template", "config.env.example"):
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_NAMES)


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _read_text(path: Path) -> str:
    if not path.exists():
        raise ToolError(f"{path} does not exist.")
    if path.is_dir():
        raise ToolError(f"{path} is a folder. Use list_files.")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise ToolError(f"{path} is {size // 1024} KB, too large to read (limit 2 MB). Use search.")
    try:
        data = path.read_bytes()
    except PermissionError:
        raise ToolError(f"Permission denied: {path}")
    if _is_binary(data):
        raise ToolError(f"{path} is a binary file.")
    return data.decode("utf-8", errors="replace")


def _short(path: Path, cwd: str) -> str:
    try:
        rel = path.relative_to(cwd)
        return str(rel) if str(rel) != "." else "."
    except ValueError:
        home = Path.home()
        return "~/" + str(path.relative_to(home)) if home in path.parents else str(path)


# ----------------------------------------------------------------- reading --

def list_files(cwd: str, path: str | None = None, depth: int | None = None) -> str:
    root = resolve(path, cwd)
    depth = max(1, min(int(depth or 2), 5))
    if not root.exists():
        raise ToolError(f"{root} does not exist.")
    if not root.is_dir():
        return f"{root} is a file ({root.stat().st_size} bytes)."
    lines = [f"{root}/"]
    count = 0
    skipped = 0

    def walk(folder: Path, level: int, prefix: str) -> None:
        nonlocal count, skipped
        try:
            entries = sorted(folder.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            lines.append(f"{prefix}(permission denied)")
            return
        for entry in entries:
            if count >= MAX_LIST_ENTRIES:
                return
            if entry.is_dir() and not entry.is_symlink():
                if entry.name in SKIP_DIRS:
                    skipped += 1
                    lines.append(f"{prefix}{entry.name}/ (skipped)")
                    continue
                lines.append(f"{prefix}{entry.name}/")
                count += 1
                if level < depth:
                    walk(entry, level + 1, prefix + "  ")
            else:
                try:
                    size = entry.stat().st_size
                    lines.append(f"{prefix}{entry.name} ({_human(size)})")
                except OSError:
                    lines.append(f"{prefix}{entry.name}")
                count += 1

    walk(root, 1, "  ")
    if count >= MAX_LIST_ENTRIES:
        lines.append(f"... stopped at {MAX_LIST_ENTRIES} entries; list a subfolder for more.")
    return "\n".join(lines)


def _human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def search(cwd: str, pattern: str, path: str | None = None, file_filter: str | None = None,
           case_sensitive: bool | None = False) -> str:
    root = resolve(path, cwd)
    try:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    except re.error as e:
        raise ToolError(f"Invalid regular expression: {e}")
    if not root.exists():
        raise ToolError(f"{root} does not exist.")

    files = [root] if root.is_file() else _iter_files(root)
    matches: list[str] = []
    names: list[str] = []                # files whose path matches, e.g. "login" -> login.component.ts
    secret_skipped = 0
    deadline = time.monotonic() + SEARCH_TIME_LIMIT_S
    timed_out = False
    for f in files:
        if time.monotonic() > deadline:
            timed_out = True
            break
        if file_filter and not fnmatch.fnmatch(f.name, file_filter):
            continue
        short = _short(f, cwd)
        if len(names) < MAX_MATCHES and regex.search(short if root.is_dir() else f.name):
            names.append(short)
        if is_secret(f):
            secret_skipped += 1
            continue
        try:
            if f.stat().st_size > MAX_FILE_BYTES:
                continue
            data = f.read_bytes()
        except OSError:
            continue
        if _is_binary(data):
            continue
        for no, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if regex.search(line):
                matches.append(f"{_short(f, cwd)}:{no}: {line.strip()[:200]}")
                if len(matches) >= MAX_MATCHES:
                    break
        if len(matches) >= MAX_MATCHES:
            break

    out = "\n".join(matches) if matches else "No matching lines."
    if names:
        out = "Files whose name matches:\n" + "\n".join(names) + "\n\nMatching lines:\n" + out
    elif not matches:
        out = "No matches."
    notes = []
    if len(matches) >= MAX_MATCHES:
        notes.append(f"stopped at {MAX_MATCHES} matches; narrow the search")
    if timed_out:
        notes.append(f"stopped after {SEARCH_TIME_LIMIT_S}s; search a smaller folder")
    if secret_skipped:
        notes.append(f"{secret_skipped} secret file(s) skipped")
    if notes:
        out += "\n(" + "; ".join(notes) + ")"
    return out


def _iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_file() and not p.is_symlink():
                yield p


def read_file(cwd: str, path: str, start_line: int | None = None, end_line: int | None = None) -> tuple[str, Path]:
    """Return (numbered text, resolved path)."""
    p = resolve(path, cwd)
    lines = _read_text(p).splitlines()
    total = len(lines)
    start = max(1, int(start_line or 1))
    end = int(end_line) if end_line else start + MAX_READ_LINES - 1
    end = min(end, start + MAX_READ_LINES - 1, total)
    if total == 0:
        return f"{p} is empty.", p
    if start > total:
        raise ToolError(f"{p} has only {total} lines.")
    width = len(str(end))
    body = "\n".join(f"{i:>{width}}\t{lines[i - 1]}" for i in range(start, end + 1))
    header = f"{p} (lines {start}-{end} of {total})"
    if end < total:
        header += f". More: read_file with start_line={end + 1}"
    return f"{header}\n{body}", p


# ----------------------------------------------------------------- writing --

@dataclass
class PlannedChange:
    path: Path
    new_content: str
    old_content: str | None  # None when the file does not exist yet
    diff: str
    summary: str


def plan_edit(cwd: str, path: str, old_text: str, new_text: str) -> PlannedChange:
    p = resolve(path, cwd)
    content = _read_text(p)
    if not old_text:
        raise ToolError("old_text is empty. Copy the exact text to replace from the file.")
    old_text, new_text = _repair(content, old_text, new_text)
    count = content.count(old_text)
    if count == 0:
        raise ToolError(f"old_text was not found in {p}. Read the file again and copy the text exactly "
                        "(without line numbers).")
    if count > 1:
        raise ToolError(f"old_text appears {count} times in {p}. Include more surrounding lines so it is unique.")
    new_content = content.replace(old_text, new_text, 1)
    return PlannedChange(p, new_content, content, _diff(content, new_content, p), "edit")


LINE_NO = re.compile(r"^\s*\d+\t")


def _strip_line_numbers(text: str) -> str:
    """Remove read_file's "  12<TAB>" prefixes if every non-empty line has one."""
    lines = text.split("\n")
    numbered = [l for l in lines if l.strip()]
    if numbered and all(LINE_NO.match(l) for l in numbered):
        return "\n".join(LINE_NO.sub("", l, count=1) for l in lines)
    return text


def _repair(content: str, old_text: str, new_text: str) -> tuple[str, str]:
    """Fix common slips of smaller models so an edit still matches exactly once.

    Tries: the text as given, without copied line numbers, and without
    surrounding blank lines. Only a variant that matches exactly once is used.
    """
    if content.count(old_text) == 1:
        return old_text, new_text
    candidates = []
    stripped_old = _strip_line_numbers(old_text)
    stripped_new = new_text
    if stripped_old != old_text:
        # old_text had copied line numbers: drop them from new_text's lines too.
        stripped_new = "\n".join(LINE_NO.sub("", l, count=1) for l in new_text.split("\n"))
    candidates.append((stripped_old, stripped_new))
    candidates.append((stripped_old.strip("\n"), stripped_new.strip("\n")))
    for cand_old, cand_new in candidates:
        if cand_old and content.count(cand_old) == 1:
            return cand_old, cand_new
    return old_text, new_text


def plan_write(cwd: str, path: str, content: str) -> PlannedChange:
    p = resolve(path, cwd)
    if p.is_dir():
        raise ToolError(f"{p} is a folder.")
    old = _read_text(p) if p.exists() else None
    diff = _diff(old, content, p) if old is not None else ""
    return PlannedChange(p, content, old, diff, "overwrite" if old is not None else "new file")


def _diff(old: str, new: str, path: Path) -> str:
    return "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=f"{path} (before)", tofile=f"{path} (after)", n=3,
    ))


def apply(change: PlannedChange) -> None:
    change.path.parent.mkdir(parents=True, exist_ok=True)
    tmp = change.path.with_name(f".{change.path.name}.shell-agent-tmp")
    tmp.write_text(change.new_content, encoding="utf-8")
    if change.path.exists():
        os.chmod(tmp, change.path.stat().st_mode)
    os.replace(tmp, change.path)
