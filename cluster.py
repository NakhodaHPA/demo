"""Provision the demo's single k3d cluster and its controller lanes."""

import contextlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import tarfile
import time
from io import BytesIO
import urllib.request
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

import progress
from demo_tools import helm
from scheduler import LANES, MIN_REPLICAS

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".demo"
CLUSTER = "nakhoda-demo"
NAMESPACE = "nakhoda-demo"
KUBECONFIG = STATE / "kubeconfig"
K3D_VERSION = "v5.9.0"
K3S_IMAGE = "rancher/k3s:v1.35.5-k3s1@sha256:2074403abe1bded11ef3dde09d457e13be8e0b64c218b1c4f8269b4565cfbc65"
PROMETHEUS_IMAGE = "prom/prometheus:v3.5.1@sha256:38c3b05c3bc744ff1b0b7b4eb82196026442845e62a1e2073795565da506d7a2"
K3D_CHECKSUMS = {
    "darwin-arm64": "fe106541d5d0a3f18debcd4d432a16f8c0ce3e6ddc06f8fbb6f696a122313e00",
    "darwin-amd64": "b4aabc37534f95b9c764e7823f2df923f50d57600837aa60a06266cce47db732",
    "linux-arm64": "03cde5cf23e6e8e67de5a039ecf26e5b85aca82fba3e5d13dadf904cd218a250",
    "linux-amd64": "06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0",
    "windows-amd64.exe": "49d0b9c796f5b8ba6f58a1dd5469e8b7b34bf9b6ce9078633eedb2789680a034",
}
IMAGES = {key: f"nakhoda-local/{key}:dev" for key in ("thumbnailer", "controller", "gateway")}
PHPA_IMAGE = "nakhoda-local/phpa:v0.13.2"
PHPA_REVISION = "c91d060920fb7197c74dce1323f4ba560180ed5f"
BASELINES = ROOT.parent / "baselines" / "autoscaling_baselines"
# The controller repository, named nakhoda since December 2026 (autoscaler in older checkouts).
AUTOSCALER = next((ROOT.parent / name for name in ("nakhoda", "autoscaler") if (ROOT.parent / name).is_dir()),
                  ROOT.parent / "nakhoda")
WORKLOAD = ROOT.parent / "experiments" / "applications" / "thumbnailer"
PROFILE = ROOT / "profiles" / "thumbnailer-demo"
PYTHON_CONTROLLERS = {"nakhoda", "fasthpa", "autopilot"}
DEFAULT_STARTUP_DELAY_S = 20
# CPU request and limit of the thumbnailer as in our cluster experiments. The memory
# request is lower than on the cluster, measured on the demo machine (see the README).
POD_REQUEST = {"cpu": "200m", "memory": "96Mi"}
POD_LIMIT = {"cpu": "250m", "memory": "256Mi"}
POD_MILLICPU = 200
POD_MEMORY_MIB = 96
# CPU target of each method: the best setting of Nakhoda and the most reliable setting
# of each baseline for this service in the paper.
TARGETS = {"nakhoda": 60, "hpa": 50, "fasthpa": 50, "predictive": 50, "autopilot": 50}


def run(*args, capture=False, input_text=None, timeout=420, env=None):
    """Run a tool. Its messages go to .demo/launch.log, so the terminal shows the steps only."""
    with progress.log() as handle:
        handle.write("$ " + " ".join(map(str, args))[:400] + "\n")
        handle.flush()
        result = subprocess.run(args, stdout=subprocess.PIPE if capture else handle, stderr=handle, text=True,
                                input=input_text, timeout=timeout, env=env)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, args, result.stdout)
    return result.stdout


def k3d(download=False):
    system = platform.system().lower()
    architecture = {"aarch64": "arm64", "arm64": "arm64", "amd64": "amd64", "x86_64": "amd64"}.get(
        platform.machine().lower()
    )
    asset = f"{system}-{architecture}" + (".exe" if system == "windows" else "")
    if asset not in K3D_CHECKSUMS:
        raise ValueError(f"Unsupported k3d host {system}/{architecture}.")
    binary = STATE / f"k3d-{K3D_VERSION}" / asset
    if not binary.exists() and download:
        url = f"https://github.com/k3d-io/k3d/releases/download/{K3D_VERSION}/k3d-{asset}"
        binary.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=30) as response:
            content = response.read(64 * 1024 * 1024)
        if hashlib.sha256(content).hexdigest() != K3D_CHECKSUMS[asset]:
            raise ValueError("k3d release checksum does not match.")
        temporary = binary.with_suffix(".part")
        temporary.write_bytes(content)
        temporary.chmod(0o700)
        temporary.replace(binary)
    return str(binary)


def k3d_run(binary, *args, **options):
    environment = os.environ.copy()
    environment["KUBECONFIG"] = str(STATE / "k3d-default-kubeconfig")
    return run(binary, *args, env=environment, **options)


