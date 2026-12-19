# Shell Agent — terminal

A terminal assistant: you type (or speak) what you want, an LLM works out the shell
commands and code changes, and they run on **your machine only after you approve them**.

This repo is the **terminal app**. It talks to the backend in
shell-agent-api (private), which talks to the LLM.

```
 Your machine                      Server                           Home PC (Arc A770)
┌──────────────────┐  HTTPS   ┌──────────────────────┐ Tailscale ┌────────────────────┐
│ shell-agent      │ ───────► │ shell-agent-api      │ ────────► │ llama-server       │
│ keyboard / voice │ ◄─────── │ sessions, safety,    │           │ gpt-oss-20b on GPU │
│ runs the tools   │          │ history (MySQL)      │ ───────►  └────────────────────┘
└──────────────────┘          └──────────────────────┘  Claude / Gemini / OpenAI / Mistral
```

All tools run here, on your machine. Voice is turned into text here too (Whisper, offline).

## What the agent can do

| Tool | Approval |
|---|---|
| `list_files`, `search`, `read_file`: look around anywhere on the machine | Automatic (secret files such as `~/.ssh`, `.env`, `*.key` ask first) |
| `edit_file`, `write_file`: change or create files | Shows a diff: `y` / `n` / `a` = all edits for this request |
| `run_command`: shell commands | `y` for normal, type `yes` for dangerous, blocked ones never run |

Before every file change a backup is saved in `~/.cache/shell-agent/backups/`; `/undo`
restores the last change (or deletes a file the agent created). Edits are refused if the
agent hasn't read the file, or if the file changed since it read it.

Safety: commands are classed as *normal*, *dangerous* or *blocked*. The check runs on the
server **and** again here. Confirmations are always typed on the keyboard, never by voice.

## Install

On any Linux or macOS machine (no root needed):

```bash
curl -fsSL https://raw.githubusercontent.com/major-NEELKAMAL/shell-agent-terminal/main/get.sh | bash
```

`get.sh` downloads this repo into a temporary folder, runs `install.sh` and removes the
folder. Only see the plan: `... | bash -s -- --dry-run`. To read the script first:
`curl -fsSL <same address> -o get.sh && less get.sh && bash get.sh`. From a clone:
`./install.sh` (or `./install.sh --dry-run`).

The installer detects the OS, lists everything it can install, and asks before each
optional part:

| Item | Size | Asked? |
|---|---|---|
| Shell Agent app (own Python environment in `~/.local/share/shell-agent`, command in `~/.local/bin`) | ~10 MB | required, but you confirm first |
| Voice input packages (faster-whisper, sounddevice, numpy) | ~370 MB | yes/no |
| Audio recorder `alsa-utils` (system package, uses sudo; only if no recorder is found) | small | yes/no, command shown first |
| Whisper speech model | ~150 MB | yes/no (otherwise downloads on first use) |

