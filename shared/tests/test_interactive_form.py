"""Unit tests untuk shared.interactive_form."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from shared.interactive_form import (
    FieldOption,
    FieldValidation,
    FormFieldSchema,
    InteractiveFormContract,
    build_nota_dinas_parameter_form,
    parse_interactive_form_submission,
)


def test_build_nota_dinas_parameter_form_valid() -> None:
    contract = build_nota_dinas_parameter_form()
    data = json.loads(contract.to_json_str())
    assert data["version"] == "1.0"
    assert data["form_id"] == "nota_dinas_params"
    assert len(data["fields"]) == 6


def test_rejects_forbidden_field_id() -> None:
    with pytest.raises(ValidationError):
        InteractiveFormContract(
            form_id="bad_form",
            title="Bad",
            fields=[FormFieldSchema(id="__proto__", type="text", label="Bad")],
        )


def test_rejects_duplicate_field_id() -> None:
    with pytest.raises(ValidationError):
        InteractiveFormContract(
            form_id="dup_form",
            title="Dup",
            fields=[
                FormFieldSchema(id="nama", type="text", label="Nama 1"),
                FormFieldSchema(id="nama", type="text", label="Nama 2"),
            ],
        )


def test_rejects_invalid_regex_pattern() -> None:
    with pytest.raises(ValidationError):
        FormFieldSchema(
            id="kode",
            type="text",
            label="Kode",
            validation=FieldValidation(pattern="[unclosed"),
        )


def test_requires_options_for_choice_fields() -> None:
    with pytest.raises(ValidationError):
        FormFieldSchema(id="pilih", type="radio", label="Pilih")

    valid = FormFieldSchema(
        id="pilih",
        type="select",
        label="Pilih",
        options=[FieldOption(label="A", value="a")],
    )
    assert valid.type == "select"


def test_parse_interactive_form_submission() -> None:
    msg = (
        "**Parameter Nota Dinas**\n"
        "- **Kepada Yth.**: Dirjen Bangda\n\n"
        "```json\n"
        '{"type":"interactive_form_submission","version":"1.0","form_id":"nota_dinas_params",'
        '"tool_call_id":"tc-1","submitted_at":"2026-12-22T04:00:00Z","answers":{"kepada":"Dirjen Bangda"}}\n'
        "```"
    )
    parsed = parse_interactive_form_submission(msg)
    assert parsed is not None
    assert parsed["form_id"] == "nota_dinas_params"
    assert parsed["answers"]["kepada"] == "Dirjen Bangda"
