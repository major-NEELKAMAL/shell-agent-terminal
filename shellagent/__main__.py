"""Shell Agent terminal client.

Type a request (or press F2 to speak it). The agent can look around your files
on its own; changing files and running commands always need your approval.
"""

import json
import re
import argparse
import getpass
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console, Group
from rich.markdown import Markdown
from rich.table import Table
from rich.markup import escape
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text

from . import __version__, account, backups, runner, setup_check, tools, update, voice
from .api import Backend, BackendError
from .safety import classify, stricter

CONFIG_DIR = Path.home() / ".config" / "shell-agent"
VOICE = "\x00voice"
# Holding Space this long on an empty prompt starts voice input. A held key repeats
# (after ~0.5 s, then ~30 times a second); a gap longer than HOLD_GAP means it was let go.
HOLD_SECONDS = float(os.environ.get("VOICE_HOLD_SECONDS", "3"))
HOLD_GAP = 0.7
# Slash commands: (command, arguments, what it does). Used for /help and the hints shown
# while typing "/".
COMMANDS = [
    ("/voice", "", "speak a request (or hold Space, or press F2); Enter stops recording"),
    ("/history", "[N | #ID]", "your recent requests (stored on the server); #ID shows one in detail"),
    ("/undo", "", "undo the agent's last file change"),
    ("/new", "", "start a new conversation"),
    ("/thinking", "", "show or hide the model's thinking"),
    ("/provider", "local | claude", "switch the LLM (starts a new conversation)"),
    ("/login", "", "sign in again with another token"),
    ("/setup-voice", "", "set up voice input (asks before installing anything)"),
    ("/update", "", "update Shell Agent to the newest version"),
    ("/help", "", "show this help"),
    ("/exit", "", "quit (Ctrl+D also works)"),
]
COMMAND_ARGS = {"/provider": ["local", "claude"]}

HELP = """\
[bold]Type a request[/] in plain English, or [bold]hold Space[/] for 3 seconds (or press F2) to speak it.
Type [bold]/[/] to see the commands.

The agent looks at files on its own (list, search, read). Changing files and
running commands always ask you first. Secret files (~/.ssh, .env, keys...)
are only read if you allow it.

""" + "\n".join(f"  {(c + ' ' + a).strip():<22} {d}" for c, a, d in COMMANDS) + """

Confirmations are always typed on the keyboard, never by voice.
"""


class SlashCompleter(Completer):
    """Typing "/" lists the commands; each letter typed narrows the list."""

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or "\n" in text:
            return
        if " " not in text:
            for cmd, args, desc in COMMANDS:
                if cmd.startswith(text.lower()):
                    yield Completion(cmd, start_position=-len(text),
                                     display=f"{cmd} {args}".strip(), display_meta=desc)
            return
        cmd, _, arg = text.partition(" ")
        for option in COMMAND_ARGS.get(cmd.lower(), []):
            if option.startswith(arg.lower()):
                yield Completion(option, start_position=-len(arg))


READ_TOOLS = ("list_files", "search", "read_file")
CHANGE_TOOLS = ("edit_file", "write_file")
PREVIEW_LINES = 80

console = Console()


def os_description() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    try:
        info = platform.freedesktop_os_release()
        return f"{info.get('PRETTY_NAME', 'Linux')} ({platform.machine()})"
    except OSError:
        return f"{platform.system()} {platform.release()}"


