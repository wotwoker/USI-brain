from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import pathlib
import re
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter, defaultdict
from typing import Any

from benchmark_common import (
    BenchmarkRecord,
    filter_image_subsets,
    load_benchmark_identity,
    load_benchmark_records,
    parse_jsonl,
    request_error_label,
    verify_prediction_identity,
    write_jsonl,
)

CLOSED_TASKS = {
    "T1",
    "T3",
    "T4",
    "T5",
    "T8",
    "T9",
    "T10",
    "T11",
    "T12",
    "T14",
    "T17",
    "T18-a",
    "T18-b",
    "T18-d",
}
OPEN_TASKS = {"T6", "T7", "T13", "T16"}
SINGLE_BBOX_TASKS = {"T2"}
RANKING_TASKS = {"T18-c"}
DETECTION_TASKS = {"T15"}
DISCRETE_SCORING_MODES = {
    "single_choice",
    "multi_choice",
    "yes_no",
    "count",
    "semantic_short_answer",
}

STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "by",
    "for",
    "from",
    "in",
    "is",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
    "this",
    "that",
    "their",
    "its",
    "near",
}
COLOR_SYNONYMS = {
    "grey": "gray",
    "golden": "yellow",
    "gold": "yellow",
    "turquoise": "blue",
    "teal": "blue",
    "cyan": "blue",
    "beige": "tan",
    "stripes": "striped",
    "stripe": "striped",
    "spots": "spotted",
    "spot": "spotted",
}
CATEGORY_SYNONYMS = {
    "human divers": "diver",
    "divers": "diver",
    "reefs": "reef",
    "reef": "reef",
    "corals": "coral",
    "aquatic plants": "plant",
    "plants": "plant",
    "jellyfishes": "jellyfish",
}
CATEGORY_HINTS = {
    "coral": {"coral", "corals", "gorgonian", "gorgonians", "sea fan", "sea fans", "sea rod", "sea rods", "sea whip", "sea whips", "soft coral", "soft corals"},
    "reef": {"reef", "reefs", "coral reef", "reef structure"},
    "diver": {"diver", "divers", "scuba diver", "scuba divers", "human diver", "human divers"},
    "turtle": {"turtle", "sea turtle", "sea turtles"},
    "fish": {"fish", "fishes", "grunt", "grunts", "snapper", "snappers", "tang", "tangs"},
    "plant": {"plant", "plants", "algae", "seaweed", "seagrass"},
    "holothurian": {"holothurian", "sea cucumber", "sea cucumbers"},
    "echinus": {"echinus", "sea urchin", "sea urchins", "urchin", "urchins"},
    "scallop": {"scallop", "scallops", "shell", "shells"},
    "starfish": {"starfish", "sea star", "sea stars"},
    "cuttlefish": {"cuttlefish", "cuttlefishes"},
    "jellyfish": {"jellyfish", "jellyfishes"},
}
SPATIAL_CANONICAL = {
    "left of": "left-of",
    "to the left of": "left-of",
    "left-of": "left-of",
    "right of": "right-of",
    "to the right of": "right-of",
    "right-of": "right-of",
    "above": "above",
    "below": "below",
    "overlap": "overlapping",
    "overlapping": "overlapping",
    "inside": "inside",
    "within": "inside",
    "in front of": "in-front-of",
    "foreground": "in-front-of",
    "behind": "behind",
    "background": "behind",
}
POSITIVE_WORDS = {"yes", "true", "1", "y"}
NEGATIVE_WORDS = {"no", "false", "0", "n"}
SEMANTIC_T13_GROUPS = [
    {"shelter", "habitat", "refuge", "home"},
    {"feed", "feeding", "forage", "foraging", "food"},
    {"protect", "protection", "hide", "hiding", "cover"},
    {"nursery", "breeding", "spawn", "spawning"},
]
CUSTOM_T13_SLOT_GROUPS = [
    {"shelter", "habitat", "refuge", "home", "cover"},
    {"protection", "protect", "safe", "safety", "hide", "hiding", "concealment"},
    {"feed", "feeding", "food", "forage", "foraging", "nutrition"},
    {"illumination", "light", "lighting", "visibility"},
    {"camouflage", "blend", "concealment"},
    {"nursery", "breeding", "spawn", "spawning", "reproduction"},
]
T7_SYNONYM_MAP = {
    "swim": "swim",
    "swimming": "swim",
    "schooling": "swim",
    "school": "swim",
    "hover": "hover",
    "hovering": "hover",
    "observe": "observe",
    "observing": "observe",
    "watching": "observe",
    "rest": "rest",
    "resting": "rest",
    "drift": "drift",
    "drifting": "drift",
    "forage": "forage",
    "foraging": "forage",
    "feed": "forage",
    "feeding": "forage",
    "substrate": "bottom",
    "bottom": "bottom",
    "seafloor": "bottom",
    "seabed": "bottom",
    "floor": "bottom",
    "reef": "reef",
    "coral": "reef",
}
EVALUATION_PROTOCOL_VERSION = "1.0.0"


CUSTOM_SPATIAL_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("left-of", ("left-of", "to the left of", "left of", "leftward", "left")),
    ("right-of", ("right-of", "to the right of", "right of", "rightward", "right")),
    ("above", ("above", "higher", "closer to the top")),
    ("below", ("below", "lower", "closer to the bottom")),
    ("overlapping", ("overlap", "overlapping")),
    ("adjacent-to", ("adjacent-to", "adjacent", "next to")),
    ("in-front-of", ("in front of",)),
    ("behind", ("behind",)),
    ("among", ("among",)),
    ("far", ("far apart", "far")),
    ("inside", ("inside", "within")),
    ("surrounding", ("surrounding", "surrounded by")),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate benchmark predictions against the local benchmark ground truth."
    )
    parser.add_argument(
        "--subsets",
        nargs="+",
        choices=("main", "visibility", "coral"),
        help="Select one or more image subsets. The default includes all images.",
    )
    parser.add_argument(
        "--dataset",
        default=str(pathlib.Path(__file__).resolve().parent / "data/ground_truth.jsonl"),
        help="Path to the release ground-truth index or complete annotations.",
    )
    parser.add_argument(
        "--predictions",
        required=True,
        help="Path to the predictions JSONL file generated by benchmark_inference.py.",
    )
    parser.add_argument(
        "--summary-output",
        default="",
        help="Optional summary JSON output path.",
    )
    parser.add_argument(
        "--details-output",
        default="",
        help="Optional per-sample JSONL output path.",
    )
    parser.add_argument(
        "--only-predicted",
        action="store_true",
        help="Evaluate only samples that appear in the predictions file.",
    )
    parser.add_argument(
        "--judge-backend",
        choices=["off", "openai-compatible", "anthropic-compatible", "gemini-native"],
        default="off",
        help="Judge backend for open-ended tasks.",
    )
    parser.add_argument("--judge-model", default=os.getenv("JUDGE_MODEL", ""), help="Model name for judge backend.")
    parser.add_argument(
        "--judge-base-url",
        default=os.getenv("JUDGE_BASE_URL", ""),
        help="Base URL for the OpenAI-compatible judge backend.",
    )
    parser.add_argument(
        "--judge-api-key",
        default="",
        help="Explicit API key for the judge backend.",
    )
    parser.add_argument(
        "--judge-api-key-env",
        default="JUDGE_API_KEY",
        help="Environment variable for the judge API key.",
    )
    parser.add_argument(
        "--judge-api-style",
        choices=["chat.completions", "responses"],
        default="chat.completions",
        help="HTTP API shape for the OpenAI-compatible judge backend.",
    )
    parser.add_argument(
        "--judge-timeout",
        type=int,
        default=120,
        help="HTTP timeout in seconds for the judge backend.",
    )
    parser.add_argument(
        "--judge-anthropic-version",
        default="2023-06-01",
        help="Anthropic API version header for anthropic-compatible judge backends.",
    )
    parser.add_argument(
        "--allow-heuristic-sentence-description",
        action="store_true",
        help="Allow heuristic fallback for sentence descriptions when no judge backend is configured.",
    )
    parser.add_argument(
        "--reuse-details",
        default="",
        help="Optional existing details JSONL to reuse prior judge outputs for sentence_description samples.",
    )
    parser.add_argument(
        "--judge-workers",
        type=int,
        default=1,
        help="Number of concurrent judge requests for sentence description tasks.",
    )
    parser.add_argument(
        "--judge-retries",
        type=int,
        default=3,
        help="Number of retries for judge API requests.",
    )
    parser.add_argument(
        "--judge-retry-sleep",
        type=float,
        default=2.0,
        help="Seconds to sleep between judge API retries.",
    )
    parser.add_argument(
        "--judge-skip-ssl-verify",
        action="store_true",
        help="Skip SSL certificate verification for judge API requests.",
    )
    parser.add_argument(
        "--prediction-bbox-format", choices=["xywh", "xyxy"], default="xywh",
        help="Explicit prediction box format. Both formats use a 0-1000 normalized scale; the filename has no effect.",
    )
    return parser.parse_args()


class JudgeClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        api_style: str,
        timeout_seconds: int,
        retries: int,
        retry_sleep: float,
        skip_ssl_verify: bool,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("Configure --judge-base-url or JUDGE_BASE_URL before enabling the judge.")
        if not model:
            raise ValueError("--judge-model is required when --judge-backend=openai-compatible")
        if not api_key:
            raise ValueError("Judge API key is required when judge backend is enabled.")

        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.api_style = api_style
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.retry_sleep = retry_sleep
        self.skip_ssl_verify = skip_ssl_verify
        self.unverified_ssl_context = ssl._create_unverified_context()

    def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        use_unverified_ssl = self.skip_ssl_verify
        total_attempts = max(1, self.retries)
        for attempt in range(1, total_attempts + 1):
            request = urllib.request.Request(
                url=f"{self.base_url}{endpoint}",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                    context=self.unverified_ssl_context if use_unverified_ssl else None,
                ) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                last_error = exc
                if not self.skip_ssl_verify and is_ssl_certificate_verify_error(exc):
                    raise
                if attempt >= total_attempts:
                    break
                time.sleep(self.retry_sleep)
        assert last_error is not None
        raise last_error

    def judge_sentence_description(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a benchmark answer with text-only semantic evaluation.\n"
            f"Task type: {task_type}\n"
            "You must judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Treat unsupported extra claims as hallucinations when they are not justified by the reference answer.\n"
            "Use this 0-5 rubric strictly:\n"
            "5: semantically equivalent or fully consistent with the reference answer, with no unsupported claims.\n"
            "4: mostly correct, with only minor omissions or wording differences, and no substantial error.\n"
            "3: partially correct, but misses important information or contains minor semantic errors.\n"
            "2: gets a small part right, but the core meaning is mostly wrong or unsupported claims begin to appear.\n"
            "1: mostly incorrect and largely inconsistent with the reference answer.\n"
            "0: completely incorrect or contains severe hallucinations.\n"
            "Focus on semantic consistency, core entities, actions, attributes, counts, and relations stated in the reference answer.\n"
            "Return JSON with keys: score, hallucination, explanation.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        if self.api_style == "responses":
            payload = {
                "model": self.model,
                "max_output_tokens": 256,
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": judge_text}],
                    }
                ],
            }
            response = self._post("/responses", payload)
            raw_text = response.get("output_text", "")
            if not raw_text:
                parts: list[str] = []
                for item in response.get("output", []):
                    for part in item.get("content", []):
                        if part.get("type") == "output_text":
                            parts.append(part.get("text", ""))
                raw_text = "\n".join(parts)
        else:
            payload = {
                "model": self.model,
                "temperature": 0.0,
                "max_tokens": 256,
                "messages": [
                    {
                        "role": "user",
                        "content": judge_text,
                    }
                ],
            }
            response = self._post("/chat/completions", payload)
            raw_text = response["choices"][0]["message"]["content"]
            if isinstance(raw_text, list):
                raw_text = "\n".join(
                    part.get("text", "")
                    for part in raw_text
                    if isinstance(part, dict) and part.get("type") == "text"
                )
        parsed = try_parse_json_object(str(raw_text))
        return {
            "score": float(parsed.get("score", 0.0)),
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": str(raw_text).strip(),
        }

    def judge_short_answer(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a short-answer benchmark response.\n"
            f"Task type: {task_type}\n"
            "Judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Accept semantically equivalent short answers, optional articles, optional explanatory wrapping, and harmless wording differences when the core answer matches.\n"
            "Object-name rule: a prediction may be more specific than the reference answer if it is a true subtype or more detailed restatement of the same object, but it may not be more generic.\n"
            "Examples: 'brain coral' is acceptable for 'coral' only if the question is asking for object identity broadly and the reference is generic; 'coral' is not acceptable for 'brain coral'.\n"
            "For non-object-name answers such as color, shape, texture, function, position, relation, or state, require semantic equivalence of the asked attribute.\n"
            "Do not accept answers that switch attribute category, become more generic, contradict the reference, or omit a required core attribute or relation.\n"
            "Color must stay in the same semantic band. Shape and texture terms are not interchangeable. Spatial relations must preserve the same relation meaning.\n"
            "Return JSON with keys: correct, score, hallucination, explanation.\n"
            "Use score 5 for correct and 0 for incorrect.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        if self.api_style == "responses":
            payload = {
                "model": self.model,
                "max_output_tokens": 256,
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": judge_text}],
                    }
                ],
            }
            response = self._post("/responses", payload)
            raw_text = response.get("output_text", "")
            if not raw_text:
                parts: list[str] = []
                for item in response.get("output", []):
                    for part in item.get("content", []):
                        if part.get("type") == "output_text":
                            parts.append(part.get("text", ""))
                raw_text = "\n".join(parts)
        else:
            payload = {
                "model": self.model,
                "temperature": 0.0,
                "max_tokens": 256,
                "messages": [
                    {
                        "role": "user",
                        "content": judge_text,
                    }
                ],
            }
            response = self._post("/chat/completions", payload)
            raw_text = response["choices"][0]["message"]["content"]
            if isinstance(raw_text, list):
                raw_text = "\n".join(
                    part.get("text", "")
                    for part in raw_text
                    if isinstance(part, dict) and part.get("type") == "text"
                )
        parsed = try_parse_json_object(str(raw_text))
        correct = parsed.get("correct")
        score = float(parsed.get("score", 0.0))
        if isinstance(correct, str):
            correct = correct.strip().lower() == "true"
        return {
            "correct": bool(correct) if correct is not None else score >= 4.0,
            "score": score,
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": str(raw_text).strip(),
        }


class AnthropicJudgeClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        anthropic_version: str,
        timeout_seconds: int,
        retries: int,
        retry_sleep: float,
        skip_ssl_verify: bool,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("Configure --judge-base-url or JUDGE_BASE_URL before enabling the judge.")
        if not model:
            raise ValueError("--judge-model is required when --judge-backend=anthropic-compatible")
        if not api_key:
            raise ValueError("Judge API key is required when judge backend is enabled.")

        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.anthropic_version = anthropic_version
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.retry_sleep = retry_sleep
        self.skip_ssl_verify = skip_ssl_verify
        self.unverified_ssl_context = ssl._create_unverified_context()

    def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        use_unverified_ssl = self.skip_ssl_verify
        total_attempts = max(1, self.retries)
        for attempt in range(1, total_attempts + 1):
            request = urllib.request.Request(
                url=f"{self.base_url}{endpoint}",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "x-api-key": self.api_key,
                    "anthropic-version": self.anthropic_version,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                    context=self.unverified_ssl_context if use_unverified_ssl else None,
                ) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                last_error = exc
                if not self.skip_ssl_verify and is_ssl_certificate_verify_error(exc):
                    raise
                if attempt >= total_attempts:
                    break
                time.sleep(self.retry_sleep)
        assert last_error is not None
        raise last_error

    def judge_sentence_description(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a benchmark answer with text-only semantic evaluation.\n"
            f"Task type: {task_type}\n"
            "You must judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Treat unsupported extra claims as hallucinations when they are not justified by the reference answer.\n"
            "Use this 0-5 rubric strictly:\n"
            "5: semantically equivalent or fully consistent with the reference answer, with no unsupported claims.\n"
            "4: mostly correct, with only minor omissions or wording differences, and no substantial error.\n"
            "3: partially correct, but misses important information or contains minor semantic errors.\n"
            "2: gets a small part right, but the core meaning is mostly wrong or unsupported claims begin to appear.\n"
            "1: mostly incorrect and largely inconsistent with the reference answer.\n"
            "0: completely incorrect or contains severe hallucinations.\n"
            "Focus on semantic consistency, core entities, actions, attributes, counts, and relations stated in the reference answer.\n"
            "Return JSON with keys: score, hallucination, explanation.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        payload = {
            "model": self.model,
            "max_tokens": 256,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": judge_text}],
                }
            ],
        }
        response = self._post("/messages", payload)
        raw_text = "\n".join(
            item.get("text", "") for item in response.get("content", []) if item.get("type") == "text"
        ).strip()
        parsed = try_parse_json_object(raw_text)
        return {
            "score": float(parsed.get("score", 0.0)),
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": raw_text,
        }

    def judge_short_answer(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a short-answer benchmark response.\n"
            f"Task type: {task_type}\n"
            "Judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Accept semantically equivalent short answers, optional articles, optional explanatory wrapping, and harmless wording differences when the core answer matches.\n"
            "Object-name rule: a prediction may be more specific than the reference answer if it is a true subtype or more detailed restatement of the same object, but it may not be more generic.\n"
            "Examples: 'brain coral' is acceptable for 'coral' only if the question is asking for object identity broadly and the reference is generic; 'coral' is not acceptable for 'brain coral'.\n"
            "For non-object-name answers such as color, shape, texture, function, position, relation, or state, require semantic equivalence of the asked attribute.\n"
            "Do not accept answers that switch attribute category, become more generic, contradict the reference, or omit a required core attribute or relation.\n"
            "Color must stay in the same semantic band. Shape and texture terms are not interchangeable. Spatial relations must preserve the same relation meaning.\n"
            "Return JSON with keys: correct, score, hallucination, explanation.\n"
            "Use score 5 for correct and 0 for incorrect.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        payload = {
            "model": self.model,
            "max_tokens": 256,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": judge_text}],
                }
            ],
        }
        response = self._post("/messages", payload)
        raw_text = "\n".join(
            item.get("text", "") for item in response.get("content", []) if item.get("type") == "text"
        ).strip()
        parsed = try_parse_json_object(raw_text)
        correct = parsed.get("correct")
        score = float(parsed.get("score", 0.0))
        if isinstance(correct, str):
            correct = correct.strip().lower() == "true"
        return {
            "correct": bool(correct) if correct is not None else score >= 4.0,
            "score": score,
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": raw_text,
        }


class GeminiNativeJudgeClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: int,
        retries: int,
        retry_sleep: float,
        skip_ssl_verify: bool,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("Configure --judge-base-url or JUDGE_BASE_URL before enabling the judge.")
        if not model:
            raise ValueError("--judge-model is required when --judge-backend=gemini-native")
        if not api_key:
            raise ValueError("Judge API key is required when judge backend is enabled.")

        normalized_base_url = base_url.rstrip("/")
        if normalized_base_url.endswith("/responses"):
            self.endpoint_url = normalized_base_url
        else:
            self.endpoint_url = f"{normalized_base_url}/responses"
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.retry_sleep = retry_sleep
        self.skip_ssl_verify = skip_ssl_verify
        self.unverified_ssl_context = ssl._create_unverified_context()

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        use_unverified_ssl = self.skip_ssl_verify
        total_attempts = max(1, self.retries)
        for attempt in range(1, total_attempts + 1):
            request = urllib.request.Request(
                url=self.endpoint_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "Trace-Id": str(uuid.uuid4()),
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                    context=self.unverified_ssl_context if use_unverified_ssl else None,
                ) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                last_error = exc
                if not self.skip_ssl_verify and is_ssl_certificate_verify_error(exc):
                    raise
                if attempt >= total_attempts:
                    break
                time.sleep(self.retry_sleep)
        assert last_error is not None
        raise last_error

    @staticmethod
    def _extract_text(response: dict[str, Any]) -> str:
        candidates = response.get("candidates", [])
        parts: list[str] = []
        for candidate in candidates:
            content = candidate.get("content", {})
            for part in content.get("parts", []):
                text = part.get("text")
                if text:
                    parts.append(str(text))
        if parts:
            return "\n".join(parts).strip()
        return json.dumps(response, ensure_ascii=False)

    def _judge(self, prompt: str) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 256,
            },
        }
        response = self._post(payload)
        raw_text = self._extract_text(response)
        parsed = try_parse_json_object(raw_text)
        return {"parsed": parsed, "raw_text": raw_text}

    def judge_sentence_description(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a benchmark answer with text-only semantic evaluation.\n"
            f"Task type: {task_type}\n"
            "You must judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Treat unsupported extra claims as hallucinations when they are not justified by the reference answer.\n"
            "Use this 0-5 rubric strictly:\n"
            "5: semantically equivalent or fully consistent with the reference answer, with no unsupported claims.\n"
            "4: mostly correct, with only minor omissions or wording differences, and no substantial error.\n"
            "3: partially correct, but misses important information or contains minor semantic errors.\n"
            "2: gets a small part right, but the core meaning is mostly wrong or unsupported claims begin to appear.\n"
            "1: mostly incorrect and largely inconsistent with the reference answer.\n"
            "0: completely incorrect or contains severe hallucinations.\n"
            "Focus on semantic consistency, core entities, actions, attributes, counts, and relations stated in the reference answer.\n"
            "Return JSON with keys: score, hallucination, explanation.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        judged = self._judge(judge_text)
        parsed = judged["parsed"]
        return {
            "score": float(parsed.get("score", 0.0)),
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": str(judged["raw_text"]).strip(),
        }

    def judge_short_answer(
        self,
        question: str,
        reference_answer: str,
        prediction: str,
        task_type: str,
    ) -> dict[str, Any]:
        judge_text = (
            "You are grading a short-answer benchmark response.\n"
            f"Task type: {task_type}\n"
            "Judge the model answer only by comparing it against the reference answer and the question.\n"
            "Do not use any image, visual assumption, or outside world knowledge.\n"
            "Accept semantically equivalent short answers, optional articles, optional explanatory wrapping, and harmless wording differences when the core answer matches.\n"
            "Object-name rule: a prediction may be more specific than the reference answer if it is a true subtype or more detailed restatement of the same object, but it may not be more generic.\n"
            "Examples: 'brain coral' is acceptable for 'coral' only if the question is asking for object identity broadly and the reference is generic; 'coral' is not acceptable for 'brain coral'.\n"
            "For non-object-name answers such as color, shape, texture, function, position, relation, or state, require semantic equivalence of the asked attribute.\n"
            "Do not accept answers that switch attribute category, become more generic, contradict the reference, or omit a required core attribute or relation.\n"
            "Color must stay in the same semantic band. Shape and texture terms are not interchangeable. Spatial relations must preserve the same relation meaning.\n"
            "Return JSON with keys: correct, score, hallucination, explanation.\n"
            "Use score 5 for correct and 0 for incorrect.\n\n"
            f"Question: {question}\n"
            f"Reference answer: {reference_answer}\n"
            f"Model answer: {prediction}\n"
        )
        judged = self._judge(judge_text)
        parsed = judged["parsed"]
        correct = parsed.get("correct")
        score = float(parsed.get("score", 0.0))
        if isinstance(correct, str):
            correct = correct.strip().lower() == "true"
        return {
            "correct": bool(correct) if correct is not None else score >= 4.0,
            "score": score,
            "hallucination": bool(parsed.get("hallucination", False)),
            "explanation": str(parsed.get("explanation", "")).strip(),
            "raw_judge_text": str(judged["raw_text"]).strip(),
        }

def try_parse_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return {}
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return {}


def is_ssl_certificate_verify_error(exc: Exception) -> bool:
    candidates = [exc]
    if isinstance(exc, urllib.error.URLError) and getattr(exc, "reason", None) is not None:
        candidates.append(exc.reason)

    for candidate in candidates:
        if isinstance(candidate, ssl.SSLCertVerificationError):
            return True
        text = str(candidate)
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate verify failed" in text.lower():
            return True
    return False


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def normalize_text(text: str) -> str:
    text = normalize_ws(text)
    text = re.sub(r"[^\w,\-\s]", "", text)
    text = text.replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def tokenize(text: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", normalize_text(text)) if token]


def content_tokens(text: str) -> list[str]:
    return [token for token in tokenize(text) if token not in STOPWORDS]


def canonical_label(text: str) -> str:
    normalized = normalize_text(text)
    normalized = CATEGORY_SYNONYMS.get(normalized, normalized)
    if normalized.endswith("s") and normalized[:-1] in {
        "fish",
        "diver",
        "coral",
        "reef",
        "jellyfish",
        "turtle",
        "cuttlefish",
        "starfish",
    }:
        normalized = normalized[:-1]
    return normalized


def first_word(text: str) -> str:
    match = re.search(r"[A-Za-z0-9]+", text.strip().lower())
    return match.group(0) if match else ""


def canonical_yes_no_reference(text: str) -> str | None:
    token = first_word(text)
    if token in POSITIVE_WORDS:
        return "1"
    if token in NEGATIVE_WORDS:
        return "0"
    return None


def canonical_yes_no_prediction(text: str) -> str | None:
    token = first_word(text)
    if token == "yes":
        return "1"
    if token == "no":
        return "0"
    return None


def canonical_yes_no_prediction_strict(text: str) -> str | None:
    normalized = normalize_ws(text)
    if normalized == "yes":
        return "1"
    if normalized == "no":
        return "0"
    return None


def parse_option_map(question: str) -> dict[str, str]:
    text = question.replace("\n", " ")
    options = {}
    for letter, body in re.findall(r"([A-Z])\)\s*(.*?)(?=(?:\s+[A-Z]\)|$))", text):
        options[letter] = body.strip(" ;,.")
    return options


def looks_like_yes_no_question(question: str) -> bool:
    normalized = normalize_ws(question)
    prefixes = (
        "is ",
        "are ",
        "do ",
        "does ",
        "did ",
        "can ",
        "could ",
        "has ",
        "have ",
        "had ",
        "was ",
        "were ",
        "will ",
        "would ",
        "should ",
    )
    return normalized.startswith(prefixes)


def looks_like_count_question(question: str) -> bool:
    normalized = normalize_ws(question)
    return normalized.startswith("how many ")


def looks_like_ranking_question(question: str) -> bool:
    normalized = normalize_ws(question)
    return any(
        phrase in normalized
        for phrase in (
            "rank the following",
            "from nearest to farthest",
            "from farthest to nearest",
            "order the following",
        )
    )


def looks_like_detection_question(question: str) -> bool:
    normalized = normalize_ws(question)
    return "detect all" in normalized or (
        "all annotated" in normalized and "bounding box" in normalized
    )


def looks_like_bbox_question(question: str) -> bool:
    normalized = normalize_ws(question)
    return (
        "bounding box" in normalized
        or "bbox" in normalized
        or "[x, y, width, height]" in normalized
    )


def looks_like_sentence_description_question(question: str, reference_answer: str) -> bool:
    normalized = normalize_ws(question)
    if not normalized.startswith(("describe ", "briefly describe ", "summarize ")):
        return False
    return len(content_tokens(reference_answer)) >= 6


def looks_like_single_bbox_answer(text: str) -> bool:
    return (
        re.fullmatch(
            r"\[\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\]",
            text.strip(),
        )
        is not None
    )


def looks_like_detection_answer_format(text: str) -> bool:
    return (
        re.search(
            r"[A-Za-z][A-Za-z0-9 _/\-]*\s*:\s*\[\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\]",
            text.strip(),
        )
        is not None
    )


def looks_like_integer_answer(text: str) -> bool:
    return re.fullmatch(r"-?\d+", text.strip()) is not None


def looks_like_sentence_answer(text: str) -> bool:
    normalized = normalize_ws(text)
    if not normalized:
        return False
    if len(content_tokens(text)) >= 8:
        return True
    if any(punct in text for punct in ".;"):
        return len(content_tokens(text)) >= 6
    return False


def answer_to_option_letters(answer: str, question: str) -> list[str]:
    answer = answer.strip()
    direct_letters = re.findall(r"\b([A-Z])\b", answer)
    if direct_letters:
        return sorted(set(direct_letters))

    options = parse_option_map(question)
    if not options:
        return []

    normalized_answer = normalize_text(answer)
    matches: list[str] = []
    for letter, option_text in options.items():
        normalized_option = normalize_text(option_text)
        if normalized_answer == normalized_option or normalized_option and normalized_option in normalized_answer:
            matches.append(letter)
    return sorted(set(matches))


def score_option_answer(gt_letters: list[str], pred_letters: list[str], is_multiselect: bool) -> float:
    if not gt_letters:
        return 0.0
    gt_set = set(gt_letters)
    pred_set = set(pred_letters)
    if pred_set == gt_set:
        return 1.0
    if not is_multiselect:
        return 0.0
    if pred_set and pred_set < gt_set:
        return 0.5
    return 0.0


def infer_scoring_mode(record: BenchmarkRecord) -> str:
    reference_answer = str(record.reference_answer).strip()

    if looks_like_detection_answer_format(reference_answer) or record.task_type in DETECTION_TASKS:
        return "detection"
    if looks_like_single_bbox_answer(reference_answer) or record.task_type in SINGLE_BBOX_TASKS:
        return "single_bbox"
    if looks_like_ranking_question(record.question) or record.task_type in RANKING_TASKS:
        return "ranking"

    options = parse_option_map(record.question)
    if options:
        gt_letters = answer_to_option_letters(record.reference_answer, record.question)
        if gt_letters:
            return "multi_choice" if len(gt_letters) > 1 else "single_choice"

    if looks_like_yes_no_question(record.question) and canonical_yes_no_reference(
        record.reference_answer
    ) is not None:
        return "yes_no"

    if looks_like_integer_answer(reference_answer) and (
        looks_like_count_question(record.question) or record.task_type == "T3"
    ):
        return "count"

    if (
        looks_like_sentence_description_question(record.question, record.reference_answer)
        or record.task_type in {"T6", "T16"}
        or looks_like_sentence_answer(reference_answer)
    ):
        return "sentence_description"

    return "semantic_short_answer"


def canonical_color_answer(text: str) -> str:
    raw_tokens = content_tokens(text)
    normalized_tokens = [COLOR_SYNONYMS.get(token, token) for token in raw_tokens]
    palette = [
        token
        for token in normalized_tokens
        if token
        in {
            "yellow",
            "blue",
            "green",
            "red",
            "orange",
            "brown",
            "black",
            "white",
            "gray",
            "pink",
            "purple",
            "tan",
        }
    ]
    modifiers = [token for token in normalized_tokens if token in {"striped", "spotted"}]
    if palette or modifiers:
        return ",".join(sorted(dict.fromkeys(palette + modifiers)))
    return normalize_text(text)


def canonical_spatial_answer(text: str) -> str:
    normalized = normalize_text(text)
    found: list[str] = []
    for phrase, canonical in SPATIAL_CANONICAL.items():
        if phrase in normalized:
            found.append(canonical)
    if found:
        order = ["left-of", "right-of", "above", "below", "inside", "overlapping", "in-front-of", "behind"]
        return ",".join(token for token in order if token in set(found))
    return normalized


def custom_spatial_labels(text: str) -> list[str]:
    # Frozen v1.0.0 relation vocabulary. An unrecognized reference also scores zero.
    normalized = normalize_text(text)
    labels: list[str] = []
    for canonical, phrases in CUSTOM_SPATIAL_PATTERNS:
        for phrase in phrases:
            if phrase in normalized:
                labels.append(canonical)
                break
    deduped: list[str] = []
    for label in labels:
        if label not in deduped:
            deduped.append(label)
    return deduped



def parse_count(text: str) -> int | None:
    match = re.search(r"-?\d+", text)
    return int(match.group(0)) if match else None


def parse_bbox(text: str) -> list[float] | None:
    match = re.search(
        r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
        text,
    )
    if not match:
        return None
    return [float(match.group(i)) for i in range(1, 5)]


def xyxy_to_xywh(box: list[float]) -> list[float]:
    x1, y1, x2, y2 = [float(v) for v in box]
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def parse_detection_answer(text: str) -> list[dict[str, Any]]:
    detections: list[dict[str, Any]] = []
    labeled_pattern = re.compile(
        r"([A-Za-z][A-Za-z0-9 _/\-]*?)"
        r"(?:\s*@\s*(0(?:\.\d+)?|1(?:\.0+)?))?"
        r"\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]"
    )
    for idx, match in enumerate(labeled_pattern.finditer(text)):
        detections.append(
            {
                "label": canonical_label(match.group(1)),
                "score": float(match.group(2)) if match.group(2) else 1.0 - idx * 1e-6,
                "bbox": [float(match.group(i)) for i in range(3, 7)],
            }
        )
    if detections:
        return detections

    unlabeled_pattern = re.compile(
        r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]"
    )
    for idx, match in enumerate(unlabeled_pattern.finditer(text)):
        detections.append(
            {
                "label": "object",
                "score": 1.0 - idx * 1e-6,
                "bbox": [float(match.group(i)) for i in range(1, 5)],
            }
        )
    return detections


def normalize_bbox_format(box: list[float] | None, bbox_format: str) -> list[float] | None:
    if box is None:
        return None
    if bbox_format == "xyxy":
        return xyxy_to_xywh(box)
    return [float(v) for v in box]


def normalize_detection_items_bbox_format(
    items: list[dict[str, Any]],
    bbox_format: str,
) -> list[dict[str, Any]]:
    if bbox_format != "xyxy":
        return items
    normalized: list[dict[str, Any]] = []
    for item in items:
        copied = dict(item)
        copied["bbox"] = xyxy_to_xywh(item["bbox"])
        normalized.append(copied)
    return normalized



def bbox_iou(box_a: list[float], box_b: list[float]) -> float:
    ax1, ay1, aw, ah = box_a
    bx1, by1, bw, bh = box_b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh

    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)
    inter_w = max(0.0, inter_x2 - inter_x1)
    inter_h = max(0.0, inter_y2 - inter_y1)
    inter_area = inter_w * inter_h
    union = aw * ah + bw * bh - inter_area
    return 0.0 if union <= 0 else inter_area / union


