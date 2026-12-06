"""Write the replay as a static folder that any web server can host."""

import argparse
import io
import re
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPOS = ("demo", "autoscaler", "baselines", "experiments")
LAUNCHERS = {
    "demo.sh": '#!/bin/sh\nexec "$(dirname "$0")/demo/demo.sh" "$@"\n',
    "demo.ps1": '& (Join-Path $PSScriptRoot "demo/demo.ps1") @args\nexit $LASTEXITCODE\n',
}
FILES = ("index.html", "style.css", "tokens.css", "dashboard.js", "links.js", "recording.json", "helm.svg")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=ROOT / "replay-dist")
    parser.add_argument("--inside-site", action="store_true",
                        help="Link to the project page one folder above, for the copy hosted in the page.")
    parser.add_argument("--bundle", action="store_true",
                        help="Also write nakhoda-demo.zip, the four repositories that the demo needs.")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        if not (output / "dashboard.js").is_file():
            parser.error("The output directory exists and is not an earlier export.")
        shutil.rmtree(output)
    output.mkdir(parents=True)
    for name in FILES:
        shutil.copy2(ROOT / "web" / name, output / name)
    shutil.copytree(ROOT / "web" / "fonts", output / "fonts")
    shutil.copytree(ROOT / "web" / "thumbs", output / "thumbs")
    if args.inside_site:
        links = output / "links.js"
        links.write_text(links.read_text().replace('const SITE = "https://nakhodahpa.github.io/";', 'const SITE = "../";'))
    if args.bundle:
        bundle(output / "nakhoda-demo.zip")
    print(f"Wrote {output}")


def bundle(path):
    """Zip the committed files of the four repositories side by side, without their history,
    with a launcher at the top and the copyright holders anonymized."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for repo in REPOS:
            source = ROOT.parent / repo
            data = subprocess.run(["git", "-C", str(source), "archive", "HEAD"], check=True, capture_output=True).stdout
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                for member in tar.getmembers():
                    if not member.isfile():
                        continue
                    content = tar.extractfile(member).read()
                    content = re.sub(rb"(?m)^[ \t]*# Author:.*\n", b"", content)
                    if Path(member.name).name == "LICENSE":
                        content = re.sub(rb"(?m)^(Copyright \(c\) [0-9-]+) .+$", rb"\1 The Nakhoda authors", content)
                    info = zipfile.ZipInfo(f"nakhoda-demo/{repo}/{member.name}", date_time=(2026, 1, 1, 0, 0, 0))
                    info.external_attr = (member.mode & 0o777 | 0o100000) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(info, content)
        for name, text in LAUNCHERS.items():
            info = zipfile.ZipInfo(f"nakhoda-demo/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100755 << 16
            archive.writestr(info, text)


if __name__ == "__main__":
    main()
