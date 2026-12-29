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


ULA_KANAL_OPTIONS: tuple[FieldOption, ...] = (
    FieldOption(label="Loket Fisik", value="FISIK_LOKET"),
    FieldOption(label="Kurir", value="KURIR"),
    FieldOption(label="WhatsApp", value="WHATSAPP"),
    FieldOption(label="Lainnya", value="LAINNYA"),
)

ULA_KATEGORI_OPTIONS: tuple[FieldOption, ...] = (
    FieldOption(label="Eksternal (0001/L/YYYY)", value="EKSTERNAL"),
    FieldOption(label="Internal (0001/Unit/Bangda/YYYY)", value="INTERNAL"),
)

ULA_SIFAT_OPTIONS: tuple[FieldOption, ...] = (
    FieldOption(label="Biasa", value="BIASA"),
    FieldOption(label="Penting", value="PENTING"),
    FieldOption(label="Kilat", value="KILAT"),
    FieldOption(label="Rahasia", value="RAHASIA"),
)

ULA_UNIT_OPTIONS: tuple[FieldOption, ...] = (
    FieldOption(label="Ditjen Bina Bangda (Umum)", value="DITJEN_BINA_BANGDA"),
    FieldOption(label="Sekretariat Ditjen (Setditjen)", value="SETDITJEN"),
    FieldOption(label="Direktorat PEIPD", value="DIT_PEIPD"),
    FieldOption(label="Direktorat SUPD I", value="DIT_SUPD_I"),
    FieldOption(label="Direktorat SUPD II", value="DIT_SUPD_II"),
    FieldOption(label="Direktorat SUPD III", value="DIT_SUPD_III"),
    FieldOption(label="Direktorat SUPD IV", value="DIT_SUPD_IV"),
)


def _sanitize_text_default(prefill: dict[str, Any], key: str, max_len: int = 1000) -> str | None:
    val = prefill.get(key)
    if val is None:
        return None
    text = str(val).strip()
    if not text or text == "-" or text.startswith("(Belum terdeteksi"):
        return None
    return text[:max_len]


def _sanitize_option_default(
    prefill: dict[str, Any],
    key: str,
    options: tuple[FieldOption, ...],
    fallback: str | None = None,
) -> str | None:
    val = prefill.get(key)
    if val is not None:
        upper = str(val).strip().upper()
        valid_values = {opt.value for opt in options}
        if upper in valid_values:
            return upper
    return fallback


def _sanitize_multi_option_default(
    prefill: dict[str, Any],
    key: str,
    options: tuple[FieldOption, ...],
) -> list[str] | None:
    raw = prefill.get(key)
    if not isinstance(raw, list):
        return None
    valid_values = {opt.value for opt in options}
    cleaned = [str(item).strip().upper() for item in raw if str(item).strip().upper() in valid_values]
    return cleaned or None


def build_ula_intake_form(
    form_id: str = "ula_intake_form",
    prefill: dict[str, Any] | None = None,
) -> InteractiveFormContract:
    """Builder formulir input surat baru & verifikasi pratinjau OCR untuk Loket ULA."""
    data = prefill or {}
    return InteractiveFormContract(
        form_id=form_id,
        title="Registrasi Surat Masuk — Loket ULA Bangda",
        description=(
            "Periksa atau lengkapi metadata surat sebelum disimpan permanen ke buku register "
            "ULA dan diterbitkan nomor resinya."
        ),
        submit_label="Simpan ke Register ULA",
        cancel_label="Batal",
        fields=[
            FormFieldSchema(
                id="kanal_asal",
                type="segmented",
                label="Kanal Kedatangan",
                required=True,
                defaultValue=_sanitize_option_default(
                    data, "kanal_asal", ULA_KANAL_OPTIONS, fallback="FISIK_LOKET"
                ),
                options=list(ULA_KANAL_OPTIONS),
            ),
            FormFieldSchema(
                id="kategori_berkas",
                type="segmented",
                label="Kategori Berkas",
                required=True,
                defaultValue=_sanitize_option_default(
                    data, "kategori_berkas", ULA_KATEGORI_OPTIONS, fallback="EKSTERNAL"
                ),
                options=list(ULA_KATEGORI_OPTIONS),
            ),
            FormFieldSchema(
                id="pengirim",
                type="text",
                label="Instansi / Pejabat Pengirim",
                placeholder="Contoh: Bappeda Provinsi Jawa Barat",
                required=True,
                defaultValue=_sanitize_text_default(data, "pengirim", max_len=300),
                validation=FieldValidation(minLength=2, maxLength=300),
            ),
            FormFieldSchema(
                id="perihal",
                type="textarea",
                label="Perihal Surat",
                placeholder="Ringkasan pokok/perihal surat",
                required=True,
                defaultValue=_sanitize_text_default(data, "perihal", max_len=1000),
                validation=FieldValidation(minLength=3, maxLength=1000),
            ),
            FormFieldSchema(
                id="sifat_surat",
                type="segmented",
                label="Sifat Surat",
                required=True,
                defaultValue=_sanitize_option_default(
                    data, "sifat_surat", ULA_SIFAT_OPTIONS, fallback="BIASA"
                ),
                options=list(ULA_SIFAT_OPTIONS),
            ),
            FormFieldSchema(
                id="unit_tujuan",
                type="select",
                label="Unit Tujuan Utama (Bangda)",
                required=True,
                defaultValue=_sanitize_option_default(
                    data, "unit_tujuan", ULA_UNIT_OPTIONS, fallback="DITJEN_BINA_BANGDA"
                ),
                options=list(ULA_UNIT_OPTIONS),
            ),
            FormFieldSchema(
                id="unit_tujuan_list",
                type="checkbox",
                label="Unit Terkait / Multi-Unit (Opsional)",
                description="Centang apabila surat perlu didisposisikan ke lebih dari satu unit kerja.",
                required=False,
                defaultValue=_sanitize_multi_option_default(
                    data, "unit_tujuan_list", ULA_UNIT_OPTIONS
                ),
                options=list(ULA_UNIT_OPTIONS),
            ),
            FormFieldSchema(
                id="catatan_loket",
                type="textarea",
                label="Catatan Loket (Opsional)",
                placeholder="Nomor surat asli, kelengkapan lampiran, atau catatan petugas penerima",
                required=False,
                defaultValue=_sanitize_text_default(data, "catatan_loket", max_len=1000),
                validation=FieldValidation(maxLength=1000),
            ),
        ],
    )