def ranking_from_answer(answer: str, question: str) -> list[str]:
    letters = answer_to_option_letters(answer, question)
    option_map = parse_option_map(question)
    if letters and option_map:
        parts = [option_map[letter] for letter in letters if letter in option_map]
        if len(parts) == 1:
            answer = parts[0]

    answer = normalize_text(answer)
    if ">" in answer:
        items = [segment.strip() for segment in answer.split(">")]
    else:
        items = [segment.strip() for segment in answer.split(",")]
    return [canonical_rank_item(item) for item in items if item.strip()]


def canonical_rank_item(text: str) -> str:
    tokens = [token for token in content_tokens(text) if token not in {"near", "nearest", "far", "farthest"}]
    return " ".join(tokens)


def ranking_metrics(gt_ranking: list[str], pred_ranking: list[str]) -> tuple[float, float, bool]:
    gt_ranking = [item for item in gt_ranking if item]
    pred_ranking = [item for item in pred_ranking if item]
    if not gt_ranking or not pred_ranking:
        return 0.0, 0.0, False

    gt_pos = {item: idx for idx, item in enumerate(gt_ranking)}
    pred_pos = {item: idx for idx, item in enumerate(pred_ranking)}
    concordant = 0
    discordant = 0
    total_pairs = 0
    for left_idx in range(len(gt_ranking)):
        for right_idx in range(left_idx + 1, len(gt_ranking)):
            a = gt_ranking[left_idx]
            b = gt_ranking[right_idx]
            total_pairs += 1
            if a not in pred_pos or b not in pred_pos:
                continue
            gt_order = gt_pos[a] < gt_pos[b]
            pred_order = pred_pos[a] < pred_pos[b]
            if gt_order == pred_order:
                concordant += 1
            else:
                discordant += 1
    pairwise_accuracy = 0.0 if total_pairs == 0 else concordant / total_pairs
    comparable = concordant + discordant
    kendall_tau = 0.0 if comparable == 0 else (concordant - discordant) / comparable
    return pairwise_accuracy, kendall_tau, gt_ranking == pred_ranking


def token_f1(reference: str, prediction: str) -> float:
    ref = Counter(content_tokens(reference))
    pred = Counter(content_tokens(prediction))
    if not ref and not pred:
        return 1.0
    overlap = sum((ref & pred).values())
    if overlap == 0:
        return 0.0
    precision = overlap / max(1, sum(pred.values()))
    recall = overlap / max(1, sum(ref.values()))
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def semantic_match_t13(reference: str, prediction: str) -> bool:
    ref_tokens = set(content_tokens(reference))
    pred_tokens = set(content_tokens(prediction))
    matched_groups = 0
    for group in SEMANTIC_T13_GROUPS:
        if ref_tokens & group and pred_tokens & group:
            matched_groups += 1
    return matched_groups >= 1 or token_f1(reference, prediction) >= 0.6


