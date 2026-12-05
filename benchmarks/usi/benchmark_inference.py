from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import os
import pathlib
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from benchmark_common import (
    BenchmarkRecord,
    append_jsonl,
    detect_actual_mime_type,
    encode_image_as_data_url,
    filter_image_subsets,
    load_benchmark_identity,
    load_benchmark_records,
    parse_jsonl,
    request_error_label,
    resolve_image_path,
    verify_prediction_identity,
)

INFERENCE_PROTOCOL_VERSION = "1.0.0"


BASE_SYSTEM_PROMPT = (
    "You are answering a visual question. "
    "Use only the image and the question. "
    "Return only the final answer text. "
    "Return the shortest valid final answer immediately. "
    "Do not produce drafts, notes, plans, self-corrections, or step-by-step analysis. "
    "Do not explain your reasoning. "
    "Do not add lead-ins, bullets, markdown, or extra commentary. "
    "If the answer is not visually supported, return exactly UNKNOWN, unless the question requires choosing from provided options or a box/detection output."
)

OPTION_TASKS = {
    "T8",
    "T9",
    "T10",
    "T11",
    "T12",
    "T17",
    "T18-a",
    "T18-c",
    "T18-d",
}
YES_NO_TASKS = {"T18-b"}
COUNT_TASKS = {"T3"}
SINGLE_BBOX_TASKS = {"T2"}
DETECTION_TASKS = {"T15"}
RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
RECOVERY_PASS_MAX_WORKERS = 2
TRUNCATION_RETRY_MIN_TOKENS_BY_TASK = {
    "T2": 1024,
    "T6": 1024,
    "T15": 2048,
    "T16": 1024,
    "T18-c": 1024,
}
REQUEST_LOG_LOCK = threading.Lock()


def log_progress(message: str) -> None:
    with REQUEST_LOG_LOCK:
        print(message, flush=True)


def parse_option_map(question: str) -> dict[str, str]:
    text = question.replace("\n", " ")
    options = {}
    for letter, body in re.findall(r"([A-Z])\)\s*(.*?)(?=(?:\s+[A-Z]\)|$))", text):
        options[letter] = body.strip(" ;,.")
    return options


def is_multiselect_question(question: str) -> bool:
    normalized = question.lower()
    return any(
        phrase in normalized
        for phrase in ("select all", "choose all", "multiple answers", "one or more")
    )


def build_system_prompt(record: BenchmarkRecord) -> str:
    instructions = [BASE_SYSTEM_PROMPT]
    option_map = parse_option_map(record.question)

    if record.task_type == "T18-c" and not option_map:
        instructions.append(
            "Return only the final ordered items separated by commas. "
            "Do not number the items. Do not add introductory phrases, option letters, or explanations."
        )
    elif option_map:
        answer_format = record.raw.get("answer_format")
        multiselect = answer_format == "multi_choice" or (
            answer_format != "single_choice" and (
                is_multiselect_question(record.question) or record.task_type == "T18-d"
            )
        )
        instructions.append(
            "If options are provided, return only the option letter and nothing else. "
            "Do not repeat the option text. Do not explain your choice."
            if not multiselect
            else "Select all applicable options. Return only the option letters separated by commas and nothing else. "
            "Do not repeat the option text. Do not explain your choice."
        )
    elif record.task_type in YES_NO_TASKS:
        instructions.append(
            "Return exactly Yes or No. "
            "Do not add punctuation, explanations, or any other words."
        )
    elif record.task_type in COUNT_TASKS:
        instructions.append(
            "Return only one integer. "
            "Do not add words, ranges, approximation markers, units, or explanations."
        )
    elif record.task_type in SINGLE_BBOX_TASKS:
        instructions.append(
            "Return exactly one box in [x, y, width, height] format using integers only. "
            "All coordinates must be integers in the range 0 to 1000, representing relative position in the image. "
            "x and y are the top-left corner. width and height are box size, not bottom-right coordinates. "
            "Return only the bracketed box and nothing else. "
            "Do not add any words, labels, explanations, angle brackets, x_min, y_min, x_max, or y_max."
        )
    elif record.task_type in DETECTION_TASKS:
        instructions.append(
            "Return detections only, one per line, in the exact format label: [x, y, width, height]. "
            "Use only the exact target object label requested by the question, with no synonyms or extra descriptors. "
            "Do not number the detections. "
            "All coordinates must be integers in the range 0 to 1000, representing relative position in the image. "
            "x and y are the top-left corner. width and height are box size, not bottom-right coordinates. "
            "Do not add explanations, confidence scores, prefixes, suffixes, x_min, y_min, x_max, or y_max. "
            "If there are multiple objects, repeat the same label on multiple lines. "
            "If no target object is visible, return exactly NONE."
        )
    elif record.task_type == "T1":
        instructions.append(
            "Return only a short noun phrase and nothing else. "
            "Do not add explanations or full sentences."
        )
    else:
        if record.task_type == "T4" or record.task_type == "T5":
            instructions.append(
                "Return only a short word or phrase and nothing else. "
                "Do not add explanations or full sentences."
            )
        elif record.task_type == "T6":
            instructions.append(
                "Return exactly one concise sentence and nothing else. "
                "Do not add extra sentences or explanations."
            )
        elif record.task_type == "T7" or record.task_type == "T13" or record.task_type == "T14":
            instructions.append(
                "Return only a short word or phrase and nothing else. "
                "Do not add explanations or full sentences."
            )
        elif record.task_type == "T16":
            instructions.append(
                "Return exactly one concise sentence and nothing else. "
                "Do not add extra sentences or explanations."
            )
        else:
            instructions.append("Keep the answer as short as possible while still answering the question.")

    return " ".join(instructions)