KUBECTL_VERSION = "v1.35.5"
KUBECTL_CHECKSUMS = {
    "darwin/arm64": "4d79aa4ca3015d6c70ac593d8c387efe09f4000b5ff1098f42610e6030a8ccb3",
    "darwin/amd64": "d6af0a35e78865ab3352a3f76e7346041f6657d08641db1c1e93830210fce334",
    "linux/amd64": "90f75ea6ecc9ea5633262e1c0b83a40560003b30fc94a04cb099404fcef0c224",
    "linux/arm64": "ac69e06fd6860d69786692f5af1c3a1208ed54f8366a4d97ab15c172e99765ee",
    "windows/amd64": "5d8b15772199f652286ca8a17ba683cb453dcbbba40dc948f71fec81d9e9ca30",
}
_kubectl = []


def kubectl_binary():
    """kubectl from the PATH, or a pinned release that we download into the demo folder."""
    if _kubectl:
        return _kubectl[0]
    found = shutil.which("kubectl")
    if not found:
        system = platform.system().lower()
        architecture = {"aarch64": "arm64", "arm64": "arm64", "amd64": "amd64", "x86_64": "amd64"}.get(
            platform.machine().lower())
        target = f"{system}/{architecture}"
        if target not in KUBECTL_CHECKSUMS:
            raise ValueError(f"Install kubectl first. We have no kubectl download for {target}.")
        name = "kubectl.exe" if system == "windows" else "kubectl"
        binary = STATE / f"kubectl-{KUBECTL_VERSION}" / name
        if not binary.exists():
            progress.note(f"Downloading kubectl {KUBECTL_VERSION} into the demo folder.")
            with urllib.request.urlopen(f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/{target}/{name}",
                                        timeout=120) as response:
                content = response.read(200 * 1024 * 1024)
            if hashlib.sha256(content).hexdigest() != KUBECTL_CHECKSUMS[target]:
                raise ValueError("kubectl release checksum does not match.")
            binary.parent.mkdir(parents=True, exist_ok=True)
            temporary = binary.with_suffix(".part")
            temporary.write_bytes(content)
            temporary.chmod(0o700)
            temporary.replace(binary)
        found = str(binary)
    _kubectl.append(found)
    return found


def kubectl(*args):
    return (kubectl_binary(), "--kubeconfig", str(KUBECONFIG), *args)


def exists(binary):
    clusters = json.loads(k3d_run(binary, "cluster", "list", "--output", "json", capture=True))
    return any(info["name"] == CLUSTER for info in clusters or [])


def cluster_owner():
    return STATE / "owned-cluster"


def require_local_engine():
    context = os.environ.get("DOCKER_CONTEXT")
    endpoint = None if context else os.environ.get("DOCKER_HOST")
    if not endpoint:
        args = ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        if context:
            args.append(context)
        endpoint = run(*args, capture=True).strip()
    url = urlsplit(endpoint)
    if url.scheme in {"unix", "npipe"} or (url.scheme == "tcp" and url.hostname in {"localhost", "127.0.0.1", "::1"}):
        return
    raise ValueError("Select a local Docker context for the Nakhoda demo.")


def allocation():
    require_local_engine()
    raw = json.loads(run("docker", "info", "--format", "{{json .}}", capture=True))
    if raw["OSType"] != "linux":
        raise ValueError("The demo requires Docker in Linux container mode.")
    return {"cpu": raw["NCPU"], "memory_mib": raw["MemTotal"] // (1024 ** 2),
            "engine": raw["ServerVersion"], "architecture": raw["Architecture"]}


def controller_configuration(lanes, cap, peak=46, slo_ms=250, startup_delay_s=DEFAULT_STARTUP_DELAY_S):
    options = {
        "nakhoda": {"decision_mode": "hybrid", "forecaster": "nhits trained on the demo trace", "forecast_horizon_s": 30, "onset_detection": True, "request_metric": "gateway_arrivals", "profile": "thumbnailer-demo", "downscale_s": 30},
        "hpa": {"downscale_s": 300},
        "fasthpa": {"downscale_s": 30},
        "autopilot": {"downscale_s": 60, "sample_window_s": 30, "horizon_s": 60, "statistic": "max"},
        "predictive": {"downscale_s": 30, "model": "linear", "history": 6, "lookahead_s": 15},
        "keda-rps": {"metric": "requests_per_second_per_pod", "target": peak / cap},
        "keda-lat": {"metric": "p90_latency_seconds", "target": slo_ms / 1000},
    }
    return {lane: {"min_replicas": MIN_REPLICAS, "max_replicas": cap, "sync_s": 15,
                   "emulated_startup_delay_s": startup_delay_s, "pod_requests": POD_REQUEST, "pod_limits": POD_LIMIT,
                   **({"target_cpu": TARGETS[lane] / 100} if not lane.startswith("keda-") else {}),
                   **options[lane]} for lane in lanes}


