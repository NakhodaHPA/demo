"""Finished results per autoscaler, joined into one recording for the replay.

A machine runs one or two autoscalers at a time. Every finished run adds its autoscalers to
the library. For each autoscaler we keep the latest finished result whose request schedule
matches the current trace, so the replay can show all of them together.
"""

import json
from pathlib import Path

from cluster import STATE
from trace_workload import plan

RECORDINGS = STATE / "recordings"


def fingerprint():
    return plan()[1]["sha256"]


def finished(directory=RECORDINGS):
    """Finished recordings of the current trace, oldest first."""
    current = fingerprint()
    found = []
    for path in Path(directory).glob("*/recording.json"):
        try:
            recording = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        meta = recording.get("metadata", {})
        if recording.get("done") and meta.get("workload", {}).get("sha256") == current:
            found.append(recording)
    return sorted(found, key=lambda recording: recording["metadata"]["started_at"])


def joined(recordings):
    """One recording with the latest result of each autoscaler, or None."""
    if not recordings:
        return None
    lanes, names, sources = {}, {}, {}
    for recording in recordings:
        for key, lane in recording["lanes"].items():
            lanes[key] = dict(lane, source_run=recording["metadata"]["run_id"])
            names[key] = recording["metadata"]["lanes"][key]
            sources[key] = recording
    latest = recordings[-1]
    used = []
    for recording in recordings:
        keys = [key for key in lanes if sources[key] is recording]
        if keys:
            used.append({"run_id": recording["metadata"]["run_id"], "started_at": recording["metadata"]["started_at"],
                         "lanes": keys})
    config = {}
    for key, recording in sources.items():
        config[key] = recording["metadata"].get("controller_config", {}).get(key)
    errors = sum(recording.get("metric_errors", 0) for recording in recordings
                 if any(source is recording for source in sources.values()))
    return dict(latest, lanes=lanes, metric_errors=errors,
                metadata=dict(latest["metadata"], lanes=names, controller_config=config, source_runs=used,
                              run_id="+".join(run["run_id"] for run in used)))


def library():
    return joined(finished())
