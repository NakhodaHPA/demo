"""Tell the user which step of the start runs, how long it usually takes, and how long it
has run so far. The long output of Docker, k3d and kubectl goes to .demo/launch.log."""

import os
import sys
import threading
import time
from pathlib import Path

LOG = Path(__file__).resolve().parent / ".demo" / "launch.log"
# Step, and how long it usually takes on our Mac. The first start downloads a few GB.
STEPS = {
    "python": ("Preparing the Python packages", "about a minute the first time, then seconds"),
    "docker": ("Checking Docker", "seconds, or a few minutes if Docker has to start"),
    "cluster": ("Starting the Kubernetes cluster", "about a minute"),
    "images": ("Building the container images",
               "10 to 30 minutes the first time, depending on your connection, then about a minute"),
    "load": ("Loading the images into the cluster", "one to three minutes"),
    "services": ("Starting the services", "about a minute"),
}
ORDER = list(STEPS)
TERMINAL = sys.stdout.isatty()
# The launcher restarts itself in its own Python, so the start time travels in the environment.
os.environ.setdefault("NAKHODA_DEMO_START", str(time.time()))
_state = {"step": None, "since": 0.0, "extra": "", "thread": None, "paused": False,
          "start": time.monotonic() - (time.time() - float(os.environ["NAKHODA_DEMO_START"]))}
_lock = threading.Lock()


def clock(seconds):
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def log():
    """The log file for the output of the tools, opened for appending."""
    LOG.parent.mkdir(exist_ok=True)
    return LOG.open("a", encoding="utf-8")


def _line(text):
    with _lock:
        if TERMINAL:
            sys.stdout.write("\r\033[K" + text)
        else:
            sys.stdout.write(text + "\n")
        sys.stdout.flush()


def _tick():
    last_report = time.monotonic()
    while _state["step"] is not None:
        now = time.monotonic()
        elapsed = now - _state["since"]
        if _state["paused"]:
            pass
        elif TERMINAL:
            _line(f"  running for {clock(elapsed)}{_state['extra']}")
        elif now - last_report >= 60:
            _line(f"  still running, {clock(elapsed)}{_state['extra']}")
            last_report = now
        time.sleep(1)


def finish():
    if _state["step"] is None:
        return
    elapsed = time.monotonic() - _state["since"]
    _state["step"] = None
    if _state["thread"]:
        _state["thread"].join()
    _line(f"  done in {clock(elapsed)}")
    if TERMINAL:
        sys.stdout.write("\n")


def step(key):
    """Start a step of the launch and end the one before."""
    finish()
    title, usual = STEPS[key]
    number = ORDER.index(key) + 1
    _line(f"Step {number} of {len(ORDER)}: {title} ({usual})")
    if TERMINAL:
        sys.stdout.write("\n")
    _state.update(step=key, since=time.monotonic())
    _state["thread"] = threading.Thread(target=_tick, daemon=True)
    _state["thread"].start()


def extra(text):
    """A short status after the elapsed time, for example the photos downloaded so far."""
    _state["extra"] = f", {text}" if text else ""


def ask(question):
    """A yes or no question, yes by default. Without a terminal the answer is no."""
    if not sys.stdin.isatty():
        return False
    _state["paused"] = True
    try:
        with _lock:
            sys.stdout.write("\r\033[K" if TERMINAL else "")
            sys.stdout.flush()
        return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        return False
    finally:
        _state["paused"] = False


def note(text):
    """A message during a step, on its own line."""
    _line(text)
    if TERMINAL:
        sys.stdout.write("\n")


def ready():
    finish()
    note(f"The demo is ready after {clock(time.monotonic() - _state['start'])}.")


def stop():
    """End the current step without a summary, for example after an error."""
    if _state["step"] is not None:
        _state["step"] = None
        if _state["thread"]:
            _state["thread"].join()
        if TERMINAL:
            sys.stdout.write("\n")