def estimate(lanes, cap):
    return {
        "application": {"millicpu": POD_MILLICPU * cap * len(lanes), "memory_mib": POD_MEMORY_MIB * cap * len(lanes)},
        "cluster_and_metrics_allowance": {"millicpu": 600, "memory_mib": 768},
        "prometheus": {"millicpu": 150, "memory_mib": 256},
        "local_ingress": {"millicpu": 150, "memory_mib": 128},
        "host_scheduler_and_dashboard_allowance": {"millicpu": 200, "memory_mib": 192},
        "python_controllers": {"millicpu": sum(200 if lane == "nakhoda" else 100 for lane in set(lanes) & PYTHON_CONTROLLERS),
                               "memory_mib": sum(1024 if lane == "nakhoda" else 384 for lane in set(lanes) & PYTHON_CONTROLLERS)},
        "keda_operator_allowance": {"millicpu": 300, "memory_mib": 384}
        if set(lanes) & {"keda-rps", "keda-lat"} else {"millicpu": 0, "memory_mib": 0},
        "predictive_operator_allowance": {"millicpu": 150, "memory_mib": 128}
        if "predictive" in lanes else {"millicpu": 0, "memory_mib": 0},
    }


def obj(api, kind, name, **fields):
    return {"apiVersion": api, "kind": kind, "metadata": {"name": name, "namespace": NAMESPACE}, **fields}


def deployment(name, image, cpu, memory, *, port=None, args=None, env=None, service_account=None,
               limits=None):
    container = {"name": name, "image": image, "imagePullPolicy": "IfNotPresent",
                 "resources": {"requests": {"cpu": cpu, "memory": memory}}}
    if limits:
        container["resources"]["limits"] = limits
    if args:
        container["args"] = args
    if env:
        container["env"] = [{"name": key, "value": value} for key, value in env.items()]
    if port:
        container["ports"] = [{"containerPort": port}]
        container["readinessProbe"] = {
            "httpGet": {"port": port, "path": "/-/ready" if name == "prometheus" else "/healthz"},
            "periodSeconds": 2,
        }
    pod = {"containers": [container], "automountServiceAccountToken": bool(service_account)}
    if service_account:
        pod["serviceAccountName"] = service_account
    labels = {"app": name}
    return obj("apps/v1", "Deployment", name, spec={
        "replicas": 1, "selector": {"matchLabels": labels},
        "template": {"metadata": {"labels": labels}, "spec": pod},
    })


def service(name, port, *, node_port=None, target=None):
    ports = {"port": port, "targetPort": port if target is None else target}
    spec = {"selector": {"app": name}, "ports": [ports]}
    if node_port:
        spec["type"] = "NodePort"
        ports["nodePort"] = node_port
    return obj("v1", "Service", name, spec=spec)


def shared_resources(lanes):
    config = "global:\n  scrape_interval: 2s\nscrape_configs:\n  - job_name: local-ingress\n    static_configs:\n      - targets: ['gateway:8080']\n"
    monitor = deployment("prometheus", PROMETHEUS_IMAGE, "150m", "256Mi", port=9090,
                         args=["--config.file=/etc/demo/prometheus.yml", "--storage.tsdb.retention.time=30m"])
    metrics_pod = monitor["spec"]["template"]["spec"]
    metrics_pod["volumes"] = [{"name": "config", "configMap": {"name": "prometheus"}}]
    metrics_pod["containers"][0]["volumeMounts"] = [
        {"name": "config", "mountPath": "/etc/demo", "readOnly": True}
    ]
    return [
        obj("v1", "ConfigMap", "prometheus", data={"prometheus.yml": config}),
        monitor, service("prometheus", 9090),
        deployment("gateway", IMAGES["gateway"], "150m", "128Mi", port=8080, env={"DEMO_LANES": ",".join(lanes)}),
        service("gateway", 8080, node_port=30080),
    ]


