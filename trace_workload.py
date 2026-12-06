"""Replay the request schedule of a cluster run of the paper at a rate that fits a laptop."""

import csv
import hashlib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TRACE = ROOT / "traces" / "cluster-thumbnailing-timed-bursts.csv"
BURSTS = TRACE.with_suffix(".json")
POOL = ROOT / "traces" / "photo-pool.json"
TRACE_LABEL = "Downscaled Huawei trace with timed bursts"
# The demo keeps the request rate of the cluster run between bursts, scaled down to fit one
# node, and places the burst that we measured on the cluster twice, with its shape: at minute
# 2, as on the cluster, and at 9:30, after HPA has released the replicas of the first burst
# (its window is five minutes). Both bursts reach PEAK_RPS, about four times the base rate,
# which a laptop serves: at 330 requests/s the load generator and the gateway fell behind.
SCALE = 1 / 5
PEAK_RPS = 275
BURST_AT_S = (120, 570)
# On the cluster, arrivals stay above the rate around the burst from second 120 to 235. Its
# first 30 s are a smaller rise before the main one, which we keep at a third of its height.
MEASURED_BURST_S = (120, 235)
EARLY_RISE_S, EARLY_RISE_SHARE = 30, 1 / 3
# The cluster trace has a value per 5 s. We smooth the burst over 5 s, so it rises naturally.
SMOOTH_S = 5
# Before each turn, the demo replays the end of the trace from the second burst on. Nakhoda's
# forecast then has real history when the measurement starts. The autoscalers are off during
# the warm-up, and it is not measured.
WARMUP_FROM_S = 570
SECONDS = 900
SEED = 2027


def plan(seconds=SECONDS):
    with TRACE.open(newline="") as file:
        cluster = [float(row["requests_per_second"]) for row in csv.DictReader(file)][:seconds]
    start, end = MEASURED_BURST_S
    length = end - start
    before = sum(cluster[start - 30:start]) / 30
    after = sum(cluster[end:end + 30]) / 30
    line = [before + (after - before) * i / length for i in range(length)]
    raw = [max(0.0, cluster[start + i] - line[i]) * (EARLY_RISE_SHARE if i < EARLY_RISE_S else 1.0)
           for i in range(length)]
    shape = [sum(raw[max(0, i - SMOOTH_S // 2):i + SMOOTH_S // 2 + 1]) / len(raw[max(0, i - SMOOTH_S // 2):i + SMOOTH_S // 2 + 1])
             for i in range(length)]
    top = max(shape)
    # The rate without the measured burst, scaled down.
    base = [value * SCALE for value in cluster]
    base[start:end] = [value * SCALE for value in line]
    exact = list(base)
    for at in BURST_AT_S:
        around = sum(base[at - 30:at]) / 30
        for i, value in enumerate(shape):
            if at + i < len(exact):
                exact[at + i] = base[at + i] + (PEAK_RPS - around) * value / top
    # Carry the rounding remainder to the next second, so the total stays as computed.
    rates, remainder = [], 0.0
    for value in exact:
        value += remainder
        rates.append(max(0, round(value)))
        remainder = value - rates[-1]
    bursts = [{"start_s": at, "seconds": length} for at in BURST_AT_S]
    settings = {"scale": SCALE, "peak_rps": PEAK_RPS, "bursts": bursts, "measured": MEASURED_BURST_S,
                "early": [EARLY_RISE_S, EARLY_RISE_SHARE], "smooth": SMOOTH_S, "warmup_from": WARMUP_FROM_S}
    fingerprint = hashlib.sha256(TRACE.read_bytes() + json.dumps(settings).encode())
    return rates, {
        "type": "cluster-trace", "label": TRACE_LABEL,
        "sha256": fingerprint.hexdigest(),
        "scale": SCALE, "peak_rps": max(rates), "duration_s": len(rates),
        "cluster_peak_rps": round(max(cluster), 1),
        "pulses": [{"offset_ms": burst["start_s"] * 1000, "seconds": burst["seconds"], "kind": "timed"}
                   for burst in bursts],
        "warmup": {"seconds": len(rates) - WARMUP_FROM_S, "rates": rates[WARMUP_FROM_S:],
                   "burst_s": 0},
    }


def pool():
    """The photos that the requests upload, a fixed set so the replay can show them."""
    return json.loads(POOL.read_text())


def schedules(photos, seconds=SECONDS):
    rates, source = plan(seconds)
    available = [photo for photo in pool() if photo in photos]
    if len(available) < 40:
        raise ValueError("Too few photos of the pool are cached. Run up again with a network connection.")
    rng = random.Random(SEED)
    source.update(scheduled_rates=rates, seed=SEED, photo_pool=len(available))
    schedule = [(second * 1000 + index * 1000 // rate, rng.choice(available))
                for second, rate in enumerate(rates) for index in range(rate)]
    return schedule, source


def warmup_schedule(photos):
    """The end of the trace, replayed before the measurement. Returns the schedule and its length."""
    rates = plan()[1]["warmup"]["rates"]
    available = [photo for photo in pool() if photo in photos]
    rng = random.Random(SEED + 1)
    schedule = [(second * 1000 + index * 1000 // rate, rng.choice(available))
                for second, rate in enumerate(rates) for index in range(rate)]
    return schedule, len(rates)
