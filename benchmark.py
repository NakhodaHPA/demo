"""Measure the installed methods in batches that fit the machine, and check every batch."""

import argparse
import json
import shutil
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from verify import check

ROOT = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:17881"
opener = build_opener(ProxyHandler({}))


def call(path, body=None):
    request = Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=20) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lanes", help="Comma-separated methods. Defaults to all installed methods.")
    parser.add_argument("--peak", type=int, help="Peak requests/s per method, including pulses.")
    parser.add_argument("--seconds", type=int, choices=range(600, 901), metavar="600-900", default=900)
    parser.add_argument("--wavesurfer", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--warmup", action="store_true", help="Include the optional five-minute warm-up.")
    parser.add_argument("--bundle", action="store_true",
                        help="Make the joined results of all methods the recording that the replay shows.")
    args = parser.parse_args()
    config = call("/api/config")
    body = {"lanes": args.lanes.split(",") if args.lanes else list(config["lanes"]), "seconds": args.seconds,
            "seed": 2027, "wavesurfer": args.wavesurfer, "warmup": args.warmup}
    if args.peak is not None:
        body["peak"] = args.peak
    started = call("/api/run", body)
    print(f"Measuring in batches: {started['batches']}", flush=True)
    deadline = time.monotonic() + len(started["batches"]) * (args.seconds + 900)
    while time.monotonic() < deadline:
        state = call("/api/state?light=true")
        if state.get("error"):
            raise SystemExit(state["error"])
        if not state["active"]:
            break
        time.sleep(2)
    else:
        raise SystemExit("The run did not finish before the deadline.")
    problems = []
    for run_id in state["queue"]["run_ids"]:
        directory = ROOT / ".demo" / "recordings" / run_id
        print(f"Batch {run_id}:", flush=True)
        problems += check(json.loads((directory / "recording.json").read_text()),
                          json.loads((directory / "raw-recording.json").read_text()),
                          json.loads((directory / "schedule.json").read_text()))
    if problems:
        raise SystemExit("\n".join(problems))
    if args.bundle:
        from library import library
        (ROOT / "web" / "recording.json").write_text(json.dumps(library(), separators=(",", ":")))
        print("The replay now shows the joined results.")


if __name__ == "__main__":
    main()
