"""Risk check for shell commands proposed by the LLM.

The same file is copied into the client (client/shellagent/safety.py), because the
client is the one that runs commands and must not trust the server blindly.
Keep the two copies identical.

Levels:
  blocked   - never run (wipes disks or the whole system, fork bombs, ...)
  dangerous - deletes/changes things or needs root; the user must type "yes"
  normal    - the user confirms with "y"
"""

import re

BLOCKED = [
    (r"\brm\s+(?:-\S+\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)(?:\s+\S+)*?\s+"
     r"(?:/\*?|~/?\*?|\$HOME/?|/(?:home|etc|usr|var|boot|bin|sbin|lib|lib64|opt|root|srv)/?)(?:\s|;|&|\||$)",
     "recursive delete of a system or home folder"),
    (r"--no-preserve-root", "rm --no-preserve-root"),
    (r"\bmkfs(\.\w+)?\b", "formats a disk"),
    (r"\b(wipefs|shred)\b.*\s/dev/", "wipes a disk"),
    (r"\bdd\b.*\bof=/dev/(sd|nvme|hd|vd|mmcblk|disk)", "writes raw data to a disk"),
    (r">\s*/dev/(sd|nvme|hd|vd|mmcblk)", "overwrites a disk device"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork bomb"),
    (r"\bchmod\s+(-R\s+)?[0-7]*777\s+/(\s|$)", "makes the whole system world-writable"),
    (r"\bchown\s+-R\s+\S+\s+/(\s|$)", "changes owner of the whole system"),
    (r"\bmv\s+/(\s|\*)", "moves the root folder"),
]

DANGEROUS = [
    (r"\bsudo\b|\bsu\s|\bdoas\b", "runs as root"),
    (r"\brm\b|\brmdir\b|\bunlink\b", "deletes files"),
    (r"-delete\b|-exec\s+rm\b", "find that deletes files"),
    (r"\bmv\b", "moves or overwrites files"),
    (r"\btruncate\b|\bdd\b", "overwrites file contents"),
    (r"(^|[^>&0-9])>(?!>|&)(?!\s*/dev/null)\s*[^\s&|]", "redirect that overwrites a file"),
    (r"\bchmod\b|\bchown\b|\bchgrp\b", "changes permissions or owner"),
    (r"\b(kill|pkill|killall)\b", "stops processes"),
    (r"\b(shutdown|reboot|poweroff|halt)\b", "turns off or restarts the machine"),
    (r"\bsystemctl\s+(stop|disable|restart|mask|kill)", "changes system services"),
    (r"\b(apt|apt-get|dnf|yum|pacman|zypper|snap|brew)\s+(remove|purge|autoremove|erase|uninstall|-R)",
     "uninstalls packages"),
    (r"\b(apt|apt-get|dnf|yum|pacman|zypper|snap)\s+(install|upgrade|dist-upgrade|-S)", "installs packages"),
    (r"\bpip3?\s+uninstall\b|\bnpm\s+(uninstall|rm)\b", "uninstalls packages"),
    (r"\bdocker\s+(rm|rmi|kill|stop|system\s+prune|volume\s+rm|network\s+rm)", "removes Docker resources"),
    (r"\bgit\s+(reset\s+--hard|clean\s+-[a-zA-Z]*f|push\s+.*(--force|-f\b)|checkout\s+--\s)", "discards git work"),
    (r"\b(curl|wget)\b.*\|\s*(sudo\s+)?(ba|z)?sh\b", "runs a script downloaded from the internet"),
    (r"\b(iptables|nft|ufw|firewall-cmd)\b", "changes the firewall"),
    (r"\bcrontab\s+-r\b", "deletes all cron jobs"),
    (r"\b(useradd|userdel|usermod|passwd|groupdel)\b", "changes user accounts"),
    (r"\b(mount|umount|fdisk|parted|mkswap|swapoff)\b", "changes disks or mounts"),
]

LEVELS = {"normal": 0, "dangerous": 1, "blocked": 2}


def classify(command: str) -> tuple[str, str]:
    """Return (level, reason) for a shell command."""
    for pattern, reason in BLOCKED:
        if re.search(pattern, command):
            return "blocked", reason
    for pattern, reason in DANGEROUS:
        if re.search(pattern, command):
            return "dangerous", reason
    return "normal", ""


def stricter(a: tuple[str, str], b: tuple[str, str]) -> tuple[str, str]:
    """Pick the more severe of two classify() results."""
    return a if LEVELS[a[0]] >= LEVELS[b[0]] else b