def lane_resources(lane, cap, startup_delay_s=DEFAULT_STARTUP_DELAY_S):
    app_name = f"thumbnailer-{lane}"
    name = f"{app_name}-deployment"
    workload = deployment(name, IMAGES["thumbnailer"], POD_REQUEST["cpu"], POD_REQUEST["memory"], port=8000,
                          limits=dict(POD_LIMIT))
    # Emulated startup delay. A new pod serves traffic only after this many seconds,
    # as a pod that pulls an image or loads a model would. It is the same in every lane.
    # The probe checks the port, not an HTTP answer. A pod that is busy with requests then
    # stays Ready, and the autoscalers keep receiving its CPU metrics during a burst.
    workload["spec"]["template"]["spec"]["containers"][0]["readinessProbe"] = {
        "tcpSocket": {"port": 8000}, "periodSeconds": 2, "initialDelaySeconds": startup_delay_s,
    }
    app_service = service(app_name, 8000)
    app_service["spec"]["selector"]["app"] = name
    resources = [workload, app_service]
    python_entry = {
        "nakhoda": ["nakhoda/run_nakhoda.py", "--model", "nhits", "--forecaster-trace", "demo", "--onset-detection",
                    "--log-file", "/tmp/controller.log"],
        "autopilot": ["autoscaling_baselines/run_autopilot.py", "--log-file", "/tmp/controller.log",
                      "--averaging-window-seconds", "30", "--horizon-seconds", "60",
                      "--scale-down-stabilization-seconds", "60", "--statistic", "max"],
        "fasthpa": ["autoscaling_baselines/run_fasthpa.py"],
    }
    if lane in python_entry:
        account = f"controller-{lane}"
        resources.extend([
            obj("v1", "ServiceAccount", account),
            obj("rbac.authorization.k8s.io/v1", "Role", account, rules=[
                {"apiGroups": ["apps"], "resources": ["deployments", "deployments/scale"],
                 "resourceNames": [name], "verbs": ["get"]},
                {"apiGroups": ["apps"], "resources": ["deployments/scale"],
                 "resourceNames": [name], "verbs": ["patch", "update"]},
                {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
                {"apiGroups": ["metrics.k8s.io"], "resources": ["pods"], "verbs": ["get", "list"]},
            ]),
            obj("rbac.authorization.k8s.io/v1", "RoleBinding", account,
                roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": account},
                subjects=[{"kind": "ServiceAccount", "name": account, "namespace": NAMESPACE}]),
            # Nakhoda loads PyTorch for its forecast and needs more memory than the baselines.
            controller := deployment(account, IMAGES["controller"], "200m" if lane == "nakhoda" else "100m",
                                     "1Gi" if lane == "nakhoda" else "384Mi", service_account=account,
                       args=python_entry[lane] + ["--min-replicas", str(MIN_REPLICAS), "--max-replicas", str(cap),
                                                 "--target-value", str(TARGETS[lane] / 100)],
                       env={"AB_APP_NAME": app_name, "AB_PROFILE_NAME": "thumbnailer-demo",
                            "AB_NAMESPACE": NAMESPACE, "AB_PROMETHEUS_API": "http://prometheus:9090/api/v1",
                            "AB_REQUEST_METRIC_SOURCE": "nakhoda-demo",
                            "AB_EVENT_LOG": "/tmp/events.jsonl", "AB_RUN_ID": "demo"}),
        ])
        # The capacity profile of the demo machine is a ConfigMap, so that
        # `profile` can replace it without a new controller image.
        pod = controller["spec"]["template"]["spec"]
        pod["volumes"] = [{"name": "profile", "configMap": {"name": "thumbnailer-profile"}}]
        pod["containers"][0]["volumeMounts"] = [
            {"name": "profile", "mountPath": "/app/wes/profiles/thumbnailer-demo", "readOnly": True}
        ]
    return resources


def profile_config():
    return obj("v1", "ConfigMap", "thumbnailer-profile",
               data={path.name: path.read_text() for path in sorted(PROFILE.iterdir()) if path.is_file()})


def apply(objects):
    run(*kubectl("apply", "-f", "-"), input_text=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}))


def baseline_spec(lane, cap, peak=46, slo_ms=250):
    file = {
        "hpa": "native-hpa.yaml",
        "predictive": "phpa/predictivehorizontalpodautoscaler_linear.yaml",
        "keda-rps": "keda/scaledobject_requests.yaml",
        "keda-lat": "keda/scaledobject_latency.yaml",
    }.get(lane)
    if file is None:
        return
    name = f"thumbnailer-{lane}"
    params = {"AB_APP_NAME": name, "AB_DEPLOYMENT_NAME": f"{name}-deployment", "AB_NAMESPACE": NAMESPACE,
              "MIN_REPLICAS": str(MIN_REPLICAS), "MAX_REPLICAS": str(cap), "TARGET_CPU_PERCENT": str(TARGETS.get(lane, 50)),
              "PROMETHEUS_URL": f"http://prometheus.{NAMESPACE}.svc:9090",
              "KEDA_RPS_PER_POD": str(peak / cap), "KEDA_LATENCY_SECONDS": str(slo_ms / 1000)}
    return Template((BASELINES / file).read_text()).substitute(params)


def apply_baseline(lane, cap):
    spec = baseline_spec(lane, cap)
    if spec:
        run(*kubectl("apply", "-f", "-"), input_text=spec)


