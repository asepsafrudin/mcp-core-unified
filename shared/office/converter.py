"""
Pustaka Bersama: Konversi Format Berkas Office ke PDF
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, Optional, Any
import shutil
import subprocess
import tempfile


def convert_to_pdf(
    input_path: Optional[str] = None,
    output_path: Optional[str] = None,
    file_path: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Mengonversi berkas DOCX atau XLSX ke PDF menggunakan LibreOffice headless.
    
    Args:
        input_path: Jalur berkas masukan (.docx, .xlsx, .pptx)
        output_path: Jalur berkas keluaran .pdf (default: nama sama dengan ekstensi .pdf)
        file_path: Alias untuk input_path
        
    Returns:
        Status konversi dan jalur PDF hasil
    """
    try:
        source_path = input_path or file_path
        if not source_path:
            return {
                'success': False,
                'error': 'Jalur berkas masukan (input_path/file_path) wajib diberikan.'
            }

        input_file = Path(source_path)
        
        if not input_file.exists():
            return {
                'success': False,
                'error': f'Berkas masukan tidak ditemukan: {input_path}'
            }
        
        if output_path is None:
            output_path = str(input_file.with_suffix('.pdf'))
        
        file_extension = input_file.suffix.lower()
        
        soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice_bin:
            return {
                'success': False,
                'error': 'LibreOffice (soffice) tidak ditemukan pada sistem untuk konversi PDF.'
            }

        target_out = Path(output_path)
        target_out.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="lo_pdf_conv_") as tmpdir:
            cmd = [
                soffice_bin,
                f"-env:UserInstallation=file://{tmpdir}/profile",
                "--headless",
                "--convert-to", "pdf",
                "--outdir", tmpdir,
                str(input_file)
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=120)
            if res.returncode != 0:
                err_msg = res.stderr.decode("utf-8", errors="replace").strip()
                return {
                    'success': False,
                    'error': f'Konversi LibreOffice gagal: {err_msg}',
                    'input_path': input_path
                }

            produced_pdf = Path(tmpdir) / f"{input_file.stem}.pdf"
            if not produced_pdf.exists():
                return {
                    'success': False,
                    'error': f'Hasil PDF tidak ditemukan setelah konversi: {input_file.name}',
                    'input_path': input_path
                }

            shutil.copy2(produced_pdf, target_out)

        return {
            'success': True,
            'input_path': str(input_file),
            'output_path': str(target_out),
            'conversion_type': f'{file_extension.upper().lstrip(".")} to PDF',
            'method': 'LibreOffice Headless'
        }
            
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'input_path': input_path
        }
