"""Write the replay as a static folder that any web server can host."""

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ("index.html", "style.css", "tokens.css", "dashboard.js", "links.js", "recording.json", "helm.svg")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=ROOT / "replay-dist")
    parser.add_argument("--inside-site", action="store_true",
                        help="Link to the project page one folder above, for the copy hosted in the page.")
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
    print(f"Wrote {output}")


if __name__ == "__main__":
    main()
