"""The plain words a board job shows when its model call fails, shared by the script job and the
post draft job.

Most reasons are the same whatever the model was asked to write. Two name the thing written
("the script was longer than the model may write", "didn't fit the script form"), so each job
adds its own wording for ``truncated`` and ``schema`` on top of these.
"""

from core.llm.errors import ErrorKind

WENT_WRONG_REASON = "Something went wrong"

REASON_BY_MODEL_ERROR_ANY_JOB: dict[ErrorKind, str] = {
    "http": "The writing model's service didn't answer",
    "timeout": "The writing model took too long to answer",
    "provider_error": "The writing model's service had an error",
    "empty": "The writing model gave an empty answer",
    "credits": "OpenRouter is out of credits",
    "auth": "OpenRouter refused the key",
    "bad_request": "The writing model refused the request",
    "refusal": "The writing model refused to write it",
}
