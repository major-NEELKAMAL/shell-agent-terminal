#!/usr/bin/env bash
# Shell Agent installer (terminal client).
#
# Shows everything it will install, asks before each optional part, and asks
# once more before changing anything. Nothing needs root except the optional
# system audio recorder, and that command is shown before it runs.
#
#   ./install.sh             interactive
#   ./install.sh --dry-run   only show what would be installed
#
# Install location can be changed with SHELL_AGENT_HOME and SHELL_AGENT_BIN.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_HOME="${SHELL_AGENT_HOME:-$HOME/.local/share/shell-agent}"
BIN_DIR="${SHELL_AGENT_BIN:-$HOME/.local/bin}"
CONFIG_DIR="$HOME/.config/shell-agent"
WHISPER_MODEL="${WHISPER_MODEL:-base.en}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ask() {  # ask "question" default(y|n)
    local reply hint="[y/N]"; [[ "$2" == y ]] && hint="[Y/n]"
    read -r -p "$1 $hint " reply || reply=""
    reply="${reply:-$2}"
    [[ "$reply" =~ ^[Yy] ]]
}

# ------------------------------------------------------------- detect ----
OS="$(uname -s)"
case "$OS" in
    Linux)  OS_NAME="$( . /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-Linux}" || echo Linux)" ;;
    Darwin) OS_NAME="macOS $(sw_vers -productVersion 2>/dev/null)" ;;
    *)      echo "Unsupported system: $OS. Shell Agent needs Linux or macOS (on Windows, use WSL)."; exit 1 ;;
esac

PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        PY="$(command -v "$candidate")"; break
    fi
done

PKG_INSTALL=""
if [[ "$OS" == Linux ]]; then
    if   command -v apt-get >/dev/null; then PKG_INSTALL="apt-get install -y"
    elif command -v dnf     >/dev/null; then PKG_INSTALL="dnf install -y"
    elif command -v yum     >/dev/null; then PKG_INSTALL="yum install -y"
    elif command -v pacman  >/dev/null; then PKG_INSTALL="pacman -S --needed --noconfirm"
    elif command -v zypper  >/dev/null; then PKG_INSTALL="zypper --non-interactive install"
    elif command -v apk     >/dev/null; then PKG_INSTALL="apk add"
    fi
    SUDO=""; [[ $EUID -ne 0 ]] && SUDO="sudo "
fi

# System packages that may be needed.
SYS_PKGS=()
VENV_OK=1
if [[ -n "$PY" ]] && ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then
    VENV_OK=0
    [[ "$OS" == Linux ]] && SYS_PKGS+=("python3-venv")
fi
# Already installed? Then this is an update: keep what is there (voice, settings, token).
INSTALLED=""; HAS_VOICE=0
if [[ -x "$APP_HOME/venv/bin/python" ]]; then
    INSTALLED=$("$APP_HOME/venv/bin/python" -I -c 'import shellagent; print(getattr(shellagent, "__version__", "0.1.0"))' 2>/dev/null || echo "unknown")
    "$APP_HOME/venv/bin/python" -I -c 'import faster_whisper' 2>/dev/null && HAS_VOICE=1
fi
NEW_VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC_DIR/shellagent/__init__.py" 2>/dev/null)
MODEL_CACHED=0
[[ -d "$HOME/.cache/huggingface/hub/models--Systran--faster-whisper-$WHISPER_MODEL" ]] && MODEL_CACHED=1
NEED_RECORDER=0
if [[ "$OS" == Linux ]] && ! command -v arecord >/dev/null && ! ldconfig -p 2>/dev/null | grep -q libportaudio; then
    NEED_RECORDER=1
fi

# -------------------------------------------------------------- plan -----
bold "Shell Agent installer"
echo "  System:  $OS_NAME"
echo "  Python:  ${PY:-not found (3.10 or newer needed)}"
if [[ -n "$INSTALLED" ]]; then
echo "  Update:  Shell Agent $INSTALLED is installed; this installs ${NEW_VERSION:-the latest version}."
echo "           Your settings and token are kept.$([[ $HAS_VOICE -eq 1 ]] && echo ' Voice input is kept.')"
fi
echo
if [[ -z "$PY" ]]; then
    echo "Please install Python 3.10 or newer first, then run this again."; exit 1
fi

bold "What can be installed:"
echo
echo "  1. Shell Agent app (required, about 10 MB)"
echo "       Python packages: httpx, rich, prompt_toolkit, python-dotenv"
echo "       Into: $APP_HOME (its own Python environment)"
echo "       Command: $BIN_DIR/shell-agent"
if [[ $VENV_OK -eq 0 ]]; then
echo "       Also needs the system package python3-venv (uses sudo): ${SUDO}${PKG_INSTALL} python3-venv"
fi
echo
# Voice parts already on this computer are not listed again (an update keeps them).
VOICE_ALL_THERE=0
[[ $HAS_VOICE -eq 1 && $NEED_RECORDER -eq 0 && $MODEL_CACHED -eq 1 ]] && VOICE_ALL_THERE=1
if [[ $VOICE_ALL_THERE -eq 1 ]]; then
echo "  Voice input: already installed (packages, audio recorder, speech model '$WHISPER_MODEL'); kept as it is."
echo
else
if [[ $HAS_VOICE -eq 0 ]]; then
echo "  2. Voice input (optional, about 370 MB)"
echo "       Python packages: faster-whisper, sounddevice, numpy"
echo "       Lets you speak requests (hold Space or F2). Speech is turned into text on this computer."
echo
fi
if [[ $NEED_RECORDER -eq 1 ]]; then
    if [[ -n "$PKG_INSTALL" ]]; then