def _git(cwd: str, *args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def machine_context(cwd: str) -> dict:
    ctx = {"os": os_description(), "shell": runner.user_shell(), "cwd": cwd, "user": getpass.getuser()}
    root = _git(cwd, "rev-parse", "--show-toplevel")
    if root:
        ctx["git_project_root"] = root
        ctx["git_branch"] = _git(cwd, "branch", "--show-current") or "(detached)"
    return ctx


def short_path(path: str | Path, cwd: str) -> str:
    p = Path(path)
    try:
        return str(p.relative_to(cwd))
    except ValueError:
        home = Path.home()
        return "~/" + str(p.relative_to(home)) if home in p.parents else str(p)


class App:
    def __init__(self, backend: Backend, provider: str | None, timeout: int) -> None:
        self.show_thinking = os.environ.get("SHOW_THINKING", "true").lower() == "true"
        self.backend = backend
        self.provider = provider
        self.timeout = timeout
        self.cwd = os.getcwd()
        self.read_mtimes: dict[Path, int] = {}   # files the agent has read, and their state then
        self.secret_ok: set[Path] = set()        # secret files the user allowed this conversation
        self.auto_edits = False                  # "all edits for this request"
        self.notes: list[str] = []               # things to tell the agent with the next message
        self.plan_pending = False                # last answer was a plan ending "Go ahead?"
        self.count_requests = 0                  # for the goodbye message
        self.count_commands = 0
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        setup_check.first_run_check()

        keys = KeyBindings()

        self.at_main_prompt = False              # the request prompt, not a y/n question
        self.hold_start = self.hold_last = 0.0   # Space being held on an empty prompt

        @keys.add("f2", filter=Condition(lambda: self.at_main_prompt))
        def _(event):
            event.app.exit(result=VOICE)

        @keys.add(" ", filter=Condition(lambda: self.at_main_prompt and not get_app().current_buffer.text))
        def _(event):
            # Space on an empty prompt: count how long it is held; long enough starts voice.
            now = time.monotonic()
            if now - self.hold_last > HOLD_GAP:
                self.hold_start = now
            self.hold_last = now
            if now - self.hold_start >= HOLD_SECONDS:
                self.hold_start = self.hold_last = 0.0
                event.app.exit(result=VOICE)

        self.prompt = PromptSession(history=FileHistory(str(CONFIG_DIR / "history")), key_bindings=keys,
                                    completer=SlashCompleter(), complete_while_typing=True,
                                    placeholder=self.prompt_hint, refresh_interval=0.2)
        self.voice_ok, self.voice_msg = voice.available()

    # ----------------------------------------------------------- session --

    def start_session(self) -> None:
        self.backend.new_session(self.provider, machine_context(self.cwd))
        self.read_mtimes.clear()
        self.secret_ok.clear()
        self.notes.clear()
        console.print(f"[dim]New conversation, LLM: [bold]{self.backend.provider}[/][/]")

    def holding_space(self) -> float | None:
        """Seconds Space has been held on the empty prompt, or None if it isn't."""
        now = time.monotonic()
        if self.hold_last and now - self.hold_last <= HOLD_GAP:
            return now - self.hold_start
        return None

    def prompt_hint(self):
        """Grey text in the empty request prompt: how to speak, or how long to keep holding."""
        if not self.at_main_prompt or get_app().is_done:
            return ""          # never left behind in the scrollback once the line is done
        held = self.holding_space()
        if held is not None:
            left = max(0.0, HOLD_SECONDS - held)
            bar = "●" * int(held) + "○" * max(0, int(HOLD_SECONDS) - int(held))
            return [("fg:ansimagenta bold", f"🎤 keep holding Space {bar} {left:.1f}s")]
        return [("fg:ansibrightblack", f"type a request · hold Space {HOLD_SECONDS:g}s or F2 to speak · / for commands")]

    def setup_voice(self) -> None:
        """Re-run voice setup from inside the app, e.g. after declining it at install time."""
        setup_check.run_setup(in_app=True)
        self.voice_ok, self.voice_msg = voice.available()
        if self.voice_ok:
            voice.preload()

    def listen(self) -> str:
        if not self.voice_ok:
            console.print(f"[yellow]{self.voice_msg} Type [bold]/setup-voice[/] to set it up.[/]")
            return ""
        console.print("[bold magenta]🎤 Listening... press Enter to stop.[/]")

        def show(text: str) -> None:
            # One line that updates while you speak: the latest words, cut to the screen width.
            width = max(20, console.width - 4)
            line = text if len(text) <= width else "…" + text[-(width - 1):]
            sys.stdout.write("\r\033[2K\033[2m  " + line + "\033[0m")
            sys.stdout.flush()

        try:
            audio = voice.record_live(show)
        except Exception as e:  # microphone/driver problems
            console.print(f"\n[red]Microphone error: {e}[/]")
            return ""
        # Enter moved the cursor below the live line: go back up and clear it (the full
        # transcript comes next, ready to edit).
        sys.stdout.write("\033[1A\r\033[2K")
        sys.stdout.flush()
        with console.status("Transcribing..."):
            text = voice.transcribe(audio)
        if not text:
            console.print("[yellow]Didn't catch anything.[/]")
            return ""
        # Let the user check and fix the transcript before it is sent.
        return self.prompt.prompt("you (edit, then Enter) > ", default=text).strip()

    def undo(self) -> None:
        entry = backups.last()
        if not entry:
            console.print("Nothing to undo.")
            return
        path = entry["path"]
        action = "restore the previous version of" if entry["existed"] else "delete (the agent created it)"
        if backups.changed_since(entry):
            console.print(f"[yellow]{path} was changed again after the agent's edit. "
                          "Undoing will also discard those later changes.[/]")
        if self.prompt.prompt(f"Undo: {action} {path}? [y/N] > ").strip().lower() not in ("y", "yes"):
            return
        message = backups.undo()
        console.print(f"[green]{message}[/]")
        self.read_mtimes.pop(Path(path), None)
        self.notes.append(f"(Note: the user undid your last change to {path}; it is back to the earlier version.)")

    # -------------------------------------------------------------- tools --

    def run_tool(self, step: dict) -> dict:
        """Run one tool call from the agent. Returns the result body for the backend."""
        name, args = step["tool"], step.get("args") or {}
        try:
            if name == "run_command":
                return self.tool_command(args, (step.get("risk") or "normal", step.get("risk_reason") or ""))
            if name in READ_TOOLS:
                return self.tool_read(name, args)
            if name in CHANGE_TOOLS:
                return self.tool_change(name, args)
            return {"is_error": True, "output": f"Unknown tool {name}."}
        except tools.ToolError as e:
            console.print(f"[dim yellow]  ↳ {e}[/]")
            return {"is_error": True, "output": str(e)}
        except (TypeError, ValueError, KeyError) as e:
            return {"is_error": True, "output": f"Bad arguments for {name}: {e}"}
        except OSError as e:
            console.print(f"[dim yellow]  ↳ {e}[/]")
            return {"is_error": True, "output": str(e)}

    def tool_read(self, name: str, args: dict) -> dict:
        if name == "list_files":
            console.print(f"[dim]  📂 list {short_path(tools.resolve(args.get('path'), self.cwd), self.cwd)}[/]")
            return {"output": tools.list_files(self.cwd, args.get("path"), args.get("depth"))}

        if name == "search":
            where = short_path(tools.resolve(args.get("path"), self.cwd), self.cwd)
            console.print(f"[dim]  🔎 search '{args['pattern']}' in {where}"
                          + (f" ({args['file_filter']})" if args.get("file_filter") else "") + "[/]")
            return {"output": tools.search(self.cwd, args["pattern"], args.get("path"),
                                           args.get("file_filter"), args.get("case_sensitive"))}

        # read_file
        path = tools.resolve(args["path"], self.cwd)
        if tools.is_secret(path) and path not in self.secret_ok:
            console.print(Panel(
                Text(f"The agent wants to read {path}\n\nThis looks like a secret file (keys, passwords, "
                     f"tokens). Its contents would be sent to the LLM ({self.backend.provider}).",
                     style="yellow"),
                title="Secret file", border_style="yellow", expand=False))
            if self.prompt.prompt("Allow reading it? [y/N] > ").strip().lower() not in ("y", "yes"):
                return {"declined": True, "reason": "it is a secret file and the user did not allow reading it"}
            self.secret_ok.add(path)
        text, path = tools.read_file(self.cwd, args["path"], args.get("start_line"), args.get("end_line"))
        self.read_mtimes[path] = path.stat().st_mtime_ns
        span = ""
        if args.get("start_line") or args.get("end_line"):
            span = f" (lines {args.get('start_line') or 1}-{args.get('end_line') or '…'})"
        console.print(f"[dim]  📖 read {short_path(path, self.cwd)}{span}[/]")
        return {"output": text}

    def tool_change(self, name: str, args: dict) -> dict:
        if name == "edit_file":
            change = tools.plan_edit(self.cwd, args["path"], args["old_text"], args["new_text"])
        else:
            change = tools.plan_write(self.cwd, args["path"], args["content"])

        # Never overwrite something the agent hasn't seen, or that changed since it looked.
        if change.old_content is not None:
            seen = self.read_mtimes.get(change.path)
            if seen is None:
                raise tools.ToolError(f"Read {change.path} with read_file before changing it.")
            if seen != change.path.stat().st_mtime_ns:
                raise tools.ToolError(f"{change.path} was changed since you read it. Read it again first.")

        shown = short_path(change.path, self.cwd)
        explanation = str(args.get("explanation") or "").strip()
        if change.old_content is None:
            lines = change.new_content.splitlines()
            preview = "\n".join(lines[:PREVIEW_LINES])
            if len(lines) > PREVIEW_LINES:
                preview += f"\n... ({len(lines) - PREVIEW_LINES} more lines)"
            body = Syntax(preview, Syntax.guess_lexer(str(change.path), code=preview),
                          line_numbers=True, word_wrap=True)
            title = f"New file: {shown}"
        else:
            body = Syntax(change.diff or "(no changes)", "diff", word_wrap=True)
            title = f"{'Edit' if name == 'edit_file' else 'Overwrite'}: {shown}"
        parts = [Text(explanation, style="dim"), Text("")] if explanation else []
        console.print(Panel(Group(*parts, body), title=title, border_style="cyan", expand=False))

        if self.auto_edits:
            console.print("[dim]  (applying: approved)[/]")
        else:
            answer = self.prompt.prompt("Apply? [y]es / [n]o / [a]ll edits for this request > ").strip().lower()
            if answer in ("a", "all"):
                self.auto_edits = True
            elif answer not in ("y", "yes") and not is_go_ahead(answer):
                why = self.prompt.prompt("Skipped. Tell the agent why (optional) > ").strip()
                return {"declined": True, "reason": why}

        backups.save(change.path)
        tools.apply(change)
        backups.record_result(change.path)
        self.read_mtimes[change.path] = change.path.stat().st_mtime_ns
        added = sum(1 for l in change.diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in change.diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        if change.old_content is None:
            added = len(change.new_content.splitlines())
        console.print(f"[green]  ✓ {'Created' if change.old_content is None else 'Updated'} {shown} "
                      f"(+{added} -{removed})[/]")
        return {"output": f"Done: {change.summary} {change.path} (+{added} -{removed} lines)."}

    def tool_command(self, args: dict, server_risk: tuple[str, str]) -> dict:
        command = str(args["command"]).strip()
        explanation = str(args.get("explanation") or "").strip()
        # Never trust the server alone: re-check the command here.
        risk = stricter(server_risk, classify(command))
        original = command
        while True:
            level, reason = risk
            style = {"normal": "cyan", "dangerous": "red"}.get(level, "red")
            body = Text(command, style="bold")
            if explanation:
                body.append(f"\n\n{explanation}", style="dim")
            if level == "dangerous":
                body.append(f"\n\n⚠  Dangerous: {reason}", style="bold red")
            console.print(Panel(body, title="Proposed command", border_style=style, expand=False))

            if level == "blocked":
                console.print(f"[bold red]Blocked on this machine: {reason}. Not running it.[/]")
                return {"declined": True, "reason": f"blocked by the client safety policy: {reason}"}

            if level == "dangerous":
                answer = self.prompt.prompt("Type 'yes' to run, 'e' to edit, anything else to skip > ").strip()
                approved = answer == "yes"
            else:
                answer = self.prompt.prompt("Run it? [y]es / [n]o / [e]dit > ").strip().lower()
                approved = answer in ("y", "yes")

            if answer.lower() == "e":
                command = self.prompt.prompt("edit > ", default=command).strip()
                if not command:
                    return {"declined": True, "reason": "the user cleared the command"}
                risk = classify(command)
                explanation = ""
                continue
            if not approved:
                why = self.prompt.prompt("Skipped. Tell the agent why (optional) > ").strip()
                return {"declined": True, "reason": why}
            break

        console.rule(style="dim")
        self.count_commands += 1
        result = runner.run(command, self.cwd, timeout=self.timeout,
                            echo=lambda line: console.print(line, markup=False, highlight=False))
        console.rule(style="dim")
        if result.timed_out:
            console.print(f"[yellow]Stopped after {self.timeout}s.[/]")
        elif result.exit_code:
            console.print(f"[yellow]Exit code {result.exit_code}[/]")
        self.cwd = result.cwd

        lines = []
        if command != original:
            lines.append(f"The user edited the command and ran: {command}")
        lines.append("Timed out and was stopped." if result.timed_out else f"Exit code: {result.exit_code}")
        lines.append(f"Working directory after: {result.cwd}")
        lines.append("Output:\n" + (result.output if result.output.strip() else "(no output)"))
        return {"output": "\n".join(lines)}

    # --------------------------------------------------------------- loop --

    def handle(self, text: str) -> None:
        """Send one request and keep going until the agent gives a final answer."""
        # "go ahead" after a plan approves its edits: diffs are shown, not asked one by one.
        self.auto_edits = self.plan_pending and is_go_ahead(text)
        if self.auto_edits:
            console.print("[dim]Plan approved: edits will be shown and applied; commands still ask. /undo reverts.[/]")
        self.plan_pending = False
        self.count_requests += 1
        if self.notes:
            text = "\n".join(self.notes) + "\n\n" + text
            self.notes.clear()
        try:
            with console.status("Thinking..."):
                step = self.backend.send_message(text)
        except BackendError as e:
            if "Session not found" not in str(e):
                raise
            # The server restarted (e.g. a deploy) and forgot the conversation: start a new
            # one and send the same request again, instead of making the user retype it.
            console.print("[dim]The server restarted, so this is a new conversation. Sending your request again...[/]")
            self.start_session()
            with console.status("Thinking..."):
                step = self.backend.send_message(text)
        while step["type"] == "tool":
            self.show_extras(step)
            if step.get("text"):
                console.print(Markdown(step["text"]))
            result = self.run_tool(step)
            result["call_id"] = step["call_id"]
            with console.status("Thinking..."):
                step = self.backend.send_result(result)
        self.show_extras(step)
        console.print(Markdown(step["text"]))
        self.plan_pending = (step.get("text") or "").rstrip().rstrip("*").lower().endswith("go ahead?")
        stats = step.get("stats") or {}
        if stats.get("speed_tps") or stats.get("ctx_used_pct") is not None:
            bits = []
            if stats.get("speed_tps"):
                bits.append(f"{stats['speed_tps']} tokens/s")
            if stats.get("ctx_used_pct") is not None:
                bits.append(f"context {stats['ctx_used_pct']}% used")
            console.print(f"[dim]{' · '.join(bits)}[/]")

    def show_extras(self, step: dict) -> None:
        """The model's thinking (dim) and the backend's warnings (yellow)."""
        thinking = (step.get("thinking") or "").strip()
        if thinking and self.show_thinking:
            short = thinking if len(thinking) <= 400 else thinking[:400] + " …"
            console.print(f"[dim italic]💭 {escape(short)}[/]")
        for warning in step.get("warnings") or []:
            console.print(f"[yellow]⚠  {escape(warning)}[/]")

    def show_history(self, arg: str) -> None:
        try:
            if arg.startswith("#") and arg[1:].isdigit():
                self.show_history_detail(int(arg[1:]))
                return
            rows = self.backend.history(int(arg) if arg.isdigit() else 15)
        except BackendError as e:
            console.print(f"[red]{e}[/]")
            return
        if not rows:
            console.print("No history yet.")
            return
        table = Table(show_header=True, header_style="bold", box=None)
        for col in ("ID", "When", "Request", "Steps", "Commands", "Status"):
            table.add_column(col)
        for r in reversed(rows):
            table.add_row(str(r["id"]), str(r["created_at"])[5:16], escape(r["text"][:70]),
                          str(r["steps"]), str(r["commands_run"]), r["status"])
        console.print(table)
        console.print("[dim]/history #ID shows one request in detail.[/]")

    def show_history_detail(self, request_id: int) -> None:
        try:
            d = self.backend.history_detail(request_id)
        except BackendError as e:
            console.print(f"[red]{e}[/]")
            return
        console.print(f"[bold]#{d['id']}[/] {d['created_at']}  [bold]{escape(d['text'])}[/]")
        for t in d.get("tool_calls", []):
            args = t.get("args") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            what = args.get("command") or args.get("path") or args.get("pattern") or ""
            console.print(f"  {t['tool']:<11} {t['status']:<9} {escape(str(what))[:90]}")
        if d.get("answer"):
            console.print(Markdown(d["answer"]))

    def login(self) -> None:
        """Sign in again with another token and start a new conversation."""
        try:
            url, token, me = account.ensure(None, None, force=True)
        except SystemExit as e:
            console.print(f"[yellow]{e} Still signed in as before.[/]")
            return
        self.backend.end_session()
        self.backend = Backend(url, token)
        console.print(f"[green]Signed in as {me.get('username')}.[/]")
        self.start_session()

    def run(self) -> None:
        console.print(Panel.fit(HELP, title=f"Shell Agent {__version__}", border_style="green"))
        if self.voice_ok:
            voice.preload()
        self.start_session()
        while True:
            try:
                self.at_main_prompt = True
                text = self.prompt.prompt(f"{Path(self.cwd).name or '/'} ❯ ").strip()
            except KeyboardInterrupt:
                console.print("[dim]To quit, type /exit or press Ctrl+D.[/]")
                continue
            except EOFError:
                break
            finally:
                self.at_main_prompt = False
            if text == VOICE or text == "/voice":
                text = self.listen()
            if not text:
                continue
            if text in ("/exit", "/quit"):
                break
            if text == "/help":
                console.print(HELP)
                continue
            if text == "/new":
                self.start_session()
                continue
            if text == "/login":
                self.login()
                continue
            if text == "/undo":
                self.undo()
                continue
            if text.split()[0] == "/history":
                self.show_history(text.split()[1] if len(text.split()) > 1 else "")
                continue
            if text == "/thinking":
                self.show_thinking = not self.show_thinking
                console.print(f"Showing the model's thinking: {'on' if self.show_thinking else 'off'}")
                continue
            if text == "/setup-voice":
                self.setup_voice()
                continue
            if text == "/update":
                self.backend.end_session()
                code = update.run_update()
                if code == 0 and update.installed_version() not in (None, __version__):
                    sys.exit(0)
                console.print("[dim]Still running this version.[/]")
                self.start_session()
                continue
            first = text.split()[0]
            if re.fullmatch(r"/[A-Za-z-]+", first) and first.lower() not in {c for c, _, _ in COMMANDS}:
                close = [c for c, _, _ in COMMANDS if c.startswith(first.lower()[:3])]
                console.print(f"[yellow]Unknown command {escape(first)}."
                              + (f" Did you mean {', '.join(close)}?" if close else "") + " Type / to see all.[/]")
                continue
            if text.startswith("/provider"):
                parts = text.split()
                if len(parts) == 2:
                    self.provider = parts[1]
                    try:
                        self.start_session()
                    except BackendError as e:
                        console.print(f"[red]{e}[/]")
                else:
                    console.print("Usage: /provider local | claude")
                continue
            try:
                self.handle(text)
            except BackendError as e:
                console.print(f"[red]{e}[/]")
                if str(e).startswith("426"):
                    console.print("[yellow]Type /update to update now.[/]")
                if "Session not found" in str(e):
                    self.start_session()
            except KeyboardInterrupt:
                console.print("[yellow]Interrupted. Starting a new conversation.[/]")
                self.start_session()
        self.backend.end_session()
        self.goodbye()

    def goodbye(self) -> None:
        r, c = self.count_requests, self.count_commands
        done = (f"{r} request{'s' * (r != 1)}, {c} command{'s' * (c != 1)} run. " if r else "")
        console.print(f"[green]👋 Bye![/] {done}[dim]Start again with [bold]shell-agent[/]; "
                      f"your history is kept (/history).[/]")


GO_AHEAD = re.compile(r"^(yes|yeah|yep|y|ok|okay|sure|go ahead|go|proceed|do it|apply|apply it|"
                      r"looks good|lgtm|confirm|approved?|yes,? go ahead|ok,? go ahead|okay,? go ahead|"
                      r"go ahead and (do it|change it|apply it))[.!]*$", re.IGNORECASE)


def is_go_ahead(text: str) -> bool:
    """A plain yes to a plan. Anything longer is sent as a change to the plan, edits asked one by one."""
    return bool(GO_AHEAD.match(text.strip()))


def main() -> None:
    load_dotenv(CONFIG_DIR / "config.env")
    if sys.argv[1:2] == ["setup"]:
        sys.exit(setup_check.run_setup())
    if sys.argv[1:2] == ["update"]:
        sys.exit(update.run_update())
    if sys.argv[1:2] == ["uninstall"]:
        sys.exit(update.uninstall())
    if sys.argv[1:2] == ["login"]:
        _, _, me = account.ensure(os.environ.get("SHELL_AGENT_URL"), os.environ.get("SHELL_AGENT_TOKEN"), force=True)
        console.print(f"[green]Signed in as {me.get('username')}.[/]")
        sys.exit(0)
    parser = argparse.ArgumentParser(prog="shell-agent", description=__doc__,
                                     epilog="Other commands: `shell-agent login` (another token), `shell-agent setup` (voice), "
                                            "`shell-agent update`, `shell-agent uninstall`.")
    parser.add_argument("--version", action="version", version=f"shell-agent {__version__}")
    parser.add_argument("--url", default=os.environ.get("SHELL_AGENT_URL"),
                        help="only for testing another server (or SHELL_AGENT_URL)")
    parser.add_argument("--provider", default=os.environ.get("SHELL_AGENT_PROVIDER"),
                        help="local or claude (default: the server's default)")
    parser.add_argument("--timeout", type=int, default=120, help="seconds before a command is stopped")
    args = parser.parse_args()

    check = update.Check()          # looks for a newer version while we sign in
    url, token, me = account.ensure(args.url, os.environ.get("SHELL_AGENT_TOKEN"))
    console.print(f"[green]Signed in as {me.get('username')}[/] [dim]on {url}[/]")
    found = check.result()
    if found and update.should_ask(found[0]):
        update.offer(found)
    try:
        App(Backend(url, token), args.provider, args.timeout).run()
    except BackendError as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
