"""Loopback dashboard and event recording API."""

import asyncio
import hashlib
import json
import re
from contextlib import suppress

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt
from starlette.middleware.trustedhost import TrustedHostMiddleware

from cluster import (NAMESPACE, PYTHON_CONTROLLERS, ROOT, STATE, controller_configuration, estimate, kubectl,
                     prepare_lanes, resume_lanes)
from library import library
from photo_catalog import CATALOG
from scheduler import LANES, MAX_TOTAL_RPS, MAX_DURATION_S, MIN_MEASUREMENT_S, MIN_REPLICAS, WARMUP_S, Run
from trace_workload import SCALE, SECONDS, TRACE_LABEL, plan, schedules, warmup_schedule


class Stop(BaseModel):
    run_id: str


class Start(BaseModel):
    lanes: list[str]


SLO_MS = 250
ORDER = ("nakhoda", "hpa", "fasthpa", "predictive", "keda-rps", "keda-lat", "autopilot")


# The gateway and the load generator are single Python processes. One autoscaler per turn
# keeps them far from their limit on any laptop, so the demo measures one at a time.
def batch_size(engine, lanes, cap, peak_rps):
    return 1


async def sample_replicas(lanes):
    process = await asyncio.create_subprocess_exec(
        *kubectl("-n", NAMESPACE, "get", "deployments,pods,hpa", "-o", "json"),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(3):
            stdout, stderr = await process.communicate()
    except (TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
        raise
    if process.returncode:
        raise OSError(stderr.decode().strip())
    items = json.loads(stdout)["items"]
    observations = {}
    for lane in lanes:
        name = f"thumbnailer-{lane}-deployment"
        workload = next((item for item in items if item["kind"] == "Deployment"
                         and item["metadata"]["name"] == name), None)
        if workload is None:
            raise ValueError(f"Deployment missing for {lane}.")
        pods = {}
        allocated = 0
        for item in items:
            if item["kind"] != "Pod" or item["metadata"]["labels"].get("app") != name:
                continue
            status = item["status"]
            pod = item["metadata"]
            if item["spec"].get("nodeName") and status.get("phase") not in {"Succeeded", "Failed"}:
                allocated += 1
            pods[pod["name"]] = {
                "phase": status.get("phase"),
                "deleting": "deletionTimestamp" in pod,
                "ready": any(condition["type"] == "Ready" and condition["status"] == "True"
                             for condition in status.get("conditions", [])),
                "oom_kills": sum(
                    container.get(state, {}).get("terminated", {}).get("reason") == "OOMKilled"
                    for container in status.get("containerStatuses", [])
                    for state in ("state", "lastState")
                ),
            }
        scaler = next((item for item in items if item["kind"] == "HorizontalPodAutoscaler"
                       and item["metadata"]["name"] == name), None)
        cpu = None
        for metric in (scaler or {}).get("status", {}).get("currentMetrics") or []:
            cpu = metric.get("resource", {}).get("current", {}).get("averageUtilization", cpu)
        observations[lane] = {
            "cpu": cpu,
            "desired": workload["spec"]["replicas"],
            "allocated": allocated,
            "ready": workload["status"].get("readyReplicas", 0),
            "pods": pods,
        }
    return observations


async def controller_log(lane):
    """Lines of the event log that a Python controller keeps in its pod."""
    if lane not in PYTHON_CONTROLLERS:
        return []
    process = await asyncio.create_subprocess_exec(
        *kubectl("-n", NAMESPACE, "exec", f"deployment/controller-{lane}", "--", "cat", "/tmp/events.jsonl"),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(4):
            stdout, _ = await process.communicate()
    except (TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()
        raise
    if process.returncode:
        raise OSError("The controller log is not available yet.")
    return stdout.decode(errors="replace").splitlines()


# The page on the project site talks to this server. It checks API_VERSION and offers a
# new download when it no longer matches.
HOSTED_ORIGINS = {"https://nakhodahpa.github.io"}
API_VERSION = 1
VERSION = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else None


def application(lanes, cap, engine, photos):
    web = ROOT / "web"
    recordings = STATE / "recordings"
    initial = MIN_REPLICAS
    peak = plan()[1]["peak_rps"]
    catalog_sha256 = hashlib.sha256(CATALOG.read_bytes()).hexdigest()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    current = None
    task = None
    error = None
    queue = {"batches": [], "index": 0, "run_ids": []}
    # The load generator shares this process. Open dashboards therefore share one view of
    # the run, built at most every two seconds, so they cannot slow down the requests.
    view = {"run_id": None, "at": 0.0, "recording": None}
    per_batch = batch_size(engine, lanes, cap, peak)

    @app.middleware("http")
    async def origins(request: Request, call_next):
        # The dashboard on the project site may read and control this server from the
        # visitor's browser. Other sites may not start or stop runs.
        from fastapi.responses import JSONResponse, Response

        origin = request.headers.get("origin")
        hosted = origin in HOSTED_ORIGINS
        if request.method == "OPTIONS" and hosted:
            response = Response(status_code=204, headers={
                "Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Max-Age": "600"})
            if request.headers.get("access-control-request-private-network"):
                response.headers["Access-Control-Allow-Private-Network"] = "true"
        elif request.method == "POST" and origin and not hosted and origin != f"http://{request.headers.get('host')}":
            return JSONResponse({"detail": "Open the localhost demo to control the workload."}, status_code=403)
        else:
            response = await call_next(request)
        if hosted:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    @app.get("/api/config")
    async def config():
        return {"engine": {key: engine[key] for key in ("cpu", "memory_mib", "architecture")},
                "estimate": estimate(lanes, cap), "cap": cap, "min_replicas": MIN_REPLICAS,
                "startup_delay_s": engine.get("startup_delay_s"), "peak_rps": peak, "scale": SCALE,
                "lanes": {lane: LANES[lane] for lane in lanes}, "available_methods": LANES,
                "seconds": SECONDS, "initial_replicas": initial, "trace": TRACE_LABEL,
                "warning": engine.get("warning"), "batch_size": per_batch,
                "api": API_VERSION, "version": VERSION}

    @app.get("/api/library")
    async def results():
        """The latest finished result of each autoscaler for the current trace."""
        return {"recording": await asyncio.to_thread(library)}

    async def execute(run, peak, slo_ms):
        nonlocal error

        async def activate():
            await asyncio.to_thread(resume_lanes, run.lanes, cap, peak, slo_ms)

        try:
            await asyncio.to_thread(prepare_lanes, lanes, run.lanes, cap, initial, lambda: run.stop_requested)
            if not run.stop_requested:
                await run.execute(activate)
        except Exception as exc:
            error = str(exc) or type(exc).__name__

    def new_run(batch):
        schedule, source = schedules(photos)
        source["photo_catalog_sha256"] = catalog_sha256
        warm, warm_s = warmup_schedule(photos)
        return Run(recordings, batch, photos, schedule, warm, source, SLO_MS,
                   controller_configuration(batch, cap, peak, SLO_MS, engine.get("startup_delay_s")),
                   sample_replicas, cap, engine, initial, SECONDS, warm_s, controller_log)

    async def execute_all(batches):
        """Run the batches one after the other. A stop or an error ends the series."""
        nonlocal current
        for index, batch in enumerate(batches):
            queue["index"] = index
            if index:
                current = new_run(batch)
                queue["run_ids"].append(current.run_id)
            await execute(current, peak, SLO_MS)
            if error or not current.done:
                return

    @app.post("/api/run")
    async def start(body: Start):
        nonlocal current, task, error
        if task is not None and not task.done():
            raise HTTPException(409, "A workload is already running.")
        if not body.lanes or len(set(body.lanes)) != len(body.lanes) or not set(body.lanes) <= set(lanes):
            raise HTTPException(400, "Select distinct methods installed in this cluster.")
        chosen = sorted(body.lanes, key=lambda lane: ORDER.index(lane) if lane in ORDER else len(ORDER))
        batches = [chosen[i:i + per_batch] for i in range(0, len(chosen), per_batch)]
        try:
            if peak * len(batches[0]) > MAX_TOTAL_RPS:
                raise ValueError("The load generator serves at most four methods at once.")
            current = new_run(batches[0])
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(400, str(exc)) from exc
        error = None
        queue.update(batches=batches, index=0, run_ids=[current.run_id])
        task = asyncio.create_task(execute_all(batches))
        return {"run_id": current.run_id, "batches": batches}

    @app.post("/api/stop")
    async def stop_run(body: Stop):
        if current is None or task.done() or current.done or current.run_id != body.run_id:
            raise HTTPException(409, "That run is no longer active.")
        current.stop()
        return {"stopping": True}

    @app.get("/api/state")
    async def state(light: bool = False):
        """The compact recording of the current run, as far as it has progressed."""
        if current is None:
            return {"active": False, "recording": None, "queue": queue}
        phase = "measuring"
        warmup_ms = 0
        if current.origin is None:
            phase = "preparing"
            if current.warm_origin is not None:
                phase = "warm-up"
                warmup_ms = max(0, min(current.warmup_s * 1000,
                                       (asyncio.get_running_loop().time() - current.warm_origin) * 1000))
        elif task.done():
            phase = "done" if current.done else "stopped"
        recording = None
        if current.origin is not None and not light:
            now = asyncio.get_running_loop().time()
            if view["run_id"] != current.run_id or now - view["at"] >= 2 or task.done():
                snapshot = current.summary.snapshot()
                # The data of this view ends here, even when the view is served later.
                snapshot["data_end_s"] = round(min(current.elapsed_ms() / 1000, snapshot["seconds"]), 2)
                view.update(run_id=current.run_id, at=now, recording=snapshot)
            recording = dict(view["recording"])
        if recording and not task.done():
            recording["position_s"] = round(min(current.elapsed_ms() / 1000, recording["seconds"]), 2)
        return {"active": not task.done(), "phase": phase, "run_id": current.run_id, "error": error,
                "stopping": current.stop_requested, "warmup_s": current.warmup_s, "warmup_ms": warmup_ms,
                "recording": recording, "queue": queue}

    @app.get("/api/recording/{run_id}/{artifact}")
    async def recording(run_id: str, artifact: str):
        if not re.fullmatch(r"[0-9a-f]{32}", run_id) or artifact not in {"recording.json", "raw-recording.json", "schedule.json", "warmup-schedule.json"}:
            raise HTTPException(404)
        path = recordings / run_id / artifact
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="application/json", filename=f"{run_id}-{artifact}")

    @app.get("/LICENSE")
    async def license_file():
        return FileResponse(ROOT / "LICENSE", media_type="text/plain")

    app.mount("/", StaticFiles(directory=web, html=True), name="dashboard")
    return app
