"""
Pustaka Bersama: Manipulasi Dokumen Excel (.xlsx)
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, List, Optional, Any
from openpyxl import load_workbook


def read_xlsx(file_path: str, sheet_name: Optional[str] = None) -> Dict[str, Any]:
    """
    Membaca data dan lembar kerja berkas XLSX.
    
    Args:
        file_path: Jalur berkas .xlsx
        sheet_name: Nama sheet spesifik (None untuk semua sheet)
        
    Returns:
        Dictionary data sheet dan metadata
    """
    try:
        wb = load_workbook(file_path, data_only=True)
        
        sheets_data = {}
        sheets_to_read = [sheet_name] if sheet_name else wb.sheetnames
        
        for s_name in sheets_to_read:
            if s_name not in wb.sheetnames:
                continue
                
            ws = wb[s_name]
            sheet_data = {
                'rows': [],
                'max_row': ws.max_row,
                'max_column': ws.max_column,
                'headers': []
            }
            
            # Baca baris
            for row in ws.iter_rows(values_only=True):
                row_data = [str(cell) if cell is not None else '' for cell in row]
                sheet_data['rows'].append(row_data)
            
            # Header dari baris pertama
            if sheet_data['rows']:
                sheet_data['headers'] = sheet_data['rows'][0]
            
            sheets_data[s_name] = sheet_data
        
        return {
            'success': True,
            'file_path': file_path,
            'sheets': sheets_data,
            'sheet_names': wb.sheetnames,
            'total_sheets': len(wb.sheetnames)
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }
