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
import re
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


# --------------------------------------------------- live (with preview) ----

class _Live:
    """Records until stop(); audio so far is available at any time for a preview."""

    def __init__(self) -> None:
        import numpy as np
        self.np = np
        self.lock = threading.Lock()
        self.parts: list = []          # float32 arrays
        self.name = recorder()
        if self.name == "sounddevice":
            import sounddevice as sd
            self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                         callback=lambda indata, *a: self._add(indata[:, 0].copy()))
            self.stream.start()
        elif self.name == "arecord":
            cmd = ["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1", "-t", "raw"]
            device = os.environ.get("VOICE_DEVICE", "").strip()
            if device:
                cmd += ["-D", device]
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.reader = threading.Thread(target=self._read_arecord, daemon=True)
            self.reader.start()
            time.sleep(0.2)
            if self.proc.poll() is not None and self.proc.returncode != 0:
                raise RuntimeError(f"arecord failed: {self.proc.stderr.read().decode(errors='replace').strip()}")
        else:
            raise RuntimeError("No audio recorder found. Run: shell-agent setup")

    def _add(self, chunk) -> None:
        with self.lock:
            self.parts.append(chunk)

    def _read_arecord(self) -> None:
        rest = b""
        for chunk in iter(lambda: self.proc.stdout.read(3200), b""):
            chunk = rest + chunk
            usable = len(chunk) - len(chunk) % 2
            rest = chunk[usable:]
            self._add(self.np.frombuffer(chunk[:usable], dtype=self.np.int16).astype(self.np.float32) / 32768.0)

    def audio(self):
        with self.lock:
            return self.np.concatenate(self.parts) if self.parts else self.np.zeros(0, dtype="float32")

    def stop(self):
        if self.name == "sounddevice":
            self.stream.stop()
            self.stream.close()
        else:
            self.proc.terminate()
            self.proc.wait()
            self.reader.join(timeout=2)
        return self.audio()


def _quiet_keys():
    """While recording, don't echo typed keys: Space may still be held from starting voice
    by holding it. Enter still ends the line and moves to the next one. Returns a function
    that restores the terminal and drops any keys left over."""
    try:
        import termios
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        termios.tcflush(fd, termios.TCIFLUSH)        # spaces typed before recording began
        quiet = termios.tcgetattr(fd)
        quiet[3] = (quiet[3] & ~termios.ECHO) | termios.ECHONL
        termios.tcsetattr(fd, termios.TCSANOW, quiet)
    except (ImportError, OSError, ValueError):
        return lambda: None

    def restore() -> None:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
            termios.tcflush(fd, termios.TCIFLUSH)
        except (OSError, ValueError):
            pass
    return restore


PREVIEW_EVERY = 1.0      # seconds between preview updates
PREVIEW_WINDOW = 30      # only the last 30 s are shown live (keeps each update fast)


def record_live(on_text) -> object:
    """Record until Enter, calling on_text(words so far) about once a second.

    Returns the whole recording; the caller transcribes it once more, fully."""
    rec = _Live()
    done = threading.Event()

    def preview() -> None:
        shown = ""
        while not done.wait(PREVIEW_EVERY):
            audio = rec.audio()[-PREVIEW_WINDOW * SAMPLE_RATE:]
            if len(audio) < SAMPLE_RATE * 0.7:
                continue
            try:
                text = transcribe(audio, quick=True)
            except Exception:  # noqa: BLE001  (the preview must never break recording)
                continue
            if text and text != shown and not done.is_set():
                shown = text
                on_text(text)

    worker = threading.Thread(target=preview, daemon=True)
    worker.start()
    quiet = _quiet_keys()
    try:
        input()
    finally:
        quiet()
        done.set()
        audio = rec.stop()
        worker.join(timeout=10)       # let a running preview finish before the final pass
    return audio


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


def transcribe(audio, quick: bool = False) -> str:
    """Speech to text. quick=True (live preview) is faster and a little less accurate."""
    if len(audio) < SAMPLE_RATE * 0.3:
        return ""
    options = {"beam_size": 1, "condition_on_previous_text": False} if quick else {}
    segments, _ = _get_model().transcribe(audio, language="en", vad_filter=True, **options)
    return spoken_symbols(" ".join(seg.text.strip() for seg in segments).strip())


# Spoken symbols, mostly for paths: "list home slash neel slash my dash app" ->
# "list home/neel/my-app", "open slash etc slash hosts" -> "open /etc/hosts".
SYMBOLS = {"slash": "/", "slashes": "/", "dash": "-", "hyphen": "-", "underscore": "_", "tilde": "~"}
# Ordinary words a path never continues from: "in slash home" means "in /home".
NOT_PATH = set("""a an the in into inside on at to from of for under within and or is are was called named
    file files folder folders directory directories dir path open list show read run check go cd
    tree look see find search edit change delete remove create make write move copy please me my
    this that it there here use with""".split())
PUNCT = ",.;:!?"


def spoken_symbols(text: str) -> str:
    words = text.split()
    out: list[str] = []
    glue = False                      # the next word joins the path being built
    for i, word in enumerate(words):
        core = word.lower().strip(PUNCT)
        nxt = words[i + 1].lower().strip(PUNCT) if i + 1 < len(words) else ""
        if core == "forward" and nxt in ("slash", "slashes"):
            continue
        symbol = SYMBOLS.get(core)
        if symbol is None:
            if glue and out:
                out[-1] += word.strip(PUNCT) if i + 1 < len(words) else word.rstrip(PUNCT)
            else:
                out.append(word)
            glue = False
            continue
        prev = out[-1].rstrip(PUNCT) if out else ""
        attach = prev and (symbol in "-_" or (symbol == "/" and prev.lower() not in NOT_PATH))
        if attach:
            out[-1] = prev + symbol
        else:
            out.append(symbol)
        glue = True
    return " ".join(out)