def build_ula_koreksi_form(
    form_id: str = "ula_koreksi_form",
    prefill: dict[str, Any] | None = None,
) -> InteractiveFormContract:
    """Builder formulir koreksi metadata surat ULA pasca-registrasi (non-destruktif)."""
    data = prefill or {}
    return InteractiveFormContract(
        form_id=form_id,
        title="Koreksi Metadata Surat — Loket ULA Bangda",
        description=(
            "Perbarui metadata tiket intake secara non-destruktif tanpa mengubah transkripsi "
            "verbatim sumber."
        ),
        submit_label="Terapkan Koreksi",
        cancel_label="Batal",
        fields=[
            FormFieldSchema(
                id="intake_id",
                type="text",
                label="ID Tiket Intake / Nomor Resi",
                placeholder="Contoh: ULA-INTAKE-20261228-ABC123 atau 0001/L/2026",
                required=True,
                defaultValue=_sanitize_text_default(data, "intake_id", max_len=120),
                validation=FieldValidation(minLength=3, maxLength=120),
            ),
            FormFieldSchema(
                id="pengirim",
                type="text",
                label="Instansi / Pejabat Pengirim",
                required=False,
                defaultValue=_sanitize_text_default(data, "pengirim", max_len=300),
                validation=FieldValidation(maxLength=300),
            ),
            FormFieldSchema(
                id="perihal",
                type="textarea",
                label="Perihal Surat",
                required=False,
                defaultValue=_sanitize_text_default(data, "perihal", max_len=1000),
                validation=FieldValidation(maxLength=1000),
            ),
            FormFieldSchema(
                id="sifat_surat",
                type="segmented",
                label="Sifat Surat",
                required=False,
                defaultValue=_sanitize_option_default(
                    data, "sifat_surat", ULA_SIFAT_OPTIONS, fallback=None
                ),
                options=list(ULA_SIFAT_OPTIONS),
            ),
            FormFieldSchema(
                id="unit_tujuan",
                type="select",
                label="Unit Tujuan Utama (Bangda)",
                required=False,
                defaultValue=_sanitize_option_default(
                    data, "unit_tujuan", ULA_UNIT_OPTIONS, fallback=None
                ),
                options=list(ULA_UNIT_OPTIONS),
            ),
            FormFieldSchema(
                id="unit_tujuan_list",
                type="checkbox",
                label="Unit Terkait / Multi-Unit (Opsional)",
                required=False,
                defaultValue=_sanitize_multi_option_default(
                    data, "unit_tujuan_list", ULA_UNIT_OPTIONS
                ),
                options=list(ULA_UNIT_OPTIONS),
            ),
            FormFieldSchema(
                id="catatan_loket",
                type="textarea",
                label="Catatan Loket",
                required=False,
                defaultValue=_sanitize_text_default(data, "catatan_loket", max_len=1000),
                validation=FieldValidation(maxLength=1000),
            ),
            FormFieldSchema(
                id="alasan_koreksi",
                type="text",
                label="Alasan Koreksi",
                placeholder="Contoh: Penyesuaian unit tujuan sesuai disposisi pimpinan",
                required=True,
                defaultValue=_sanitize_text_default(data, "alasan_koreksi", max_len=300),
                validation=FieldValidation(minLength=3, maxLength=300),
            ),
        ],
    )
