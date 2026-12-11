"""Plain words for why an Opus call failed, for the owner. Raw provider messages stay in logs."""

from simone.llm.errors import ErrorKind

__all__ = ["plain_reason_for_opus_failure"]

_REASONS: dict[ErrorKind, str] = {
    "truncated": "Opus's answer was cut off",
    "timeout": "Opus took too long to answer",
    "credits": "OpenRouter is out of credit",
    "auth": "OpenRouter refused the API key",
    "refusal": "Opus refused to answer",
    "empty": "Opus gave an empty answer",
    "schema": "Opus's answer wasn't in the expected shape",
    "bad_request": "OpenRouter refused the request",
    "provider_error": "Opus's provider had an error",
    "http": "Opus couldn't be reached",
}


def plain_reason_for_opus_failure(kind: ErrorKind) -> str:
    return _REASONS[kind]
