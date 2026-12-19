"""Find the files a request is about when it names none.

"add phone number to sign up" in a Spring Boot project touches the sign-up controller, the
service, the repository, the User entity and the request DTO, yet names none of them. Here:

1. Topic words are taken from the request ("sign up"; words like add/update/the are
   dropped) and widened to their usual spellings in code (signup, sign_up, register...).
2. Project files are scored: the topic in the file name counts most, then in the content.
   The best few are the starting files.
3. From those, the files they use are followed, two steps: classes they mention that have
   their own file (UserService -> UserService.java) and imports of project files (Dart,
   TypeScript/JavaScript, Python). That brings in the service, repository, entity and DTO
   behind a controller, or the widgets and services behind a page.

Everything runs locally, in a few seconds at most, and only reads text files in the project.
"""
import os
import re
import time
from pathlib import Path

from . import attach, tools

MAX_START = 5          # starting files (best topic matches)
MAX_FOUND = 10         # all found files together
HOPS = 2               # steps from the starting files to the files they use
SECONDS = 3
READ_LIMIT = 200_000   # bigger files are not searched

PROJECT_MARKERS = (".git", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "pubspec.yaml",
                   "package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml", "angular.json")
CODE = {"java", "kt", "kts", "dart", "ts", "tsx", "js", "jsx", "mjs", "vue", "svelte", "py", "go", "rs", "cs",
        "swift", "php", "rb", "html", "scss", "css", "xml", "yaml", "yml", "properties", "sql", "gradle", "json"}
CLASS_PER_FILE = {"java", "kt", "cs", "swift", "scala", "groovy"}

STOP = set("""
a an the and or but to into in on of for from with without by at as is are be been was were it its this that
these those there here i me my we our you your they them their he she his her please pls also just only
add adding added update updating updated change changing changed edit modify remove removing delete deleting
fix fixing create creating make making new put set show showing check checking look see open review explain
debug find want need needs should would could can will must let lets field fields column columns option
options button buttons page pages screen screens file files code project app application feature part
something thing things like same all any some more less other another then than when where what which how why
do does did done not no yes ok okay go ahead now first after before using use used get give number value
text name names data type types support allow enable disable call called section area tab panel
framework frameworks language languages stack tech technology technologies built written made
developed repo repository codebase folder directory kind purpose about overview summary describe
""".split())

# Topic words and the spellings they usually have in code.
SYNONYMS = {
    "signup": ["signup", "sign_up", "sign-up", "register", "registration"],
    "register": ["register", "registration", "signup", "sign_up"],
    "login": ["login", "log_in", "signin", "sign_in", "auth"],
    "logout": ["logout", "log_out", "signout", "sign_out"],
    "password": ["password", "passwd", "pwd"],
    "profile": ["profile", "account"],
    "settings": ["settings", "setting", "preferences", "config"],
    "dashboard": ["dashboard", "home"],
    "payment": ["payment", "pay", "checkout", "billing"],
    "cart": ["cart", "basket"],
    "notification": ["notification", "notify", "alert"],
    "email": ["email", "mail"],
    "otp": ["otp", "verification", "verify"],
}
_JOIN = [(re.compile(r"\bsign[\s_-]+up\b"), "signup"), (re.compile(r"\blog[\s_-]+in\b"), "login"),
         (re.compile(r"\bsign[\s_-]+in\b"), "login"), (re.compile(r"\blog[\s_-]+out\b"), "logout"),
         (re.compile(r"\bsign[\s_-]+out\b"), "logout"), (re.compile(r"\bto[\s_-]?do\b"), "todo")]


def is_project(cwd: str) -> bool:
    here = Path(cwd)
    if here == Path.home() or here == Path("/"):
        return False
    return any((d / m).exists() for d in (here, *list(here.parents)[:3]) for m in PROJECT_MARKERS)


def topics(text: str) -> list[list[str]]:
    """Topic words of a request, each with its code spellings. Pasted code is ignored."""
    plain = attach._FENCE.sub(" ", text).lower()
    plain = "\n".join(line for line in plain.splitlines() if len(line) < 300)  # long pasted lines
    for pattern, word in _JOIN:
        plain = pattern.sub(word, plain)
    out, seen = [], set()
    for w in re.findall(r"[a-z][a-z0-9_]{2,}", plain):
        if w in STOP or w in seen:
            continue
        seen.add(w)
        base = w[:-1] if w.endswith("s") and len(w) > 4 and w[:-1] in SYNONYMS else w
        out.append(SYNONYMS.get(base, [base]))
    return out[:6]


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _files(cwd: str, deadline: float):
    for root, dirs, files in os.walk(cwd):
        dirs[:] = [d for d in dirs if d not in attach.SKIP_DIRS and not d.startswith(".")]
        for f in files:
            ext = f.rsplit(".", 1)[-1].lower() if "." in f else ""
            if ext in CODE:
                yield Path(root) / f
        if time.monotonic() > deadline:
            return


