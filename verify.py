"""Check a recording of the demo and print its totals.

Without arguments it checks the bundled recording. With the directory of a run
(.demo/recordings/RUN_ID) it also compares the event log with the saved schedule.
"""

import argparse
import json
from pathlib import Path

from recording_metrics import summarize

ROOT = Path(__file__).resolve().parent


def check(recording, raw=None, schedule=None):
    """Print the totals of a compact recording and return a list of problems."""
    problems = []
    meta = recording["metadata"]
    if not recording.get("done"):
        problems.append("The run did not finish.")
    if recording.get("metric_errors"):
        problems.append(f'{recording["metric_errors"]} replica samples failed.')
    reference = None
    for key, lane in recording["lanes"].items():
        total = lane["totals"]
        print(f'{lane["name"]}: {total["offered"]} offered, {total["violations"]} SLO violations '
              f'({total["violation_rate"]:.2f}%), {total["pod_seconds"]:.0f} pod-seconds, '
              f'{total["deadline_misses"]} missed send deadlines')
        if total["resolved"] != total["offered"] or total["offered"] != sum(lane["offered"]):
            problems.append(f"{key}: offered and resolved requests differ.")
        if total["violations"] != sum(lane["violations"]):
            problems.append(f"{key}: the violation total does not match the series.")
        if total["deadline_misses"]:
            problems.append(f"{key}: the load generator missed send deadlines.")
        if total["oom_kills"]:
            problems.append(f"{key}: a pod ran out of memory.")
        first = lane["replicas"][0]
        if first[1:4] != [meta["initial_replicas"]] * 3:
            problems.append(f"{key}: the run did not start at the common replica count.")
        reference = reference or lane["offered"]
        if lane["offered"] != reference:
            problems.append(f"{key}: the offered requests differ from the other methods.")
    if raw is not None:
        if summarize(raw) != recording:
            problems.append("The compact recording does not follow from the event log.")
        events = raw["events"]
        if any(a["at_ms"] > b["at_ms"] for a, b in zip(events, events[1:])):
            problems.append("The event log is out of order.")
        for key in meta["lanes"]:
            offers = [[event["scheduled_ms"], event["photo"]] for event in events
                      if event["type"] == "offer" and event["lane"] == key]
            if schedule is not None and offers != schedule:
                problems.append(f"{key}: the offers differ from the saved schedule.")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, nargs="?", help="Directory of a run. Defaults to the bundled recording.")
    args = parser.parse_args()
    if args.run:
        load = lambda name: json.loads((args.run / name).read_text())
        problems = check(load("recording.json"), load("raw-recording.json"), load("schedule.json"))
    else:
        problems = check(json.loads((ROOT / "web" / "recording.json").read_text()))
    if problems:
        raise SystemExit("\n".join(problems))
    print("The recording is consistent.")


if __name__ == "__main__":
    main()
