"""Helper Pydantic kontrak InteractiveForm v1.0 untuk server MCP Satria/LibreChat."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

FORM_CONTRACT_VERSION = "1.0"
MAX_CONTRACT_BYTES = 65_536
MAX_FIELDS = 30
MAX_OPTIONS = 100
MAX_REGEX_LENGTH = 256
FORBIDDEN_FIELD_IDS = frozenset({"__proto__", "constructor", "prototype"})

FieldType = Literal[
    "text",
    "textarea",
    "number",
    "date",
    "radio",
    "checkbox",
    "select",
    "segmented",
]

_OPTION_REQUIRED_TYPES = frozenset({"radio", "checkbox", "select", "segmented"})
_JSON_FENCE_RE = re.compile(r"```json\s*([\s\S]*?)```", re.IGNORECASE)


class FieldOption(BaseModel):
    """Opsi pilihan untuk field radio, checkbox, select, atau segmented."""

    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    disabled: bool | None = None


class FieldValidation(BaseModel):
    """Aturan validasi deterministik sisi klien untuk satu field."""

    minLength: int | None = Field(default=None, ge=0, le=10_000)
    maxLength: int | None = Field(default=None, ge=1, le=10_000)
    min: float | str | None = None
    max: float | str | None = None
    pattern: str | None = Field(default=None, max_length=MAX_REGEX_LENGTH)
    patternMessage: str | None = Field(default=None, max_length=300)

    @field_validator("pattern")
    @classmethod
    def _validate_regex(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"Pola regex tidak valid: {exc}") from exc
        return value


class FormFieldSchema(BaseModel):
    """Definisi skema satu field pada InteractiveForm v1.0."""

    id: str = Field(min_length=1, max_length=100)
    type: FieldType
    label: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=1000)
    placeholder: str | None = Field(default=None, max_length=300)
    required: bool | None = None
    defaultValue: str | float | list[str] | None = None
    options: list[FieldOption] | None = Field(default=None, max_length=MAX_OPTIONS)
    validation: FieldValidation | None = None

    @field_validator("id")
    @classmethod
    def _validate_field_id(cls, value: str) -> str:
        if value in FORBIDDEN_FIELD_IDS:
            raise ValueError(f"ID field '{value}' tidak diizinkan.")
        return value

    @model_validator(mode="after")
    def _validate_options_requirement(self) -> FormFieldSchema:
        if self.type in _OPTION_REQUIRED_TYPES and (not self.options or len(self.options) == 0):
            raise ValueError(
                f"Field '{self.id}' bertipe '{self.type}' wajib memiliki minimal 1 opsi."
            )
        return self


class InteractiveFormContract(BaseModel):
    """Kontrak lengkap InteractiveForm v1.0 yang kompatibel dengan LibreChat UI."""

    version: str = FORM_CONTRACT_VERSION
    form_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=2000)
    submit_label: str | None = Field(default=None, min_length=1, max_length=80)
    cancel_label: str | None = Field(default=None, min_length=1, max_length=80)
    fields: list[FormFieldSchema] = Field(min_length=1, max_length=MAX_FIELDS)

    @model_validator(mode="after")
    def _validate_unique_ids_and_size(self) -> InteractiveFormContract:
        seen: set[str] = set()
        for field in self.fields:
            if field.id in seen:
                raise ValueError(f"ID field duplikat: '{field.id}'.")
            seen.add(field.id)

        serialized = self.model_dump_json(exclude_none=True)
        if len(serialized) > MAX_CONTRACT_BYTES:
            raise ValueError(
                f"Ukuran kontrak ({len(serialized)} karakter) melebihi batas {MAX_CONTRACT_BYTES}."
            )
        return self

    def to_json_str(self) -> str:
        """Serialisasi kontrak ke JSON ringkas tanpa field bernilai None."""
        return self.model_dump_json(exclude_none=True)


def build_nota_dinas_parameter_form(form_id: str = "nota_dinas_params") -> InteractiveFormContract:
    """Contoh builder form parameter Nota Dinas untuk pilot mcp-office."""
    return InteractiveFormContract(
        form_id=form_id,
        title="Parameter Nota Dinas",
        description="Lengkapi metadata pokok Nota Dinas sebelum penyusunan draf.",
        submit_label="Susun Nota Dinas",
        cancel_label="Batal",
        fields=[
            FormFieldSchema(
                id="kepada",
                type="text",
                label="Kepada Yth.",
                placeholder="Contoh: Direktur Jenderal Bina Pembangunan Daerah",
                required=True,
                validation=FieldValidation(minLength=3, maxLength=200),
            ),
            FormFieldSchema(
                id="dari",
                type="text",
                label="Dari",
                placeholder="Contoh: Sekretaris Ditjen Bina Bangda",
                required=True,
            ),
            FormFieldSchema(
                id="tanggal",
                type="date",
                label="Tanggal Nota Dinas",
                required=True,
            ),
            FormFieldSchema(
                id="sifat",
                type="segmented",
                label="Sifat Naskah",
                defaultValue="biasa",
                required=True,
                options=[
                    FieldOption(label="Biasa", value="biasa"),
                    FieldOption(label="Segera", value="segera"),
                    FieldOption(label="Sangat Segera", value="sangat_segera"),
                ],
            ),
            FormFieldSchema(
                id="rujukan_surat",
                type="text",
                label="Nomor / Sumber Surat Rujukan (Opsional)",
                description="Jika diisi atau ada PDF terlampir, Agent akan menelusuri/mengekstrak isinya sebagai konteks.",
                placeholder="Contoh: 000.7.2.2/01044/Bappeda/2025 tanggal 4 Juni 2025",
                required=False,
                validation=FieldValidation(maxLength=300),
            ),
            FormFieldSchema(
                id="hal",
                type="textarea",
                label="Hal / Pokok Masalah",
                placeholder="Ringkasan pokok isi Nota Dinas",
                required=True,
                validation=FieldValidation(minLength=5, maxLength=1000),
            ),
        ],
    )


def parse_interactive_form_submission(message_text: str) -> dict[str, Any] | None:
    """Ekstrak payload Dual-Envelope `interactive_form_submission` dari pesan pengguna."""
    if not message_text or "interactive_form_submission" not in message_text:
        return None
    for match in _JSON_FENCE_RE.finditer(message_text):
        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("type") == "interactive_form_submission":
            return payload
    return None
