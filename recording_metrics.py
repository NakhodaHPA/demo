"""Turn the event log of a run into the compact recording that the dashboard draws.

The dashboard uses one format for a live run and for a replay. Per method it holds
requests, SLO violations and latency per second of scheduled time, the replica
samples, and the decisions that the controller logged.
"""

from datetime import datetime

LATENCY_WINDOW_S = 5
GALLERY_PER_SECOND = 3  # requests per second and method kept for the photo gallery
TICK_FIELDS = ("current_replicas", "target_replicas", "hpa_desired", "current_workload_rps",
               "peak_forecast_capacity", "forecast_valid",
               "feedback_workload_rps", "current_capacity", "feedback_capacity",
               "observed_cpu_utilization", "onset_active", "cpu_calibration", "reason",
               "recommendation", "current_metric", "ready_replicas")


def replica_usage(samples, metric, end_ms):
    """Integrate sampled replica counts over the measurement interval."""
    measured = [sample for sample in samples if sample["at_ms"] < end_ms]
    boundaries = [0, *(sample["at_ms"] for sample in measured[1:]), end_ms]
    total = sum((right - left) / 1000 * sample[metric]
                for sample, left, right in zip(measured, boundaries, boundaries[1:]))
    peak = max((sample[metric] for sample in measured), default=0)
    return total, peak


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def mechanism(tick):
    """Name the part of Nakhoda that set the target in one control period."""
    target, current, anchor = tick.get("target_replicas"), tick.get("current_replicas"), tick.get("hpa_desired")
    if target is None or current is None or anchor is None:
        return None
    if target > current and target > anchor:
        if tick.get("onset_active"):
            return "spotter"
        forecast, observed = tick.get("peak_forecast_capacity"), tick.get("current_capacity")
        if tick.get("forecast_valid") and forecast is not None and observed is not None and forecast > observed:
            return "forecast"
        return "lookout"
    return "anchor"


