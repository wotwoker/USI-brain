"""Release schema and relational integrity checks for USI-Bench."""

import collections
import csv
import hashlib
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
from PIL import Image

from benchmark_common import (
    benchmark_fingerprint,
    load_benchmark_records,
    resolve_image_path,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe_child(root, name):
    require(isinstance(name, str) and name and "\\" not in name, f"Invalid relative path: {name}")
    path = (root / name).resolve()
    require(path.is_relative_to(root), f"Path outside benchmark directory: {name}")
    return path


def validate(data_dir, *, indexes_only=False):
    data_dir = Path(data_dir).resolve()
    info = json.loads((data_dir / "dataset_info.json").read_text(encoding="utf-8"))
    validators = {}
    for key, filename in info["schemas"].items():
        schema = json.loads(safe_child(data_dir, filename).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validators[key] = Draft202012Validator(schema)
    validators["dataset_info"].validate(info)
    require(info["fingerprint"] == benchmark_fingerprint(info), "Benchmark fingerprint mismatch")
    required_hashes = set(info["files"].values()) | set(info["schemas"].values())
    require(
        set(info["sha256"]) == required_hashes, "Checksum list must cover every index and schema"
    )
    for name, checksum in info["sha256"].items():
        path = safe_child(data_dir, name)
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == checksum, f"Checksum mismatch: {name}"
        )

    for kind in ["inputs", "ground_truth"]:
        path = safe_child(data_dir, info["files"][kind])
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            try:
                validators[kind].validate(row)
            except ValidationError as exc:
                raise ValueError(f"{path.name} line {number}: {exc.message}") from exc

    input_path = data_dir / info["files"]["inputs"]
    inputs = load_benchmark_records(input_path)
    gold = load_benchmark_records(data_dir / info["files"]["ground_truth"])
    annotations = load_benchmark_records(data_dir / info["files"]["annotations"])
    input_map, gold_map, annotation_map = (
        {r.id: r for r in rows} for rows in (inputs, gold, annotations)
    )
    require(len(inputs) == info["qa_count"], "QA count differs from the release descriptor")
    require(
        set(input_map) == set(gold_map) == set(annotation_map), "Input/GT/annotation ID sets differ"
    )
    require(all(not r.reference_answer for r in inputs), "Inference inputs contain ground truth")
    box_pattern = re.compile(
        r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]"
    )
    canonical_keys = {
        "id",
        "image_id",
        "image",
        "task_type",
        "conversations",
        "answer_format",
        "coordinate_format",
    }
    for sample_id, record in input_map.items():
        gt, canonical = gold_map[sample_id], annotation_map[sample_id]
        require(set(canonical.raw) <= canonical_keys, f"Unexpected annotation fields: {sample_id}")
        for key in ["image_id", "task_type", "answer_format", "coordinate_format"]:
            require(
                record.raw.get(key) == gt.raw.get(key) == canonical.raw.get(key),
                f"{key} mismatch: {sample_id}",
            )
        require(
            gt.question == record.question == canonical.question, f"Question mismatch: {sample_id}"
        )
        require(gt.image == record.image == canonical.image, f"Image path mismatch: {sample_id}")
        require(
            gt.reference_answer == canonical.reference_answer and bool(gt.reference_answer.strip()),
            f"GT answer mismatch: {sample_id}",
        )
        answer_format = record.raw["answer_format"]
        if answer_format == "single_bbox":
            require(
                bool(box_pattern.fullmatch(gt.reference_answer)),
                f"Expected one bounding box: {sample_id}",
            )
        elif answer_format == "detection":
            require(
                gt.reference_answer.upper() == "NONE"
                or bool(box_pattern.search(gt.reference_answer)),
                f"Expected labeled detections: {sample_id}",
            )
        elif answer_format == "count":
            require(
                bool(re.fullmatch(r"\d+", gt.reference_answer)),
                f"Expected a non-negative integer: {sample_id}",
            )
        elif answer_format in {"single_choice", "multi_choice"}:
            options = set(re.findall(r"\b([A-Z])\)", record.question))
            letters = re.findall("[A-Z]", gt.reference_answer)
            require(
                bool(re.fullmatch(r"[A-Z](?:\s*[,;]\s*[A-Z])*", gt.reference_answer))
                and set(letters) <= options,
                f"Invalid GT options: {sample_id}",
            )
            require(
                (len(letters) == 1) == (answer_format == "single_choice"),
                f"Choice response type mismatch: {sample_id}",
            )
        fmt = record.raw.get("coordinate_format")
        if fmt:
            for values in box_pattern.findall(record.question + "\n" + gt.reference_answer):
                x, y, a, b = map(float, values)
                valid = (
                    0 <= x and 0 <= y and a > 0 and b > 0 and x + a <= 1000 and y + b <= 1000
                    if fmt == "xywh_normalized_0_1000"
                    else 0 <= x < a <= 1000 and 0 <= y < b <= 1000
                )
                require(valid, f"Coordinate bounds conflict: {sample_id}")

    with (data_dir / info["files"]["image_manifest"]).open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        reader = csv.DictReader(handle)
        require(
            len(reader.fieldnames) == len(set(reader.fieldnames)),
            "Duplicate image-manifest columns",
        )
        manifest = list(reader)
    image_map = {row["image_id"]: row for row in manifest}
    require(
        len(manifest) == info["image_count"] == len(image_map), "Image count or IDs are invalid"
    )
    require(
        len({row["image"] for row in manifest}) == len(manifest),
        "Duplicate image paths in manifest",
    )
    grouped = collections.defaultdict(list)
    for record in inputs:
        image_id = record.raw["image_id"]
        require(
            image_id in image_map and record.image == image_map[image_id]["image"],
            f"Sample/image-manifest mapping mismatch: {record.id}",
        )
        grouped[image_id].append(record.id)
    image_index = json.loads(
        (data_dir / info["files"]["image_qa_index"]).read_text(encoding="utf-8")
    )
    validators["image_qa_index"].validate(image_index)
    require(set(grouped) == set(image_index) == set(image_map), "Image index ID sets differ")
    for image_id, row in image_map.items():
        require(
            image_index[image_id]["image"] == row["image"], f"Image index path mismatch: {image_id}"
        )
        require(
            sorted(grouped[image_id]) == sorted(image_index[image_id]["qa_ids"]),
            f"Image/QA reverse mapping mismatch: {image_id}",
        )
        require(
            len(grouped[image_id]) == int(row["qa_count"]), f"Image QA count mismatch: {image_id}"
        )
        if indexes_only:
            continue
        path = resolve_image_path(input_path, row["image"])
        require(path.is_file(), f"Missing image: {path}")
        require(path.stat().st_size == int(row["bytes"]), f"Image size mismatch: {image_id}")
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"],
            f"Image checksum mismatch: {image_id}",
        )
        with Image.open(path) as image:
            image.load()
            require(
                image.size == (int(row["width"]), int(row["height"])),
                f"Image dimensions mismatch: {image_id}",
            )
    with (data_dir / info["files"]["tasks"]).open(encoding="utf-8-sig", newline="") as handle:
        task_rows = list(csv.DictReader(handle))
    expected_tasks = {row["task_type"]: int(row["qa_count"]) for row in task_rows}
    require(
        len(task_rows) == len(expected_tasks) == info["task_label_count"],
        "Task-label count or IDs differ",
    )
    require(
        dict(collections.Counter(r.task_type for r in inputs)) == expected_tasks,
        "Task QA counts differ",
    )
    return {
        "status": "passed",
        "benchmark_version": info["benchmark_version"],
        "schema_version": info["schema_version"],
        "fingerprint": info["fingerprint"],
        "qa_records": len(inputs),
        "images": len(manifest),
        "task_labels": len(expected_tasks),
        "schemas_valid": True,
        "input_gt_ids_match": True,
        "inference_inputs_contain_no_answers": True,
        "cross_file_fields_match": True,
        "images_decoded_and_hash_verified": not indexes_only,
        "coordinate_bounds_valid": True,
    }
