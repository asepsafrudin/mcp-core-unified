"""
Unit test untuk modul kompresi PDF (shared.office.compress_pdf)
"""
import tempfile
from pathlib import Path
import fitz
from PIL import Image
import io

from shared.office import compress_pdf


def test_compress_pdf_nonexistent_file():
    res = compress_pdf("/nonexistent/file/test_dummy_12345.pdf")
    assert res["success"] is False
    assert "tidak ditemukan" in res["error"]


def test_compress_pdf_lossless():
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "source.pdf"
        dst = Path(tmpdir) / "source_compressed.pdf"

        # Buat dokumen PDF sederhana berbasis teks dengan fitz
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 100), "Uji Coba Kompresi Lossless MCP Unified Hub", fontsize=14)
        doc.save(str(src))
        doc.close()

        assert src.exists()
        orig_size = src.stat().st_size
        assert orig_size > 0

        res = compress_pdf(str(src), output_path=str(dst), mode="lossless")
        assert res["success"] is True
        assert dst.exists()
        assert res["pages"] == 1
        assert res["compressed_size_bytes"] > 0
        assert res["images_optimized"] == 0

        # Verifikasi bahwa dokumen tetap valid dan dapat dibaca
        doc_res = fitz.open(str(dst))
        assert len(doc_res) == 1
        assert "Uji Coba Kompresi" in doc_res[0].get_text()
        doc_res.close()


def test_compress_pdf_with_raster_image():
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "image_doc.pdf"
        dst = Path(tmpdir) / "image_doc_opt.pdf"

        # Buat gambar raster relatif besar (600x800)
        im = Image.new("RGB", (600, 800), color=(200, 220, 240))
        img_bytes = io.BytesIO()
        im.save(img_bytes, format="PNG")
        img_bytes.seek(0)

        # Buat PDF dan masukkan gambar
        doc = fitz.open()
        page = doc.new_page(width=600, height=800)
        page.insert_image(page.rect, stream=img_bytes.getvalue())
        doc.save(str(src))
        doc.close()

        res = compress_pdf(str(src), output_path=str(dst), mode="balanced")
        assert res["success"] is True
        assert dst.exists()
        assert res["pages"] == 1
        assert res["images_optimized"] >= 1

        # Verifikasi integritas dokumen hasil kompresi
        doc_res = fitz.open(str(dst))
        assert len(doc_res) == 1
        doc_res.close()


def test_compress_pdf_auto_max_size():
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "heavy_doc.pdf"
        dst = Path(tmpdir) / "heavy_doc_max1mb.pdf"

        # Buat PDF dengan gambar berulang
        doc = fitz.open()
        for i in range(3):
            page = doc.new_page(width=500, height=500)
            im = Image.new("RGB", (500, 500), color=(100 + i * 20, 150, 200))
            b = io.BytesIO()
            im.save(b, format="JPEG", quality=95)
            page.insert_image(page.rect, stream=b.getvalue())
        doc.save(str(src))
        doc.close()

        res = compress_pdf(str(src), output_path=str(dst), max_size_mb=2.0, mode="auto")
        assert res["success"] is True
        assert dst.exists()
        assert res["compressed_size_mb"] <= 2.0
        assert res["pages"] == 3