echo "  3. Audio recorder (optional, system package, uses sudo)"
echo "       No audio recorder found. Voice input needs one. Command:"
echo "         ${SUDO}${PKG_INSTALL} alsa-utils"
    else
echo "  3. Audio recorder: none found, and no known package manager to install one."
echo "       Install 'alsa-utils' yourself to use voice input."
    fi
echo
fi
if [[ $MODEL_CACHED -eq 0 ]]; then
echo "  4. Speech model (optional, about 150 MB download)"
echo "       Whisper '$WHISPER_MODEL', saved in ~/.cache/huggingface."
echo "       If skipped, it downloads automatically the first time you use voice."
echo
fi
if [[ $HAS_VOICE -eq 1 ]]; then
echo "  Voice input packages: already installed, kept."
echo
fi
fi

if [[ $DRY_RUN -eq 1 ]]; then echo "(dry run: nothing was installed)"; exit 0; fi

# ------------------------------------------------------------ choices ----
WANT_VOICE=0; WANT_RECORDER=0; WANT_MODEL=0
if [[ $HAS_VOICE -eq 1 ]]; then
    WANT_VOICE=1
else
    ask "Install voice input (item 2)?" n && WANT_VOICE=1
fi
if [[ $WANT_VOICE -eq 1 ]]; then
    [[ $NEED_RECORDER -eq 1 && -n "$PKG_INSTALL" ]] && ask "Install the audio recorder alsa-utils with sudo (item 3)?" n && WANT_RECORDER=1
    if [[ $MODEL_CACHED -eq 1 ]]; then
        :   # already downloaded (said in the list above)
    else
        ask "Download the speech model now (item 4)?" n && WANT_MODEL=1
    fi
fi

echo
bold "Summary:"
echo "  - Shell Agent app"
[[ $VENV_OK -eq 0 ]]      && echo "  - python3-venv (system package, sudo)"
[[ $WANT_VOICE -eq 1 ]]    && echo "  - Voice input packages"
[[ $WANT_RECORDER -eq 1 ]] && echo "  - alsa-utils (system package, sudo)"
[[ $WANT_MODEL -eq 1 ]]    && echo "  - Whisper speech model ($WHISPER_MODEL)"
echo
ask "Go ahead?" n || { echo "Cancelled. Nothing was installed."; exit 0; }

# ------------------------------------------------------------ install ----
SYS_TO_INSTALL=()
[[ $VENV_OK -eq 0 ]]      && SYS_TO_INSTALL+=("python3-venv")
[[ $WANT_RECORDER -eq 1 ]] && SYS_TO_INSTALL+=("alsa-utils")
if [[ ${#SYS_TO_INSTALL[@]} -gt 0 ]]; then
    if [[ -z "$PKG_INSTALL" ]]; then
        echo "Please install these system packages yourself: ${SYS_TO_INSTALL[*]}"; exit 1
    fi
    echo "Running: ${SUDO}${PKG_INSTALL} ${SYS_TO_INSTALL[*]}"
    # shellcheck disable=SC2086
    ${SUDO}${PKG_INSTALL} "${SYS_TO_INSTALL[@]}"
fi

echo "Creating Python environment in $APP_HOME ..."
mkdir -p "$APP_HOME" "$BIN_DIR"
"$PY" -m venv "$APP_HOME/venv"
"$APP_HOME/venv/bin/pip" install -q --upgrade pip

TARGET="$SRC_DIR"
[[ $WANT_VOICE -eq 1 ]] && TARGET="$SRC_DIR[voice]"
echo "Installing Shell Agent ..."
"$APP_HOME/venv/bin/pip" install -q --upgrade "$TARGET"
# Always replace the app's own files, even if the version number did not change.
"$APP_HOME/venv/bin/pip" install -q --upgrade --force-reinstall --no-deps "$SRC_DIR"
ln -sf "$APP_HOME/venv/bin/shell-agent" "$BIN_DIR/shell-agent"

if [[ $WANT_MODEL -eq 1 ]]; then
    echo "Downloading speech model $WHISPER_MODEL ..."
    "$APP_HOME/venv/bin/python" -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER_MODEL', device='cpu', compute_type='int8')"
fi

mkdir -p "$CONFIG_DIR"
if [[ ! -f "$CONFIG_DIR/config.env" ]]; then
    CONFIG_NOTE="Get your personal token at https://www.astelverse.com/shell-agent (sign in, then Create token). shell-agent asks for it on first start."
else
    CONFIG_NOTE="Kept your existing $CONFIG_DIR/config.env (shell-agent checks it on every start; shell-agent login changes it)."
fi

echo
bold "Done."
echo "  $CONFIG_NOTE"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "  Add $BIN_DIR to your PATH to run 'shell-agent' from anywhere." ;; esac
[[ $WANT_VOICE -eq 1 ]] && echo "  Check voice any time with: shell-agent setup"
echo "  Start with: shell-agent"
