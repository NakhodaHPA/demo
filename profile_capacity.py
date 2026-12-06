"""Profile the thumbnailer on this machine and write the capacity profile of the demo.

We hold the replica count of one method constant, send requests at a series of fixed
rates and read the CPU usage of its pods from the Kubernetes Metrics API. The result
has the format that the controller reads: CPU cores used for requests per request rate.
Run it while `up` is serving and no run is active.
"""

import asyncio
import json
import random
import subprocess
import time
from statistics import median

import httpx

import cluster
from photo_catalog import installed_photos
from trace_workload import pool
from scheduler import INGRESS

# Enough replicas to serve the top rate at about half of their CPU request.
REPLICAS = 12
# Up to the peak of the bursts in the demo trace, so the capacity model does not flatten.
RATES = (0, 15, 30, 50, 70, 90, 110, 130, 170, 210, 250, 290)
HOLD_S = 55
SAMPLE_AT_S = (32, 42, 52)
QUANTILES = (0.5, 0.9, 0.95, 0.99)


def pod_cpu(name):
    """CPU cores per pod of one deployment, from the Metrics API."""
    raw = json.loads(cluster.run(*cluster.kubectl(
        "get", "--raw", f"/apis/metrics.k8s.io/v1beta1/namespaces/{cluster.NAMESPACE}/pods"), capture=True))
    usage = []
    for pod in raw["items"]:
        if pod["metadata"].get("labels", {}).get("app") != name:
            continue
        value = pod["containers"][0]["usage"]["cpu"]
        units = {"n": 1e-9, "u": 1e-6, "m": 1e-3}
        usage.append(float(value[:-1]) * units[value[-1]] if value[-1] in units else float(value))
    return usage


async def offer(lane, rate, seconds, photos, sample):
    results = []

    async def one(client, path):
        try:
            with path.open("rb") as content:
                response = await client.post(f"{INGRESS}/lane/{lane}/predict",
                                             files={"file": ("photo.jpg", content, "image/jpeg")})
            results.append(response.status_code == 200)
        except httpx.HTTPError:
            results.append(False)

    samples = []
    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        start = time.monotonic()
        tasks = []
        pending = list(SAMPLE_AT_S)
        total = rate * seconds
        index = 0
        while time.monotonic() - start < seconds:
            now = time.monotonic() - start
            if pending and now >= pending[0]:
                pending.pop(0)
                samples.append(await asyncio.to_thread(sample))
            if index < total and now >= index / max(rate, 1):
                tasks.append(asyncio.create_task(one(client, random.choice(photos))))
                index += 1
            else:
                await asyncio.sleep(0.002)
        await asyncio.gather(*tasks)
    return samples, (sum(results) / len(results) if results else 1.0)


def quantile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def main():
    selection = cluster.STATE / "selection.json"
    if not cluster.KUBECONFIG.is_file() or not selection.exists():
        raise ValueError("Start the cluster with up before profiling.")
    lanes, cap, _ = json.loads(selection.read_text())
    lane = lanes[-1]
    name = f"thumbnailer-{lane}-deployment"
    cached = installed_photos()
    photos = [cached[photo] for photo in pool() if photo in cached]
    if not photos:
        raise ValueError("The photo cache is empty. Run up once to download it.")
    replicas = min(REPLICAS, cap)
    print(f"Profiling {name} at {replicas} replicas. This takes about {len(RATES) * HOLD_S // 60 + 2} minutes.", flush=True)
    cluster.prepare_lanes(lanes, [lane], cap, replicas, lambda: False)
    rows, idle = [], 0.0
    try:
        for rate in RATES:
            samples, success = asyncio.run(offer(lane, rate, HOLD_S, photos, lambda: pod_cpu(name)))
            totals = [sum(sample) for sample in samples if len(sample) == replicas]
            if not totals:
                raise ValueError("The Metrics API returned no usage for the pods.")
            if rate == 0:
                idle = median(value for sample in samples for value in sample)
                print(f"idle: {idle * 1000:.1f} millicores per pod", flush=True)
                continue
            work = [max(0.0, total - replicas * idle) for total in totals]
            utilization = max(totals) / (replicas * cluster.POD_MILLICPU / 1000)
            print(f"{rate:3d} requests/s: {median(work):.3f} cores for requests, "
                  f"{100 * utilization:.0f}% of the CPU request, {100 * success:.1f}% answered", flush=True)
            if success < 0.99 or utilization > 0.95 * 1.25:  # the limit is 1.25 times the request
                print("    left out, the pods were saturated", flush=True)
                continue
            rows.append((rate, work))
    finally:
        subprocess.run(cluster.kubectl("-n", cluster.NAMESPACE, "scale", f"deployment/{name}", "--replicas=2"),
                       check=False)
    if len(rows) < 4:
        raise ValueError("Fewer than four usable rates. Give Docker more CPUs and repeat.")
    cluster.PROFILE.mkdir(parents=True, exist_ok=True)
    lines = ["rps,samples," + ",".join(f"workload_cpu_q{q:g}" for q in QUANTILES)]
    lines += [f"{float(rate)},{len(work)}," + ",".join(repr(quantile(work, q)) for q in QUANTILES)
              for rate, work in rows]
    (cluster.PROFILE / "estimator_cpu_workload.bins.csv").write_text("\n".join(lines) + "\n")
    engine = cluster.allocation()
    (cluster.PROFILE / "estimator_cpu_workload.metadata.json").write_text(json.dumps({
        "schema_version": 2, "input_unit": "requests_per_second", "output_unit": "cpu_cores",
        "cpu_signal": "kubernetes_metrics_api", "cpu_request_cores_per_pod": cluster.POD_MILLICPU / 1000,
        "model_input_divisor": 1.0, "model_output_multiplier": 1.0,
        "model_output_semantics": "workload_cpu", "training_replicas": 0,
        "idle_cpu_per_replica": idle, "fixed_replica_counts": [replicas],
        "quantiles": list(QUANTILES), "training_rps_range": [rows[0][0], rows[-1][0]],
        "hold_seconds_per_rate": HOLD_S,
        "machine": {"architecture": engine["architecture"], "docker_cpus": engine["cpu"],
                    "docker_memory_mib": engine["memory_mib"]},
    }, indent=2) + "\n")
    cluster.apply([cluster.profile_config()])
    print(f"Wrote {cluster.PROFILE.relative_to(cluster.ROOT)}. The next run uses it.", flush=True)


if __name__ == "__main__":
    main()