def custom_t13_slot_metrics(reference: str, prediction: str) -> tuple[float, float, float]:
    ref_tokens = set(content_tokens(reference))
    pred_tokens = set(content_tokens(prediction))
    ref_groups = [group for group in CUSTOM_T13_SLOT_GROUPS if ref_tokens & group]
    if not ref_groups:
        coverage = token_f1(reference, prediction)
        brevity_factor = min(1.0, max(1, len(content_tokens(reference))) / max(1, len(content_tokens(prediction))))
        return coverage, coverage, coverage * brevity_factor

    matched_ref = sum(1 for group in ref_groups if pred_tokens & group)
    pred_groups = [group for group in CUSTOM_T13_SLOT_GROUPS if pred_tokens & group]
    matched_pred = sum(1 for group in pred_groups if ref_tokens & group)

    coverage = matched_ref / len(ref_groups)
    precision = matched_pred / len(pred_groups) if pred_groups else 0.0
    f1 = 0.0 if coverage + precision == 0 else 2 * coverage * precision / (coverage + precision)
    brevity_factor = min(1.0, max(1, len(content_tokens(reference))) / max(1, len(content_tokens(prediction))))
    return coverage, f1, coverage * brevity_factor


def custom_t6_reference_coverage(reference: str, prediction: str) -> tuple[float, float]:
    ref_tokens = set(content_tokens(reference))
    pred_tokens = set(content_tokens(prediction))
    if not ref_tokens:
        return 0.0, 0.0
    coverage = sum(1 for token in ref_tokens if token in pred_tokens) / len(ref_tokens)
    brevity_factor = min(1.0, max(1, len(content_tokens(reference))) / max(1, len(content_tokens(prediction))))
    return coverage, coverage * brevity_factor


def normalize_t7_tokens(text: str) -> set[str]:
    return {T7_SYNONYM_MAP.get(token, token) for token in content_tokens(text)}


def custom_t7_actions(text: str) -> list[str]:
    actions: list[str] = []
    for token in re.findall(r"[a-z]+", str(text).lower()):
        base = T7_SYNONYM_MAP.get(token)
        if base and base not in {"bottom", "reef"} and base not in actions:
            actions.append(base)
    return actions


def category_semantic_match(reference: str, prediction: str) -> bool:
    gt_label = canonical_label(reference)
    pred_text = normalize_text(prediction)
    if gt_label == canonical_label(prediction):
        return True
    if re.search(rf"\b{re.escape(gt_label)}\b", pred_text):
        return True
    for hint in CATEGORY_HINTS.get(gt_label, set()):
        if re.search(rf"\b{re.escape(normalize_text(hint))}\b", pred_text):
            return True
    return False


def color_semantic_match(reference: str, prediction: str) -> bool:
    gt_tokens = set(filter(None, canonical_color_answer(reference).split(",")))
    pred_tokens = set(filter(None, canonical_color_answer(prediction).split(",")))
    if not gt_tokens:
        return normalize_text(reference) == normalize_text(prediction)
    return gt_tokens <= pred_tokens


def spatial_semantic_match(reference: str, prediction: str) -> bool:
    gt_label = canonical_spatial_answer(reference)
    gt_tokens = [token for token in gt_label.split(",") if token]
    if not gt_tokens:
        return False
    pred_label = canonical_spatial_answer(prediction)
    if pred_label == gt_label:
        return True

    pred_text = normalize_text(prediction)
    reverse_aliases: dict[str, set[str]] = defaultdict(set)
    for phrase, canonical in SPATIAL_CANONICAL.items():
        reverse_aliases[canonical].add(normalize_text(phrase))

    for token in gt_tokens:
        aliases = reverse_aliases.get(token, {token})
        if not any(re.search(rf"\b{re.escape(alias)}\b", pred_text) for alias in aliases):
            return False
    return True


def t7_semantic_match(reference: str, prediction: str) -> tuple[bool, float]:
    gt_tokens = normalize_t7_tokens(reference)
    pred_tokens = normalize_t7_tokens(prediction)
    if not gt_tokens:
        return False, 0.0
    overlap = len(gt_tokens & pred_tokens) / len(gt_tokens)
    return overlap >= 0.67, overlap


def heuristic_open_score(record: BenchmarkRecord, prediction: str) -> dict[str, Any]:
    if record.task_type == "T13":
        correct = semantic_match_t13(record.reference_answer, prediction)
        return {
            "binary_correct": correct,
            "score": 5.0 if correct else round(token_f1(record.reference_answer, prediction) * 5, 3),
            "hallucination": False,
            "method": "semantic-cluster+heuristic",
        }
    if record.task_type == "T7":
        similarity = token_f1(record.reference_answer, prediction)
        return {
            "binary_correct": similarity >= 0.67,
            "score": round(similarity * 5, 3),
            "hallucination": False,
            "method": "heuristic-token-f1",
        }
    similarity = token_f1(record.reference_answer, prediction)
    return {
        "binary_correct": similarity >= 0.8,
        "score": round(similarity * 5, 3),
        "hallucination": False,
        "method": "heuristic-token-f1",
    }


def evaluate_semantic_short_answer(record: BenchmarkRecord, prediction: str) -> dict[str, Any]:
    gt = record.reference_answer
    if record.task_type == "T1":
        gt_label = canonical_label(gt)
        pred_label = normalize_text(prediction)
        correct = category_semantic_match(gt, prediction)
        return {
            "correct": correct,
            "sample_score": 1.0 if correct else 0.0,
            "gt_label": gt_label,
            "pred_label": pred_label,
        }

    if record.task_type == "T4":
        gt_label = canonical_color_answer(gt)
        pred_label = canonical_color_answer(prediction)
        correct = color_semantic_match(gt, prediction)
        return {
            "correct": correct,
            "sample_score": 1.0 if correct else 0.0,
            "gt_label": gt_label,
            "pred_label": pred_label,
        }

    if record.task_type == "T5":
        gt_label = canonical_spatial_answer(gt)
        pred_label = normalize_text(prediction)
        correct = spatial_semantic_match(gt, prediction)
        return {
            "correct": correct,
            "sample_score": 1.0 if correct else 0.0,
            "gt_label": gt_label,
            "pred_label": pred_label,
        }

    if record.task_type == "T7":
        correct, similarity = t7_semantic_match(gt, prediction)
        return {
            "correct": correct,
            "sample_score": 1.0 if correct else 0.0,
            "gt_label": normalize_text(gt),
            "pred_label": normalize_text(prediction),
            "semantic_similarity": round(similarity, 3),
        }

    if record.task_type == "T13":
        correct = semantic_match_t13(gt, prediction)
        return {
            "correct": correct,
            "sample_score": 1.0 if correct else 0.0,
            "gt_label": normalize_text(gt),
            "pred_label": normalize_text(prediction),
        }

    similarity = token_f1(gt, prediction)
    correct = similarity >= 0.67
    return {
        "correct": correct,
        "sample_score": 1.0 if correct else 0.0,
        "gt_label": normalize_text(gt),
        "pred_label": normalize_text(prediction),
        "semantic_similarity": round(similarity, 3),
    }


def evaluate_discrete_task(record: BenchmarkRecord, prediction: str, scoring_mode: str) -> dict[str, Any]:
    gt = record.reference_answer
    question = record.question

    if scoring_mode in {"single_choice", "multi_choice"}:
        gt_letters = answer_to_option_letters(gt, question)
        pred_letters = answer_to_option_letters(prediction, question)
        is_multiselect = scoring_mode == "multi_choice"
        gt_label = ",".join(gt_letters)
        pred_label = ",".join(pred_letters) if pred_letters else normalize_text(prediction)
        sample_score = score_option_answer(gt_letters, pred_letters, is_multiselect)
        return {
            "correct": sample_score == 1.0,
            "sample_score": sample_score,
            "gt_label": gt_label,
            "pred_label": pred_label,
        }

    if scoring_mode == "yes_no":
        yes_no_gt = canonical_yes_no_reference(gt)
        yes_no_pred = canonical_yes_no_prediction_strict(prediction)
        pred_label = yes_no_pred if yes_no_pred is not None else normalize_text(prediction)
        return {
            "correct": pred_label == yes_no_gt,
            "sample_score": 1.0 if pred_label == yes_no_gt else 0.0,
            "gt_label": yes_no_gt,
            "pred_label": pred_label,
        }

    if scoring_mode == "count":
        gt_count = parse_count(gt)
        pred_count = parse_count(prediction)
        return {
            "correct": pred_count == gt_count,
            "sample_score": 1.0 if pred_count == gt_count else 0.0,
            "gt_label": str(gt_count),
            "pred_label": "" if pred_count is None else str(pred_count),
        }

    return evaluate_semantic_short_answer(record, prediction)


