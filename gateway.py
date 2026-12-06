"""Local demo ingress with the metric contract used by the controllers."""

import os
import time
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from starlette.requests import ClientDisconnect

registry = CollectorRegistry()
buckets = (0.005, 0.01, 0.025, 0.05, 0.1, 0.15, 0.25, 0.5, 1, 2.5, 5)
labels = ("exported_service", "status")
arrivals = Counter("nakhoda_demo_arrivals", "Requests admitted to the local ingress",
                   ("exported_service",), registry=registry)
count = Counter("nakhoda_demo_ingress", "Demo requests", labels, registry=registry)
response_time = Histogram(
    "nginx_ingress_controller_response_duration_seconds", "Backend response latency",
    labels, registry=registry, buckets=buckets,
)
request_time = Histogram(
    "nginx_ingress_controller_request_duration_seconds", "Time in the local demo ingress",
    labels, registry=registry, buckets=buckets,
)
services = {lane: f"thumbnailer-{lane}" for lane in os.environ["DEMO_LANES"].split(",")}
for service in services.values():
    arrivals.labels(service)
    count.labels(service, "200")
    for histogram in (request_time, response_time):
        histogram.labels(service, "200")


@asynccontextmanager
async def lifespan(application):
    async with AsyncExitStack() as stack:
        # Each request opens its own connection. The cluster service then spreads the
        # requests over all Ready pods, including the pods that have just started.
        application.state.backends = {
            lane: await stack.enter_async_context(httpx.AsyncClient(
                timeout=4, trust_env=False, limits=httpx.Limits(max_connections=260, max_keepalive_connections=0)
            ))
            for lane in services
        }
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz")
def health():
    return {"status": "ready"}


@app.get("/metrics")
def metrics():
    data = generate_latest(registry).decode().replace(
        "nakhoda_demo_ingress_total", "nginx_ingress_controller_requests"
    )
    return Response(data, media_type="text/plain; version=0.0.4")


@app.post("/lane/{lane}/predict")
async def predict(lane: str, request: Request):
    if lane not in services:
        raise HTTPException(404)
    service = services[lane]
    arrivals.labels(service).inc()
    started = time.monotonic()
    status = 400
    try:
        length = request.headers.get("Content-Length", "")
        if not length.isdecimal() or len(length) > 10:
            status = 411
            return Response(status_code=status)
        if int(length) > 2 * 1024 * 1024:
            status = 413
            return Response(status_code=status)
        upstream = await app.state.backends[lane].post(
            f"http://{service}:8000/predict",
            content=request.stream(),
            headers={
                "Content-Type": request.headers.get("Content-Type", ""),
                "Content-Length": length,
            },
        )
        status = upstream.status_code
        return Response(upstream.content, status_code=status, media_type="application/json")
    except ClientDisconnect:
        status = 499
        return Response(status_code=status)
    except httpx.TimeoutException:
        status = 504
        return Response(status_code=status)
    except httpx.HTTPError:
        status = 502
        return Response(status_code=status)
    finally:
        elapsed = time.monotonic() - started
        count.labels(service, str(status)).inc()
        response_time.labels(service, str(status)).observe(elapsed)
        request_time.labels(service, str(status)).observe(elapsed)