def _read(p: Path) -> str:
    try:
        if p.stat().st_size > READ_LIMIT or tools.is_secret(p):
            return ""
        data = p.read_bytes()
        return "" if b"\x00" in data[:4096] else data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _uses(p: Path, text: str, by_stem: dict[str, list[Path]], cwd: Path) -> list[Path]:
    """Project files that p uses: classes with their own file, and imported project files."""
    ext = p.suffix.lstrip(".").lower()
    found: list[Path] = []
    if ext in CLASS_PER_FILE:
        for ident in dict.fromkeys(re.findall(r"\b([A-Z][A-Za-z0-9]{2,})\b", text)):
            for q in by_stem.get(ident, []):
                if q != p and q.suffix.lstrip(".").lower() in CLASS_PER_FILE:
                    found.append(q)
    else:
        for target in re.findall(r"""(?:import|export|from|require\()\s*[^'"\n]*?['"]([^'"]+)['"]""", text):
            q = _resolve_import(p, target, cwd)
            if q:
                found.append(q)
        if ext == "py":
            for mod in re.findall(r"^\s*(?:from|import)\s+([\w.]+)", text, re.M):
                q = _resolve_python(p, mod, cwd)
                if q:
                    found.append(q)
    return list(dict.fromkeys(found))


def _resolve_import(p: Path, target: str, cwd: Path) -> Path | None:
    if target.startswith("package:"):               # Dart: package:<name>/x/y.dart -> lib/x/y.dart
        rest = target.split("/", 1)[1] if "/" in target else ""
        for root in (cwd, *list(cwd.parents)[:3]):
            q = root / "lib" / rest
            if q.is_file():
                return q
        return None
    if not target.startswith("."):
        return None                                 # a library, not a project file
    base = (p.parent / target).resolve()
    for q in (base, *(base.with_name(base.name + e) for e in (".ts", ".tsx", ".js", ".jsx", ".dart", ".vue")),
              base / "index.ts", base / "index.js"):
        if q.is_file():
            return q
    return None


def _resolve_python(p: Path, mod: str, cwd: Path) -> Path | None:
    if mod.startswith("."):
        level = len(mod) - len(mod.lstrip("."))
        base = p.parent
        for _ in range(level - 1):
            base = base.parent
        parts = [x for x in mod.lstrip(".").split(".") if x]
    else:
        base, parts = cwd, mod.split(".")
    q = base.joinpath(*parts) if parts else base
    for c in (q.with_suffix(".py"), q / "__init__.py"):
        if c.is_file():
            return c
    return None


def find(text: str, cwd: str) -> tuple[list[Path], list[str]]:
    """Files a request is about (best first), and the topic words used."""
    words = topics(text)
    if not words or not is_project(cwd):
        return [], []
    deadline = time.monotonic() + SECONDS
    root = Path(cwd)
    patterns = [re.compile("|".join(re.escape(v) for v in group), re.I) for group in words]
    squashed = [[_squash(v) for v in group] for group in words]
    scores: dict[Path, float] = {}
    contents: dict[Path, str] = {}
    by_stem: dict[str, list[Path]] = {}
    for p in _files(cwd, deadline):
        by_stem.setdefault(p.stem, []).append(p)
        name = _squash(p.stem)
        score = sum(10 for group in squashed if any(v in name for v in group))
        if time.monotonic() < deadline:
            text_p = _read(p)
            if text_p:
                contents[p] = text_p
                score += sum(min(len(pat.findall(text_p)), 5) for pat in patterns)
        if score:
            if "/test" in str(p).lower() or p.stem.lower().endswith(("test", "tests", "spec")):
                score *= 0.3                       # tests last, unless nothing else matches
            scores[p] = score
    if not scores:
        return [], [g[0] for g in words]
    start = sorted(scores, key=lambda q: -scores[q])[:MAX_START]
    best = scores[start[0]]
    start = [q for q in start if scores[q] >= best * 0.25]   # leave out weak matches
    # Follow what they use, two steps (controller -> service -> repository/entity).
    found, layer = list(start), list(start)
    for _step in range(HOPS):
        next_layer = []
        for p in layer:
            for q in _uses(p, contents.get(p) or _read(p), by_stem, root):
                if q not in found and len(found) < MAX_FOUND:
                    found.append(q)
                    next_layer.append(q)
        layer = next_layer
    return found[:MAX_FOUND], [g[0] for g in words]