def canonical_yes_no(text: str) -> str | None:
    normalized = text.strip().lower()
    if re.match(r"^(yes|true|y)\b", normalized):
        return "Yes"
    if re.match(r"^(no|false|n)\b", normalized):
        return "No"
    return None


def format_number(value: str) -> str:
    numeric = float(value)
    return str(int(numeric)) if numeric.is_integer() else str(round(numeric, 3))


def normalize_prediction(record: BenchmarkRecord, prediction: str) -> str:
    text = prediction.strip()
    if not text:
        return text

    option_map = parse_option_map(record.question)
    if option_map:
        # Canonicalize only an explicit option response. Never extract letters
        # from object names, possessives, or explanatory prose.
        candidate = re.sub(r"^(?:answer|options?|choices?)\s*:\s*", "", text, flags=re.IGNORECASE)
        candidate = re.sub(r"\band\b|&", ",", candidate, flags=re.IGNORECASE).strip().rstrip(".!。")
        if re.fullmatch(r"[A-Za-z](?:\s*[,;]\s*[A-Za-z])*", candidate):
            letters = re.findall(r"[A-Za-z]", candidate.upper())
            if all(letter in option_map for letter in letters):
                return ",".join(dict.fromkeys(letters))

    if record.task_type == "T18-c":
        return text

    if record.task_type in YES_NO_TASKS:
        canonical = canonical_yes_no(text)
        if canonical:
            return canonical

    if record.task_type in COUNT_TASKS:
        match = re.search(r"-?\d+", text)
        if match:
            return match.group(0)

    if record.task_type in SINGLE_BBOX_TASKS:
        match = re.search(
            r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
            text,
        )
        if match:
            return f"[{', '.join(format_number(match.group(i)) for i in range(1, 5))}]"

    if record.task_type in DETECTION_TASKS:
        lines = []
        for label, x, y, w, h in re.findall(
            r"([A-Za-z][A-Za-z0-9 _/\-]*?)\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
            text,
        ):
            clean_label = " ".join(label.split())
            lines.append(
                f"{clean_label}: [{format_number(x)}, {format_number(y)}, {format_number(w)}, {format_number(h)}]"
            )
        if lines:
            return "\n".join(lines)

    return text


