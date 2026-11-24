"""Live check of the Exa /search response shape (spec Open verification 1).

Run (spends a little Exa credit, about $0.01):

    uv run --env-file .env python -m scripts.live.verify_exa

Makes ONE ``Exa.search`` call and saves the raw (key-redacted) API JSON, plus the SDK-parsed
view and a per-result field report, to ``docs/research/live/2026-11-24-exa.json``.
"""

import os
import sys
from collections.abc import Mapping
from typing import Literal

import requests
from exa_py import Exa

from scripts.live._common import (
    LIVE_DIR,
    JSONValue,
    load_secrets,
    redact,
    to_json,
    write_capture,
)

QUERY = "why do people procrastinate"
TIMEOUT_SECONDS = 60.0


class CapturingExa(Exa):
    """Exa client that keeps the raw JSON body of every response ``request`` returns.

    ``Exa.search`` parses the API's JSON into dataclasses and drops unknown fields, so the raw
    body is kept here to see exactly what the API sent (exa_py/api.py: ``search`` -> ``request``).
    """

    def __init__(self, api_key: str, timeout: float) -> None:
        super().__init__(api_key=api_key, timeout=timeout)
        self.raw_responses: list[dict[str, JSONValue]] = []
        self.sent_bodies: list[JSONValue] = []

    def request(
        self,
        endpoint: str,
        data: dict[str, JSONValue] | str | None = None,
        method: str = "POST",
        params: dict[str, JSONValue] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        extra_headers: Mapping[str, str | None] | None = None,
        extra_query: Mapping[str, object] | None = None,
        extra_body: Mapping[str, object] | None = None,
    ) -> dict[str, JSONValue] | requests.Response:
        self.sent_bodies.append(data if not isinstance(data, str) else None)
        result = super().request(
            endpoint,
            data,
            method,
            params,
            headers,
            timeout,
            extra_headers,
            extra_query,
            extra_body,
        )
        if isinstance(result, requests.Response):
            return result
        raw = to_json(result)
        if isinstance(raw, dict):
            self.raw_responses.append(raw)
        return result


def _fields_report(raw_results: list[JSONValue]) -> list[JSONValue]:
    report: list[JSONValue] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        present: list[JSONValue] = list(sorted(item.keys()))
        absent: list[JSONValue] = [
            key
            for key in ("title", "publishedDate", "author", "image", "favicon", "text")
            if item.get(key) is None
        ]
        report.append(
            {
                "url": item.get("url"),
                "present_keys": present,
                "none_or_missing": absent,
                "text_length": len(text) if isinstance(text, str) else None,
            }
        )
    return report


def main() -> int:
    api_key = os.environ.get("EXA_API_KEY", "")
    if not api_key:
        print("EXA_API_KEY is not set (run with `uv run --env-file .env ...`).", file=sys.stderr)
        return 1

    search_type: Literal["auto"] = "auto"
    client = CapturingExa(api_key=api_key, timeout=TIMEOUT_SECONDS)
    response = client.search(
        QUERY,
        type=search_type,
        num_results=5,
        contents={"text": {"max_characters": 20000}},
        timeout=TIMEOUT_SECONDS,
    )
    if not client.raw_responses:
        print("No raw JSON body was captured.", file=sys.stderr)
        return 1
    raw = client.raw_responses[0]
    raw_results_value = raw.get("results")
    raw_results = raw_results_value if isinstance(raw_results_value, list) else []
    report = _fields_report(raw_results)

    payload: JSONValue = {
        "query": QUERY,
        "request_body_sent": client.sent_bodies[0],
        "raw_response": raw,
        "sdk_parsed_response": to_json(response),
        "per_result_field_report": report,
    }
    path = write_capture("exa", redact(payload, load_secrets()), LIVE_DIR)

    text_lengths = [r.text and len(r.text) for r in response.results]
    print(f"Saved: {path}")
    print(f"Top-level raw keys: {sorted(raw.keys())}")
    print(f"resolved_search_type: {response.resolved_search_type}")
    print(f"cost_dollars: {to_json(response.cost_dollars)}")
    print(f"results: {len(response.results)}")
    print(f"per-result raw keys: {[r['present_keys'] for r in report if isinstance(r, dict)][:1]}")
    print(f"text is None: {sum(r.text is None for r in response.results)}")
    print(f"published_date missing: {sum(r.published_date is None for r in response.results)}")
    print(f"author missing: {sum(r.author is None for r in response.results)}")
    print(f"text lengths: {text_lengths}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
