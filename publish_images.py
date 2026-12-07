"""Build the container images of the demo for Intel/AMD and ARM machines and push them to the
GitHub container registry, so that a first start downloads them instead of building them.

Run it in an unzipped download (nakhoda-demo/demo), so that the images hold the same files
as the download, after `docker login ghcr.io`. The tags are digests of the build contexts
(cluster.context_digest), the same digests that a download computes when it starts.
"""

import subprocess
import sys

import cluster

LANES = ["nakhoda", "hpa", "fasthpa", "predictive"]
PLATFORMS = "linux/amd64,linux/arm64"
SOURCE = "https://github.com/NakhodaHPA/demo"


def main():
    push = "--build-only" not in sys.argv  # --build-only fills the build cache, for a later push
    cluster.STATE.mkdir(exist_ok=True)
    with cluster.image_contexts(LANES) as contexts:
        for name, _, context in contexts:
            image = f"{cluster.REGISTRY}{name}:{cluster.context_digest(context)}"
            print(f"Building and pushing {image}", flush=True)
            subprocess.run(["docker", "buildx", "build", "--platform", PLATFORMS,
                            "--label", f"org.opencontainers.image.source={SOURCE}",
                            "--label", "org.opencontainers.image.description=Container image of the Nakhoda demo",
                            "--provenance=false", "--sbom=false",
                            "-t", image, *(["--push"] if push else []), str(context)], check=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from exc
    sys.exit(0)