def prepare_lanes(lanes, selected, cap, initial, stopped):
    """Suspend scaling and wait for the common starting replica count."""
    namespace = ("-n", NAMESPACE)
    controller_targets = [f"deployment/controller-{lane}" for lane in lanes
                          if lane in PYTHON_CONTROLLERS]
    workloads = [f"deployment/thumbnailer-{lane}-deployment" for lane in lanes]
    selected_workloads = [f"deployment/thumbnailer-{lane}-deployment" for lane in selected]
    steps = []
    if controller_targets:
        steps.append(((*namespace, "scale", *controller_targets, "--replicas=0"), None))
        steps.extend(((*namespace, "rollout", "status", target, "--timeout=60s"), None)
                     for target in controller_targets)
        # A stopping controller can still scale once while it shuts down, so we wait until
        # its pod is gone before the copies are reset.
        steps.append((("controllers-gone",), None))
    for lane in lanes:
        spec = baseline_spec(lane, cap)
        if spec:
            steps.append((("delete", "-f", "-", "--ignore-not-found", "--cascade=foreground", "--timeout=60s"), spec))
    steps.append(((*namespace, "scale", *workloads, "--replicas=0"), None))
    steps.append(((*namespace, "scale", *selected_workloads, f"--replicas={initial}"), None))
    steps.extend(((*namespace, "rollout", "status", target, "--timeout=150s"), None)
                 for target in selected_workloads)
    steps.append(((*namespace, "rollout", "restart", "deployment/prometheus"), None))
    steps.append(((*namespace, "rollout", "status", "deployment/prometheus", "--timeout=60s"), None))
    for command, spec in steps:
        if stopped():
            return
        if command == ("controllers-gone",):
            deadline = time.monotonic() + 90
            while run(*kubectl(*namespace, "get", "pods", "-o", "name"), capture=True).count("pod/controller-"):
                if stopped() or time.monotonic() > deadline:
                    break
                time.sleep(1)
            continue
        args = kubectl(*command)
        deadline = time.monotonic() + 160
        with subprocess.Popen(args, text=True, stdin=subprocess.PIPE if spec else None) as process:
            try:
                while True:
                    if stopped():
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(args, 160)
                    try:
                        process.communicate(input=spec, timeout=min(.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        spec = None
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, args)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()


def resume_lanes(lanes, cap, peak, slo_ms):
    targets = [f"deployment/controller-{lane}" for lane in lanes
               if lane in PYTHON_CONTROLLERS]
    if targets:
        run(*kubectl("-n", NAMESPACE, "scale", *targets, "--replicas=1"))
    specs = [spec for lane in lanes if (spec := baseline_spec(lane, cap, peak, slo_ms))]
    if specs:
        run(*kubectl("apply", "-f", "-"), input_text="\n---\n".join(specs))


# Ready-made images of the demo for Intel/AMD and ARM machines, published by
# publish_images.py. Their tag is a digest of the files they are built from, so a download
# finds its images, and changed code builds its own.
REGISTRY = "ghcr.io/nakhodahpa/demo-"


def context_digest(directory):
    digest = hashlib.sha256()
    for path in sorted(item for item in Path(directory).rglob("*")
                       if item.is_file() and "__pycache__" not in item.parts):
        digest.update(path.relative_to(directory).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


@contextlib.contextmanager
def image_contexts(lanes):
    """The build context of each image that the lanes need: (name, local tag, folder)."""
    skip = shutil.ignore_patterns("__pycache__")
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        root = Path(directory)
        contexts = []
        shutil.copytree(WORKLOAD, root / "thumbnailer", ignore=skip)
        contexts.append(("thumbnailer", IMAGES["thumbnailer"], root / "thumbnailer"))
        (root / "gateway").mkdir()
        for name in ("Dockerfile", "gateway.py", "gateway-requirements.txt"):
            shutil.copy2(ROOT / name, root / "gateway" / name)
        contexts.append(("gateway", IMAGES["gateway"], root / "gateway"))
        if set(lanes) & PYTHON_CONTROLLERS:
            context = root / "controller"
            for part in ("nakhoda", "wes", "lg"):
                shutil.copytree(AUTOSCALER / part, context / part, dirs_exist_ok=True, ignore=skip)
            shutil.copytree(BASELINES, context / "autoscaling_baselines", dirs_exist_ok=True, ignore=skip)
            shutil.copy2(AUTOSCALER / "requirements-runtime.txt", context / "requirements-runtime.txt")
            # The demo image adds the forecast and its trained files (forecaster/README.md).
            shutil.copy2(ROOT / "forecaster" / "Dockerfile", context / "Dockerfile")
            if (ROOT / "forecaster" / "artifacts").is_dir():
                shutil.copytree(ROOT / "forecaster" / "artifacts", context / "wes" / "deepar", dirs_exist_ok=True)
            contexts.append(("controller", IMAGES["controller"], context))
        if "predictive" in lanes:
            source = release_asset(
                f"https://codeload.github.com/jthomperoo/predictive-horizontal-pod-autoscaler/tar.gz/{PHPA_REVISION}",
                "7e90e879ffb234a697eb0e656f3345a0d200f7997b7616fbf6738a1ac0719af3",
            )
            with tarfile.open(fileobj=BytesIO(source), mode="r:gz") as archive:
                archive.extractall(root / "phpa-source", filter="data")
            context = root / "phpa-source" / f"predictive-horizontal-pod-autoscaler-{PHPA_REVISION}"
            shutil.copy2(BASELINES / "phpa" / "Dockerfile", context / "Dockerfile")
            contexts.append(("phpa", PHPA_IMAGE, context))
        yield contexts


def have_image(image):
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0


def build_images(lanes):
    """Download the published images, or build them when the code differs or we are offline."""
    images = []
    with image_contexts(lanes) as contexts:
        for name, tag, context in contexts:
            published = f"{REGISTRY}{name}:{context_digest(context)}"
            try:
                if not have_image(published):
                    run("docker", "pull", "--quiet", published, timeout=1800)
                run("docker", "tag", published, tag)
            except subprocess.SubprocessError:
                run("docker", "build", "-t", tag, str(context), timeout=3600)
            images.append(tag)
    return images


def release_asset(url, digest):
    """A pinned download, kept in .demo so that later starts work offline."""
    cached = STATE / "assets" / digest
    if cached.is_file() and hashlib.sha256(cached.read_bytes()).hexdigest() == digest:
        return cached.read_bytes()
    with urllib.request.urlopen(url, timeout=30) as response:
        content = response.read(20 * 1024 * 1024)
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("Operator release checksum does not match.")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(content)
    return content


def install_operators(lanes):
    if set(lanes) & {"keda-rps", "keda-lat"}:
        url = "https://github.com/kedacore/keda/releases/download/v2.18.0/keda-2.18.0.yaml"
        manifest = release_asset(url, "1f1de559c2fe795f4077ccd54d6669138710d365dad6fe55ffd4a8d7dcd0ba60")
        content = manifest.decode()
        keda_images = {
            "keda": "fe551cf11fbf720af72ad37da041dd7bc73f7eed81ca55cc0d2507d52e1d24a2",
            "keda-metrics-apiserver": "c6f0eb5551d60fd0434ee75218ddf2fe4cb41a6b82fc2b50fa5a3f15f9a662b4",
            "keda-admission-webhooks": "95f923ff25e397519ae2d1ce98efd565d4c431dbfff087e065605c3d4eb1b1fa",
        }
        for name, digest in keda_images.items():
            reference = f"ghcr.io/kedacore/{name}:2.18.0"
            content = content.replace(reference, f"{reference}@sha256:{digest}")
        run(*kubectl("apply", "--server-side", "-f", "-"), input_text=content)
        run(*kubectl("wait", "--for=condition=Established", "crd/scaledobjects.keda.sh", "--timeout=120s"))
        run(*kubectl("-n", "keda", "rollout", "status", "deployment/keda-operator", "--timeout=180s"))
        run(*kubectl("-n", "keda", "rollout", "status", "deployment/keda-admission", "--timeout=180s"))
        run(*kubectl("-n", "keda", "rollout", "status", "deployment/keda-metrics-apiserver", "--timeout=180s"))
    if "predictive" in lanes:
        url = "https://github.com/jthomperoo/predictive-horizontal-pod-autoscaler/releases/download/v0.13.2/predictive-horizontal-pod-autoscaler-v0.13.2.tgz"
        chart = release_asset(url, "96febdd5b8b590c00b3e1d14d770d82b51e3a99d6ae51fb229dc77893a4cb055")
        with tempfile.TemporaryDirectory(dir=STATE) as directory:
            local = Path(directory) / "phpa.tgz"
            local.write_bytes(chart)
            rendered = run(helm(STATE), "template", "phpa", str(local), "--namespace", "phpa",
                           "--include-crds", capture=True)
        namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "phpa"}}
        apply([namespace])
        rendered = rendered.replace("jthomperoo/predictive-horizontal-pod-autoscaler:v0.13.2", PHPA_IMAGE)
        run(*kubectl("-n", "phpa", "apply", "-f", "-"), input_text=rendered)
        run(*kubectl("-n", "phpa", "rollout", "status",
                     "deployment/predictive-horizontal-pod-autoscaler", "--timeout=180s"))
        run(*kubectl("wait", "--for=condition=Established",
                     "crd/predictivehorizontalpodautoscalers.jamiethompson.me", "--timeout=120s"))


