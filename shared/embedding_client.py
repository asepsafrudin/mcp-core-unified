# shared/embedding_client.py
"""Klien tipis untuk API embedding Ollama.

Fase 0 hardening knowledge index (2026-12-03):
- Memakai endpoint modern ``/api/embed`` yang menerima daftar ``input`` sekaligus
  (batch) dan menangani pemotongan konteks secara internal.
- Fallback otomatis ke ``/api/embeddings`` (legacy) bila server Ollama lama tidak
  menyediakan ``/api/embed`` (HTTP 404).
- Timeout eksplisit dari ``config/ollama.yaml`` (``timeout_seconds``) agar
  pemanggilan tidak menggantung saat model belum termuat.
- Model dapat dioverride via env ``OLLAMA_EMBED_MODEL`` (mis. ``nomic-embed-text``
  untuk kualitas lebih tinggi, 768 dimensi).

Mengapa penting: endpoint legacy menolak input yang melebihi konteks model
(``all-minilm`` +-512 token, setara +-600-800 karakter) dengan HTTP 500
"the input length exceeds the context length". Chunker knowledge index memakai
1.000 karakter per chunk, sehingga jalur legacy membuat mayoritas chunk gagal
di-embed secara senyap.

Contoh pemakaian:
```python
from shared.embedding_client import get_embedding, get_embeddings
vector = get_embedding('Halo dunia')
vectors = get_embeddings(['chunk satu', 'chunk dua'])
```
"""
from __future__ import annotations

import logging
import os
from typing import Iterable, List, Optional, Sequence

import requests

from .config_loader import load_config

logger = logging.getLogger(__name__)

# Muat konfigurasi Ollama (mis. ``ollama_endpoint: http://localhost:11434``).
try:
    _ollama_cfg = load_config("ollama.yaml")
except (FileNotFoundError, OSError, ValueError):
    _ollama_cfg = {}

OLLAMA_ENDPOINT = str(
    os.environ.get("OLLAMA_ENDPOINT")
    or _ollama_cfg.get("ollama_endpoint", "http://localhost:11434")
).rstrip("/")

DEFAULT_EMBED_MODEL = str(
    os.environ.get("OLLAMA_EMBED_MODEL")
    or _ollama_cfg.get("default_model", "all-minilm")
)

DEFAULT_TIMEOUT = float(
    os.environ.get("OLLAMA_EMBED_TIMEOUT") or _ollama_cfg.get("timeout_seconds", 30)
)

# Ukuran sub-batch. Satu permintaan besar (mis. 200 chunk x 1.000 karakter) dapat
# melewati timeout server; dipecah agar setiap permintaan tetap singkat.
MAX_BATCH_SIZE = int(
    os.environ.get("OLLAMA_EMBED_BATCH_SIZE") or _ollama_cfg.get("embed_batch_size", 16)
)

_SESSION = requests.Session()

