"""Write the replay as a static folder that any web server can host."""

import argparse
import html
import io
import json
import re
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPOS = ("demo", "autoscaler", "baselines", "experiments")
LAUNCHERS = {
    # Windows marks downloaded scripts, so the default policy would block demo.ps1.
    "demo.cmd": '@powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0demo\\demo.ps1" %*\r\n',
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
    docs_page(output)
    if args.inside_site:
        links = output / "links.js"
        links.write_text(links.read_text().replace('const SITE = "https://nakhodahpa.github.io/";', 'const SITE = "../";'))
    if args.bundle:
        version = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
        bundle(output / "nakhoda-demo.zip", version)
        # The launcher and the page compare this with the VERSION file of a download.
        (output / "version.json").write_text(json.dumps({"version": version}) + "\n")
    print(f"Wrote {output}")


DOC_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>How the Nakhoda demo works</title>
  <link rel="icon" href="helm.svg" type="image/svg+xml">
  <script>
    try {{ const t = localStorage.getItem("nakhoda-theme");
      document.documentElement.dataset.theme = t || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    }} catch (e) {{ document.documentElement.dataset.theme = "light"; }}
  </script>
  <link rel="stylesheet" href="tokens.css">
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <header class="topbar">
    <div class="wrap bar">
      <a class="brand" href="./"><img class="helm" src="helm.svg" alt="" width="24" height="24"><span>Nakhoda</span></a>
      <nav class="links"><a href="./">Back to the demo</a></nav>
    </div>
  </header>
  <main class="wrap docs">
{body}
  </main>
</body>
</html>
"""


def inline(text):
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img src="\2" alt="\1">', text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
    return text


def markdown(source):
    """Headings, paragraphs, code blocks, links and images, as docs/details.md uses them."""
    out, paragraph, code = [], [], None
    def flush():
        if paragraph:
            out.append(f"<p>{inline(' '.join(paragraph))}</p>")
            paragraph.clear()
    for line in source.splitlines():
        if code is not None:
            if line.startswith("```"):
                out.append("<pre class=\"cmd\"><code>" + html.escape("\n".join(code)) + "</code></pre>")
                code = None
            else:
                code.append(line)
        elif line.startswith("```"):
            flush()
            code = []
        elif line.startswith("#"):
            flush()
            level = len(line) - len(line.lstrip("#"))
            out.append(f"<h{level}>{inline(line[level:].strip())}</h{level}>")
        elif not line.strip():
            flush()
        else:
            paragraph.append(line.strip())
    flush()
    return "\n".join(out)


def docs_page(output):
    """docs/details.md as a page of the demo, so the hosted demo can link to it."""
    shutil.copy2(ROOT / "docs" / "frontier.svg", output / "frontier.svg")
    body = markdown((ROOT / "docs" / "details.md").read_text())
    body = body.replace("https://nakhodahpa.github.io/demo/", "./")
    (output / "docs.html").write_text(DOC_PAGE.format(body=body))


def bundle(path, version):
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
                    if b"\0" not in content:  # text files only
                        content = re.sub(rb"(?m)^[ \t]*# Author:.*\n", b"", content)
                    if Path(member.name).name == "LICENSE":
                        content = re.sub(rb"(?m)^(Copyright \(c\) [0-9-]+) .+$", rb"\1 The Nakhoda authors", content)
                    info = zipfile.ZipInfo(f"nakhoda-demo/{repo}/{member.name}", date_time=(2026, 1, 1, 0, 0, 0))
                    info.external_attr = (member.mode & 0o777 | 0o100000) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(info, content)
        info = zipfile.ZipInfo("nakhoda-demo/demo/VERSION", date_time=(2026, 1, 1, 0, 0, 0))
        info.external_attr = 0o100644 << 16
        archive.writestr(info, version + "\n")
        for name, text in LAUNCHERS.items():
            info = zipfile.ZipInfo(f"nakhoda-demo/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100755 << 16
            archive.writestr(info, text)


if __name__ == "__main__":
    main()
