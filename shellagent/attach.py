"""Files sent with a request.

When a request names files ("update login.dart and auth_service.dart", "@lib/main.dart",
"compare src/app/app.ts with this: <pasted code>"), the app reads them and sends them
together with the request, so the model gets everything in one go instead of asking for
each file one by one. Code pasted into the request stays in the text.

A name counts as a file when it has a usual code/text extension (or is written with @, or
is a known name like Dockerfile) and the file exists: in the current folder, or found once
in the project by its name. Secret files are never sent this way, and neither are files the
model already has unchanged in this conversation.
"""
import os
import re
import time
from pathlib import Path

from . import tools

MAX_FILES = 10
MAX_FILE_CHARS = 60_000     # longer files: only the start is sent (the model can read the rest)
MAX_TOTAL_CHARS = 120_000   # all files of one request together (the server has the same limit)
MAX_SAME_NAME = 3           # a bare name found in more places than this is left to the model
SEARCH_SECONDS = 2
SEARCH_FILES = 30_000

EXTENSIONS = {
    "py", "pyi", "ipynb", "dart", "java", "kt", "kts", "gradle", "groovy", "scala", "swift", "m", "mm",
    "c", "h", "cc", "cpp", "hpp", "cs", "go", "rs", "rb", "php", "pl", "lua", "r", "jl",
    "js", "jsx", "mjs", "cjs", "ts", "tsx", "vue", "svelte", "html", "htm", "css", "scss", "sass", "less",
    "json", "yaml", "yml", "toml", "ini", "cfg", "conf", "properties", "xml", "plist", "gradle",
    "sql", "graphql", "proto", "sh", "bash", "zsh", "fish", "ps1", "bat", "cmd",
    "md", "rst", "txt", "csv", "tsv", "env.example", "tf", "hcl", "nginx", "service", "arb", "lock",
}
KNOWN_NAMES = {"Dockerfile", "Jenkinsfile", "Makefile", "Procfile", "Gemfile", "Rakefile", "Vagrantfile",
               "pubspec.yaml", "package.json", "requirements.txt", ".gitignore", ".dockerignore"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "build", "dist", "target",
             ".dart_tool", ".idea", ".vscode", ".gradle", ".next", ".angular", ".cache", ".pub-cache",
             "Pods", ".mypy_cache", ".pytest_cache", "coverage", ".terraform"}

# A word that looks like a path or file name: optional @, folders, a name with a dot.
_TOKEN = re.compile(r"(?<![\w/.@~:-])(@?)((?:~?/)?(?:[\w.-]+/)*[\w.-]*[\w-])(?![\w/-])")
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)


def _candidates(text: str) -> list[tuple[str, bool]]:
    """(name, written with @) for every word that may be a file, in order, without repeats.
    Fenced code blocks are skipped (names inside pasted code are not requests)."""
    plain = _FENCE.sub(" ", text)
    seen, out = set(), []
    for at, word in _TOKEN.findall(plain):
        word = word.rstrip(".")
        name = word.rsplit("/", 1)[-1]
        ext = name.split(".", 1)[1].lower() if "." in name.strip(".") else ""
        looks_like_file = bool(at) or name in KNOWN_NAMES or ext in EXTENSIONS or ext.rsplit(".", 1)[-1] in EXTENSIONS
        if looks_like_file and word not in seen:
            seen.add(word)
            out.append((word, bool(at)))
    return out


def _project_files(cwd: str):
    """Files under cwd (skipping build/vendor folders), for finding a bare name."""
    deadline = time.monotonic() + SEARCH_SECONDS
    count = 0
    for root, dirs, files in os.walk(cwd):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            yield Path(root) / f
            count += 1
            if count >= SEARCH_FILES or time.monotonic() > deadline:
                return


def find(text: str, cwd: str) -> list[Path]:
    """The files a request names, existing ones only, at most MAX_FILES."""
    found: list[Path] = []
    names = _candidates(text)
    if not names:
        return found
    listing: list[Path] | None = None
    for word, _at in names:
        direct = tools.resolve(word, cwd)
        if direct.is_file():
            matches = [direct]
        else:
            if listing is None:
                listing = list(_project_files(cwd))
            if "/" in word:
                matches = [p for p in listing if str(p).endswith("/" + word)]
            else:
                matches = [p for p in listing if p.name == word]
            if len(matches) > MAX_SAME_NAME:
                matches = []   # too many with that name: the model will ask or search
        for p in matches:
            p = Path(os.path.normpath(p))
            if p not in found:
                found.append(p)
        if len(found) >= MAX_FILES:
            break
    return found[:MAX_FILES]


def collect(text: str, cwd: str, known: dict[Path, int], auto: bool = True) -> tuple[list[dict], list[str], list[str]]:
    """Files to send with this request, notes for the user (skipped ones), and the topic
    words used when the files were found rather than named.
    known: files the model already has (path -> mtime); unchanged ones are not sent again.
    auto: when the request names no file, find the files it is about (related.py)."""
    from . import overview, related
    files, notes, total = [], [], 0
    paths, topic = find(text, cwd), []
    found = False
    limits: dict[Path, int] = {}
    if not paths and auto and overview.asks_about_project(text):
        # "what is this project / which framework and language": README, build files, file list.
        root, picked = overview.files(cwd)
        if root is not None:
            tree = overview.listing(root)
            if tree:
                files.append({"path": f"{tools._short(root, cwd) or '.'}/ (file list, {overview.LIST_DEPTH} levels)",
                              "content": tree, "lines": tree.count("\n") + 1, "truncated": False,
                              "found": True, "_abs": None, "_mtime": None})
                total += len(tree)
            paths = [p for p, _ in picked]
            limits = {p: lim for p, lim in picked}
            topic, found = ["project overview"], True
            known = {}          # send them again: the answer must come from what is there now
    elif not paths and auto:
        paths, topic = related.find(text, cwd)
        found = bool(paths)
    for path in paths:
        short = tools._short(path, cwd)
        if tools.is_secret(path):
            notes.append(f"{short}: a secret file, not sent (the agent can ask to read it)")
            continue
        try:
            mtime = path.stat().st_mtime_ns
            if known.get(path) == mtime:
                continue        # the model has it already, unchanged
            content = tools._read_text(path)
        except (tools.ToolError, OSError) as e:
            notes.append(f"{short}: {e}")
            continue
        lines = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
        room = min(limits.get(path, MAX_FILE_CHARS), MAX_TOTAL_CHARS - total)
        if room <= 0:
            notes.append(f"{short}: not sent (enough text already; the agent can read it)")
            continue
        truncated = len(content) > room
        if truncated:
            content = content[:room].rsplit("\n", 1)[0]
        total += len(content)
        files.append({"path": short, "content": content, "lines": lines, "truncated": truncated,
                      "found": found, "_abs": path, "_mtime": mtime})
    return files, notes, (topic if found and files else [])
