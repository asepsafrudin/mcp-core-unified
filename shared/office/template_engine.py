"""
Pustaka Bersama: Rendering Template Word (.docx) berbasis docxtpl / Jinja2
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, Any, Optional
from docxtpl import DocxTemplate


def render_docx_template(
    template_path: str,
    output_path: str,
    context: Optional[Dict[str, Any]] = None,
    context_data: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Merender template DOCX menggunakan docxtpl dengan variabel konteks data.
    
    Args:
        template_path: Jalur berkas template .docx
        output_path: Jalur berkas hasil render .docx
        context: Kamus (dict) berisi variabel konteks pengganti template
        context_data: Alias untuk context
        
    Returns:
        Dict status keberhasilan, jalur keluaran, dan pesan
    """
    try:
        ctx = context if context is not None else (context_data if context_data is not None else {})
        t_path = Path(template_path).expanduser().resolve()
        o_path = Path(output_path).expanduser().resolve()
        
        if not t_path.exists():
            return {
                'success': False,
                'error': f"Berkas template tidak ditemukan di: {template_path}"
            }
            
        o_path.parent.mkdir(parents=True, exist_ok=True)
        
        doc = DocxTemplate(str(t_path))
        doc.render(ctx)
        doc.save(str(o_path))
        
        return {
            'success': True,
            'template_path': str(t_path),
            'output_path': str(o_path),
            'message': 'Template berhasil dirender'
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'template_path': template_path,
            'output_path': output_path
        }
