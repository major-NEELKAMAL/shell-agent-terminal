"""Questions about the project itself: its name, language, framework, what it is.

"what is this project", "which framework and language is used here", "what's the tech
stack" name no file and no feature, so searching by topic words finds the wrong files
(a widget that happens to mention "language"). Such a question is answered from the
project's own description instead: the README, the build/manifest files (pubspec.yaml,
package.json, pom.xml, pyproject.toml...) and the top-level file list. These are sent
with the request, so the model answers from facts, not from the folder name.
"""
import re
from pathlib import Path

from . import tools

# Build and manifest files that say what a project is, most telling first.
MANIFESTS = ("pubspec.yaml", "package.json", "angular.json", "pom.xml", "build.gradle", "build.gradle.kts",
             "settings.gradle", "settings.gradle.kts", "pyproject.toml", "setup.py", "setup.cfg",
             "requirements.txt", "Pipfile", "go.mod", "Cargo.toml", "composer.json", "Gemfile",
             "mix.exs", "CMakeLists.txt", "Makefile", "Dockerfile", "docker-compose.yml", "compose.yaml")
READMES = ("README.md", "README.rst", "README.txt", "README", "readme.md", "Readme.md")
MARKERS = (".git", *MANIFESTS)
SKIP = {"node_modules", ".venv", "venv", "env", "build", "dist", "target", "__pycache__", ".dart_tool",
        ".idea", ".vscode", ".gradle", ".angular", ".next", "ios", "android", "macos", "windows", "linux", "web"}

README_CHARS = 6_000        # the start of the README is enough to know what it is
MANIFEST_CHARS = 15_000
MAX_FILES = 8
LIST_DEPTH = 2

_PROJECT = r"(?:project|app|application|repo|repository|codebase|code\s*base|folder|directory|code)"
_ABOUT = re.compile(
    r"\b(?:frameworks?|languages?|tech(?:nology|nologies)?\s*stack|stack|technolog(?:y|ies)"
    r"|built\s+(?:with|in|using|on)|written\s+in|made\s+(?:with|in)|developed\s+(?:with|in)"
    r"|what\s+(?:is|'s|does)\s+(?:this|the|my|our)\s+" + _PROJECT +
    r"|(?:name|purpose)\s+of\s+(?:this|the|my|our)\s+" + _PROJECT +
    r"|" + _PROJECT + r"(?:'s)?\s+name"
    r"|about\s+(?:this|the|my|our)\s+" + _PROJECT +
    r"|(?:overview|summary|summari[sz]e|describe|explain)\s+(?:of\s+)?(?:this|the|my|our)\s+" + _PROJECT +
    r"|what\s+kind\s+of\s+" + _PROJECT + r")\b", re.I)
# A change request is about code to write, not about what the project is.
_CHANGE = re.compile(r"^\s*(?:please\s+|pls\s+|can\s+you\s+|could\s+you\s+)?"
                     r"(?:add|update|change|fix|remove|delete|create|write|implement|migrate|upgrade|"
                     r"convert|rename|refactor|move|replace|install|edit|modify|make)\b", re.I)


def asks_about_project(text: str) -> bool:
    plain = text.strip()
    if not plain or len(plain) > 400 or "```" in plain:
        return False
    return bool(_ABOUT.search(plain)) and not _CHANGE.search(plain)


def project_root(cwd: str) -> Path | None:
    """The folder of the project cwd is in: nearest folder (cwd or up to 3 above) with a
    .git or a build file. None outside a project (home, /)."""
    here = Path(cwd)
    for d in (here, *list(here.parents)[:3]):
        if d == Path.home() or d == Path("/"):
            return None
        if any((d / m).exists() for m in MARKERS):
            return d
    return None


def _first(folder: Path, names) -> list[Path]:
    return [folder / n for n in names if (folder / n).is_file()]


def files(cwd: str) -> tuple[Path | None, list[tuple[Path, int]]]:
    """(project root, [(file, most characters to send)]): README and manifests of the
    root, of cwd if it is a sub-project, and of sub-projects one level down (backend/,
    client/...). Empty outside a project."""
    root = project_root(cwd)
    if root is None:
        return None, []
    out: list[tuple[Path, int]] = []

    def add(folder: Path, readme: bool) -> None:
        if readme:
            for p in _first(folder, READMES)[:1]:
                out.append((p, README_CHARS))
        for p in _first(folder, MANIFESTS):
            out.append((p, MANIFEST_CHARS))

    add(root, True)
    here = Path(cwd)
    if here != root and here.is_relative_to(root):
        add(here, True)
    if not any(lim == MANIFEST_CHARS for _, lim in out):     # no build file at the top: a monorepo?
        try:
            subs = sorted(d for d in root.iterdir()
                          if d.is_dir() and not d.name.startswith(".") and d.name not in SKIP)
        except OSError:
            subs = []
        for d in subs:
            add(d, False)
    seen, unique = set(), []
    for p, lim in out:
        if p not in seen and not tools.is_secret(p):
            seen.add(p)
            unique.append((p, lim))
    return root, unique[:MAX_FILES]


def listing(root: Path) -> str:
    try:
        return tools.list_files(str(root), str(root), LIST_DEPTH)
    except tools.ToolError:
        return ""