class Summary:
    def __init__(self, metadata):
        self.metadata = metadata
        self.slo_ms = metadata["slo_ms"]
        self.tolerance_ms = metadata["generator_deadline_tolerance_ms"]
        self.seconds = metadata["measurement_ms"] // 1000
        self.started = None
        self.position_ms = 0
        self.done = False
        self.bursts = []
        self.metric_errors = 0
        rates = metadata["workload"].get("scheduled_rates") or [1]
        self.stride = max(1, round(sum(rates) / len(rates) / GALLERY_PER_SECOND))
        self.lanes = {
            lane: {
                "name": name, "offered": [0] * self.seconds, "violations": [0] * self.seconds,
                "errors": [0] * self.seconds, "resolved": 0, "deadline_misses": 0,
                "latency": [[] for _ in range(self.seconds // LATENCY_WINDOW_S + 1)],
                "scheduled": {}, "replicas": [], "ticks": [], "oom_kills": 0, "gallery": [],
            } for lane, name in metadata["lanes"].items()
        }

    def feed(self, event):
        kind = event["type"]
        self.position_ms = max(self.position_ms, event["at_ms"])
        if kind == "end":
            self.done = True
        elif kind == "burst":
            self.bursts.append({"start_s": event["offset_ms"] / 1000, "seconds": event["seconds"],
                                "kind": "manual", "rate": event["rate"]})
        elif kind == "metrics-error":
            self.metric_errors += 1
        lane = self.lanes.get(event.get("lane"))
        if lane is None:
            return
        if kind == "offer":
            second = min(self.seconds - 1, event["scheduled_ms"] // 1000)
            lane["scheduled"][event["id"]] = second
            if event["id"] % self.stride == 0:
                lane.setdefault("photos", {})[event["id"]] = (event["scheduled_ms"], event["photo"])
            lane["offered"][second] += 1
        elif kind == "dispatch":
            lane["deadline_misses"] += event["dispatch_delay_ms"] > self.tolerance_ms
        elif kind == "complete":
            second = lane["scheduled"].pop(event["id"], None)
            if second is None:
                return
            lane["resolved"] += 1
            failed = bool(event["error"])
            lane["deadline_misses"] += event["error"] == "Generator in-flight limit"
            lane["errors"][second] += failed
            lane["violations"][second] += failed or (event["latency_ms"] or 0) > self.slo_ms
            if not failed:
                lane["latency"][second // LATENCY_WINDOW_S].append(event["latency_ms"])
            sample = lane.get("photos", {}).pop(event["id"], None)
            if sample is not None:
                # [scheduled s, latency ms or null, 0 within the SLO, 1 slow, 2 failed, photo]
                late = (event["latency_ms"] or 0) > self.slo_ms
                lane["gallery"].append([round(sample[0] / 1000, 2),
                                        None if event["latency_ms"] is None else round(event["latency_ms"]),
                                        2 if failed else int(late), sample[1]])
        elif kind == "replicas":
            lane["replicas"].append({key: event[key] for key in ("at_ms", "allocated", "ready", "desired")}
                                    | ({"cpu": event["cpu"]} if event.get("cpu") is not None else {}))
            lane["oom_kills"] = max(lane["oom_kills"], sum(pod["oom_kills"] for pod in event["pods"].values()))
        elif kind == "controller":
            tick = {"at_ms": event["tick_ms"], **{key: event[key] for key in TICK_FIELDS if key in event}}
            if event["event"] == "policy_snapshot":
                tick["mechanism"] = mechanism(tick)
                lane["ticks"].append(tick)
            elif event["event"] == "decision" and event["lane"] != "nakhoda":
                lane["ticks"].append(tick)

    def window_percentile(self, lane, index, fraction, final):
        cache = lane.setdefault("percentiles", {})
        if (index, fraction) in cache and not self.done:
            return cache[(index, fraction)]
        value = percentile(lane["latency"][index], fraction)
        value = None if value is None else round(value, 1)
        if index < final or self.done:
            cache[(index, fraction)] = value
        return value

    def snapshot(self):
        end_ms = min(self.position_ms, self.seconds * 1000) if not self.done else self.seconds * 1000
        # A latency window cannot change once its requests have timed out, so its
        # percentiles are kept. A live dashboard then costs the generator little time.
        final = (self.position_ms / 1000 - 10) // LATENCY_WINDOW_S
        lanes = {}
        for key, lane in self.lanes.items():
            pod_seconds, peak = replica_usage(lane["replicas"], "allocated", end_ms)
            offered, violations = sum(lane["offered"]), sum(lane["violations"])
            lanes[key] = {
                "name": lane["name"], "offered": lane["offered"], "violations": lane["violations"],
                "errors": lane["errors"],
                "p95_ms": [self.window_percentile(lane, index, .95, final) for index in range(len(lane["latency"]))],
                "p50_ms": [self.window_percentile(lane, index, .5, final) for index in range(len(lane["latency"]))],
                "replicas": [[round(sample["at_ms"] / 1000, 2), sample["allocated"], sample["ready"],
                              sample["desired"], sample.get("cpu")] for sample in lane["replicas"]],
                "ticks": lane["ticks"],
                "gallery": sorted(lane["gallery"]),
                "totals": {
                    "offered": offered, "resolved": lane["resolved"], "violations": violations,
                    "errors": sum(lane["errors"]),
                    "violation_rate": round(100 * violations / offered, 3) if offered else 0,
                    "pod_seconds": round(pod_seconds, 1), "peak_allocated": peak,
                    "deadline_misses": lane["deadline_misses"], "oom_kills": lane["oom_kills"],
                },
            }
        workload = self.metadata["workload"]
        pulses = [{"start_s": pulse["offset_ms"] / 1000, "seconds": pulse["seconds"], "kind": pulse["kind"]}
                  for pulse in workload.get("pulses", [])] + self.bursts
        metadata = {key: value for key, value in self.metadata.items() if key != "workload"}
        metadata["workload"] = {key: value for key, value in workload.items() if key != "scheduled_rates"}
        return {
            "schema_version": 2, "metadata": metadata, "seconds": self.seconds,
            "latency_window_s": LATENCY_WINDOW_S, "gallery_stride": self.stride, "position_s": round(end_ms / 1000, 2), "done": self.done,
            "pulses": pulses, "metric_errors": self.metric_errors, "lanes": lanes,
        }


def summarize(recording):
    """Compact form of a finished raw recording (metadata and events)."""
    summary = Summary(recording["metadata"])
    for event in recording["events"]:
        summary.feed(event)
    return summary.snapshot()


def event_offset_ms(timestamp, started_at):
    """Milliseconds from the start of the measurement to a controller log timestamp."""
    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return (moment - datetime.fromisoformat(started_at)).total_seconds() * 1000
