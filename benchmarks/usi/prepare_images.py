"""Locate original USI-Bench images by content and install them under their benchmark names."""

import argparse
import csv
import hashlib
import os
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_destination(data_dir: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if relative.parent != PurePosixPath("benchmark/images") or not re.fullmatch(r"image_\d{4}\.jpg", relative.name):
        raise ValueError(f"Invalid image path in manifest: {name}")
    destination = data_dir / relative
    if not destination.resolve().is_relative_to(data_dir) or destination.is_symlink():
        raise ValueError(f"Image path points outside the expected location: {name}")
    return destination


def prepare(source_root: Path, data_dir: Path) -> None:
    source_root = source_root.resolve(strict=True)
    data_dir = data_dir.resolve(strict=True)
    if not source_root.is_dir():
        raise ValueError(f"Expected an extracted source directory: {source_root}")
    with (data_dir / "image_manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        manifest = list(csv.DictReader(stream))
    if not manifest:
        raise ValueError("The image manifest is empty.")

    pending = {}
    sizes = defaultdict(set)
    for row in manifest:
        destination = image_destination(data_dir, row["image"])
        checksum = row["sha256"]
        size = int(row["bytes"])
        if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError(f"Invalid size or checksum for {row['image_id']}")
        if checksum in pending:
            raise ValueError(f"Duplicate SHA-256 in image manifest: {row['image_id']}")
        if destination.exists():
            if destination.is_file() and destination.stat().st_size == size and sha256(destination) == checksum:
                continue
            raise ValueError(f"Existing image differs from manifest: {destination}. Move it aside and retry.")
        pending[checksum] = (destination, row)
        sizes[size].add(checksum)

    found = {}
    for folder, _, filenames in os.walk(source_root):
        if len(found) == len(pending):
            break
        for name in filenames:
            candidate = Path(folder) / name
            if candidate.suffix.lower() not in {".jpg", ".jpeg"} or not candidate.is_file():
                continue
            size = candidate.stat().st_size
            if size not in sizes:
                continue
            checksum = sha256(candidate)
            if checksum in sizes[size]:
                found[checksum] = candidate
                sizes[size].remove(checksum)
                if not sizes[size]:
                    del sizes[size]

    missing = [row for checksum, (_, row) in pending.items() if checksum not in found]
    if missing:
        examples = ", ".join(f"{r['source_id']}/{r['source_relative_path']}" for r in missing[:8])
        raise ValueError(f"Missing {len(missing)} exact source images. Check extracted originals including {examples}.")

    for checksum, (destination, _) in pending.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(found[checksum], temporary)
            if sha256(temporary) != checksum:
                raise ValueError(f"Source contents changed while copying {destination.name}. Retry preparation.")
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Ready: {len(manifest)} images ({len(pending)} copied, {len(manifest) - len(pending)} already verified).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True, help="Directory containing extracted original JPEGs")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent / "data",
                        help="Benchmark directory containing image_manifest.csv")
    args = parser.parse_args()
    try:
        prepare(args.source_root, args.data_dir)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
