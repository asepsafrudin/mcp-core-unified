"""
Pustaka Bersama Primitif Office (shared.office)

Logika murni manipulasi berkas DOCX, XLSX, PDF, dan Template Jinja2
tanpa dependensi ke protokol server MCP.
"""
from shared.office.docx_handler import read_docx, write_docx
from shared.office.xlsx_handler import read_xlsx
from shared.office.pdf_handler import extract_text_pdf, get_pdf_info, compress_pdf
from shared.office.converter import convert_to_pdf
from shared.office.template_engine import render_docx_template

__all__ = [
    "read_docx",
    "write_docx",
    "read_xlsx",
    "extract_text_pdf",
    "get_pdf_info",
    "compress_pdf",
    "convert_to_pdf",
    "render_docx_template",
]