def evaluate_open_task(
    record: BenchmarkRecord,
    prediction: str,
    judge_client: JudgeClient | None,
    dataset_path: str,
) -> dict[str, Any]:
    heuristic = heuristic_open_score(record, prediction)
    if judge_client is None:
        return {
            **heuristic,
            "sample_score": round(float(heuristic["score"]) / 5.0, 6),
        }

    judged = judge_client.judge_sentence_description(
        question=record.question,
        reference_answer=record.reference_answer,
        prediction=prediction,
        task_type=record.task_type,
    )
    judged["binary_correct"] = judged["score"] >= 4.0
    judged["method"] = "llm-judge"
    judged["sample_score"] = round(float(judged["score"]) / 5.0, 6)
    if record.task_type == "T6":
        ref_len = max(1, len(re.findall(r"[A-Za-z0-9']+", record.reference_answer)))
        pred_len = len(re.findall(r"[A-Za-z0-9']+", prediction))
        if pred_len > max(24, 2 * ref_len + 6):
            adjusted = max(0.0, float(judged["score"]) - 1.0)
            judged["score"] = adjusted
            judged["binary_correct"] = adjusted >= 4.0
            judged["sample_score"] = round(adjusted / 5.0, 6)
            judged["brevity_penalty_applied"] = True
    if record.task_type == "T16":
        ref_len = max(1, len(content_tokens(record.reference_answer)))
        pred_len = max(1, len(content_tokens(prediction)))
        brevity_penalty = min(1.0, 1.5 * ref_len / pred_len)
        adjusted = float(judged["score"]) * brevity_penalty
        judged["score"] = adjusted
        judged["binary_correct"] = adjusted >= 4.0
        judged["sample_score"] = round(adjusted / 5.0, 6)
        judged["brevity_penalty"] = round(brevity_penalty, 6)
    return judged


def evaluate_semantic_short_answer_with_judge(
    record: BenchmarkRecord,
    prediction: str,
    judge_client: Any,
) -> dict[str, Any]:
    heuristic = evaluate_semantic_short_answer(record, prediction)
    if judge_client is None:
        return {
            **heuristic,
            "score": 5.0 if heuristic["correct"] else 0.0,
            "hallucination": False,
            "method": "heuristic-semantic-short-answer",
        }

    judged = judge_client.judge_short_answer(
        question=record.question,
        reference_answer=record.reference_answer,
        prediction=prediction,
        task_type=record.task_type,
    )
    return {
        **heuristic,
        **judged,
        "correct": bool(judged["correct"]),
        "sample_score": 1.0 if judged["correct"] else 0.0,
        "method": "llm-judge-short-answer",
    }


def apply_custom_task_overrides(
    record: BenchmarkRecord,
    prediction: str,
    evaluated_row: dict[str, Any],
) -> dict[str, Any]:
    row = dict(evaluated_row)

    if record.task_type == "T5" and row.get("scoring_mode") in {"semantic_short_answer", "sentence_description"}:
        gt_labels = custom_spatial_labels(record.reference_answer)
        pred_labels = custom_spatial_labels(prediction)
        correct = bool(gt_labels) and pred_labels == gt_labels
        row["correct"] = correct
        row["sample_score"] = 1.0 if correct else 0.0
        row["gt_label"] = ",".join(gt_labels) if gt_labels else normalize_text(record.reference_answer)
        row["pred_label"] = ",".join(pred_labels) if pred_labels else normalize_text(prediction)
        row["method"] = "custom-closed-set-spatial"
        return row

    if record.task_type == "T7" and row.get("scoring_mode") == "semantic_short_answer":
        gt_actions = custom_t7_actions(record.reference_answer)
        pred_actions = custom_t7_actions(prediction)
        if gt_actions:
            correct = any(action in pred_actions for action in gt_actions)
            row["correct"] = correct
            row["sample_score"] = 1.0 if correct else 0.0
            row["gt_label"] = ",".join(gt_actions)
            row["pred_label"] = ",".join(pred_actions) if pred_actions else normalize_text(prediction)
            row["method"] = "custom-action-slot"
        return row

    if record.task_type == "T13":
        coverage, slot_f1, weighted_brev = custom_t13_slot_metrics(record.reference_answer, prediction)
        blended_score = 0.8 * coverage + 0.2 * weighted_brev
        row["correct"] = coverage >= 0.999
        row["sample_score"] = blended_score
        row["slot_coverage"] = round(coverage, 6)
        row["slot_f1"] = round(slot_f1, 6)
        row["weighted_brev"] = round(weighted_brev, 6)
        row["blended_score"] = round(blended_score, 6)
        row["gt_label"] = normalize_text(record.reference_answer)
        row["pred_label"] = normalize_text(prediction)
        row["method"] = "custom-slot-coverage-weighted-brevity"
        return row

    return row


def compute_macro_f1(y_true: list[str], y_pred: list[str]) -> float:
    labels = sorted(set(y_true) | set(y_pred))
    if not labels:
        return 0.0
    f1_values: list[float] = []
    for label in labels:
        tp = sum(1 for gt, pred in zip(y_true, y_pred) if gt == label and pred == label)
        fp = sum(1 for gt, pred in zip(y_true, y_pred) if gt != label and pred == label)
        fn = sum(1 for gt, pred in zip(y_true, y_pred) if gt == label and pred != label)
        if tp == 0 and fp == 0 and fn == 0:
            f1_values.append(0.0)
            continue
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
        f1_values.append(f1)
    return sum(f1_values) / len(f1_values)


def compute_binary_f1(y_true: list[str], y_pred: list[str], positive_label: str = "1") -> float:
    tp = sum(1 for gt, pred in zip(y_true, y_pred) if gt == positive_label and pred == positive_label)
    fp = sum(1 for gt, pred in zip(y_true, y_pred) if gt != positive_label and pred == positive_label)
    fn = sum(1 for gt, pred in zip(y_true, y_pred) if gt == positive_label and pred != positive_label)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


def compute_ap(recalls: list[float], precisions: list[float]) -> float:
    if not recalls:
        return 0.0
    mrec = [0.0] + recalls + [1.0]
    mpre = [0.0] + precisions + [0.0]
    for idx in range(len(mpre) - 2, -1, -1):
        mpre[idx] = max(mpre[idx], mpre[idx + 1])
    ap = 0.0
    for idx in range(1, len(mrec)):
        if mrec[idx] != mrec[idx - 1]:
            ap += (mrec[idx] - mrec[idx - 1]) * mpre[idx]
    return ap


def evaluate_detection(rows: list[dict[str, Any]], bbox_format: str = "xywh") -> dict[str, Any]:
    gt_by_class: dict[str, dict[str, list[list[float]]]] = defaultdict(lambda: defaultdict(list))
    pred_by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total_gt = 0
    total_pred = 0

    for row in rows:
        sample_id = row["id"]
        gt_items = parse_detection_answer(row["reference_answer"])
        pred_items = normalize_detection_items_bbox_format(
            parse_detection_answer(row["prediction"]),
            bbox_format,
        )
        total_gt += len(gt_items)
        total_pred += len(pred_items)

        for item in gt_items:
            gt_by_class[item["label"]][sample_id].append(item["bbox"])
        for item in pred_items:
            pred_by_class[item["label"]].append(
                {
                    "sample_id": sample_id,
                    "bbox": item["bbox"],
                    "score": item["score"],
                }
            )

    class_names = sorted(set(gt_by_class) | set(pred_by_class))
    ap_values: dict[str, float] = {}
    global_tp = 0
    global_fp = 0

    for class_name in class_names:
        gt_for_class = gt_by_class.get(class_name, {})
        matched = {
            sample_id: [False] * len(boxes)
            for sample_id, boxes in gt_for_class.items()
        }
        predictions = sorted(
            pred_by_class.get(class_name, []),
            key=lambda item: item["score"],
            reverse=True,
        )
        tp_flags: list[int] = []
        fp_flags: list[int] = []
        gt_count = sum(len(boxes) for boxes in gt_for_class.values())

        for prediction in predictions:
            sample_id = prediction["sample_id"]
            candidates = gt_for_class.get(sample_id, [])
            best_iou = 0.0
            best_index = -1
            for idx, gt_box in enumerate(candidates):
                if matched[sample_id][idx]:
                    continue
                iou = bbox_iou(prediction["bbox"], gt_box)
                if iou > best_iou:
                    best_iou = iou
                    best_index = idx
            if best_iou >= 0.5 and best_index >= 0:
                matched[sample_id][best_index] = True
                tp_flags.append(1)
                fp_flags.append(0)
                global_tp += 1
            else:
                tp_flags.append(0)
                fp_flags.append(1)
                global_fp += 1

        cum_tp = 0
        cum_fp = 0
        recalls: list[float] = []
        precisions: list[float] = []
        for tp, fp in zip(tp_flags, fp_flags):
            cum_tp += tp
            cum_fp += fp
            recalls.append(0.0 if gt_count == 0 else cum_tp / gt_count)
            precisions.append(0.0 if cum_tp + cum_fp == 0 else cum_tp / (cum_tp + cum_fp))
        ap_values[class_name] = compute_ap(recalls, precisions)

    recall = 0.0 if total_gt == 0 else global_tp / total_gt
    precision = 0.0 if total_pred == 0 else global_tp / total_pred
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {
        "count": len(rows),
        "task_score": recall,
        "mAP@IoU0.5": 0.0 if not ap_values else sum(ap_values.values()) / len(ap_values),
        "Recall@IoU0.5": recall,
        "Precision@IoU0.5": precision,
        "F1@IoU0.5": f1,
        "per_class_ap": ap_values,
    }


