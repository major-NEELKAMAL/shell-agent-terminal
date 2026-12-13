"""Voice input: record from the microphone, turn speech into text on this machine.

Recording uses the first recorder that works:
  1. sounddevice (PortAudio): bundled with pip on macOS and Windows; on Linux it
     needs the system library (libportaudio2 / portaudio).
  2. arecord (ALSA utils): already present on most Linux desktops.
Set VOICE_RECORDER=sounddevice|arecord to force one, VOICE_DEVICE to pick an
arecord device (see `arecord -L`).

Speech-to-text uses faster-whisper (an optimized version of OpenAI's open Whisper
model) on the CPU. Nothing is sent to the internet. The model (~150 MB for
base.en) downloads once on first use.
"""

import os
import queue
import shutil
import subprocess
import sys
import threading
import time

# The speech model downloads anonymously from Hugging Face; hide its rate-limit notice.
os.environ.setdefault("HF_HUB_VERBOSITY", "error")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base.en")  # tiny.en | base.en | small.en
SAMPLE_RATE = 16000

_model = None
_model_lock = threading.Lock()


# ------------------------------------------------------------ recorders ----

def _sounddevice_ok() -> bool:
    try:
        import sounddevice  # noqa: F401  (raises OSError if PortAudio is missing)
    except (ImportError, OSError):
        return False
    return True


def _arecord_ok() -> bool:
    return sys.platform.startswith("linux") and shutil.which("arecord") is not None


RECORDERS = {"sounddevice": _sounddevice_ok, "arecord": _arecord_ok}


def recorder() -> str | None:
    """Name of the recorder that will be used, or None if there is none."""
    forced = os.environ.get("VOICE_RECORDER", "").strip()
    if forced:
        check = RECORDERS.get(forced)
        return forced if check and check() else None
    for name, check in RECORDERS.items():
        if check():
            return name
    return None


def whisper_ok() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def available() -> tuple[bool, str]:
    if not whisper_ok():
        return False, "Voice input is not installed."
    if recorder() is None:
        return False, "No audio recorder was found."
    return True, ""


def record(seconds: float | None = None):
    """Record mono 16 kHz audio as a float32 numpy array.

    seconds=None records until the user presses Enter.
    """
    name = recorder()
    if name == "sounddevice":
        return _record_sounddevice(seconds)
    if name == "arecord":
        return _record_arecord(seconds)
    raise RuntimeError("No audio recorder found. Run: shell-agent setup")


def record_until_enter():
    return record(None)


def _record_sounddevice(seconds):
    import numpy as np
    import sounddevice as sd

    if seconds is not None:
        audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="float32")
        sd.wait()
        return audio[:, 0]

    chunks: queue.Queue = queue.Queue()

    def callback(indata, frames, time_info, status):
        chunks.put(indata.copy())

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=callback):
        input()
    parts = []
    while not chunks.empty():
        parts.append(chunks.get())
    return np.concatenate(parts)[:, 0] if parts else np.zeros(0, dtype="float32")


def _record_arecord(seconds):
    import numpy as np

    cmd = ["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1", "-t", "raw"]
    device = os.environ.get("VOICE_DEVICE", "").strip()
    if device:
        cmd += ["-D", device]
    if seconds is not None:
        cmd += ["-d", str(max(1, round(seconds)))]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    data = bytearray()

    def reader():
        for chunk in iter(lambda: proc.stdout.read(4096), b""):
            data.extend(chunk)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    time.sleep(0.2)
    if proc.poll() is not None and proc.returncode != 0:
        raise RuntimeError(f"arecord failed: {proc.stderr.read().decode(errors='replace').strip()}")

    if seconds is None:
        try:
            input()
        finally:
            proc.terminate()
    proc.wait()
    thread.join(timeout=2)
    usable = len(data) - len(data) % 2
    return np.frombuffer(bytes(data[:usable]), dtype=np.int16).astype(np.float32) / 32768.0


# -------------------------------------------------------- speech-to-text ----

def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            _model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        return _model


def preload() -> None:
    """Load the speech model in the background so the first voice command is fast."""
    threading.Thread(target=_get_model, daemon=True).start()


def transcribe(audio) -> str:
    if len(audio) < SAMPLE_RATE * 0.3:
        return ""
    segments, _ = _get_model().transcribe(audio, language="en", vad_filter=True)
    return " ".join(seg.text.strip() for seg in segments).strip()
