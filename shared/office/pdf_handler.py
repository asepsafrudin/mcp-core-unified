"""
Pustaka Bersama: Ekstraksi Teks dan Informasi PDF
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, Optional, Tuple, Any


def extract_text_pdf(
    file_path: str,
    page_range: Optional[Tuple[int, int]] = None
) -> Dict[str, Any]:
    """
    Mengekstrak teks dari dokumen PDF (Tier 0).
    Mendukung PyPDF2 dengan fallback pdfplumber.
    
    Args:
        file_path: Jalur berkas PDF
        page_range: Tuple opsional (halaman_mulai, halaman_selesai) berbasis 1-indexed
        
    Returns:
        Status dan hasil ekstraksi teks
    """
    try:
        # Coba PyPDF2 terlebih dahulu
        try:
            from PyPDF2 import PdfReader
            
            reader = PdfReader(file_path)
            num_pages = len(reader.pages)
            
            start_page = page_range[0] - 1 if page_range else 0
            end_page = page_range[1] if page_range else num_pages
            
            start_page = max(0, start_page)
            end_page = min(num_pages, end_page)
            
            extracted_text = []
            for page_num in range(start_page, end_page):
                page = reader.pages[page_num]
                text = page.extract_text()
                if text:
                    extracted_text.append(f'--- Page {page_num + 1} ---\n{text}')
            
            full_text = '\n\n'.join(extracted_text)
            
            return {
                'success': True,
                'file_path': file_path,
                'total_pages': num_pages,
                'pages_extracted': end_page - start_page,
                'text': full_text,
                'method': 'PyPDF2'
            }
            
        except ImportError:
            # Fallback ke pdfplumber
            try:
                import pdfplumber
                
                with pdfplumber.open(file_path) as pdf:
                    num_pages = len(pdf.pages)
                    
                    start_page = page_range[0] - 1 if page_range else 0
                    end_page = page_range[1] if page_range else num_pages
                    
                    start_page = max(0, start_page)
                    end_page = min(num_pages, end_page)
                    
                    extracted_text = []
                    for page_num in range(start_page, end_page):
                        page = pdf.pages[page_num]
                        text = page.extract_text()
                        if text:
                            extracted_text.append(f'--- Page {page_num + 1} ---\n{text}')
                    
                    full_text = '\n\n'.join(extracted_text)
                    
                    return {
                        'success': True,
                        'file_path': file_path,
                        'total_pages': num_pages,
                        'pages_extracted': end_page - start_page,
                        'text': full_text,
                        'method': 'pdfplumber'
                    }
            except ImportError:
                return {
                    'success': False,
                    'error': 'Pustaka PDF (PyPDF2/pdfplumber) belum terpasang.'
                }
                
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }


def get_pdf_info(file_path: str) -> Dict[str, Any]:
    """
    Mengambil metadata berkas PDF.
    
    Args:
        file_path: Jalur berkas PDF
        
    Returns:
        Metadata PDF
    """
    try:
        from PyPDF2 import PdfReader
        
        reader = PdfReader(file_path)
        metadata = reader.metadata
        
        return {
            'success': True,
            'file_path': file_path,
            'num_pages': len(reader.pages),
            'is_encrypted': reader.is_encrypted,
            'metadata': {
                'title': metadata.title if metadata else None,
                'author': metadata.author if metadata else None,
                'creator': metadata.creator if metadata else None,
                'producer': metadata.producer if metadata else None,
            }
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }
