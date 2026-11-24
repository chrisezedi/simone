"""Live check that a Langfuse-traced OpenRouter call records model, usage and cost
(spec Open verification 4 and part of 6; research Addendum A.6).

Run (spends a fraction of a cent on one tiny OpenRouter call; needs Broadcast OFF in OpenRouter):

    uv run --env-file .env python -m scripts.live.verify_langfuse

Makes one chat call through the ``langfuse.openai`` wrapper (named ``verify-llm-call``) inside a
root observation, flushes, then polls the Langfuse observations v2 API for up to ~60 s and saves
the stored observations (redacted) to ``docs/research/live/2026-11-24-langfuse.json``.
"""

import os
import sys
import time

import openai
from langfuse import Langfuse
from langfuse.api.core.api_error import ApiError

# langfuse.openai has no client class of its own: importing it patches openai's Completions/
# Responses/Embeddings methods in place and re-exports openai.OpenAI (hence attr-defined).
from langfuse.openai import OpenAI  # type: ignore[attr-defined]

from scripts.live._common import (
    LIVE_DIR,
    JSONValue,
    load_secrets,
    redact,
    to_json,
    write_capture,
)

BASE_URL = "https://openrouter.ai/api/v1"
# Cheapest generator slug (research section 3.4: gpt-6-luna is $0.10 / $0.50 per 1M tokens).
MODEL = "openai/gpt-6-luna"
PROVIDER_PREF: dict[str, JSONValue] = {
    "order": ["openai"],
    "allow_fallbacks": False,
    "require_parameters": True,
}
POLL_SECONDS = 60
POLL_INTERVAL = 5
FIELDS = "core,basic,time,io,metadata,model,usage,metrics,trace_context"
ROOT_NAME = "verify-langfuse-root"
GENERATION_NAME = "verify-llm-call"


def _poll(langfuse: Langfuse, trace_id: str) -> tuple[list[JSONValue], str | None]:
    """Poll observations v2 until the generation and root both appear (or time runs out)."""
    deadline = time.monotonic() + POLL_SECONDS
    observations: list[JSONValue] = []
    last_error: str | None = None
    while True:
        try:
            result = langfuse.api.observations.get_many(trace_id=trace_id, fields=FIELDS, limit=50)
            last_error = None
            observations = [to_json(item) for item in result.data]
            types = {o.get("type") for o in observations if isinstance(o, dict)}
            if "GENERATION" in types and "SPAN" in types:
                return observations, last_error
        except ApiError as exc:
            last_error = f"{type(exc).__name__}: status={exc.status_code} body={exc.body}"
        if time.monotonic() >= deadline:
            return observations, last_error
        time.sleep(POLL_INTERVAL)


def main() -> int:
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        print("OPENROUTER_API_KEY is not set (use `uv run --env-file .env ...`).", file=sys.stderr)
        return 1

    # Reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL from the environment.
    langfuse = Langfuse()
    if not langfuse.auth_check():
        print("Langfuse auth check failed (keys or LANGFUSE_BASE_URL wrong).", file=sys.stderr)
        return 1

    client = OpenAI(base_url=BASE_URL, api_key=api_key, max_retries=0, timeout=90.0)
    call_error: str | None = None
    completion_json: JSONValue = None
    with langfuse.start_as_current_observation(
        name=ROOT_NAME, as_type="span", input={"task": "say hello in three words"}
    ) as root:
        trace_id = root.trace_id
        try:
            # `name` is consumed by the langfuse wrapper (not part of the openai stub signature).
            completion = client.chat.completions.create(  # type: ignore[call-overload]
                name=GENERATION_NAME,
                model=MODEL,
                messages=[{"role": "user", "content": "Say hello in exactly three words."}],
                reasoning_effort="low",
                max_completion_tokens=500,
                extra_body={"provider": PROVIDER_PREF},
                timeout=90.0,
            )
            completion_json = to_json(completion)
            root.update(output={"reply": completion.choices[0].message.content})
        except openai.OpenAIError as exc:
            call_error = f"{type(exc).__name__}: {exc}"
            root.update(output={"error": call_error})
    langfuse.flush()

    observations, poll_error = _poll(langfuse, trace_id)
    langfuse.shutdown()

    payload: JSONValue = {
        "trace_id": trace_id,
        "model_requested": MODEL,
        "call_error": call_error,
        "openrouter_completion_as_seen_by_sdk": completion_json,
        "poll_error": poll_error,
        "stored_observations": observations,
    }
    path = write_capture("langfuse", redact(payload, load_secrets()), LIVE_DIR)

    print(f"Saved: {path}")
    print(f"trace_id: {trace_id}")
    if call_error:
        print(f"OpenRouter call failed: {call_error}")
    if poll_error:
        print(f"Last poll error: {poll_error}")
    print(f"observations found: {len(observations)}")
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        print(f"--- {obs.get('type')} name={obs.get('name')}")
        print(f"  input: {obs.get('input')}")
        print(f"  output: {obs.get('output')}")
        if obs.get("type") == "GENERATION":
            print(f"  model: {obs.get('model')}")
            print(f"  usage_details: {obs.get('usageDetails')}")
            print(f"  cost_details: {obs.get('costDetails')}")
            print(f"  total_cost: {obs.get('totalCost')}")
    if not any(isinstance(o, dict) and o.get("type") == "GENERATION" for o in observations):
        print("No generation appeared within the polling window.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