def deep_merge_missing(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        if key not in merged:
            merged[key] = value
            continue
        if isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge_missing(merged[key], value)
    return merged


def extract_finish_reason(raw_response: dict[str, Any] | None) -> str | None:
    if not isinstance(raw_response, dict):
        return None

    if "choices" in raw_response:
        choices = raw_response.get("choices") or []
        if choices and isinstance(choices[0], dict):
            return choices[0].get("finish_reason")

    if "stop_reason" in raw_response:
        stop_reason = raw_response.get("stop_reason")
        return str(stop_reason) if stop_reason is not None else None

    if raw_response.get("status") == "incomplete":
        return "incomplete"

    if raw_response.get("incomplete_details") is not None:
        return "incomplete"

    return None


def is_truncated_response(raw_response: dict[str, Any] | None) -> bool:
    finish_reason = extract_finish_reason(raw_response)
    return finish_reason in {"length", "max_tokens", "incomplete"}


def expanded_max_output_tokens(base_max_output_tokens: int, task_type: str) -> int:
    task_minimum = TRUNCATION_RETRY_MIN_TOKENS_BY_TASK.get(task_type, 512)
    safe_base = max(base_max_output_tokens, 1)
    return max(safe_base * 4, task_minimum)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run multimodal benchmark inference against the local benchmark JSON."
    )
    parser.add_argument(
        "--subsets",
        nargs="+",
        choices=("main", "visibility", "coral"),
        help="Select one or more image subsets. The default includes all images.",
    )
    parser.add_argument(
        "--dataset",
        default=str(pathlib.Path(__file__).resolve().parent / "data/inputs.jsonl"),
        help="Path to the inference input index. Use ground truth only for the reference self-check.",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Path to the output JSONL file.",
    )
    parser.add_argument(
        "--backend",
        choices=["reference", "echo", "openai-compatible", "anthropic-compatible"],
        required=True,
        help="Inference backend.",
    )
    parser.add_argument("--model", default=os.getenv("USI_MODEL", ""), help="Model name for API backends.")
    parser.add_argument(
        "--base-url",
        default=os.getenv("USI_BASE_URL", ""),
        help="Base URL for OpenAI-compatible APIs.",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Explicit API key. If omitted, uses the environment variable from --api-key-env.",
    )
    parser.add_argument(
        "--api-key-env",
        default="OPENAI_API_KEY",
        help="Environment variable holding the API key.",
    )
    parser.add_argument(
        "--api-style",
        choices=["chat.completions", "responses"],
        default="chat.completions",
        help="HTTP API shape for OpenAI-compatible backends.",
    )
    parser.add_argument(
        "--anthropic-version",
        default="2023-06-01",
        help="Anthropic API version header for anthropic-compatible backends.",
    )
    parser.add_argument(
        "--task-types",
        default="",
        help="Comma-separated task types to keep, e.g. T1,T2,T6,T15.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional maximum number of samples.",
    )
    parser.add_argument(
        "--start-index",
        type=int,
        default=0,
        help="Optional start index after filtering.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite an existing output file instead of resuming.",
    )
    parser.add_argument(
        "--save-raw-response",
        action="store_true",
        help="Include complete provider responses in the local predictions file for debugging.",
    )
    parser.add_argument(
        "--retry-errors",
        action="store_true",
        help="When resuming from an existing output file, rerun samples whose previous rows contain errors.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature for API backends.",
    )
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=256,
        help="Maximum generation length for API backends. Use 0 to omit the limit from API requests.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="HTTP timeout in seconds for API backends.",
    )
    parser.add_argument(
        "--sleep-seconds",
        type=float,
        default=0.0,
        help="Optional sleep between requests.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of concurrent requests to run. Use 1 for sequential execution.",
    )
    parser.add_argument(
        "--skip-ssl-verify",
        action="store_true",
        help="Skip SSL certificate verification for API requests.",
    )
    parser.add_argument(
        "--request-retries",
        type=int,
        default=4,
        help="Number of attempts for one API request before surfacing an error.",
    )
    parser.add_argument(
        "--request-retry-sleep",
        type=float,
        default=2.0,
        help="Base sleep in seconds between retryable API request failures.",
    )
    parser.add_argument(
        "--request-retry-backoff",
        type=float,
        default=2.0,
        help="Exponential backoff multiplier between retry attempts.",
    )
    parser.add_argument(
        "--reasoning-effort",
        default="",
        help="Optional reasoning effort hint for APIs that support it, e.g. none/minimal/low/medium/high.",
    )
    parser.add_argument(
        "--extra-body-json",
        default="",
        help="Optional JSON object merged into API payloads for provider-specific controls.",
    )
    return parser.parse_args()


class OpenAICompatibleClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        api_style: str,
        timeout_seconds: int,
        temperature: float,
        max_output_tokens: int,
        reasoning_effort: str,
        extra_body: dict[str, Any] | None,
        skip_ssl_verify: bool,
        retries: int,
        retry_sleep: float,
        retry_backoff: float,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("Configure the API base URL before using an API backend.")
        if not model:
            raise ValueError("--model is required for API backends.")
        if not api_key:
            raise ValueError("API key is required for API backends.")

        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.api_style = api_style
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.reasoning_effort = reasoning_effort.strip()
        self.extra_body = extra_body or {}
        self.skip_ssl_verify = skip_ssl_verify
        self.retries = max(1, retries)
        self.retry_sleep = max(0.0, retry_sleep)
        self.retry_backoff = max(1.0, retry_backoff)
        self.unverified_ssl_context = ssl._create_unverified_context()

    def answer(
        self,
        question: str,
        image_data_url: str,
        system_prompt: str,
        max_output_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if self.api_style == "responses":
            return self._answer_with_responses(
                question,
                image_data_url,
                system_prompt,
                max_output_tokens=max_output_tokens,
            )
        return self._answer_with_chat_completions(
            question,
            image_data_url,
            system_prompt,
            max_output_tokens=max_output_tokens,
        )

    def _post_json(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        use_unverified_ssl = self.skip_ssl_verify
        total_attempts = max(1, self.retries)
        for attempt in range(1, total_attempts + 1):
            model_name = payload.get("model", self.model)
            max_token_field = payload.get("max_tokens", payload.get("max_output_tokens", "omit"))
            log_progress(
                f"[request] openai-compatible endpoint={endpoint} model={model_name} "
                f"attempt={attempt}/{total_attempts} timeout={self.timeout_seconds}s max_tokens={max_token_field}"
            )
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
                if not is_retryable_inference_error(exc) or attempt >= total_attempts:
                    break
                time.sleep(retry_delay_seconds(self.retry_sleep, self.retry_backoff, attempt))
        assert last_error is not None
        raise last_error

    def _answer_with_chat_completions(
        self,
        question: str,
        image_data_url: str,
        system_prompt: str,
        max_output_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": image_data_url}},
                    ],
                },
            ],
        }
        effective_max_output_tokens = self.max_output_tokens if max_output_tokens is None else max_output_tokens
        if effective_max_output_tokens > 0:
            payload["max_tokens"] = effective_max_output_tokens
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        payload = deep_merge_missing(payload, self.extra_body)
        response = self._post_json("/chat/completions", payload)
        content = response["choices"][0]["message"]["content"]
        if isinstance(content, list):
            text_parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text_parts.append(part.get("text", ""))
            return "\n".join(text_parts).strip(), response
        return str(content).strip(), response

    def _answer_with_responses(
        self,
        question: str,
        image_data_url: str,
        system_prompt: str,
        max_output_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {
            "model": self.model,
            "instructions": system_prompt,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": question},
                        {"type": "input_image", "image_url": image_data_url},
                    ],
                },
            ],
        }
        effective_max_output_tokens = self.max_output_tokens if max_output_tokens is None else max_output_tokens
        if effective_max_output_tokens > 0:
            payload["max_output_tokens"] = effective_max_output_tokens
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.reasoning_effort:
            payload["reasoning"] = {"effort": self.reasoning_effort}
        payload = deep_merge_missing(payload, self.extra_body)
        response = self._post_json("/responses", payload)
        text = response.get("output_text")
        if text:
            return str(text).strip(), response

        output_text_parts: list[str] = []
        for item in response.get("output", []):
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    output_text_parts.append(part.get("text", ""))
        return "\n".join(output_text_parts).strip(), response


class AnthropicCompatibleClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        anthropic_version: str,
        timeout_seconds: int,
        temperature: float,
        max_output_tokens: int,
        extra_body: dict[str, Any] | None,
        skip_ssl_verify: bool,
        retries: int,
        retry_sleep: float,
        retry_backoff: float,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("Configure the API base URL before using an API backend.")
        if not model:
            raise ValueError("--model is required for anthropic-compatible backends.")
        if not api_key:
            raise ValueError("API key is required for anthropic-compatible backends.")

        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.anthropic_version = anthropic_version
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.extra_body = extra_body or {}
        self.skip_ssl_verify = skip_ssl_verify
        self.retries = max(1, retries)
        self.retry_sleep = max(0.0, retry_sleep)
        self.retry_backoff = max(1.0, retry_backoff)
        self.unverified_ssl_context = ssl._create_unverified_context()

    def _post_json(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        use_unverified_ssl = self.skip_ssl_verify
        total_attempts = max(1, self.retries)
        for attempt in range(1, total_attempts + 1):
            model_name = payload.get("model", self.model)
            max_token_field = payload.get("max_tokens", "omit")
            log_progress(
                f"[request] anthropic-compatible endpoint={endpoint} model={model_name} "
                f"attempt={attempt}/{total_attempts} timeout={self.timeout_seconds}s max_tokens={max_token_field}"
            )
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
                if not is_retryable_inference_error(exc) or attempt >= total_attempts:
                    break
                time.sleep(retry_delay_seconds(self.retry_sleep, self.retry_backoff, attempt))
        assert last_error is not None
        raise last_error

    def answer(
        self,
        question: str,
        image_path: pathlib.Path,
        system_prompt: str,
        max_output_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        media_type, image_base64 = encode_image_for_anthropic(image_path)
        payload = {
            "model": self.model,
            "system": system_prompt,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": media_type,
                                "data": image_base64,
                            },
                        },
                        {"type": "text", "text": question},
                    ],
                }
            ],
        }
        effective_max_output_tokens = self.max_output_tokens if max_output_tokens is None else max_output_tokens
        if effective_max_output_tokens > 0:
            payload["max_tokens"] = effective_max_output_tokens
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        payload = deep_merge_missing(payload, self.extra_body)
        response = self._post_json("/messages", payload)
        text_parts = []
        for item in response.get("content", []):
            if item.get("type") == "text":
                text_parts.append(item.get("text", ""))
        return "\n".join(text_parts).strip(), response


def encode_image_for_anthropic(image_path: pathlib.Path) -> tuple[str, str]:
    media_type = detect_actual_mime_type(image_path)
    if not media_type:
        raise ValueError(f"Unsupported image type for anthropic-compatible backend: {image_path}")
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return media_type, encoded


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


def is_retryable_inference_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_HTTP_STATUS_CODES
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError):
            return True
        if isinstance(reason, ssl.SSLError):
            return True
        reason_text = str(reason or exc).lower()
        retryable_tokens = (
            "timed out",
            "timeout",
            "unexpected eof",
            "eof occurred",
            "connection reset",
            "forcibly closed",
            "10054",
            "10060",
            "temporarily unavailable",
            "bad gateway",
            "service unavailable",
            "remote end closed connection",
        )
        return any(token in reason_text for token in retryable_tokens)
    if isinstance(exc, ssl.SSLError):
        return True
    text = str(exc).lower()
    retryable_tokens = (
        "timed out",
        "timeout",
        "unexpected eof",
        "eof occurred",
        "connection reset",
        "forcibly closed",
        "temporarily unavailable",
        "service unavailable",
    )
    return any(token in text for token in retryable_tokens)


def retry_delay_seconds(base_sleep: float, backoff: float, attempt: int) -> float:
    return base_sleep * (backoff ** max(0, attempt - 1))


def filter_records(records: list[Any], args: argparse.Namespace) -> list[Any]:
    if args.task_types:
        keep = {item.strip() for item in args.task_types.split(",") if item.strip()}
        records = [record for record in records if record.task_type in keep]
    if args.start_index:
        records = records[args.start_index :]
    if args.limit > 0:
        records = records[: args.limit]
    return records


