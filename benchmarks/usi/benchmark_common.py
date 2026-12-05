from __future__ import annotations

import base64
import csv
import hashlib
import json
import pathlib
import re
import threading
import urllib.error
from dataclasses import dataclass
from typing import Any

from PIL import Image

_APPEND_JSONL_LOCK = threading.Lock()


def request_error_label(error: Exception) -> str:
    """Report request failures without persisting provider response bodies or URLs."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    return type(error).__name__


def benchmark_fingerprint(info: dict[str, Any]) -> str:
    keys = ("benchmark", "benchmark_version", "schema_version", "release_revision", "split",
            "qa_count", "image_count", "task_label_count", "files", "schemas", "coordinate_formats", "sha256")
    payload = {key: info[key] for key in keys}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def load_benchmark_identity(dataset_path: str | pathlib.Path) -> dict[str, str]:
    root = pathlib.Path(dataset_path).resolve().parent
    descriptor = root / "dataset_info.json"
    if not descriptor.is_file():
        return {}
    info = json.loads(descriptor.read_text(encoding="utf-8"))
    if info.get("schema_version") != "1.0.0" or benchmark_fingerprint(info) != info.get("fingerprint"):
        raise ValueError("Unsupported or inconsistent benchmark descriptor; prepare the release data again.")
    selected = pathlib.Path(dataset_path).resolve()
    registered = {(root / info["files"][key]).resolve() for key in ("inputs", "ground_truth", "annotations")}
    if selected not in registered:
        compatible_alias = selected.name == "usi_final.json" and hashlib.sha256(selected.read_bytes()).hexdigest() == info["sha256"][info["files"]["annotations"]]
        if not compatible_alias:
            raise ValueError("Selected dataset is not part of the current release; use its matching version descriptor.")
    for name, expected in info["sha256"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Benchmark file checksum mismatch: {name}")
    return {key: info[key] for key in ("benchmark", "benchmark_version", "schema_version", "release_revision", "fingerprint")}


def verify_prediction_identity(rows: list[dict[str, Any]], identity: dict[str, str], require_present: bool = False) -> int:
    if not identity:
        return 0
    verified = 0
    for row in rows:
        recorded = row.get("benchmark")
        if not recorded:
            if require_present:
                raise ValueError("Existing predictions have no benchmark version; use a new output file or --overwrite.")
            continue
        if not isinstance(recorded, dict) or any(recorded.get(key) != identity[key] for key in identity):
            raise ValueError(f"Prediction benchmark version mismatch: {row.get('id')}")
        verified += 1
    return verified


@dataclass(slots=True)
class BenchmarkRecord:
    id: str
    task_type: str
    image: str
    question: str
    reference_answer: str
    raw: dict[str, Any]


def load_benchmark_records(dataset_path: str | pathlib.Path) -> list[BenchmarkRecord]:
    dataset_path = pathlib.Path(dataset_path)
    def read_rows(path: pathlib.Path) -> list[dict[str, Any]]:
        text = path.read_text(encoding="utf-8-sig")
        value = [json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl" else json.loads(text)
        if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
            raise ValueError(f"Expected a JSON array or JSONL records: {path}")
        return value

    data = read_rows(dataset_path)
    if data and "answer" in data[0] and "question" not in data[0] and "conversations" not in data[0]:
        info_path = dataset_path.parent / "dataset_info.json"
        info = json.loads(info_path.read_text(encoding="utf-8"))
        inputs_path = (dataset_path.parent / info["files"]["inputs"]).resolve()
        if not inputs_path.is_relative_to(dataset_path.parent.resolve()):
            raise ValueError("Input index must be inside the benchmark directory.")
        inputs = read_rows(inputs_path)
        input_map = {row["id"]: row for row in inputs}
        if len(input_map) != len(inputs) or len({row["id"] for row in data}) != len(data):
            raise ValueError("Duplicate sample IDs in input or ground-truth index.")
        if set(input_map) != {row["id"] for row in data}:
            raise ValueError("Input and ground-truth indexes must have the same IDs.")
        joined = []
        for gt in data:
            sample = input_map[gt["id"]]
            if any(gt.get(k) != sample.get(k) for k in ("image_id", "task_type")):
                raise ValueError(f"Input/GT mapping mismatch: {gt['id']}")
            joined.append({**sample, "reference_answer": str(gt["answer"])})
        data = joined
    records: list[BenchmarkRecord] = []
    seen_ids: set[str] = set()

    for item in data:
        task_type = item.get("task_type") or infer_task_type_from_id(item.get("id", ""))
        if not task_type:
            raise ValueError(f"Missing task type: {item.get('id')}")

        conversations = item.get("conversations", [])
        if conversations:
            if len(conversations) != 2 or [turn.get("from") for turn in conversations] != ["human", "gpt"]:
                raise ValueError(f"Invalid conversation: {item.get('id')}")
            question = extract_question_text(conversations[0].get("value", ""))
            reference_answer = str(conversations[1].get("value", "")).strip()
        else:
            question = extract_question_text(item.get("question", ""))
            reference_answer = str(item.get("reference_answer", "")).strip()
        image = str(item.get("image", "")).strip()
        sample_id = str(item.get("id", "")).strip()
        if not sample_id or sample_id in seen_ids or not question or not image:
            raise ValueError(f"Invalid or duplicate sample: {sample_id}")
        seen_ids.add(sample_id)
        item = dict(item)
        item["task_type"] = task_type

        records.append(
            BenchmarkRecord(
                id=str(item.get("id", "")).strip(),
                task_type=task_type,
                image=image,
                question=question,
                reference_answer=reference_answer,
                raw=item,
            )
        )

    return records


def filter_image_subsets(
    records: list[BenchmarkRecord], dataset_path: str, subsets: list[str] | None,
) -> list[BenchmarkRecord]:
    """Select by the manifest so every question for a selected image is retained."""
    if not subsets:
        return records
    root = pathlib.Path(dataset_path).resolve().parent
    descriptor = json.loads((root / "dataset_info.json").read_text(encoding="utf-8"))
    manifest_path = (root / descriptor["files"]["image_manifest"]).resolve()
    if not manifest_path.is_relative_to(root):
        raise ValueError("Image manifest must be inside the benchmark data directory.")
    selected = set(subsets)
    with manifest_path.open(encoding="utf-8-sig", newline="") as handle:
        image_ids = {row["image_id"] for row in csv.DictReader(handle) if row["subset"] in selected}
    return [record for record in records if record.raw["image_id"] in image_ids]


def infer_task_type_from_id(sample_id: str) -> str | None:
    match = re.search(r"_t(\d+)([a-z])?_", sample_id, flags=re.IGNORECASE)
    if not match:
        return None
    task_num = match.group(1)
    task_suffix = match.group(2)
    if task_suffix:
        return f"T{task_num}-{task_suffix.lower()}"
    return f"T{task_num}"


def extract_question_text(raw_value: str) -> str:
    text = str(raw_value).replace("<image>", "").strip()
    return re.sub(r"\s+\n", "\n", text).strip()


def resolve_image_path(dataset_path: str | pathlib.Path, image_path: str) -> pathlib.Path:
    dataset_root = pathlib.Path(dataset_path).resolve().parent
    info_path = dataset_root / "dataset_info.json"
    if info_path.is_file():
        info = json.loads(info_path.read_text(encoding="utf-8"))
        dataset_root = (dataset_root / info.get("image_root", ".")).resolve()
        result = (dataset_root / image_path).resolve()
        if not result.is_relative_to(dataset_root):
            raise ValueError(f"Image path is outside the declared image root: {image_path}")
        return result
    return (dataset_root / image_path).resolve()


def encode_image_as_data_url(image_path: pathlib.Path) -> str:
    mime_type = detect_actual_mime_type(image_path)
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def detect_actual_mime_type(image_path: pathlib.Path) -> str:
    try:
        with Image.open(image_path) as image:
            image_format = (image.format or "").upper()
    except (OSError, SyntaxError, ValueError):
        image_format = ""

    format_to_mime = {
        "JPEG": "image/jpeg",
        "PNG": "image/png",
        "WEBP": "image/webp",
        "GIF": "image/gif",
        "BMP": "image/bmp",
        "TIFF": "image/tiff",
    }
    if image_format in format_to_mime:
        return format_to_mime[image_format]

    suffix = image_path.suffix.lower()
    return {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
    }.get(suffix, "application/octet-stream")


def parse_jsonl(path: str | pathlib.Path) -> list[dict[str, Any]]:
    path = pathlib.Path(path)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def write_jsonl(path: str | pathlib.Path, rows: list[dict[str, Any]]) -> None:
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_jsonl(path: str | pathlib.Path, row: dict[str, Any]) -> None:
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(row, ensure_ascii=False) + "\n"
    with _APPEND_JSONL_LOCK, path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(encoded)
