"""Train the demo forecaster on the CPU inside the controller image."""

import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from cluster import IMAGES, build_images  # noqa: E402
from trace_workload import plan  # noqa: E402


def main():
    rates, source = plan()
    for name, values in (("demo_trace.csv", rates), ("demo_warmup.csv", source["warmup"]["rates"])):
        with (HERE / name).open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["rps"])
            writer.writerows([rate] for rate in values)
    build_images(["nakhoda"])
    subprocess.run(["docker", "run", "--rm", "--user", "0:0", "-v", f"{HERE}:/work", "-w", "/work",
                    "-e", "PYTHONPATH=/app/lg/src", IMAGES["controller"],
                    "train_forecasters.py", "--trace", "demo", "--trace-csv", "demo_trace.csv",
                    "--models", "nhits", "--no-gpu", "--out", "artifacts"], check=True)


if __name__ == "__main__":
    main()
