"""
Unit tests untuk shared.office (Pustaka Murni Manipulasi Berkas Office)
"""
import tempfile
from pathlib import Path
from docx import Document

from shared.office import (
    read_docx,
    write_docx,
    read_xlsx,
    render_docx_template,
)
from shared.office.docx_handler import read_docx as direct_read_docx
from openpyxl import Workbook


def test_write_and_read_docx():
    with tempfile.TemporaryDirectory() as tmpdir:
        doc_path = str(Path(tmpdir) / "test_doc.docx")
        content = [
            {"type": "heading", "text": "Judul Uji Coba", "level": 1},
            {"type": "paragraph", "text": "Paragraf pertama untuk pengujian unit test."},
            {"type": "table", "data": [["Kolom A", "Kolom B"], ["Nilai 1", "Nilai 2"]]}
        ]
        
        # Tulis DOCX
        write_res = write_docx(doc_path, content, title="Uji Coba", author="Pusat Otomasi")
        assert write_res["success"] is True
        assert Path(doc_path).exists()
        
        # Baca DOCX
        read_res = read_docx(doc_path)
        assert read_res["success"] is True
        assert len(read_res["paragraphs"]) >= 2
        assert len(read_res["tables"]) == 1
        assert read_res["tables"][0][0] == ["Kolom A", "Kolom B"]
        assert read_res["metadata"]["core_properties"]["title"] == "Uji Coba"


def test_read_xlsx():
    with tempfile.TemporaryDirectory() as tmpdir:
        xlsx_path = str(Path(tmpdir) / "test_sheet.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "DataUtama"
        ws.append(["ID", "Nama", "Status"])
        ws.append(["1", "Asep", "Aktif"])
        wb.save(xlsx_path)
        
        res = read_xlsx(xlsx_path)
        assert res["success"] is True
        assert "DataUtama" in res["sheets"]
        assert res["sheets"]["DataUtama"]["headers"] == ["ID", "Nama", "Status"]
        assert len(res["sheets"]["DataUtama"]["rows"]) == 2


def test_render_docx_template():
    with tempfile.TemporaryDirectory() as tmpdir:
        tpl_path = str(Path(tmpdir) / "template.docx")
        out_path = str(Path(tmpdir) / "rendered.docx")
        
        # Buat template dengan placeholder
        doc = Document()
        doc.add_paragraph("Halo {{ nama }}, selamat datang di {{ instansi }}!")
        doc.save(tpl_path)
        
        # Render
        context = {"nama": "Budi", "instansi": "Ditjen Bina Bangda"}
        res = render_docx_template(tpl_path, out_path, context)
        assert res["success"] is True
        assert Path(out_path).exists()
        
        # Verifikasi isi
        read_res = read_docx(out_path)
        assert any("Halo Budi, selamat datang di Ditjen Bina Bangda!" in p["text"] for p in read_res["paragraphs"])
