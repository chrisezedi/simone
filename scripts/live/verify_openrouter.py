"""Live check of OpenRouter model slugs, provider support and structured-output calls
(spec Open verification 2 and part of 6).

Run (spends a few cents of OpenRouter credit: two tiny chat calls):

    uv run --env-file .env python -m scripts.live.verify_openrouter

Part A: public GETs (no key sent) on /api/v1/models, /api/v1/embeddings/models and
        /api/v1/models/{author}/{slug}/endpoints. Only the matched entries are saved.
Part B: one Chat Completions call per generator slug through the official ``openai`` SDK with a
        strict json_schema response_format derived from a tiny Pydantic model, pinned provider.
Raw redacted output goes to ``docs/research/live/2026-11-24-openrouter.json``.

The plain GETs use ``httpx`` (0.28.1, installed in .venv as a dependency of langfuse).
"""

import json
import os
import sys

import httpx
import openai
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

from scripts.live._common import (
    LIVE_DIR,
    JSONValue,
    load_secrets,
    redact,
    to_json,
    write_capture,
)

BASE_URL = "https://openrouter.ai/api/v1"
GENERATOR_SLUGS = ("openai/gpt-6-luna", "openai/gpt-6.2-sol")
CHAT_SLUGS = (*GENERATOR_SLUGS, "anthropic/claude-sonnet-4.6")
EMBEDDING_SLUG = "openai/text-embedding-3-small"
TIMEOUT_SECONDS = 90.0
PREFERRED_PROVIDER = "openai"


# mypy's disallow_any_explicit flags every pydantic BaseModel subclass (BaseModel's metaclass
# is typed with Any); this is not our code's Any, so it is ignored on the class line only.
class Probe(BaseModel):
    """Tiny schema: a string plus a bounded list, to see whether bounds are enforced."""

    label: str
    items: list[str] = Field(min_length=2, max_length=3)


def _get_json(path: str) -> dict[str, JSONValue]:
    response = httpx.get(f"{BASE_URL}{path}", timeout=30.0)
    response.raise_for_status()
    value = to_json(response.json())
    if not isinstance(value, dict):
        raise TypeError(f"{path} did not return a JSON object")
    return value


def _entries(body: dict[str, JSONValue]) -> list[dict[str, JSONValue]]:
    data = body.get("data")
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _str_list(value: JSONValue) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def check_catalog() -> tuple[dict[str, JSONValue], dict[str, bool]]:
    models = _entries(_get_json("/models"))
    embedding_models = _entries(_get_json("/embeddings/models"))
    found: dict[str, bool] = {}
    matched: dict[str, JSONValue] = {}
    for slug in (*CHAT_SLUGS, EMBEDDING_SLUG):
        in_models = [m for m in models if m.get("id") == slug]
        in_embeddings = [m for m in embedding_models if m.get("id") == slug]
        found[slug] = bool(in_models or in_embeddings)
        entries: dict[str, JSONValue] = {
            "in_models_list": bool(in_models),
            "in_embeddings_models_list": bool(in_embeddings),
            "models_entry": in_models[0] if in_models else None,
            "embeddings_entry": in_embeddings[0] if in_embeddings else None,
        }
        matched[slug] = entries
    return matched, found


def check_endpoints(slug: str) -> dict[str, JSONValue]:
    """Providers serving a model and whether each lists structured output support."""
    body = _get_json(f"/models/{slug}/endpoints")
    data = body.get("data")
    raw_endpoints = data.get("endpoints") if isinstance(data, dict) else None
    providers: list[JSONValue] = []
    for endpoint in raw_endpoints if isinstance(raw_endpoints, list) else []:
        if not isinstance(endpoint, dict):
            continue
        params = _str_list(endpoint.get("supported_parameters"))
        providers.append(
            {
                "provider_name": endpoint.get("provider_name"),
                "tag": endpoint.get("tag"),
                "structured_outputs": "structured_outputs" in params,
                "response_format": "response_format" in params,
                "reasoning_effort": "reasoning_effort" in params,
                "supported_parameters": list[JSONValue](params),
                "status": endpoint.get("status"),
            }
        )
    return {"raw": body, "providers": providers}


def pick_provider(providers: list[JSONValue]) -> str | None:
    """Prefer the 'openai' tag if it lists structured outputs, else the first that does."""
    capable = [p for p in providers if isinstance(p, dict) and p.get("structured_outputs") is True]
    for p in capable:
        if p.get("tag") == PREFERRED_PROVIDER:
            return PREFERRED_PROVIDER
    for p in capable:
        tag = p.get("tag")
        if isinstance(tag, str):
            return tag
    return None