# Konfigurasi sidecar Rust `services/embedding-worker` (Proposal 43).
# Nonaktif secara default (opt-in via EMBEDDING_SIDECAR_ENABLED=true) dan
# otomatis fallback ke Ollama bila sidecar tidak tersedia.
SIDECAR_ENABLED = os.environ.get("EMBEDDING_SIDECAR_ENABLED", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
SIDECAR_ENDPOINT = str(
    os.environ.get("EMBEDDING_SIDECAR_URL") or "http://127.0.0.1:8114"
).rstrip("/")
SIDECAR_TIMEOUT = float(
    os.environ.get("EMBEDDING_SIDECAR_TIMEOUT") or DEFAULT_TIMEOUT
)
DEFAULT_RERANK_MODEL = str(
    os.environ.get("EMBEDDING_RERANK_MODEL") or "jina-reranker-v2-base-multilingual"
)

# Batas pemotongan bertahap bila satu chunk melebihi konteks model embedding.
TRUNCATE_STEPS: tuple[Optional[int], ...] = (None, 800, 600, 400)


def embedding_model() -> str:
    """Nama model embedding aktif (dapat dioverride ``OLLAMA_EMBED_MODEL``)."""
    return DEFAULT_EMBED_MODEL


def _as_text_list(texts: Iterable[str] | str) -> List[str]:
    if isinstance(texts, str):
        return [texts]
    return [item if isinstance(item, str) else str(item) for item in texts]


def _raise_if_error(payload: object) -> None:
    if isinstance(payload, dict) and payload.get("error"):
        raise ValueError(f"ollama_embed_error: {payload['error']}")


def _embed_batch_at(
    endpoint: str, texts: Sequence[str], model: str, timeout: float
) -> Optional[List[List[float]]]:
    """Coba ``/api/embed`` pada endpoint target. Kembalikan ``None`` bila 404."""
    response = _SESSION.post(
        f"{endpoint}/api/embed",
        json={"model": model, "input": list(texts)},
        timeout=timeout,
    )
    if response.status_code == 404:
        return None
    payload = response.json()
    _raise_if_error(payload)
    response.raise_for_status()
    vectors = [list(map(float, vec)) for vec in (payload.get("embeddings") or [])]
    if len(vectors) != len(texts):
        raise ValueError(
            f"ollama_embed_count_mismatch: diminta={len(texts)} diterima={len(vectors)}"
        )
    return vectors


def _embed_batch(
    texts: Sequence[str], model: str, timeout: float
) -> Optional[List[List[float]]]:
    """Coba ``/api/embed`` pada Ollama. Kembalikan ``None`` bila endpoint tidak tersedia."""
    return _embed_batch_at(OLLAMA_ENDPOINT, texts, model, timeout)


def _embed_single_legacy(text: str, model: str, timeout: float) -> List[float]:
    """Jalur legacy ``/api/embeddings`` untuk Ollama versi lama."""
    response = _SESSION.post(
        f"{OLLAMA_ENDPOINT}/api/embeddings",
        json={"model": model, "prompt": text},
        timeout=timeout,
    )
    payload = response.json()
    _raise_if_error(payload)
    response.raise_for_status()
    return [float(value) for value in (payload.get("embedding") or [])]


def _embed_ladder(text: str, call) -> List[float]:
    """Panggil ``call`` dengan pemotongan bertahap sampai berhasil."""
    last_error: Optional[Exception] = None
    for limit in TRUNCATE_STEPS:
        candidate = text if limit is None else text[:limit]
        if not candidate.strip():
            continue
        try:
            return call(candidate)
        except Exception as exc:  # noqa: BLE001 - coba batas berikutnya
            last_error = exc
    raise ValueError(f"ollama_embed_failed: {last_error}")


def _embed_via_embed_then_legacy(text: str, model: str, timeout: float) -> List[float]:
    """Coba `/api/embed` per teks, lalu legacy bila endpoint tidak tersedia."""
    vectors = _embed_batch([text], model, timeout)
    if vectors is not None and vectors and vectors[0]:
        return vectors[0]
    return _embed_single_legacy(text, model, timeout)


def _embed_one_safe(text: str, model: str, timeout: float) -> List[float]:
    """Embed satu teks dengan pemotongan bertahap bila konteks model terlampaui.

    Model kecil seperti ``all-minilm`` (512 token) dapat menolak chunk 1.000
    karakter yang padat token (markdown/kode) walau jumlah karakter tampak
    aman. Pemotongan bertahap menjaga indeksasi tetap berjalan tanpa
    meninggalkan chunk tanpa embedding secara senyap.
    """
    return _embed_ladder(
        text, lambda candidate: _embed_via_embed_then_legacy(candidate, model, timeout)
    )


def _embed_legacy_safe(text: str, model: str, timeout: float) -> List[float]:
    """Varian khusus server tanpa `/api/embed` (hindari probe 404 berulang)."""
    return _embed_ladder(
        text, lambda candidate: _embed_single_legacy(candidate, model, timeout)
    )


def get_embeddings(
    texts: Iterable[str] | str, model: Optional[str] = None
) -> List[List[float]]:
    """Hitung embedding untuk banyak teks secara sub-batch.

    Teks dipecah menjadi kelompok ``MAX_BATCH_SIZE`` agar satu permintaan tidak
    melewati timeout server. Bila satu kelompok ditolak (mis. satu chunk
    melebihi konteks model), hanya kelompok itu yang diulang per teks dengan
    pemotongan bertahap.
    """
    batch = _as_text_list(texts)
    if not batch:
        return []
    chosen = model or DEFAULT_EMBED_MODEL

    vectors: List[List[float]] = []
    for offset in range(0, len(batch), MAX_BATCH_SIZE):
        window = batch[offset:offset + MAX_BATCH_SIZE]
        if SIDECAR_ENABLED:
            try:
                sidecar_part = _embed_batch_at(
                    SIDECAR_ENDPOINT, window, chosen, SIDECAR_TIMEOUT
                )
                if sidecar_part is not None:
                    vectors.extend(sidecar_part)
                    continue
            except Exception as exc:  # noqa: BLE001 - fallback otomatis ke Ollama
                logger.warning(
                    "embedding_sidecar_fallback: model=%s size=%d error=%s",
                    chosen,
                    len(window),
                    str(exc),
                )
        try:
            part = _embed_batch(window, chosen, DEFAULT_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - fallback per teks untuk kelompok ini
            logger.warning(
                "embedding_batch_rejected: size=%d error=%s", len(window), str(exc)
            )
            vectors.extend(_embed_one_safe(text, chosen, DEFAULT_TIMEOUT) for text in window)
            continue
        if part is None:
            # HTTP 404: server Ollama lama -> kelompok ini lewat endpoint legacy.
            vectors.extend(_embed_legacy_safe(text, chosen, DEFAULT_TIMEOUT) for text in window)
        else:
            vectors.extend(part)
    return vectors


def get_embedding(text: str, model: Optional[str] = None) -> List[float]:
    """Hitung embedding satu teks (kompatibel dengan pemanggil lama)."""
    vectors = get_embeddings([text], model=model)
    return vectors[0] if vectors else []


def rerank_documents(
    query: str,
    documents: Sequence[str],
    top_n: Optional[int] = None,
    model: Optional[str] = None,
    return_documents: bool = False,
    fallback_on_error: bool = True,
) -> List[dict]:
    """Susun ulang dokumen kandidat memakai cross-encoder ``/v1/rerank`` pada sidecar.

    Jika sidecar tidak aktif/gagal dan ``fallback_on_error=True``, mengembalikan urutan
    awal dokumen tanpa melempar pengecualian agar alur pencarian tetap tangguh.
    """
    docs = [d if isinstance(d, str) else str(d) for d in documents]
    if not docs:
        return []

    limit = len(docs) if top_n is None else max(0, min(int(top_n), len(docs)))
    fallback_items = [
        {
            "index": idx,
            "relevance_score": 0.0,
            **({"document": docs[idx]} if return_documents else {}),
        }
        for idx in range(limit)
    ]

    if not SIDECAR_ENABLED:
        return fallback_items

    chosen = model or DEFAULT_RERANK_MODEL
    payload = {
        "model": chosen,
        "query": query,
        "documents": docs,
        "return_documents": return_documents,
    }
    if top_n is not None:
        payload["top_n"] = int(top_n)

    try:
        response = _SESSION.post(
            f"{SIDECAR_ENDPOINT}/v1/rerank",
            json=payload,
            timeout=SIDECAR_TIMEOUT,
        )
        body = response.json()
        _raise_if_error(body)
        response.raise_for_status()
        results = body.get("results")
        if not isinstance(results, list):
            raise ValueError("sidecar_rerank_invalid_results")
        return results
    except Exception as exc:  # noqa: BLE001
        if not fallback_on_error:
            raise
        logger.warning(
            "rerank_sidecar_fallback: model=%s docs=%d error=%s",
            chosen,
            len(docs),
            str(exc),
        )
        return fallback_items
