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
└──────────────────┘          └──────────────────────┘  Claude API (provider=claude)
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

Then run `shell-agent`. On first start it asks for the backend address and **your personal
token** (the administrator creates your account and gives you the token; it is typed hidden),
checks them with the server and saves them in `~/.config/shell-agent/config.env`, readable
only by you. Every later start checks them again: if the token stops working it asks for a
new one, and if the server can't be reached you can retry or change the address. To switch
account or server, run `shell-agent login` or type `/login` inside the app.

Skipped voice during install? Type **`/setup-voice`** inside the app (or run
`shell-agent setup`) at any time. It installs only what is still missing, always showing
the command and asking first, then offers a microphone test.

## Inside the app

| | |
|---|---|
| type a request | in plain English |
| **F2** or `/voice` | speak it (Enter stops recording; you can fix the text before it is sent) |
| `/history [N]`, `/history #ID` | your recent requests, stored on the server; one request in detail |
| `/thinking` | show or hide the model's thinking (shown dimmed, on by default) |
| `/undo` | undo the agent's last file change |
| `/login` | sign in again (another address or token) |
| `/provider local` / `/provider claude` | switch the LLM (starts a new conversation) |
| `/new`, `/help`, `/exit` | |

The app also shows the backend's checks in yellow, e.g. when the model was unsure while
writing a command, and the speed and context use after each answer.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[voice]'
SHELL_AGENT_URL=http://127.0.0.1:8000 SHELL_AGENT_TOKEN=dev .venv/bin/python -m shellagent
```

`dev-tests/docker_test.sh` runs the installer in Ubuntu, Debian, Fedora, Arch and Alpine
containers. Known issue: on Fedora 45 (Python 3.15) and Alpine (musl) the voice packages
cannot be built yet.