Then get your personal token at **https://www.astelverse.com/shell-agent** (create an
account, confirm your email with the code we send, then **Create token**) and run
`shell-agent`. On first start it asks for the token (typed hidden), checks it with the
server (https://api.astelverse.com) and saves it in `~/.config/shell-agent/config.env`,
readable only by you. Every later start checks it again and asks for a new one if it
stopped working. `shell-agent login` or `/login` switches to another token.

Skipped voice during install? Type **`/setup-voice`** inside the app (or run
`shell-agent setup`) at any time. It installs only what is still missing, always showing
the command and asking first, then offers a microphone test.

## Changing files

Ask in plain words ("update the sign up page: the button should say Create account") or name
the file ("in src/app.py remove the debug print"). Shell Agent first looks in the current folder
(file names and contents), reads the files and replies with a plan: which files, and the exact
lines before and after, ending with **Go ahead?**. Nothing is changed yet.

- Reply `go ahead` (or yes, ok, do it): the planned edits are shown as diffs and applied.
- Reply with a correction ("yes, but make it blue"): it follows your version and asks for each edit.
- Reply `no`: nothing is changed.

Edits are refused until a plan has been answered; say "just do it" to skip the plan. `/undo`
reverts the last change. Commands always ask before they run.

**Several files at once.** Files named in a request are read and sent with it, together with
any code you paste: "update login.dart, auth_service.dart and app_routes.dart to use this:
<pasted code>" goes to the agent as one request with all three files, and you get one plan for
all of them. A bare name is found anywhere in the project (skipping node_modules, build output
and the like); write `@path` for a file without a usual extension. The app shows
`📎 Sending 3 files...`. Secret files are never sent this way, and a file the agent already has
unchanged is not sent again. Needs server 1.8.0 or newer.

**No file named?** "add phone number into sign up" names no file, so Shell Agent finds them: it
searches the project for the topic (sign up → signup, register...), takes the best matches,
then the files those use (classes with their own file, imports), two steps deep. In a Spring
Boot project that brings the controller, the request DTO, the service, the repository and the
User entity: `📎 Sending 5 files found for 'phone signup'...`. The agent then replies with one
plan showing the code before and after in every file (new ones too), ending with **Go ahead?**

**About the project?** "what is this project", "which framework and language is used here",
"what's the tech stack" are answered from the project's own description: the app sends the
top-level file list, the README and the build files (pubspec.yaml, package.json, pom.xml,
build.gradle, pyproject.toml, requirements.txt, angular.json, go.mod, Cargo.toml...), of the
sub-projects too when the top folder has none: `📎 Sending 3 files found for 'project overview'...`.

## Update

The Shell Agent server keeps the list of released versions (the administrator edits it on the
admin page). At every start the app asks the server, in the background, whether a newer version
is out (nothing about you is sent) and asks before updating (at most once a day per version);
the server also mentions it on the first request of each conversation (type `/update`).
`version.txt` in this repo is only read by apps older than 0.3.3. Update any
time with `/update` inside the app or `shell-agent update`; that runs the one-line installer
again, which keeps your settings, token and voice setup. `shell-agent --version` shows the
version. To turn the check off, put `SHELL_AGENT_UPDATE_CHECK=false` in
`~/.config/shell-agent/config.env`.

## Uninstall

```bash
shell-agent uninstall
```

It shows what it will remove and asks first: the app (`~/.local/share/shell-agent` and the
`shell-agent` command), then separately your settings and token (`~/.config/shell-agent`), file
backups (`~/.cache/shell-agent`) and the speech model. Your account stays on
www.astelverse.com/shell-agent; delete its tokens there if you like. If the command no longer
works, remove the same folders by hand:

```bash
rm -rf ~/.local/share/shell-agent ~/.local/bin/shell-agent     # the app
rm -rf ~/.config/shell-agent ~/.cache/shell-agent              # settings, token, backups (optional)
```

## Inside the app

| | |
|---|---|
| type a request | in plain English |
| `/` | lists all commands with a description; keep typing to narrow it down |
| hold **Space** 3 s, **F2** or `/voice` | speak it: the words appear while you talk, Enter stops and lets you fix the text. Say "slash", "dash", "underscore" for `/ - _` |
| `/history [N]`, `/history #ID` | your recent requests, stored on the server; one request in detail |
| `/thinking` | show or hide the model's thinking (shown dimmed, on by default) |
| `/undo` | undo the agent's last file change |
| `/login` | sign in again with another token |
| `/provider` | pick the LLM, then its model, from numbered lists (Enter = default). Only those the server has set up: shell-agent-provider (runs on the server you use), claude, gemini, openai, mistral |
| `/provider gemini gemini-3.7-flash` | switch straight to that LLM and model (Tab completes both) |
| `/model` / `/model <name>` | another model of the current LLM |

The LLM and model you pick are remembered (`~/.config/shell-agent/llm.json`): the next start of
shell-agent uses them too. `--provider` / `--model` override them for one start; if the remembered
model is no longer on the server, the server's default is used.
| `/update` | update to the newest version |
| `/new`, `/help` | |
| `/exit` or Ctrl+D | quit (shows a short summary); Ctrl+C at the prompt only reminds you how to quit |

The app also shows the backend's checks in yellow, e.g. when the model was unsure while
writing a command, and the speed and context use after each answer.

While it waits for the server it shows a small spinner and the seconds waited. To keep
that line still, put `SHELL_AGENT_SPINNER=off` in `~/.config/shell-agent/config.env`.

## Another server

`shell-agent` talks to https://api.astelverse.com. To use your own shell-agent-api, such as one
running on your PC:

```bash
shell-agent local                                 # http://127.0.0.1:8000
shell-agent local --port 8010                     # another port
shell-agent local --host 192.168.1.20 --port 8000 # another machine
```

`local` asks for no token (a local API doesn't need one) and remembers its LLM choice separately
(`~/.config/shell-agent/llm-local.json`), so plain `shell-agent` keeps yours for api.astelverse.com.
Any other server: `shell-agent --url https://... ` (with `SHELL_AGENT_TOKEN=...` if it needs a token).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[voice]'
.venv/bin/python -m shellagent local      # this code, against shell-agent-api on 127.0.0.1:8000
.venv/bin/python -m shellagent local --port 8010   # or another port / --host
```

`dev-tests/docker_test.sh` runs the installer in Ubuntu, Debian, Fedora, Arch and Alpine
containers. Known issue: on Fedora 45 (Python 3.15) and Alpine (musl) the voice packages
cannot be built yet.