def verify_capacity(lanes, cap):
    targets = [f"deploy/thumbnailer-{lane}-deployment" for lane in lanes]
    run(*kubectl("-n", NAMESPACE, "scale", *targets, f"--replicas={cap}"))
    try:
        for target in targets:
            run(*kubectl("-n", NAMESPACE, "rollout", "status", target, "--timeout=240s"))
        pods = json.loads(run(*kubectl("-n", NAMESPACE, "get", "pods", "-o", "json"), capture=True))
        items = pods["items"]
        for target in targets:
            name = target.split("/", 1)[1]
            matching = [pod for pod in items if pod["metadata"].get("labels", {}).get("app") == name]
            ready = [pod for pod in matching if "deletionTimestamp" not in pod["metadata"]
                     and any(condition["type"] == "Ready" and condition["status"] == "True"
                             for condition in pod["status"].get("conditions", []))]
            if len(ready) != cap:
                raise ValueError(f"{name} has {len(ready)} of {cap} ready pods.")
            for pod in matching:
                for container in pod["status"].get("containerStatuses", []):
                    if any(container.get(state, {}).get("terminated", {}).get("reason") == "OOMKilled"
                           for state in ("state", "lastState")):
                        raise ValueError(f"An application pod in {name} ran out of memory.")
        print(f"Capacity check passed with {cap * len(lanes)} Ready application pods.", flush=True)
    finally:
        run(*kubectl("-n", NAMESPACE, "scale", *targets, f"--replicas={MIN_REPLICAS}"))
        for target in targets:
            run(*kubectl("-n", NAMESPACE, "rollout", "status", target, "--timeout=240s"))


