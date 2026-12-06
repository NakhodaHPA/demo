"""Dispatch a bounded, open-loop schedule to the demo's local ingress."""

import asyncio
import gc
import json
import math
import platform
import random
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

from recording_metrics import Summary, event_offset_ms


LANES = {
    "nakhoda": "Nakhoda",
    "hpa": "Native HPA",
    "fasthpa": "FastHPA",
    "predictive": "PredictiveHPA linear",
    "keda-rps": "KEDA_RPS",
    "keda-lat": "KEDA_LAT",
    "autopilot": "AutoPilot",
}
INGRESS = "http://127.0.0.1:17880"
MAX_TOTAL_RPS = 700
MAX_REQUESTS = 300_000
MIN_REPLICAS = 4
MAX_REPLICA_CAP = 30
MAX_PENDING_PER_LANE = 400
MAX_DURATION_S = 900
MIN_MEASUREMENT_S = 600
WARMUP_S = 300
SECONDS_PER_REQUEST_TIMEOUT = 5
DEADLINE_TOLERANCE_MS = 50
PHOTO_ID = re.compile(r"[a-z0-9-]{1,48}")


def synthetic(rate, seconds, photos, seed):
    if type(rate) is not int or not 1 <= rate <= MAX_TOTAL_RPS:
        raise ValueError("Rate is outside the demo limit.")
    if type(seconds) is not int or not 1 <= seconds <= MAX_DURATION_S:
        raise ValueError("Duration is outside the demo limit.")
    rng = random.Random(seed)
    return [
        (round(index * 1000 / rate), rng.choice(photos))
        for index in range(rate * seconds)
    ]


def burst_arrivals(rate, seconds, photos, seed):
    if type(seconds) is not int or not 1 <= seconds <= 30:
        raise ValueError("Burst duration must be 1 to 30 seconds.")
    return synthetic(rate, seconds, photos, seed)


def validate_schedule(schedule, photos, lane_count):
    if not 0 < len(schedule) * lane_count <= MAX_REQUESTS:
        raise ValueError("Schedule is outside the request budget.")
    second_counts = []
    previous = -1
    first_in_window = 0
    for index, (time_ms, photo) in enumerate(schedule):
        if (type(time_ms) is not int or not previous <= time_ms < MAX_DURATION_S * 1000
                or time_ms < 0 or photo not in photos):
            raise ValueError("Schedule timestamps or photo IDs are invalid.")
        previous = time_ms
        second_counts.append(time_ms)
        while time_ms - second_counts[first_in_window] >= 1000:
            first_in_window += 1
        if (index - first_in_window + 1) * lane_count > MAX_TOTAL_RPS:
            raise ValueError("Schedule exceeds the combined rate across lanes.")