def call_generator(client: OpenAI, slug: str, provider: str) -> dict[str, JSONValue]:
    provider_pref: dict[str, JSONValue] = {
        "order": [provider],
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    record: dict[str, JSONValue] = {"slug": slug, "provider_pref": provider_pref}
    try:
        raw = client.chat.completions.with_raw_response.parse(
            model=slug,
            messages=[
                {
                    "role": "user",
                    "content": "Give a one-word label and between 2 and 3 fruit names.",
                }
            ],
            response_format=Probe,
            reasoning_effort="low",
            max_completion_tokens=2000,
            extra_body={"provider": provider_pref},
            timeout=TIMEOUT_SECONDS,
        )
    except openai.APIStatusError as exc:
        record["error"] = {
            "type": type(exc).__name__,
            "status_code": exc.status_code,
            "body": to_json(exc.body),
            "message": str(exc),
        }
        return record
    except openai.APIConnectionError as exc:
        record["error"] = {"type": type(exc).__name__, "message": str(exc)}
        return record

    http_response = raw.http_response
    sent_body = to_json(json.loads(http_response.request.content))
    response_json = to_json(http_response.json())
    record["http_status"] = http_response.status_code
    record["request_body_sent"] = sent_body
    record["raw_response"] = response_json
    try:
        parsed = raw.parse()
        record["sdk_parse_ok"] = True
        record["sdk_parsed_message"] = to_json(parsed.choices[0].message.parsed)
    except (openai.OpenAIError, ValidationError, IndexError) as exc:
        record["sdk_parse_ok"] = False
        record["sdk_parse_error"] = f"{type(exc).__name__}: {exc}"
    record["analysis"] = analyse(sent_body, response_json)
    return record


def analyse(sent_body: JSONValue, response: JSONValue) -> dict[str, JSONValue]:
    analysis: dict[str, JSONValue] = {}
    schema_text = (
        json.dumps(sent_body.get("response_format")) if isinstance(sent_body, dict) else ""
    )
    analysis["schema_sent_has_minItems"] = "minItems" in schema_text
    analysis["schema_sent_has_maxItems"] = "maxItems" in schema_text
    if not isinstance(response, dict):
        return analysis
    analysis["returned_model"] = response.get("model")
    analysis["usage"] = response.get("usage")
    choices = response.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict):
        analysis["no_choices"] = True
        analysis["top_level_error"] = response.get("error")
        return analysis
    analysis["finish_reason"] = choice.get("finish_reason")
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    analysis["content"] = content
    if isinstance(content, str):
        try:
            probe = Probe.model_validate_json(content)
        except ValidationError as exc:
            analysis["validated"] = False
            analysis["validation_error"] = str(exc)
            try:
                loaded = to_json(json.loads(content))
            except json.JSONDecodeError:
                loaded = None
            items = loaded.get("items") if isinstance(loaded, dict) else None
            analysis["items_length"] = len(items) if isinstance(items, list) else None
        else:
            analysis["validated"] = True
            analysis["items_length"] = len(probe.items)
            analysis["bounds_respected"] = 2 <= len(probe.items) <= 3
    return analysis


def call_each_generator(
    client: OpenAI, endpoint_reports: dict[str, dict[str, JSONValue]]
) -> dict[str, JSONValue]:
    """Call each generator model once, through the first provider that lists structured outputs."""
    calls: dict[str, JSONValue] = {}
    for slug in GENERATOR_SLUGS:
        report = endpoint_reports.get(slug)
        providers = report["providers"] if report else []
        provider = pick_provider(providers if isinstance(providers, list) else [])
        if provider is None:
            calls[slug] = {"skipped": "no provider lists structured_outputs (or slug missing)"}
            continue
        calls[slug] = call_generator(client, slug, provider)
    return calls


def print_providers_of_each_model(endpoint_reports: dict[str, dict[str, JSONValue]]) -> None:
    """Print which providers each model has and what each supports."""
    for slug, report in endpoint_reports.items():
        print(f"providers for {slug}:")
        providers = report["providers"]
        for provider in providers if isinstance(providers, list) else []:
            if isinstance(provider, dict):
                print(
                    f"  {provider['tag']}: structured_outputs={provider['structured_outputs']} "
                    f"response_format={provider['response_format']}"
                )


def print_analysis_of_one_call(analysis: dict[str, JSONValue]) -> None:
    """Print the cost, finish reason and schema checks found in one generator call."""
    usage = analysis.get("usage")
    cost = usage.get("cost") if isinstance(usage, dict) else None
    print(f"  returned model: {analysis.get('returned_model')}")
    print(f"  usage: {usage}")
    print(f"  cost: {cost}")
    print(f"  finish_reason: {analysis.get('finish_reason')}")
    print(
        f"  validated: {analysis.get('validated')} "
        f"bounds_respected: {analysis.get('bounds_respected')}"
    )
    print(
        f"  schema sent minItems={analysis['schema_sent_has_minItems']} "
        f"maxItems={analysis['schema_sent_has_maxItems']}"
    )


def print_generator_calls(calls: dict[str, JSONValue]) -> None:
    """Print what happened in each generator call."""
    for slug, call in calls.items():
        print(f"--- {slug}")
        if not isinstance(call, dict):
            continue
        if "error" in call or "skipped" in call:
            print(f"  {call.get('error') or call.get('skipped')}")
            continue
        analysis = call.get("analysis")
        if isinstance(analysis, dict):
            print_analysis_of_one_call(analysis)
        print(f"  sdk parse ok: {call.get('sdk_parse_ok')}")


def main() -> int:
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        print("OPENROUTER_API_KEY is not set (use `uv run --env-file .env ...`).", file=sys.stderr)
        return 1

    matched, found = check_catalog()
    endpoint_reports: dict[str, dict[str, JSONValue]] = {
        slug: check_endpoints(slug) for slug in CHAT_SLUGS if found[slug]
    }
    endpoints_json: dict[str, JSONValue] = {s: r for s, r in endpoint_reports.items()}

    # api_key is passed explicitly so the SDK never falls back to OPENAI_API_KEY.
    client = OpenAI(base_url=BASE_URL, api_key=api_key, max_retries=0, timeout=TIMEOUT_SECONDS)
    calls = call_each_generator(client, endpoint_reports)

    payload: JSONValue = {
        "slugs_found": {slug: ok for slug, ok in found.items()},
        "matched_catalog_entries": matched,
        "endpoints_by_model": endpoints_json,
        "generator_calls": calls,
    }
    path = write_capture("openrouter", redact(payload, load_secrets()), LIVE_DIR)

    print(f"Saved: {path}")
    for slug, ok in found.items():
        print(f"slug {slug}: {'FOUND' if ok else 'MISSING'}")
    print_providers_of_each_model(endpoint_reports)
    print_generator_calls(calls)
    return 0


if __name__ == "__main__":
    sys.exit(main())