def up(lanes, cap, *, startup_delay_s=DEFAULT_STARTUP_DELAY_S, rebuild=True, check_capacity=False):
    if not shutil.which("docker"):
        raise ValueError("Install Docker before starting the demo.")
    kubectl_binary()
    engine = allocation()
    needs = estimate(lanes, cap)
    with progress.log() as handle:
        handle.write(json.dumps({"engine": engine, "preflight_estimate": needs}, indent=2) + "\n")
    # A run measures as many methods at once as fit, so one method must fit at its largest size.
    single = estimate(lanes[:1], cap)
    docker_needs = [values for key, values in single.items() if not key.startswith("host_")]
    need_cpu = sum(values["millicpu"] for values in docker_needs) / 1000
    need_mib = sum(values["memory_mib"] for values in docker_needs)
    if need_cpu > engine["cpu"] or need_mib > engine["memory_mib"]:
        engine["warning"] = (
            f"One method at up to {cap} replicas may request {need_cpu:.1f} CPUs and {need_mib / 1024:.1f} GiB "
            f"of memory, and Docker has {engine['cpu']} CPUs and {engine['memory_mib'] / 1024:.1f} GiB. During a "
            "burst some pods may stay Pending. Give Docker more resources or lower --replica-cap.")
        progress.note("Warning: " + engine["warning"])
    progress.step("cluster")
    binary = k3d(download=True)
    if exists(binary) and cluster_owner().is_file() and not ensure_running(binary):
        # Our results live in .demo/recordings on the host, so a new cluster loses nothing.
        progress.note("The demo cluster did not start again. We create a new one.")
        k3d_run(binary, "cluster", "delete", CLUSTER)
    if exists(binary) and not cluster_owner().is_file():
        # Docker allows one cluster of this name, for example from an earlier download.
        if not progress.ask("Another folder of the demo has its cluster running or stopped, for example an "
                            "earlier download. Remove that cluster and create a new one here? Its results "
                            "stay in its folder."):
            raise ValueError(f"Another folder of the demo owns the cluster {CLUSTER}. Run ./demo.sh down in "
                             "that folder, then ./demo.sh here.")
        k3d_run(binary, "cluster", "delete", CLUSTER)
    if exists(binary):
        if check_capacity:
            raise ValueError("Run down before starting a fresh capacity check.")
        selection = STATE / "selection.json"
        if selection.exists() and json.loads(selection.read_text()) != [list(lanes), cap, startup_delay_s]:
            raise ValueError("Run down before changing the methods, the replica cap or the startup delay.")
    else:
        cluster_owner().write_text(CLUSTER + "\n")
        (STATE / "selection.json").write_text(json.dumps([list(lanes), cap, startup_delay_s]))
        k3d_run(binary, "cluster", "create", CLUSTER, "--image", K3S_IMAGE, "--api-port", "127.0.0.1:16455",
            "--port", "127.0.0.1:17880:30080@server:0", "--k3s-arg", "--disable=traefik@server:0",
            "--kubeconfig-update-default=false", "--kubeconfig-switch-context=false", "--wait", "--timeout", "180s")
    with KUBECONFIG.open("w") as config:
        KUBECONFIG.chmod(0o600)
        config.write(k3d_run(binary, "kubeconfig", "get", CLUSTER, capture=True))
    progress.step("images")
    images = build_images(lanes) if rebuild else [
        image for name, image in IMAGES.items()
        if name != "controller" or set(lanes) & PYTHON_CONTROLLERS
    ]
    if "predictive" in lanes and not rebuild:
        images.append(PHPA_IMAGE)
    progress.step("load")
    k3d_run(binary, "image", "import", *images, "--cluster", CLUSTER)
    progress.step("services")
    image_versions = {image: run("docker", "image", "inspect", image, "--format", "{{.Id}}",
                                 capture=True).strip() for image in images}
    lane_objects = [lane_resources(lane, cap, startup_delay_s) for lane in lanes]
    shared_objects = shared_resources(lanes)
    for resource in [item for lane in lane_objects for item in lane] + shared_objects:
        if resource["kind"] == "Deployment":
            template = resource["spec"]["template"]
            image = template["spec"]["containers"][0]["image"]
            template["metadata"]["annotations"] = {"nakhoda.dev/image-id": image_versions.get(image, image)}
    apply([{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}])
    apply([profile_config()])
    for resources in lane_objects:
        apply(resources[:2])
    apply(shared_objects)
    install_operators(lanes)
    if check_capacity:
        verify_capacity(lanes, cap)
    for resources in lane_objects:
        if resources[2:]:
            apply(resources[2:])
    for lane in lanes:
        apply_baseline(lane, cap)
    run(*kubectl("-n", NAMESPACE, "rollout", "status", "deployment", "--timeout=240s"))
    run(*kubectl("wait", "--for=condition=Available", "apiservice/v1beta1.metrics.k8s.io", "--timeout=120s"))
    engine["images"] = image_versions
    engine["k3s_image"] = K3S_IMAGE
    engine["startup_delay_s"] = startup_delay_s
    return engine


