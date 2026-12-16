"""The post draft form: title first, then description, closed to extra fields."""

import pytest
from pydantic import ValidationError

from agents.publisher.post_draft_form import PostDraftForm


def test_the_form_asks_for_the_title_then_the_description() -> None:
    schema = PostDraftForm.model_json_schema()
    assert list(schema["properties"]) == ["title", "description"]
    assert schema["required"] == ["title", "description"]
    assert schema["additionalProperties"] is False


def test_a_draft_with_both_fields_is_read() -> None:
    draft = PostDraftForm.model_validate_json('{"title": "T", "description": "D"}')
    assert (draft.title, draft.description) == ("T", "D")


def test_a_draft_missing_a_field_or_with_an_extra_one_is_refused() -> None:
    with pytest.raises(ValidationError):
        PostDraftForm.model_validate_json('{"title": "T"}')
    with pytest.raises(ValidationError):
        PostDraftForm.model_validate_json('{"title": "T", "description": "D", "tags": "x"}')
