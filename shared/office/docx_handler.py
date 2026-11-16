"""
Pustaka Bersama: Manipulasi Dokumen Word (.docx)
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, List, Optional, Any
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH


def read_docx(file_path: str) -> Dict[str, Any]:
    """
    Membaca struktur dan konten berkas DOCX.
    
    Args:
        file_path: Jalur berkas .docx
        
    Returns:
        Dictionary berisi paragraphs, tables, dan metadata
    """
    try:
        doc = Document(file_path)
        
        # Ekstrak paragraf
        paragraphs = []
        for para in doc.paragraphs:
            if para.text.strip():
                paragraphs.append({
                    'text': para.text,
                    'style': para.style.name if para.style else 'Normal',
                    'alignment': str(para.alignment) if para.alignment else 'LEFT'
                })
        
        # Ekstrak tabel
        tables = []
        for table in doc.tables:
            table_data = []
            for row in table.rows:
                row_data = [cell.text for cell in row.cells]
                table_data.append(row_data)
            tables.append(table_data)
        
        # Ekstrak metadata
        metadata = {
            'paragraph_count': len(doc.paragraphs),
            'table_count': len(doc.tables),
            'core_properties': {
                'title': doc.core_properties.title,
                'author': doc.core_properties.author,
                'created': str(doc.core_properties.created) if doc.core_properties.created else None,
                'modified': str(doc.core_properties.modified) if doc.core_properties.modified else None,
            }
        }
        
        return {
            'success': True,
            'file_path': file_path,
            'paragraphs': paragraphs,
            'tables': tables,
            'metadata': metadata
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }


def write_docx(
    file_path: str,
    content: List[Dict[str, Any]],
    title: Optional[str] = None,
    author: Optional[str] = None
) -> Dict[str, Any]:
    """
    Membuat berkas DOCX baru dari konten terstruktur.
    
    Args:
        file_path: Jalur penyimpanan berkas .docx
        content: Daftar item konten ('paragraph', 'table', atau 'heading')
        title: Judul dokumen (opsional)
        author: Penulis dokumen (opsional)
        
    Returns:
        Status operasi dan jalur berkas
    """
    try:
        doc = Document()
        
        # Metadata
        if title:
            doc.core_properties.title = title
        if author:
            doc.core_properties.author = author
        
        # Tambah konten
        for item in content:
            item_type = item.get('type', 'paragraph')
            
            if item_type == 'paragraph':
                text = item.get('text', '')
                style = item.get('style', 'Normal')
                alignment = item.get('alignment', 'LEFT')
                
                para = doc.add_paragraph(text, style=style)
                
                if alignment == 'CENTER':
                    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                elif alignment == 'RIGHT':
                    para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                elif alignment == 'JUSTIFY':
                    para.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                    
            elif item_type == 'table':
                table_data = item.get('data', [])
                if table_data:
                    table = doc.add_table(rows=len(table_data), cols=len(table_data[0]))
                    for i, row_data in enumerate(table_data):
                        for j, cell_text in enumerate(row_data):
                            table.rows[i].cells[j].text = str(cell_text)
                            
            elif item_type == 'heading':
                text = item.get('text', '')
                level = item.get('level', 1)
                doc.add_heading(text, level=level)
        
        # Buat direktori induk jika belum ada
        target_path = Path(file_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(target_path))
        
        return {
            'success': True,
            'file_path': str(target_path),
            'paragraphs_created': len([c for c in content if c.get('type') in ('paragraph', 'heading')]),
            'tables_created': len([c for c in content if c.get('type') == 'table'])
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }
