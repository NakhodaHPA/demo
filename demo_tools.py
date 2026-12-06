"""Install the pinned Helm distribution used to render PredictiveHPA."""

import hashlib
import platform
import tarfile
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

HELM_VERSION = "v3.18.6"
HELM_DIGESTS = {
    "darwin-arm64": "48e30d236a1f334c6acb78501be5a851eaa2a267fefeb1131b6484eb2f9f30d7",
    "darwin-amd64": "80cad0470e38cf25731cdead7c32dfbeb887bc177bd6fa01e31b065722f8f06b",
    "linux-arm64": "5b8e00b6709caab466cbbb0bc29ee09059b8dc9417991dd04b497530e49b1737",
    "linux-amd64": "3f43c0aa57243852dd542493a0f54f1396c0bc8ec7296bbb2c01e802010819ce",
    "windows-amd64": "4263320a8d70df0bb1e245534fba1b541f9889005cdb68dec9798b197c3f66b0",
}


def helm(state: Path):
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(machine, machine)
    target = f"{system}-{arch}"
    if target not in HELM_DIGESTS:
        raise ValueError(f"No verified Helm distribution for {target}.")
    windows = system == "windows"
    filename = "helm.exe" if windows else "helm"
    binary = state / f"helm-{HELM_VERSION}" / filename
    if not binary.exists():
        extension = "zip" if windows else "tar.gz"
        with urlopen(f"https://get.helm.sh/helm-{HELM_VERSION}-{target}.{extension}", timeout=60) as response:
            content = response.read(40 * 1024 * 1024)
        if hashlib.sha256(content).hexdigest() != HELM_DIGESTS[target]:
            raise ValueError("The Helm archive checksum does not match.")
        stream = BytesIO(content)
        member = f"{target}/{filename}"
        if windows:
            with ZipFile(stream) as archive:
                executable = archive.read(member)
        else:
            with tarfile.open(fileobj=stream, mode="r:gz") as archive:
                with archive.extractfile(member) as item:
                    executable = item.read()
        binary.parent.mkdir(parents=True, exist_ok=True)
        temporary = binary.with_suffix(".part")
        temporary.write_bytes(executable)
        temporary.chmod(0o700)
        temporary.replace(binary)
    return str(binary)
