"""Check that Docker runs before the demo starts, and start or install it with consent.

kubectl comes with the demo (cluster.kubectl_binary), and demo.sh installs Python when it
is missing. Docker needs administrator rights, so we ask before installing it.
"""

import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import progress

ROOT = Path(__file__).resolve().parent
PAGE = "https://nakhodahpa.github.io/demo/"
DOCKER_DESKTOP = "https://www.docker.com/products/docker-desktop/"


def ask(question):
    """Yes by default. Without a terminal we do not install anything."""
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")


def docker_state():
    """'ready', 'missing', 'denied' (no permission) or 'stopped'."""
    if not shutil.which("docker"):
        return "missing"
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return "stopped"
    if result.returncode == 0:
        return "ready"
    return "denied" if "permission denied" in result.stderr.lower() else "stopped"


def wait_for_docker(seconds=240):
    progress.note("Waiting for Docker to start.")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = docker_state()
        if state == "ready":
            return True
        if state == "denied":
            raise ValueError(DENIED)
        time.sleep(3)
    return False


DENIED = ("Your user may not use Docker yet. Run 'sudo usermod -aG docker $USER', log out and in, "
          "and run ./demo.sh again.")


def memory_gib():
    try:
        if platform.system() == "Darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2**30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (OSError, ValueError):
        return 16


def start_colima(fresh=False):
    """A Colima that the user already had keeps its own settings."""
    if not fresh:
        subprocess.run(["colima", "start"], check=True)
        return
    cpus = min(os.cpu_count() or 4, 12)
    memory = max(4, min(8, int(memory_gib() / 2)))
    subprocess.run(["colima", "start", "--cpu", str(cpus), "--memory", str(memory), "--disk", "40"], check=True)


def macos(state):
    desktop = Path("/Applications/Docker.app")
    if desktop.exists() and not shutil.which("colima"):
        progress.note("Starting Docker Desktop.")
        subprocess.run(["open", "-a", "Docker"], check=False)
        return
    if shutil.which("colima"):
        progress.note("Starting Colima.")
        start_colima()
        return
    if shutil.which("brew") and ask("Docker is not running on this Mac. Install Colima and the Docker "
                                    "command line with Homebrew?"):
        subprocess.run(["brew", "install", "colima", "docker"], check=True)
        remember("brew", "colima", "docker")
        start_colima(fresh=True)
        return
    raise ValueError(f"Install Docker Desktop from {DOCKER_DESKTOP}, start it, and run ./demo.sh again.")


def linux(state):
    if state == "denied":
        raise ValueError(DENIED)
    if state == "stopped" and ask("Docker is installed but not running. Start it with "
                                  "'sudo systemctl start docker'?"):
        subprocess.run(["sudo", "systemctl", "start", "docker"], check=True)
        return
    if state == "missing" and shutil.which("curl") and ask("Docker is not installed. Install it with the "
                                                           "official script from get.docker.com (needs sudo)?"):
        subprocess.run(["sh", "-c", "curl -fsSL https://get.docker.com | sudo sh"], check=True)
        remember("get.docker.com")
        subprocess.run(["sudo", "usermod", "-aG", "docker", os.environ.get("USER", "")], check=False)
        raise ValueError("Docker is installed. Log out and in once, so that your user may use it, "
                         "and run ./demo.sh again.")
    raise ValueError("Install and start Docker (https://docs.docker.com/engine/install/), "
                     "then run ./demo.sh again.")


def windows(state):
    desktop = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "Docker Desktop.exe"
    if state == "stopped" and desktop.exists():
        progress.note("Starting Docker Desktop.")
        subprocess.Popen([str(desktop)])
        return
    if state == "missing" and shutil.which("winget") and ask("Docker is not installed. Install Docker "
                                                             "Desktop with winget?"):
        subprocess.run(["winget", "install", "-e", "--id", "Docker.DockerDesktop",
                        "--accept-package-agreements", "--accept-source-agreements"], check=True)
        remember("winget", "Docker.DockerDesktop")
        raise ValueError("Docker Desktop is installed. Start it once, then run demo.cmd again.")
    raise ValueError(f"Install Docker Desktop from {DOCKER_DESKTOP}, start it, and run demo.cmd again.")


def ensure_docker():
    state = docker_state()
    if state == "ready":
        return
    {"Darwin": macos, "Linux": linux, "Windows": windows}.get(platform.system(), linux)(state)
    if not wait_for_docker():
        raise ValueError("Docker does not answer yet. Wait until it has started and run ./demo.sh again.")


INSTALLED = ROOT / ".demo" / "installed-by-demo.json"
REMOVE = {
    "brew": "colima delete && brew uninstall colima docker",
    "get.docker.com": "see https://docs.docker.com/engine/install/ for your distribution",
    "winget": "winget uninstall Docker.DockerDesktop",
}


def remember(how, *what):
    INSTALLED.parent.mkdir(exist_ok=True)
    INSTALLED.write_text(json.dumps({"how": how, "what": list(what)}))


def installed_note():
    """Tell the user how to remove the tools that the demo installed for them."""
    if INSTALLED.exists():
        how = json.loads(INSTALLED.read_text())["how"]
        print(f"The demo installed Docker for you. If you no longer need it, remove it with: {REMOVE[how]}")


def already_running():
    """True if a demo already serves the dashboard on this machine."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:17881/api/config", timeout=2) as response:
            json.load(response)
    except (OSError, ValueError):
        return False
    print(f"The demo already runs. Open {PAGE}?local=1 or http://127.0.0.1:17881. "
          "Press Ctrl+C in its terminal to stop it.")
    return True


def newer_version():
    """Tell the user when the demo page offers a newer download. Silent when offline."""
    local = ROOT / "VERSION"
    if not local.exists():
        return
    try:
        with urllib.request.urlopen(PAGE + "version.json", timeout=3) as response:
            remote = json.load(response).get("version")
    except (OSError, ValueError):
        return
    if remote and remote != local.read_text().strip():
        print(f"A newer version of the demo is available. Download it again from {PAGE}", flush=True)