def load_prediction_index(predictions_path: str | pathlib.Path) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in parse_jsonl(predictions_path):
        sample_id = row.get("id")
        if sample_id:
            index[str(sample_id)] = row
    return index


def summarize_closed_task(rows: list[dict[str, Any]]) -> dict[str, Any]:
    sample_scores = [float(row.get("sample_score", 1.0 if row["correct"] else 0.0)) for row in rows]
    correct_flags = [1 if row["correct"] else 0 for row in rows]
    y_true = [row["gt_label"] for row in rows]
    y_pred = [row["pred_label"] for row in rows]
    summary = {
        "count": len(rows),
        "task_score": sum(sample_scores) / len(rows) if rows else 0.0,
        "normalized_accuracy": sum(sample_scores) / len(rows) if rows else 0.0,
        "exact_match_accuracy": sum(correct_flags) / len(rows) if rows else 0.0,
        "macro_f1": compute_macro_f1(y_true, y_pred),
    }
    if set(y_true) <= {"0", "1"} and set(y_pred) <= {"0", "1"}:
        summary["binary_f1"] = compute_binary_f1(y_true, y_pred, positive_label="1")
    return summary


def summarize_open_task(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scores = [row["score"] for row in rows]
    normalized_scores = [float(row.get("sample_score", row["score"] / 5.0)) for row in rows]
    summary = {
        "count": len(rows),
        "task_score": statistics.fmean(normalized_scores) if normalized_scores else 0.0,
        "mean_score_0_5": statistics.fmean(scores) if scores else 0.0,
        "mean_score_normalized": (statistics.fmean(scores) / 5.0) if scores else 0.0,
        "acceptable_rate_score_ge_4": (
            sum(1 for score in scores if score >= 4.0) / len(scores) if scores else 0.0
        ),
        "hallucination_rate": (
            sum(1 for row in rows if row.get("hallucination") or row["score"] <= 2.0) / len(rows)
            if rows
            else 0.0
        ),
        "binary_accuracy": (
            sum(1 for row in rows if row["binary_correct"]) / len(rows) if rows else 0.0
        ),
    }
    methods = Counter(row.get("method", "unknown") for row in rows)
    summary["methods"] = dict(methods)
    task_types = {row.get("task_type") for row in rows}
    if task_types == {"T6"}:
        coverages = []
        brevity_coverages = []
        for row in rows:
            coverage, brevity_coverage = custom_t6_reference_coverage(
                row.get("reference_answer", ""),
                row.get("prediction", ""),
            )
            coverages.append(coverage)
            brevity_coverages.append(brevity_coverage)
        summary["reference_coverage"] = statistics.fmean(coverages) if coverages else 0.0
        summary["brevity_adjusted_coverage"] = (
            statistics.fmean(brevity_coverages) if brevity_coverages else 0.0
        )
    return summary


def summarize_bbox_task(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ious = [row["iou"] for row in rows]
    return {
        "count": len(rows),
        "task_score": statistics.fmean(ious) if ious else 0.0,
        "mean_iou": statistics.fmean(ious) if ious else 0.0,
        "Acc@IoU0.5": sum(1 for iou in ious if iou >= 0.5) / len(rows) if rows else 0.0,
        "Acc@IoU0.3": sum(1 for iou in ious if iou >= 0.3) / len(rows) if rows else 0.0,
    }


def summarize_ranking_task(rows: list[dict[str, Any]]) -> dict[str, Any]:
    sample_scores = [float(row.get("sample_score", row["pairwise_accuracy"])) for row in rows]
    return {
        "count": len(rows),
        "task_score": statistics.fmean(sample_scores) if rows else 0.0,
        "pairwise_order_accuracy": (
            statistics.fmean(row["pairwise_accuracy"] for row in rows) if rows else 0.0
        ),
        "kendalls_tau": statistics.fmean(row["kendall_tau"] for row in rows) if rows else 0.0,
        "exact_match_accuracy": (
            sum(1 for row in rows if row["exact_match"]) / len(rows) if rows else 0.0
        ),
    }


def summarize_rows(rows: list[dict[str, Any]], bbox_format: str = "xywh") -> dict[str, Any]:
    modes = {row["scoring_mode"] for row in rows}
    if not rows:
        return {"count": 0}
    if modes <= DISCRETE_SCORING_MODES:
        return summarize_closed_task(rows)
    if modes == {"single_bbox"}:
        return summarize_bbox_task(rows)
    if modes == {"detection"}:
        return evaluate_detection(rows, bbox_format=bbox_format)
    if modes == {"ranking"}:
        return summarize_ranking_task(rows)
    if modes == {"sentence_description"}:
        return summarize_open_task(rows)
    return {
        "count": len(rows),
        "scoring_modes": dict(Counter(row["scoring_mode"] for row in rows)),
    }


def round_floats(obj: Any) -> Any:
    if isinstance(obj, float):
        if math.isfinite(obj):
            return round(obj, 6)
        return obj
    if isinstance(obj, dict):
        return {key: round_floats(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [round_floats(value) for value in obj]
    return obj


def evaluate_record(
    record: BenchmarkRecord,
    prediction_row: dict[str, Any],
    judge_client: Any,
    dataset_path: str,
    prediction_bbox_format: str = "xywh",
) -> dict[str, Any]:
    prediction = str(prediction_row.get("prediction", "")).strip()
    error = prediction_row.get("error")
    scoring_mode = infer_scoring_mode(record)
    base_row = {
        "id": record.id,
        "task_type": record.task_type,
        "scoring_mode": scoring_mode,
        "image": record.image,
        "question": record.question,
        "reference_answer": record.reference_answer,
        "prediction": prediction,
        "missing_prediction": not bool(prediction),
        "prediction_error": error,
    }

    if scoring_mode in DISCRETE_SCORING_MODES:
        if scoring_mode == "semantic_short_answer":
            try:
                result = evaluate_semantic_short_answer_with_judge(record, prediction, judge_client)
                combined = {**base_row, **result}
                return apply_custom_task_overrides(record, prediction, combined)
            except Exception as exc:  # noqa: BLE001
                fallback = evaluate_semantic_short_answer(record, prediction)
                combined = {
                    **base_row,
                    **fallback,
                    "score": 5.0 if fallback["correct"] else 0.0,
                    "hallucination": False,
                    "method": "heuristic-fallback-after-short-answer-judge-error",
                    "judge_error": request_error_label(exc),
                }
                return apply_custom_task_overrides(record, prediction, combined)
        result = evaluate_discrete_task(record, prediction, scoring_mode)
        combined = {**base_row, **result}
        return apply_custom_task_overrides(record, prediction, combined)
    if scoring_mode == "single_bbox":
        gt_bbox = normalize_bbox_format(parse_bbox(record.reference_answer), "xywh")
        pred_bbox = normalize_bbox_format(parse_bbox(prediction), prediction_bbox_format)
        iou = 0.0 if not gt_bbox or not pred_bbox else bbox_iou(gt_bbox, pred_bbox)
        return {**base_row, "gt_bbox": gt_bbox, "pred_bbox": pred_bbox, "iou": iou, "sample_score": iou}
    if scoring_mode == "ranking":
        gt_ranking = ranking_from_answer(record.reference_answer, record.question)
        pred_ranking = ranking_from_answer(prediction, record.question)
        pairwise_accuracy, kendall_tau, exact_match = ranking_metrics(gt_ranking, pred_ranking)
        return {
            **base_row,
            "gt_ranking": gt_ranking,
            "pred_ranking": pred_ranking,
            "pairwise_accuracy": pairwise_accuracy,
            "kendall_tau": kendall_tau,
            "exact_match": exact_match,
            "sample_score": pairwise_accuracy,
        }
    if scoring_mode == "detection":
        return base_row
    try:
        result = evaluate_open_task(record, prediction, judge_client, dataset_path)
        combined = {**base_row, **result}
        return apply_custom_task_overrides(record, prediction, combined)
    except Exception as exc:  # noqa: BLE001
        fallback = heuristic_open_score(record, prediction)
        combined = {
            **base_row,
            **fallback,
            "sample_score": round(float(fallback["score"]) / 5.0, 6),
            "judge_error": request_error_label(exc),
            "method": "heuristic-fallback-after-judge-error",
        }
        return apply_custom_task_overrides(record, prediction, combined)


def retry_failed_judge_rows(
    detailed_rows: list[dict[str, Any]],
    records_by_id: dict[str, BenchmarkRecord],
    predictions: dict[str, dict[str, Any]],
    judge_client: Any,
    dataset_path: str,
    judge_workers: int,
) -> list[dict[str, Any]]:
    retry_ids = [
        row["id"]
        for row in detailed_rows
        if row["scoring_mode"] == "sentence_description"
        and row.get("method") == "heuristic-fallback-after-judge-error"
        and row.get("judge_error")
    ]
    if not retry_ids or judge_client is None:
        return detailed_rows

    retried_rows: dict[str, dict[str, Any]] = {}
    retry_workers = max(1, min(judge_workers, 4, len(retry_ids)))
    if retry_workers == 1:
        for record_id in retry_ids:
            record = records_by_id[record_id]
            retried_rows[record_id] = evaluate_record(
                record,
                predictions.get(record_id, {}),
                judge_client,
                dataset_path,
            )
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=retry_workers) as executor:
            future_to_id = {
                executor.submit(
                    evaluate_record,
                    records_by_id[record_id],
                    predictions.get(record_id, {}),
                    judge_client,
                    dataset_path,
                ): record_id
                for record_id in retry_ids
            }
            for future in concurrent.futures.as_completed(future_to_id):
                record_id = future_to_id[future]
                retried_rows[record_id] = future.result()

    updated_rows: list[dict[str, Any]] = []
    for row in detailed_rows:
        retried = retried_rows.get(row["id"])
        if retried is None:
            updated_rows.append(row)
            continue
        retried["judge_retry_passes"] = int(row.get("judge_retry_passes", 0)) + 1
        retried["judge_retry_recovered"] = retried.get("method") == "llm-judge"
        updated_rows.append(retried)
    return updated_rows


def load_reuse_detail_index(path: str | pathlib.Path) -> dict[str, dict[str, Any]]:
    if not path:
        return {}
    index: dict[str, dict[str, Any]] = {}
    for row in parse_jsonl(path):
        sample_id = str(row.get("id", "")).strip()
        if sample_id:
            index[sample_id] = row
    return index


def reusable_judge_detail(record, prediction_row, cached, allow_heuristic=False):
    if not isinstance(cached, dict) or not prediction_row or prediction_row.get("error"):
        return None
    required = {"id": record.id, "task_type": record.task_type, "question": record.question,
                "reference_answer": record.reference_answer, "prediction": str(prediction_row.get("prediction", "")).strip()}
    if any(cached.get(key) != value for key, value in required.items()):
        return None
    score = cached.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 5:
        return None
    if cached.get("judge_error") or cached.get("prediction_error") or not isinstance(cached.get("hallucination"), bool):
        return None
    if not allow_heuristic and "heuristic" in str(cached.get("method", "")).lower():
        return None
    row = dict(cached)
    row["scoring_mode"] = "sentence_description"
    row["binary_correct"] = score >= 4.0
    row["sample_score"] = round(float(score) / 5.0, 6)
    row["reused_judge_details"] = True
    return apply_custom_task_overrides(record, required["prediction"], row)


def main() -> int:
    args = parse_args()
    records = filter_image_subsets(load_benchmark_records(args.dataset), args.dataset, args.subsets)
    if not records or any(not record.reference_answer.strip() for record in records):
        raise ValueError("Evaluation requires non-empty GT answers. Use ground_truth.jsonl or annotations.json, not inputs.jsonl.")
    records_by_id = {record.id: record for record in records}
    benchmark_identity = load_benchmark_identity(args.dataset)
    prediction_rows = parse_jsonl(args.predictions)
    versioned_predictions = verify_prediction_identity(prediction_rows, benchmark_identity)
    if not prediction_rows:
        raise ValueError("The predictions file is missing or empty.")
    predictions = load_prediction_index(args.predictions)
    reused_details = load_reuse_detail_index(args.reuse_details)
    prediction_bbox_format = args.prediction_bbox_format
    if args.only_predicted:
        records = [record for record in records if record.id in predictions]

    valid_reused_details = {}
    for record in records:
        if infer_scoring_mode(record) == "sentence_description":
            reused = reusable_judge_detail(record, predictions.get(record.id, {}), reused_details.get(record.id), args.allow_heuristic_sentence_description)
            if reused is not None:
                valid_reused_details[record.id] = reused
    requires_sentence_judge = any(infer_scoring_mode(record) == "sentence_description" and record.id not in valid_reused_details for record in records)

    judge_client = None
    if args.judge_backend == "openai-compatible":
        judge_client = JudgeClient(
            base_url=args.judge_base_url,
            model=args.judge_model,
            api_key=args.judge_api_key or os.environ.get(args.judge_api_key_env, ""),
            api_style=args.judge_api_style,
            timeout_seconds=args.judge_timeout,
            retries=args.judge_retries,
            retry_sleep=args.judge_retry_sleep,
            skip_ssl_verify=args.judge_skip_ssl_verify,
        )
    elif args.judge_backend == "anthropic-compatible":
        judge_client = AnthropicJudgeClient(
            base_url=args.judge_base_url,
            model=args.judge_model,
            api_key=args.judge_api_key or os.environ.get(args.judge_api_key_env, ""),
            anthropic_version=args.judge_anthropic_version,
            timeout_seconds=args.judge_timeout,
            retries=args.judge_retries,
            retry_sleep=args.judge_retry_sleep,
            skip_ssl_verify=args.judge_skip_ssl_verify,
        )
    elif args.judge_backend == "gemini-native":
        judge_client = GeminiNativeJudgeClient(
            base_url=args.judge_base_url,
            model=args.judge_model,
            api_key=args.judge_api_key or os.environ.get(args.judge_api_key_env, ""),
            timeout_seconds=args.judge_timeout,
            retries=args.judge_retries,
            retry_sleep=args.judge_retry_sleep,
            skip_ssl_verify=args.judge_skip_ssl_verify,
        )
    elif requires_sentence_judge and not args.allow_heuristic_sentence_description:
        raise ValueError(
            "Sentence description tasks require a judge model. "
            "Set --judge-backend openai-compatible, anthropic-compatible, or gemini-native, or use "
            "--allow-heuristic-sentence-description only for debugging."
        )

    def evaluate_one(record):
        if record.id in valid_reused_details:
            return dict(valid_reused_details[record.id])
        return evaluate_record(record, predictions.get(record.id, {}), judge_client, args.dataset,
                               prediction_bbox_format=prediction_bbox_format)

    judge_workers = max(1, args.judge_workers)
    if judge_workers == 1:
        detailed_rows = [evaluate_one(record) for record in records]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=judge_workers) as executor:
            detailed_rows = list(executor.map(evaluate_one, records))

    detailed_rows = retry_failed_judge_rows(
        detailed_rows=detailed_rows,
        records_by_id=records_by_id,
        predictions=predictions,
        judge_client=judge_client,
        dataset_path=args.dataset,
        judge_workers=judge_workers,
    )

    if not args.allow_heuristic_sentence_description:
        failed_judges = [row["id"] for row in detailed_rows if row.get("scoring_mode") == "sentence_description" and row.get("judge_error")]
        if failed_judges:
            raise RuntimeError(f"Judge evaluation failed for {len(failed_judges)} samples; formal scores were not emitted.")

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in detailed_rows:
        by_task[row["task_type"]].append(row)
        by_mode[row["scoring_mode"]].append(row)

    per_task_summary: dict[str, Any] = {}
    for task_type, rows in sorted(by_task.items()):
        per_task_summary[task_type] = summarize_rows(rows, bbox_format=prediction_bbox_format)
        if "task_score" not in per_task_summary[task_type]:
            sample_scores = [
                float(row.get("sample_score", 1.0 if row.get("correct") else 0.0))
                for row in rows
            ]
            per_task_summary[task_type]["task_score"] = (
                statistics.fmean(sample_scores) if sample_scores else 0.0
            )
        per_task_summary[task_type]["scoring_modes"] = dict(Counter(row["scoring_mode"] for row in rows))

    per_mode_summary = {
        mode: summarize_rows(rows, bbox_format=prediction_bbox_format)
        for mode, rows in sorted(by_mode.items())
    }

    closed_rows = [row for row in detailed_rows if row["scoring_mode"] in DISCRETE_SCORING_MODES]
    bbox_rows = [row for row in detailed_rows if row["scoring_mode"] == "single_bbox"]
    ranking_rows = [row for row in detailed_rows if row["scoring_mode"] == "ranking"]
    open_rows = [row for row in detailed_rows if row["scoring_mode"] == "sentence_description"]
    detection_rows = [row for row in detailed_rows if row["scoring_mode"] == "detection"]

    summary = {
        "dataset": pathlib.Path(args.dataset).name,
        "evaluation_protocol_version": EVALUATION_PROTOCOL_VERSION,
        "inference_protocol_versions": sorted({str(row.get("inference_protocol_version", "unspecified")) for row in prediction_rows}),
        "prediction_bbox_format": prediction_bbox_format,
        "reused_judge_records": len(valid_reused_details),
        "benchmark": benchmark_identity,
        "prediction_fingerprint_verified": bool(prediction_rows) and versioned_predictions == len(prediction_rows),
        "predictions": pathlib.Path(args.predictions).name,
        "image_subsets": sorted(set(args.subsets)) if args.subsets else ["main", "visibility", "coral"],
        "only_predicted": args.only_predicted,
        "total_records": len(records),
        "predicted_records": sum(1 for row in detailed_rows if not row["missing_prediction"]),
        "missing_prediction_records": sum(1 for row in detailed_rows if row["missing_prediction"]),
        "per_task": per_task_summary,
        "per_scoring_mode": per_mode_summary,
        "task_groups": {
            "closed_classification_counting_attributes": summarize_closed_task(closed_rows),
            "single_object_localization": summarize_bbox_task(bbox_rows),
            "multi_object_detection": evaluate_detection(detection_rows, bbox_format=prediction_bbox_format),
            "scene_region_functional_open_ended": summarize_open_task(open_rows),
            "ranking_depth": summarize_ranking_task(ranking_rows),
        },
    }
    summary = round_floats(summary)

    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.summary_output:
        summary_path = pathlib.Path(args.summary_output)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.details_output:
        for row in detailed_rows:
            row.pop("raw_judge_text", None)
        write_jsonl(args.details_output, [round_floats(row) for row in detailed_rows])

    return 0


if __name__ == "__main__":
    sys.exit(main())