def run_single_record(
    record: BenchmarkRecord,
    args: argparse.Namespace,
    client: Any,
) -> dict[str, Any]:
    started_at = time.time()
    image_path = resolve_image_path(args.dataset, record.image)
    row: dict[str, Any] = {
        "id": record.id,
        "task_type": record.task_type,
        "image": record.image,
        "question": record.question,

        "backend": args.backend,
        "model": args.model,
        "benchmark": getattr(args, "benchmark_identity", {}),
        "inference_protocol_version": INFERENCE_PROTOCOL_VERSION,
    }
    system_prompt = build_system_prompt(record)
    try:
        log_progress(
            f"[start] {record.id} {record.task_type} backend={args.backend} "
            f"timeout={args.timeout}s workers={args.workers}"
        )
        if args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

        if args.backend == "reference":
            if not record.reference_answer:
                raise ValueError("The reference backend requires ground_truth.jsonl or annotations.json, not inputs.jsonl.")
            prediction = record.reference_answer
            raw_response: dict[str, Any] = {"backend": "reference"}
        elif args.backend == "echo":
            prediction = record.question
            raw_response = {"backend": "echo"}
        elif args.backend == "anthropic-compatible":
            prediction, raw_response = client.answer(record.question, image_path, system_prompt)
        else:
            image_data_url = encode_image_as_data_url(image_path)
            prediction, raw_response = client.answer(record.question, image_data_url, system_prompt)

        initial_prediction = prediction
        initial_raw_response = raw_response
        truncation_retry_info: dict[str, Any] | None = None

        if client is not None and is_truncated_response(raw_response):
            retry_max_tokens = expanded_max_output_tokens(args.max_output_tokens, record.task_type)
            retry_prompt = (
                system_prompt
                + " Your previous answer may have been cut off. "
                + "Return only the final answer immediately."
            )
            truncation_retry_info = {
                "applied": True,
                "initial_finish_reason": extract_finish_reason(raw_response),
                "initial_max_output_tokens": args.max_output_tokens,
                "retry_max_output_tokens": retry_max_tokens,
            }
            try:
                if args.backend == "anthropic-compatible":
                    retry_prediction, retry_raw_response = client.answer(
                        record.question,
                        image_path,
                        retry_prompt,
                        max_output_tokens=retry_max_tokens,
                    )
                else:
                    retry_prediction, retry_raw_response = client.answer(
                        record.question,
                        image_data_url,
                        retry_prompt,
                        max_output_tokens=retry_max_tokens,
                    )
                prediction = retry_prediction
                raw_response = retry_raw_response
                truncation_retry_info["retry_finish_reason"] = extract_finish_reason(retry_raw_response)
                truncation_retry_info["retry_error"] = None
            except Exception as exc:  # noqa: BLE001
                prediction = initial_prediction
                raw_response = initial_raw_response
                truncation_retry_info["retry_finish_reason"] = None
                truncation_retry_info["retry_error"] = request_error_label(exc)

        row["prediction"] = normalize_prediction(record, prediction)
        if args.save_raw_response:
            row["raw_response"] = raw_response
        if truncation_retry_info is not None:
            row["truncation_retry"] = truncation_retry_info
            if args.save_raw_response:
                row["raw_response_initial"] = initial_raw_response
        row["error"] = None
    except Exception as exc:  # noqa: BLE001
        row["prediction"] = ""
        row["error"] = request_error_label(exc)

    row["latency_sec"] = round(time.time() - started_at, 3)
    log_progress(
        f"[done] {record.id} {record.task_type} latency={row['latency_sec']}s "
        f"error={bool(row['error'])}"
    )
    return row


def retry_failed_records(
    output_path: pathlib.Path,
    records: list[BenchmarkRecord],
    args: argparse.Namespace,
    client: Any,
) -> None:
    if args.backend in {"reference", "echo"}:
        return

    latest_rows: dict[str, dict[str, Any]] = {}
    for row in parse_jsonl(output_path):
        sample_id = row.get("id")
        if sample_id:
            latest_rows[str(sample_id)] = row

    failed_records = [
        record
        for record in records
        if latest_rows.get(record.id, {}).get("error")
    ]
    if not failed_records:
        return

    retry_workers = max(1, min(args.workers, RECOVERY_PASS_MAX_WORKERS, len(failed_records)))
    print(f"Retrying {len(failed_records)} failed inference samples with workers={retry_workers}.")

    if retry_workers == 1:
        for index, record in enumerate(failed_records, start=1):
            row = run_single_record(record, args, client)
            append_jsonl(output_path, row)
            print(
                f"[retry {index}/{len(failed_records)}] {record.id} {record.task_type} "
                f"latency={row['latency_sec']}s error={bool(row['error'])}"
            )
        return

    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=retry_workers) as executor:
        future_to_record = {
            executor.submit(run_single_record, record, args, client): record for record in failed_records
        }
        for future in concurrent.futures.as_completed(future_to_record):
            record = future_to_record[future]
            completed += 1
            try:
                row = future.result()
            except Exception as exc:  # noqa: BLE001
                row = {
                    "id": record.id,
                    "task_type": record.task_type,
                    "image": record.image,
                    "question": record.question,

                    "backend": args.backend,
                    "model": args.model,
                    "benchmark": getattr(args, "benchmark_identity", {}),
                    "inference_protocol_version": INFERENCE_PROTOCOL_VERSION,
                    "prediction": "",
                    "error": request_error_label(exc),
                    "latency_sec": 0.0,
                }
            append_jsonl(output_path, row)
            print(
                f"[retry {completed}/{len(failed_records)}] {row['id']} {row['task_type']} "
                f"latency={row['latency_sec']}s error={bool(row['error'])}"
            )