def ensure_running(binary):
    """Start the cluster again after Ctrl+C or a restart of Docker. False if it does not answer."""
    clusters = json.loads(k3d_run(binary, "cluster", "list", "--output", "json", capture=True)) or []
    info = next((item for item in clusters if item["name"] == CLUSTER), None)
    try:
        if info and info.get("serversRunning", 0) < info.get("serversCount", 1):
            progress.note("Starting the demo cluster again.")
            k3d_run(binary, "cluster", "start", CLUSTER, "--wait", "--timeout", "180s")
        probe = STATE / "probe-kubeconfig.yaml"
        probe.write_text(k3d_run(binary, "kubeconfig", "get", CLUSTER, capture=True))
        probe.chmod(0o600)
        try:
            for _ in range(30):
                if subprocess.run([kubectl_binary(), "--kubeconfig", str(probe), "get", "--raw", "/readyz"],
                                  capture_output=True, timeout=20).returncode == 0:
                    return True
                time.sleep(3)
        finally:
            probe.unlink(missing_ok=True)
    except (subprocess.SubprocessError, OSError):
        pass
    return False


def stop():
    """Stop the cluster's containers and keep its state, so the next start is quick."""
    binary = k3d()
    if cluster_owner().is_file() and Path(binary).is_file() and exists(binary):
        print("Stopping the demo cluster. Run ./demo.sh to continue, or ./demo.sh down to remove it.", flush=True)
        k3d_run(binary, "cluster", "stop", CLUSTER)


DEMO_IMAGES = [*IMAGES.values(), PHPA_IMAGE, K3S_IMAGE.split("@")[0], K3S_IMAGE,
               f"ghcr.io/k3d-io/k3d-proxy:{K3D_VERSION.lstrip('v')}", f"ghcr.io/k3d-io/k3d-tools:{K3D_VERSION.lstrip('v')}"]


def uninstall():
    """Remove the cluster and the container images of the demo. The folder stays."""
    down()
    present = [image for image in DEMO_IMAGES
               if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0]
    for image in present:
        # An image that another container still uses stays.
        subprocess.run(["docker", "image", "rm", image], capture_output=True)
    print("Removed the demo cluster and its container images. Delete this folder to remove the rest.",
          flush=True)


def down():
    binary = k3d()
    if cluster_owner().is_file():
        require_local_engine()
        if not Path(binary).is_file():
            raise ValueError("The local k3d binary is missing. Restore it before deleting the owned cluster.")
        if exists(binary):
            k3d_run(binary, "cluster", "delete", CLUSTER)
        for path in (cluster_owner(), KUBECONFIG, STATE / "selection.json"):
            path.unlink(missing_ok=True)


def status():
    binary = k3d()
    if not cluster_owner().is_file() or not Path(binary).is_file():
        print("No demo cluster from this checkout is running.")
        return
    engine = allocation()
    if not exists(binary):
        print("No demo cluster from this checkout is running.")
        return
    print(json.dumps(engine, indent=2), flush=True)
    if KUBECONFIG.is_file():
        run(*kubectl("-n", NAMESPACE, "get", "deployments,pods,hpa"))
    else:
        print("Cluster exists. Run up again to finish startup.")
