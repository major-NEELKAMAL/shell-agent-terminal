"""`shell-agent setup`: checks this machine and installs what voice input needs.

- Detects the OS and (on Linux) the package manager.
- Checks for an audio recorder; if none is found, shows the install command and
  runs it only after the user says yes (system packages need sudo).
- Optionally tests the microphone and downloads the speech model.
"""

import importlib
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from . import voice

CONFIG_DIR = Path.home() / ".config" / "shell-agent"
DECLINED_MARKER = CONFIG_DIR / ".voice-setup-declined"

# Linux package that provides `arecord`. Same name on all major distros.
LINUX_RECORDER_PACKAGE = "alsa-utils"
PACKAGE_MANAGERS = [  # (binary, install command)
    ("apt-get", ["apt-get", "install", "-y"]),
    ("dnf", ["dnf", "install", "-y"]),
    ("yum", ["yum", "install", "-y"]),
    ("pacman", ["pacman", "-S", "--needed", "--noconfirm"]),
    ("zypper", ["zypper", "--non-interactive", "install"]),
    ("apk", ["apk", "add"]),
]


def os_info() -> dict:
    if sys.platform.startswith("linux"):
        try:
            name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
        except OSError:
            name = "Linux"
        pm = next((p for p in PACKAGE_MANAGERS if shutil.which(p[0])), None)
        return {"os": "linux", "name": name, "package_manager": pm}
    if sys.platform == "darwin":
        return {"os": "macos", "name": f"macOS {platform.mac_ver()[0]}", "package_manager": None}
    if sys.platform.startswith("win"):
        return {"os": "windows", "name": f"Windows {platform.release()}", "package_manager": None}
    return {"os": "other", "name": platform.platform(), "package_manager": None}


def install_command(info: dict) -> list[str] | None:
    """The command that installs a recorder on this machine, or None if unknown."""
    if info["os"] == "linux" and info["package_manager"]:
        cmd = info["package_manager"][1] + [LINUX_RECORDER_PACKAGE]
        if os.geteuid() != 0:
            if not shutil.which("sudo"):
                return None
            cmd = ["sudo"] + cmd
        return cmd
    if info["os"] == "macos" and shutil.which("brew"):
        return ["brew", "install", "portaudio"]
    return None


def _ask(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def ensure_recorder(interactive: bool = True) -> bool:
    """Make sure a recorder is available, installing one if the user agrees."""
    if voice.recorder():
        return True
    info = os_info()
    cmd = install_command(info)
    if info["os"] == "windows":
        print("  Voice input on Windows uses sounddevice, which should work after pip install.")
        print("  Shell Agent itself needs a Unix shell: run it inside WSL.")
        return False
    if not cmd:
        print("  Could not work out how to install an audio recorder on this system.")
        print("  Install 'alsa-utils' (for arecord) or the PortAudio library with your package manager.")
        return False

    print(f"     No audio recorder found. This installs one (uses sudo):\n\n      {' '.join(cmd)}\n")
    if not interactive or not _ask("  Run this command now?"):
        print("  Skipped. You can run it yourself, or type /setup-voice in the app later.")
        return False
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"  The install command failed (exit code {result.returncode}).")
        return False
    if voice.recorder():
        print(f"  Installed. Recorder: {voice.recorder()}")
        return True
    print("  Installed, but the recorder still isn't found. Open a new terminal and try again.")
    return False


def mic_test() -> None:
    import numpy as np

    print("  Recording 3 seconds... say something.")
    try:
        audio = voice.record(3)
    except Exception as e:  # driver or device problems
        print(f"  Microphone error: {e}")
        print("  Tip: list devices with `arecord -L` and set VOICE_DEVICE in config.env.")
        return
    if len(audio) == 0:
        print("  No audio captured. Check that a microphone is connected and not muted.")
        return
    level = float(np.sqrt(np.mean(audio ** 2)))
    peak = float(np.max(np.abs(audio)))
    verdict = "too quiet: check the mic volume or pick another device" if peak < 0.02 else "OK"
    print(f"  Level {level:.3f}, peak {peak:.3f}: {verdict}")
    if peak >= 0.02 and _ask("  Transcribe it? (downloads the speech model the first time, ~150 MB)"):
        print(f"  Heard: {voice.transcribe(audio) or '(nothing recognised)'}")


VOICE_PACKAGES = ["faster-whisper>=1.0", "sounddevice>=0.4", "numpy"]


def ensure_voice_packages() -> bool:
    """Install the voice Python packages into this app's environment if the user agrees."""
    if voice.whisper_ok():
        return True
    cmd = [sys.executable, "-m", "pip", "install", *VOICE_PACKAGES]
    print("     This installs them (about 370 MB download):")
    print(f"\n      {' '.join(cmd)}\n")
    if not _ask("  Install them now?"):
        print("  Skipped.")
        return False
    result = subprocess.run(cmd)
    importlib.invalidate_caches()
    if result.returncode != 0 or not voice.whisper_ok():
        print(f"  Installing the voice packages failed (exit code {result.returncode}).")
        return False
    print("  Voice packages installed.")
    return True


def run_setup(in_app: bool = False) -> int:
    """Check and set up voice input. Used by `shell-agent setup` and /setup-voice."""
    info = os_info()
    retry = "Type /setup-voice to try again." if in_app else "Run `shell-agent setup` to try again."
    print(f"Voice input setup ({info['name']})\n")
    installed_now = False

    # Step 1: Python packages. Install only if missing.
    print("  1. Voice packages (faster-whisper, sounddevice, numpy)")
    if voice.whisper_ok():
        print("     ✓ Already installed. Nothing to do.\n")
    else:
        print("     ✗ Not installed.")
        if not ensure_voice_packages():
            print(f"\nVoice input is not set up. {retry}")
            return 1
        installed_now = True
        print()

    # Step 2: audio recorder. Install only if missing.
    print("  2. Audio recorder")
    if voice.recorder():
        print(f"     ✓ Already installed ({voice.recorder()}). Nothing to do.\n")
    else:
        print("     ✗ Not installed.")
        if not ensure_recorder():
            print(f"\nVoice input is not set up. {retry}")
            return 1
        installed_now = True
        print()

    DECLINED_MARKER.unlink(missing_ok=True)
    if not installed_now:
        print("Everything voice input needs is already installed.")
    if _ask("  Test the microphone now?"):
        mic_test()
    print("\nVoice input is ready. Press F2 (or type /voice) to speak.")
    return 0


def first_run_check() -> None:
    """Called when the app starts: offer to install a recorder once if voice can't record."""
    ok, _ = voice.available()
    if ok or DECLINED_MARKER.exists() or not voice.whisper_ok():
        return
    print("Voice input isn't set up yet: no audio recorder was found.")
    if ensure_recorder():
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DECLINED_MARKER.touch()
    print("(Won't ask again on start. Type /setup-voice in the app any time to set it up.)\n")