def main() -> int:
    args = parse_args()
    args.benchmark_identity = load_benchmark_identity(args.dataset)
    output_path = pathlib.Path(args.output)
    extra_body: dict[str, Any] | None = None
    if args.extra_body_json.strip():
        parsed_extra = json.loads(args.extra_body_json)
        if not isinstance(parsed_extra, dict):
            raise ValueError("--extra-body-json must decode to a JSON object.")
        extra_body = parsed_extra

    records = filter_image_subsets(load_benchmark_records(args.dataset), args.dataset, args.subsets)
    records = filter_records(records, args)
    existing_rows = []
    done_ids: set[str] = set()
    if output_path.exists() and not args.overwrite:
        existing_rows = parse_jsonl(output_path)
        verify_prediction_identity(existing_rows, args.benchmark_identity, require_present=True)
        if any(row.get("inference_protocol_version", "1.0.0") != INFERENCE_PROTOCOL_VERSION for row in existing_rows):
            raise ValueError("Existing predictions use another inference protocol; use a new output file or --overwrite.")
        if any((row.get("backend"), row.get("model")) != (args.backend, args.model) for row in existing_rows):
            raise ValueError("Existing predictions use a different backend or model. Choose a new output file or --overwrite.")
        if args.retry_errors:
            done_ids = {row["id"] for row in existing_rows if "id" in row and not row.get("error")}
        else:
            done_ids = {row["id"] for row in existing_rows if "id" in row}

    if args.overwrite and output_path.exists():
        output_path.unlink()

    pending_records = [record for record in records if record.id not in done_ids]
    if not pending_records:
        print("No pending samples.")
        return 0

    client = None
    if args.backend == "openai-compatible":
        api_key = args.api_key or os.environ.get(args.api_key_env, "")
        client = OpenAICompatibleClient(
            base_url=args.base_url,
            model=args.model,
            api_key=api_key,
            api_style=args.api_style,
            timeout_seconds=args.timeout,
            temperature=args.temperature,
            max_output_tokens=args.max_output_tokens,
            reasoning_effort=args.reasoning_effort,
            extra_body=extra_body,
            skip_ssl_verify=args.skip_ssl_verify,
            retries=args.request_retries,
            retry_sleep=args.request_retry_sleep,
            retry_backoff=args.request_retry_backoff,
        )
    elif args.backend == "anthropic-compatible":
        api_key = args.api_key or os.environ.get(args.api_key_env, "")
        client = AnthropicCompatibleClient(
            base_url=args.base_url,
            model=args.model,
            api_key=api_key,
            anthropic_version=args.anthropic_version,
            timeout_seconds=args.timeout,
            temperature=args.temperature,
            max_output_tokens=args.max_output_tokens,
            extra_body=extra_body,
            skip_ssl_verify=args.skip_ssl_verify,
            retries=args.request_retries,
            retry_sleep=args.request_retry_sleep,
            retry_backoff=args.request_retry_backoff,
        )

    total = len(pending_records)
    workers = max(1, args.workers)
    encountered_errors = False
    if workers == 1:
        for index, record in enumerate(pending_records, start=1):
            row = run_single_record(record, args, client)
            append_jsonl(output_path, row)
            encountered_errors = encountered_errors or bool(row["error"])
            print(
                f"[{index}/{total}] {record.id} {record.task_type} "
                f"latency={row['latency_sec']}s error={bool(row['error'])}"
            )
    else:
        completed = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_record = {
                executor.submit(run_single_record, record, args, client): record for record in pending_records
            }
            for future in concurrent.futures.as_completed(future_to_record):
                record = future_to_record[future]
                completed += 1
                try:
                    row = future.result()
                except Exception as exc:  # noqa: BLE001
                    row = {
                        "id": record.id,
                        "task_type": record.task_type,
                        "image": record.image,
                        "question": record.question,

                        "backend": args.backend,
                        "model": args.model,
                        "benchmark": getattr(args, "benchmark_identity", {}),
                        "inference_protocol_version": INFERENCE_PROTOCOL_VERSION,
                        "prediction": "",
                        "error": request_error_label(exc),
                        "latency_sec": 0.0,
                    }

                append_jsonl(output_path, row)
                encountered_errors = encountered_errors or bool(row["error"])
                print(
                    f"[{completed}/{total}] {row['id']} {row['task_type']} "
                    f"latency={row['latency_sec']}s error={bool(row['error'])}"
                )

    if encountered_errors:
        retry_failed_records(output_path, records, args, client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
