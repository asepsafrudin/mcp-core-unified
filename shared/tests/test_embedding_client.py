"""Unit tests for shared.embedding_client (kontrak Fase 0, 2026-12-03).

Kontrak baru: endpoint modern `/api/embed` dengan `input` (batch), fallback ke
`/api/embeddings` legacy hanya bila `/api/embed` tidak tersedia (HTTP 404).
"""

from unittest.mock import MagicMock, patch

import pytest

from shared import embedding_client
from shared.embedding_client import (
    DEFAULT_EMBED_MODEL,
    OLLAMA_ENDPOINT,
    get_embedding,
    get_embeddings,
)


def _response(payload, status_code=200, raise_error=None):
    mock_response = MagicMock()
    mock_response.status_code = status_code
    mock_response.json.return_value = payload
    mock_response.raise_for_status.side_effect = raise_error
    return mock_response


class TestEmbeddingClient:
    """Test cases for embedding_client.py"""

    def test_get_embedding_success(self):
        """Satu teks dikirim sebagai batch `input` ke /api/embed."""
        mock_response = _response({"embeddings": [[0.1, 0.2, 0.3]]})

        with patch.object(embedding_client._SESSION, "post", return_value=mock_response) as mock_post:
            result = get_embedding("Hello world")

        assert result == [0.1, 0.2, 0.3]
        mock_post.assert_called_once()
        url = mock_post.call_args[0][0]
        payload = mock_post.call_args[1]["json"]
        assert url == f"{OLLAMA_ENDPOINT}/api/embed"
        assert payload["input"] == ["Hello world"]
        assert payload["model"] == DEFAULT_EMBED_MODEL
        assert mock_post.call_args[1]["timeout"] == embedding_client.DEFAULT_TIMEOUT

    def test_get_embeddings_batch_dalam_satu_permintaan(self):
        """Banyak teks dikirim sekali jalan."""
        mock_response = _response({"embeddings": [[1.0], [2.0]]})

        with patch.object(embedding_client._SESSION, "post", return_value=mock_response) as mock_post:
            result = get_embeddings(["satu", "dua"])

        assert result == [[1.0], [2.0]]
        assert mock_post.call_count == 1
        assert mock_post.call_args[1]["json"]["input"] == ["satu", "dua"]

    def test_get_embeddings_dipecah_menjadi_sub_batch(self, monkeypatch):
        """Teks dipecah per MAX_BATCH_SIZE agar tidak kena timeout server."""
        ukuran: list[int] = []

        def fake_batch(texts, model, timeout):
            ukuran.append(len(texts))
            return [[float(i)] for i in range(len(texts))]

        monkeypatch.setattr(embedding_client, "_embed_batch", fake_batch)
        monkeypatch.setattr(embedding_client, "MAX_BATCH_SIZE", 16)

        vectors = get_embeddings([f"teks-{i}" for i in range(40)])

        assert ukuran == [16, 16, 8]
        assert len(vectors) == 40

    def test_get_embeddings_sub_batch_gagal_hanya_kelompok_itu(self, monkeypatch):
        """Kegagalan satu sub-batch tidak menggagalkan kelompok lain."""
        def fake_batch(texts, model, timeout):
            if texts[0] == "rusak":
                raise ValueError("ollama_embed_error: boom")
            return [[1.0] for _ in texts]

        monkeypatch.setattr(embedding_client, "_embed_batch", fake_batch)
        monkeypatch.setattr(embedding_client, "MAX_BATCH_SIZE", 2)
        monkeypatch.setattr(
            embedding_client, "_embed_one_safe", lambda text, model, timeout: [9.0]
        )

        vectors = get_embeddings(["aman-a", "aman-b", "rusak", "aman-c"])

        assert vectors == [[1.0], [1.0], [9.0], [9.0]]

    def test_get_embedding_custom_model(self):
        """Model dapat dioverride per pemanggilan."""
        mock_response = _response({"embeddings": [[0.4, 0.5, 0.6]]})

        with patch.object(embedding_client._SESSION, "post", return_value=mock_response) as mock_post:
            result = get_embedding("Test text", model="custom-model")

        assert result == [0.4, 0.5, 0.6]
        assert mock_post.call_args[1]["json"]["model"] == "custom-model"

    def test_fallback_ke_endpoint_legacy_saat_404(self):
        """Ollama lama tanpa /api/embed harus jatuh ke /api/embeddings."""
        legacy = _response({"embedding": [0.9, 0.8]})
        not_found = _response({"error": "not found"}, status_code=404)

        with patch.object(
            embedding_client._SESSION, "post", side_effect=[not_found, legacy]
        ) as mock_post:
            result = get_embedding("Test")

        assert result == [0.9, 0.8]
        assert mock_post.call_args[0][0].endswith("/api/embeddings")
        assert mock_post.call_args[1]["json"]["prompt"] == "Test"

    def test_get_embedding_http_error(self):
        """Error dari Ollama tidak boleh ditelan; dilempar sebagai ValueError."""
        mock_response = _response({"error": "model not loaded"}, status_code=500)

        with patch.object(embedding_client._SESSION, "post", return_value=mock_response):
            with pytest.raises(ValueError, match="model not loaded"):
                get_embedding("Test")

    def test_get_embedding_missing_key(self):
        """Respons tanpa `embeddings` dianggap gagal, bukan vektor kosong."""
        mock_response = _response({"data": [0.1, 0.2]})

        with patch.object(embedding_client._SESSION, "post", return_value=mock_response):
            with pytest.raises(ValueError):
                get_embedding("Test")

    def test_ollama_endpoint_default(self):
        """Test default Ollama endpoint"""
        assert OLLAMA_ENDPOINT == "http://localhost:11434"