class Run:
    def __init__(self, output, lanes, photos, schedule, warmup, source, slo_ms, controller_config,
                 replica_sampler, max_replicas, engine, initial, duration_s, warmup_s=WARMUP_S,
                 controller_log=None):
        if set(lanes) - LANES.keys() or not lanes or len(set(lanes)) != len(lanes):
            raise ValueError("Select distinct demo lanes.")
        if not photos or any(not PHOTO_ID.fullmatch(photo) for photo in photos):
            raise ValueError("Provide a local photo catalog with valid IDs.")
        if type(slo_ms) not in (int, float) or not math.isfinite(slo_ms) or slo_ms <= 0:
            raise ValueError("SLO must be a positive duration.")
        if type(max_replicas) is not int or not MIN_REPLICAS <= max_replicas <= MAX_REPLICA_CAP:
            raise ValueError(f"Replica cap must be between {MIN_REPLICAS} and {MAX_REPLICA_CAP}.")
        validate_schedule(schedule, photos, len(lanes))
        if warmup_s:
            validate_schedule(warmup, photos, len(lanes))
        if not MIN_MEASUREMENT_S <= duration_s <= MAX_DURATION_S or schedule[-1][0] >= duration_s * 1000:
            raise ValueError("Choose a measurement window of 600 to 900 seconds.")
        self.lanes = tuple(lanes)
        self.photos = photos
        self.schedule = list(schedule)
        self.next_index = 0
        self.events = []
        self.origin = None
        self.warm_origin = None
        self.done = False
        self.stop_requested = False
        self.stop_ms = None
        self.warm_successes = dict.fromkeys(lanes, 0)
        self.warm_failures = 0
        self.accept_bursts = True
        self.replica_sampler = replica_sampler
        self.controller_log = controller_log
        self.photo_bytes = {}
        for photo in {photo for _, photo in schedule}:
            self.photo_bytes[photo] = self.photos[photo].read_bytes()
        self.controller_seen = {}
        self.warmup = warmup
        self.warmup_s = warmup_s
        self.duration_ms = duration_s * 1000
        self.initial = initial
        self.wakeup = asyncio.Event()
        self.pending = {lane: set() for lane in lanes}
        self.run_id = uuid.uuid4().hex
        self.directory = Path(output) / self.run_id
        self.directory.mkdir(parents=True, exist_ok=False)
        self.metadata = {
            "schema_version": 2,
            "run_id": self.run_id,
            "lanes": {lane: LANES[lane] for lane in lanes},
            "controller_config": controller_config,
            "slo_ms": slo_ms,
            "min_replicas": MIN_REPLICAS,
            "max_replicas": max_replicas,
            "initial_replicas": initial,
            "startup_delay_s": engine.get("startup_delay_s"),
            "warmup_s": warmup_s,
            "measurement_ms": self.duration_ms,
            "replica_metric": "allocated",
            "hardware": {"platform": platform.platform(), "node_architecture": platform.machine(),
                         "docker": engine},
            "workload": source,
            "generator_deadline_tolerance_ms": DEADLINE_TOLERANCE_MS,
        }
        self.summary = Summary(self.metadata)
        self._save_schedule()
        (self.directory / "warmup-schedule.json").write_text(json.dumps(warmup, separators=(",", ":")) + "\n")

    def elapsed_ms(self):
        return (asyncio.get_running_loop().time() - self.origin) * 1000

    def _save_schedule(self):
        temporary = self.directory / "schedule.tmp"
        temporary.write_text(json.dumps(self.schedule, separators=(",", ":")) + "\n")
        temporary.replace(self.directory / "schedule.json")

    def burst(self, rate, seconds):
        if self.origin is None or self.done or not self.accept_bursts:
            raise ValueError("Start a live run before adding a burst.")
        additions = burst_arrivals(rate, seconds, tuple(self.photos), len(self.schedule))
        start = math.ceil(self.elapsed_ms()) + 100
        additions = [(start + time_ms, photo) for time_ms, photo in additions]
        if additions[-1][0] >= self.duration_ms:
            raise ValueError("The burst must finish within the measurement window.")
        candidate = self.schedule[:self.next_index] + sorted(
            self.schedule[self.next_index:] + additions, key=lambda entry: entry[0]
        )
        validate_schedule(candidate, self.photos, len(self.lanes))
        self.schedule = candidate
        self._save_schedule()
        self.record("burst", offset_ms=start, seconds=seconds, rate=rate)
        self.wakeup.set()

    def stop(self):
        if self.stop_requested:
            return
        if self.origin is not None:
            self.stop_ms = self.elapsed_ms()
        self.stop_requested = True
        self.accept_bursts = False
        self.wakeup.set()
        for tasks in self.pending.values():
            for task in tasks:
                task.cancel()

    def record(self, kind, **fields):
        event = {"type": kind, "at_ms": round(max(0, self.elapsed_ms()), 3), **fields}
        self.log.write(json.dumps(event, separators=(",", ":")) + "\n")
        self.events.append(event)
        self.summary.feed(event)

    async def send(self, client, lane, photo):
        # The photos of a run stay in memory, so the generator does not wait for the disk.
        content = self.photo_bytes.get(photo)
        if content is None:
            content = self.photo_bytes[photo] = self.photos[photo].read_bytes()
        return await client.post(
            f"{INGRESS}/lane/{lane}/predict",
            files={"file": (f"{photo}.jpg", content, "image/jpeg")},
        )

    async def request(self, client, lane, request_id, photo, scheduled_ms):
        dispatched = self.elapsed_ms()
        self.record("dispatch", lane=lane, id=request_id, dispatch_delay_ms=round(dispatched - scheduled_ms, 3))
        error = None
        status = None
        result = {}
        try:
            async with asyncio.timeout(SECONDS_PER_REQUEST_TIMEOUT):
                response = await self.send(client, lane, photo)
                status = response.status_code
                if status != 200:
                    error = f"HTTP {status}"
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            error = type(exc).__name__
        except asyncio.CancelledError:
            error = "Run cancelled"
            raise
        finally:
            self.record("complete", lane=lane, id=request_id, error=error, status=status,
                        latency_ms=round(self.elapsed_ms() - dispatched, 3), **result)

    async def warm(self, client):
        async def send(lane, photo):
            try:
                async with asyncio.timeout(SECONDS_PER_REQUEST_TIMEOUT):
                    (await self.send(client, lane, photo)).raise_for_status()
                    self.warm_successes[lane] += 1
            except (httpx.HTTPError, TimeoutError):
                self.warm_failures += 1

        async def wait_until(deadline):
            try:
                await asyncio.wait_for(self.wakeup.wait(), max(0, deadline - loop.time()))
            except TimeoutError:
                pass

        loop = asyncio.get_running_loop()
        self.warm_origin = loop.time()
        try:
            for offset, photo in self.warmup:
                await wait_until(self.warm_origin + offset / 1000)
                if self.stop_requested:
                    return
                for lane, tasks in self.pending.items():
                    if len(tasks) < MAX_PENDING_PER_LANE:
                        task = asyncio.create_task(send(lane, photo))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            await wait_until(self.warm_origin + self.warmup_s)
        finally:
            pending = [task for tasks in self.pending.values() for task in tasks]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def collect_controller_events(self):
        """Copy the decisions that the controllers logged since the last call."""
        if self.controller_log is None:
            return
        for lane in self.lanes:
            try:
                lines = await self.controller_log(lane)
            except (OSError, TimeoutError, ValueError):
                continue
            seen = self.controller_seen.get(lane, 0)
            for line in lines[seen:]:
                try:
                    entry = json.loads(line)
                    tick_ms = event_offset_ms(entry.pop("timestamp"), self.metadata["started_at"])
                except (ValueError, KeyError):
                    continue
                if entry.get("event") in {"policy_snapshot", "decision", "scale_applied"} and tick_ms >= 0:
                    entry = {key: value for key, value in entry.items()
                             if key not in {"run_id", "source", "forecast_values", "conformal_margins"}}
                    self.record("controller", lane=lane, tick_ms=round(tick_ms, 1), **entry)
            self.controller_seen[lane] = len(lines)

    async def sample_replicas(self):
        previous = {}
        rounds = 0
        while True:
            rounds += 1
            if rounds % 4 == 0:
                await self.collect_controller_events()
            try:
                observations = await self.replica_sampler(self.lanes)
                for lane, observation in observations.items():
                    if observation != previous.get(lane):
                        self.record("replicas", lane=lane, **observation)
                        previous[lane] = observation
            except (OSError, TimeoutError, ValueError) as exc:
                self.record("metrics-error", error=str(exc))
            await asyncio.sleep(1)

    async def execute(self, activate):
        # The event list grows by several hundred entries per second. Full garbage
        # collections over it would pause the generator past its send deadlines.
        gc.collect()
        gc.freeze()
        gc.disable()
        try:
            await self._execute(activate)
        finally:
            gc.enable()

    async def _execute(self, activate):
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=SECONDS_PER_REQUEST_TIMEOUT,
            limits=httpx.Limits(
                max_connections=MAX_PENDING_PER_LANE * len(self.lanes),
                # Reuse connections. A new TCP connection per request exhausts the local
                # ports of the k3d load balancer at a few hundred requests per second. A
                # larger pool costs the generator CPU time, so 64 per method is the balance.
                max_keepalive_connections=64 * len(self.lanes),
                keepalive_expiry=4,  # below the 5 s idle timeout of the gateway (uvicorn)
            ),
        ) as client:
            if self.warmup_s:
                await self.warm(client)
            if self.stop_requested:
                return
            unavailable = [LANES[lane] for lane, count in self.warm_successes.items() if self.warmup_s and count == 0]
            if unavailable:
                raise ValueError("No thumbnail requests succeeded during warm-up for " + ", ".join(unavailable) + ".")
            starting = await self.replica_sampler(self.lanes)
            if self.stop_requested:
                return
            if any(starting[lane][metric] != self.initial for lane in self.lanes
                   for metric in ("allocated", "ready", "desired")):
                raise ValueError("The methods did not have matching replica counts at the start.")
            self.metadata["started_at"] = datetime.now(timezone.utc).isoformat()
            self.origin = asyncio.get_running_loop().time()
            (self.directory / "metadata.json").write_text(json.dumps(self.metadata, indent=2) + "\n")
            with (self.directory / "events.jsonl").open("x", encoding="utf-8") as self.log:
                for lane, observation in starting.items():
                    self.record("replicas", lane=lane, **observation)
                sampler = asyncio.create_task(self.sample_replicas())

                async def enable_scaling():
                    await activate()
                    self.record("scaling-enabled")

                activation = asyncio.create_task(enable_scaling())
                try:
                    while not self.stop_requested and (self.elapsed_ms() < self.duration_ms or self.next_index < len(self.schedule)):
                        if activation.done():
                            activation.result()
                        if self.next_index == len(self.schedule):
                            remaining = (self.duration_ms - self.elapsed_ms()) / 1000
                            if remaining <= 0:
                                break
                            try:
                                await asyncio.wait_for(self.wakeup.wait(), remaining)
                            except TimeoutError:
                                pass
                            self.wakeup.clear()
                            continue
                        scheduled_ms, photo = self.schedule[self.next_index]
                        remaining = (scheduled_ms - self.elapsed_ms()) / 1000
                        if remaining > 0:
                            try:
                                await asyncio.wait_for(self.wakeup.wait(), remaining)
                            except TimeoutError:
                                pass
                            if self.wakeup.is_set():
                                self.wakeup.clear()
                                continue
                        request_id = self.next_index
                        self.next_index += 1
                        for lane in self.lanes:
                            self.record("offer", lane=lane, id=request_id, photo=photo, scheduled_ms=scheduled_ms)
                            tasks = self.pending[lane]
                            if len(tasks) >= MAX_PENDING_PER_LANE:
                                self.record("complete", lane=lane, id=request_id,
                                            error="Generator in-flight limit", status=None, latency_ms=None)
                            else:
                                task = asyncio.create_task(self.request(client, lane, request_id, photo, scheduled_ms))
                                tasks.add(task)
                                task.add_done_callback(tasks.discard)
                        await asyncio.sleep(0)
                    self.accept_bursts = False
                    if self.stop_requested:
                        return
                    await asyncio.gather(*(task for tasks in self.pending.values() for task in tasks))
                    await activation
                    if self.stop_requested:
                        return
                    await self.collect_controller_events()
                    self.record("end")
                    self.done = True
                    (self.directory / "raw-recording.json").write_text(
                        json.dumps({"metadata": self.metadata, "events": self.events}, separators=(",", ":")) + "\n"
                    )
                    (self.directory / "recording.json").write_text(
                        json.dumps(self.summary.snapshot(), separators=(",", ":")) + "\n"
                    )
                finally:
                    pending = [task for tasks in self.pending.values() for task in tasks]
                    pending.append(sampler)
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, activation, return_exceptions=True)
