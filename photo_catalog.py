"""Download and cache the CC0 photographs used by the local demo."""

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import progress

ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "web" / "photo-catalog.json"
# The requests upload a fixed pool of photos, so the replay can show them. We download only these.
POOL = ROOT / "traces" / "photo-pool.json"
CACHE = ROOT / ".demo" / "photos"
BUCKET = "https://inaturalist-open-data.s3.amazonaws.com/photos/"
SIZE_LIMIT = 1_900_000


def read_catalog():
    manifest = json.loads(CATALOG.read_bytes())
    photos = {}
    for item in manifest["photos"]:
        match = re.fullmatch(r"inat-(\d+)", item["id"])
        if not match or item["license"] != "CC0-1.0" or item["url"] != f"{BUCKET}{match[1]}/large.jpg":
            raise ValueError("The photo catalog contains an invalid entry.")
        if item["id"] in photos:
            raise ValueError("The photo catalog contains a duplicate ID.")
        photos[item["id"]] = item
    return photos


def installed_photos():
    return {photo: CACHE / f"{photo}.jpg" for photo in read_catalog()
            if (CACHE / f"{photo}.jpg").is_file()}


def download(item):
    path = CACHE / f"{item['id']}.jpg"
    if path.is_file():
        return path
    rejected = path.with_suffix(".unavailable")
    request = Request(item["url"], headers={"User-Agent": "NakhodaHPA-demo/1.0 (https://github.com/NakhodaHPA/demo)"})
    for retry in range(3):
        try:
            with urlopen(request, timeout=15) as response:
                if response.geturl() != item["url"] or response.headers.get_content_type() != "image/jpeg":
                    rejected.touch()
                    return None
                data = response.read(SIZE_LIMIT + 1)
            if len(data) > SIZE_LIMIT or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                rejected.touch()
                return None
            temporary = path.with_suffix(".part")
            temporary.write_bytes(data)
            temporary.replace(path)
            return path
        except HTTPError as exc:
            if exc.code in {403, 404, 410}:
                rejected.touch()
                return None
            if exc.code not in {408, 429, 500, 502, 503, 504}:
                return None
        except (URLError, TimeoutError):
            pass
        if retry < 2:
            time.sleep(1.5 * (retry + 1))
    return None


def prepare(limit=None):
    wanted = set(json.loads(POOL.read_text()))
    photos = [item for item in read_catalog().values() if item["id"] in wanted]
    subset = photos if limit is None else photos[:limit]
    CACHE.mkdir(parents=True, exist_ok=True)
    missing = [item for item in subset if not any(
        (CACHE / (item["id"] + extension)).is_file() for extension in (".jpg", ".unavailable")
    )]
    if missing:
        received = 0
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(download, photo) for photo in missing]
            for completed, future in enumerate(as_completed(futures), 1):
                received += future.result() is not None
                progress.extra(f"photos {completed} of {len(missing)}")
        progress.extra("")
    available = installed_photos()
    if len([photo for photo in available if photo in wanted]) < min(len(subset), 100):
        raise ValueError("Too few photos are cached. Check the connection and run up again.")
    with progress.log() as handle:
        handle.write(f"{len(available)} CC0 photos cached locally.\n")
    return available


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("The limit must be positive.")
    prepare(args.limit)
