"""Start, inspect, or remove the local Nakhoda demo."""

import argparse
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".demo"


def install_environment(python):
    import hashlib
    import venv

    if not python.exists():
        venv.EnvBuilder(with_pip=True).create(python.parents[1])
    requirements = ROOT / "requirements.txt"
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    installed = python.parents[1] / "requirements.sha256"
    if not installed.exists() or digest != installed.read_text():
        import progress

        with progress.log() as handle:
            result = subprocess.run([python, "-m", "pip", "install", "-r", requirements], stdout=handle,
                                    stderr=subprocess.STDOUT)
        if result.returncode:
            raise ValueError(f"Installing the Python packages failed. See {progress.LOG}.")
        installed.write_text(digest)


async def serve_dashboard(app, kubeconfig, open_browser=True):
    import uvicorn
    import webbrowser

    import progress
    from prereqs import PAGE

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=17881, access_log=False,
                                           log_level="warning"))

    async def watch_cluster():
        while kubeconfig.is_file():
            await asyncio.sleep(0.5)
        server.should_exit = True

    async def open_page():
        # The page on the project site shows this machine's runs, so it is always our
        # latest page. The local copy is there for browsers that block the connection.
        while not server.started:
            await asyncio.sleep(0.2)
        progress.ready()
        print(f"Dashboard: {PAGE}?local=1\n"
              "Your browser asks whether the page may access your local network. Choose Allow, so that\n"
              "it can show the demo on this machine. Without internet, or if you prefer, open "
              "http://127.0.0.1:17881\nPress Ctrl+C to stop the demo.", flush=True)
        if open_browser:
            webbrowser.open(f"{PAGE}?local=1")

    watcher = asyncio.create_task(watch_cluster())
    opener = asyncio.create_task(open_page())
    try:
        await server.serve()
    finally:
        watcher.cancel()
        opener.cancel()
        await asyncio.gather(watcher, opener, return_exceptions=True)
    if not server.started:
        raise ValueError("Dashboard could not start.")


DEFAULT_LANES = ["nakhoda", "hpa", "fasthpa", "predictive"]
ALIASES = {"phpa": "predictive"}


def replay(port, open_browser):
    """Serve the dashboard with the bundled recording. Needs the standard library only."""
    import functools
    import http.server
    import threading
    import webbrowser

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

    handler = functools.partial(Quiet, directory=str(ROOT / "web"))
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as exc:
        raise ValueError(f"Port {port} is in use. Choose another one with --port.") from exc
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Replay of the recorded run at {url}\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="up", choices=("replay", "up", "status", "down", "uninstall", "profile"),
                        help="up (the default) starts the demo, Ctrl+C stops it, down removes the cluster, "
                             "uninstall also removes the container images.")
    parser.add_argument("--lanes", default="default",
                        help="Comma-separated methods. By default nakhoda, hpa, fasthpa and phpa. A run measures as many at once as the machine fits.")
    parser.add_argument("--check-capacity", action="store_true", help="Test all application replicas at cap on a fresh cluster.")
    parser.add_argument("--replica-cap", type=int, choices=range(4, 31), default=24, metavar="4-30",
                        help="Largest number of application pods per method.")
    parser.add_argument("--startup-delay", type=int, choices=range(0, 121), default=20, metavar="0-120",
                        help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=17882, help="Port of the replay.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the dashboard in a browser.")
    args = parser.parse_args()
    if args.command == "replay":
        replay(args.port, not args.no_browser)
        return
    if sys.version_info < (3, 12):
        raise ValueError("The live demo needs Python 3.12 or later. The replay runs on any Python 3.")
    STATE.mkdir(mode=0o700, exist_ok=True)
    environment = STATE / "venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if Path(sys.prefix) != environment and not os.getenv("NAKHODA_DEMO_USE_CURRENT_PYTHON"):
        if args.command != "up" and not python.exists():
            print("No demo cluster from this checkout is running.")
            return
        if args.command == "up":
            import progress
            import prereqs

            if prereqs.already_running():
                return
            progress.step("python")
            install_environment(python)
            progress.finish()
        if os.name == "nt":
            # Windows has no exec. The child keeps the console, and we pass on its exit code.
            raise SystemExit(subprocess.run([str(python), __file__, *sys.argv[1:]]).returncode)
        os.execv(python, [str(python), __file__, *sys.argv[1:]])

    import cluster
    from scheduler import LANES
    import prereqs
    import progress

    # A closed terminal or a kill ends the demo like Ctrl+C, so the cluster stops as well.
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, signal.default_int_handler)  # also when a parent ignored Ctrl+C
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)

    if args.command == "down":
        cluster.down()
    elif args.command == "uninstall":
        cluster.uninstall()
        prereqs.installed_note()
    elif args.command == "status":
        cluster.status()
    elif args.command == "profile":
        import profile_capacity

        profile_capacity.main()
    else:
        if prereqs.already_running():
            return
        progress.step("docker")
        prereqs.newer_version()
        prereqs.ensure_docker()
        try:
            start(args, cluster, LANES, parser)
        except KeyboardInterrupt:
            pass
        finally:
            progress.stop()
            # Ctrl+C ends the demo, also during startup. The stopped cluster frees the memory
            # of Docker and keeps its state, and ./demo.sh starts it again.
            if cluster.cluster_owner().is_file():
                cluster.stop()


def start(args, cluster, LANES, parser):
    """Prepare the cluster and serve the dashboard until Ctrl+C."""
    lanes = {"default": DEFAULT_LANES, "all": list(LANES)}.get(args.lanes) or args.lanes.split(",")
    lanes = [ALIASES.get(lane, lane) for lane in lanes]
    if not lanes or len(lanes) != len(set(lanes)) or set(lanes) - LANES.keys():
        parser.error(f"Select comma-separated methods from {', '.join(LANES)} or use all.")
    existing = STATE / "selection.json"
    if args.lanes == "default" and cluster.KUBECONFIG.is_file() and existing.exists():
        lanes, args.replica_cap, args.startup_delay = json.loads(existing.read_text())
    from photo_catalog import prepare

    with ThreadPoolExecutor(max_workers=1) as pool:
        photos = pool.submit(prepare)
        engine = cluster.up(lanes, args.replica_cap, startup_delay_s=args.startup_delay,
                            check_capacity=args.check_capacity)
        if not photos.done():
            progress.note("Waiting for the photo download to finish.")
        photos = photos.result()

    from server import application

    asyncio.run(serve_dashboard(application(lanes, args.replica_cap, engine, photos), cluster.KUBECONFIG,
                                not args.no_browser))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        import progress

        progress.stop()
        print(exc, file=sys.stderr)
        if isinstance(exc, subprocess.SubprocessError) and progress.LOG.exists():
            print(f"The last lines of {progress.LOG}:", file=sys.stderr)
            print("".join(progress.LOG.read_text(errors="replace").splitlines(True)[-15:]), file=sys.stderr)
        raise SystemExit(1) from exc
    except Exception as exc:  # an error we did not expect: keep the details in the log
        import traceback

        import progress

        progress.stop()
        with progress.log() as handle:
            traceback.print_exc(file=handle)
        print(f"The demo stopped because of an unexpected error: {exc!r}\n"
              f"The details are in {progress.LOG}. Please send us this file.", file=sys.stderr)
        raise SystemExit(1) from exc
