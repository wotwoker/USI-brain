from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EM_DASH = "--"


@dataclass(frozen=True)
class ColumnSpec:
    key: str
    header: str
    metric_label: str
    tasks: tuple[str, ...]
    metric_key: str


DEFAULT_MODELS: tuple[tuple[str, str], ...] = ()


TABLE_COLUMNS: tuple[ColumnSpec, ...] = (
    ColumnSpec("b1_1_identity", "B1-1 Identity", "Acc (T1/T4/T7)", ("T1", "T4", "T7"), "task_score"),
    ColumnSpec("b1_2_localization", "B1-2 Localization", "Acc@IoU0.5 (T2)", ("T2",), "Acc@IoU0.5"),
    ColumnSpec("b1_3_counting", "B1-3 Counting", "Acc (T3)", ("T3",), "task_score"),
    ColumnSpec("b1_4_detection", "B1-4 Detection", "Recall@0.5 (T15)", ("T15",), "Recall@IoU0.5"),
    ColumnSpec("b1_5_captioning", "B1-5 Captioning", "Judge (T16)", ("T16",), "mean_score_normalized"),
    ColumnSpec("b2_1_relations", "B2-1 2D Relations", "Acc (T5)", ("T5",), "task_score"),
    ColumnSpec("b2_2_distance", "B2-2 Distance", "Acc (T17)", ("T17",), "task_score"),
    ColumnSpec("b3_1_depth", "B3-1 Depth", "Acc (T14)", ("T14",), "task_score"),
    ColumnSpec("b3_2_viewpoint", "B3-2 Viewpoint", "Acc (T18-a/b)", ("T18-a", "T18-b"), "task_score"),
    ColumnSpec("b3_3_ordering", "B3-3 Ordering", "Tau (T18-c)", ("T18-c",), "kendalls_tau"),
    ColumnSpec("b3_4_foreground", "B3-4 Foreground", "F1-macro (T18-d)", ("T18-d",), "macro_f1"),
    ColumnSpec("b4_1_environment", "B4-1 Environment", "Acc (T9)", ("T9",), "task_score"),
    ColumnSpec("b4_2_integrity", "B4-2 Integrity", "Macro-F1 (T11)", ("T11",), "macro_f1"),
    ColumnSpec("b5_1_overview", "B5-1 Overview", "Brevity-Coverage (T6)", ("T6",), "brevity_adjusted_coverage"),
    ColumnSpec("b5_2_ecology", "B5-2 Ecology", "Weighted-Brev (T10/T13/T8/T12)", ("T10", "T13", "T8", "T12"), "task_score"),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a model comparison table from benchmark summary JSON files."
    )
    parser.add_argument(
        "--model-summary",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="Override or add a model row, for example: --model-summary \"GPT-5.4=outputs/gpt54_summary.json\"",
    )
    parser.add_argument(
        "--aggregation",
        choices=("weighted", "macro"),
        default="weighted",
        help="How to aggregate metrics when one cell maps to multiple tasks.",
    )
    parser.add_argument(
        "--decimals",
        type=int,
        default=3,
        help="Number of decimals in rendered metrics.",
    )
    parser.add_argument(
        "--markdown-output",
        default="outputs/model_benchmark_table.md",
        help="Markdown table output path.",
    )
    parser.add_argument(
        "--csv-output",
        default="outputs/model_benchmark_table.csv",
        help="CSV output path.",
    )
    args = parser.parse_args()
    if not args.model_summary:
        parser.error("Supply at least one --model-summary NAME=PATH.")
    return args


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def parse_model_overrides(items: list[str]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Invalid --model-summary value: {item!r}. Expected NAME=PATH.")
        name, path = item.split("=", 1)
        name = name.strip()
        path = path.strip()
        if not name:
            raise ValueError(f"Invalid --model-summary value: {item!r}. Model name is empty.")
        overrides[name] = path
    return overrides


def resolve_models(overrides: dict[str, str]) -> list[tuple[str, str]]:
    rows = list(DEFAULT_MODELS)
    used = {name for name, _ in rows}
    resolved: list[tuple[str, str]] = []
    for name, path in rows:
        resolved.append((name, overrides.get(name, path)))
    for name, path in overrides.items():
        if name not in used:
            resolved.append((name, path))
    return resolved


def format_metric(value: float | None, decimals: int) -> str:
    if value is None:
        return EM_DASH
    return f"{value:.{decimals}f}"


def extract_aggregate_metric(
    summary: dict[str, Any],
    column: ColumnSpec,
    aggregation: str,
) -> float | None:
    if summary.get("predicted_records", 0) == 0:
        return None

    per_task = summary.get("per_task", {})
    values: list[tuple[float, int]] = []
    for task in column.tasks:
        task_block = per_task.get(task)
        if not isinstance(task_block, dict):
            return None
        raw_value = task_block.get(column.metric_key)
        if raw_value is None:
            return None
        count = int(task_block.get("count", 0))
        values.append((float(raw_value), count))

    if not values:
        return None
    if len(values) == 1 or aggregation == "macro":
        return sum(value for value, _ in values) / len(values)

    total_weight = sum(count for _, count in values)
    if total_weight <= 0:
        return None
    return sum(value * count for value, count in values) / total_weight


def build_table_rows(
    models: list[tuple[str, str]],
    aggregation: str,
    decimals: int,
) -> tuple[list[dict[str, str]], list[str]]:
    rows: list[dict[str, str]] = []
    notes: list[str] = []

    for model_name, summary_path_str in models:
        row: dict[str, str] = {"Model": model_name}
        if not summary_path_str:
            for column in TABLE_COLUMNS:
                row[column.header] = EM_DASH
            rows.append(row)
            continue

        summary_path = Path(summary_path_str)
        if not summary_path.exists():
            for column in TABLE_COLUMNS:
                row[column.header] = EM_DASH
            notes.append(f"{model_name}: summary not found at {summary_path}")
            rows.append(row)
            continue

        summary = load_json(summary_path)
        if summary.get("predicted_records", 0) == 0:
            notes.append(f"{model_name}: predicted_records=0 in {summary_path}")

        for column in TABLE_COLUMNS:
            value = extract_aggregate_metric(summary, column, aggregation)
            row[column.header] = format_metric(value, decimals)
        rows.append(row)

    return rows, notes


def render_markdown(rows: list[dict[str, str]], aggregation: str, notes: list[str]) -> str:
    headers = ["Model"] + [f"{col.header}<br>{col.metric_label}" for col in TABLE_COLUMNS]
    align = ["---"] * len(headers)
    lines = [
        f"Aggregation: `{aggregation}`",
        "",
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(align) + " |",
    ]
    for row in rows:
        values = [row["Model"]] + [row[col.header] for col in TABLE_COLUMNS]
        lines.append("| " + " | ".join(values) + " |")
    if notes:
        lines.extend(["", "Notes:"])
        for note in notes:
            lines.append(f"- {note}")
    return "\n".join(lines) + "\n"


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    headers = ["Model"] + [f"{col.header} [{col.metric_label}]" for col in TABLE_COLUMNS]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([row["Model"]] + [row[col.header] for col in TABLE_COLUMNS])


def main() -> None:
    args = parse_args()
    overrides = parse_model_overrides(args.model_summary)
    models = resolve_models(overrides)
    rows, notes = build_table_rows(models, args.aggregation, args.decimals)

    markdown = render_markdown(rows, args.aggregation, notes)
    markdown_path = Path(args.markdown_output)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(markdown, encoding="utf-8")

    write_csv(Path(args.csv_output), rows)
    print(markdown, end="")


if __name__ == "__main__":
    main()
