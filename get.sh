#!/usr/bin/env bash
# One-line install of the Shell Agent terminal app:
#
#   curl -fsSL https://raw.githubusercontent.com/major-NEELKAMAL/shell-agent-terminal/main/get.sh | bash
#
# Downloads the app from GitHub into a temporary folder, runs its install.sh
# (which shows everything and asks before installing), then removes the folder.
# Arguments are passed on:  ... | bash -s -- --dry-run
# Another branch or tag:    ... | SHELL_AGENT_REF=v1.0 bash
#
# Nothing needs root. To read the script first:
#   curl -fsSL <same address> -o get.sh && less get.sh && bash get.sh

# Everything is inside main(), so a download cut off halfway runs nothing.
main() {
    set -euo pipefail
    local repo="major-NEELKAMAL/shell-agent-terminal"
    local ref="${SHELL_AGENT_REF:-main}"
    local url="https://github.com/$repo/archive/$ref.tar.gz"

    command -v tar >/dev/null || { echo "Shell Agent needs 'tar'. Install it and run this again." >&2; exit 1; }
    local fetch
    if command -v curl >/dev/null; then fetch="curl -fsSL"
    elif command -v wget >/dev/null; then fetch="wget -qO-"
    else echo "Shell Agent needs 'curl' or 'wget'. Install one and run this again." >&2; exit 1
    fi

    # Global (not local): the clean-up runs after main() has returned.
    SHELL_AGENT_TMP="$(mktemp -d "${TMPDIR:-/tmp}/shell-agent.XXXXXX")"
    trap 'rm -rf "$SHELL_AGENT_TMP"' EXIT
    local tmp="$SHELL_AGENT_TMP"

    echo "Downloading Shell Agent ($ref) from github.com/$repo ..."
    if ! $fetch "$url" | tar -xz -C "$tmp" --strip-components=1; then
        echo "Download failed: $url" >&2
        exit 1
    fi
    [[ -f "$tmp/install.sh" ]] || { echo "The download does not contain install.sh." >&2; exit 1; }

    # When this script arrives through a pipe, its input is the script itself, so
    # the installer's questions must read from the keyboard (/dev/tty) instead.
    if (exec </dev/tty) 2>/dev/null; then
        bash "$tmp/install.sh" "$@" </dev/tty
    else
        echo "No keyboard available: the installer will only show its plan." >&2
        echo "Run it in a terminal to install." >&2
        bash "$tmp/install.sh" --dry-run </dev/null
    fi
}

main "$@"
