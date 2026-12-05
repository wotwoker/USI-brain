"""Download and verify the original USI-Bench JPEGs from their upstream datasets."""

import argparse
import csv
import hashlib
import http.client
import os
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from prepare_images import image_destination, sha256


HERE = Path(__file__).resolve().parent
HUB = "https://huggingface.co/datasets/"
SOURCES = {
    "RUOD": "Mortallll/RUOD/resolve/c22094e45b7f78075339ed18663c778c3c7dc539/",
    "UIIS": "LiamLian0727/UIIS/resolve/44ca5db46599f14faf8e57643014664435823738/",
    "USIS10K": "LiamLian0727/USIS10K/resolve/b10f41ab819bcdd78459621aedae8ffb5cab3c59/USIS10K.zip",
    "CoralVQA": "CoralReefData/CoralVQA/resolve/3da50a4429e474f75e887d63ffa99e348b6677e7/CoralVQA_Image.zip",
}
ARCHIVES = {"USIS10K", "CoralVQA"}


def fetch(url, size, offset=None):
    headers = {"Accept-Encoding": "identity", "User-Agent": "USI-Bench/1.0"}
    if offset is not None:
        last = offset + size - 1
        headers["Range"] = f"bytes={offset}-{last}"
        # Keep redirected cache entries for different archive members separate.
        url += f"?download=true&byte_start={offset}&byte_end={last}"
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                if offset is not None:
                    content_range = response.headers.get("Content-Range", "")
                    if response.status != 206 or not content_range.startswith(f"bytes {offset}-{last}/"):
                        raise ValueError("Upstream server did not honor the requested ZIP byte range.")
                payload = response.read(size + 1)
                if len(payload) != size:
                    raise OSError(f"Expected {size} downloaded bytes, got {len(payload)}.")
                return payload
        except urllib.error.HTTPError as error:
            if error.code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)


def fetch_image(row, ranges):
    source = row["source_id"]
    url = HUB + SOURCES[source]
    size = int(row["bytes"])
    if source in ARCHIVES:
        entry = ranges[row["image_id"]]
        payload = fetch(url, int(entry["compressed_bytes"]), int(entry["offset"]))
        method = int(entry["method"])
        if method == 8:  # Raw DEFLATE stream in a ZIP member
            decoder = zlib.decompressobj(-zlib.MAX_WBITS)
            payload = decoder.decompress(payload, size + 1)
            if not decoder.eof or decoder.unused_data:
                raise ValueError("Incomplete or unexpected ZIP member.")
        elif method != 0:
            raise ValueError(f"Unsupported ZIP compression method {method}.")
    else:
        name = PurePosixPath(row["source_relative_path"])
        if source == "RUOD":
            split = "train" if name.parts[0] == "train" else "val"
            name = PurePosixPath("coco", split, name.name)
        payload = fetch(url + quote(name.as_posix()), size)
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != row["sha256"]:
        raise ValueError("Downloaded image differs from the published size or SHA-256.")
    return payload


def install(row, data_dir, ranges):
    destination = image_destination(data_dir, row["image"])
    if destination.exists():
        if (destination.is_file() and destination.stat().st_size == int(row["bytes"])
                and sha256(destination) == row["sha256"]):
            return False
        raise ValueError(f"Existing file differs from the manifest. Move it aside first: {destination}")
    payload = fetch_image(row, ranges)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(payload)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=HERE / "data",
                        help="Benchmark directory containing image_manifest.csv")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent downloads (1–16)")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16.")
    data_dir = args.data_dir.resolve()
    with (data_dir / "image_manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with (HERE / "data/image_archive_ranges.csv").open(encoding="utf-8", newline="") as stream:
        ranges = {row["image_id"]: row for row in csv.DictReader(stream)}
    downloaded = 0
    errors = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(install, row, data_dir, ranges): row for row in rows}
        for completed, job in enumerate(as_completed(jobs), 1):
            row = jobs[job]
            try:
                downloaded += int(job.result())
            except (OSError, ValueError, KeyError, http.client.HTTPException, zlib.error) as exc:
                errors.append(f"{row['image_id']} ({row['source_id']}): {exc}")
            if completed % 25 == 0:
                print(f"Checked {completed}/{len(rows)} images.", flush=True)
    if errors:
        parser.exit(1, "\n".join(errors) + "\nCorrect the listed problems and rerun to resume.\n")
    print(f"Ready: {len(rows)} images ({downloaded} downloaded, {len(rows) - downloaded} already verified).")


if __name__ == "__main__":
    main()
