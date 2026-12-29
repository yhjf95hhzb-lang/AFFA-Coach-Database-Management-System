import io
from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def workbook_response(filename, sheets):
    """sheets: list of (title, headers, rows)."""
    book = Workbook()
    book.remove(book.active)
    for title, headers, rows in sheets:
        sheet = book.create_sheet(title)
        widths = [len(str(h)) for h in headers]
        for number, row in enumerate([headers] + list(rows), start=1):
            for column, value in enumerate(row, start=1):
                if isinstance(value, str):
                    value = "".join(c for c in value if c in "\n\t" or ord(c) >= 32)
                cell = sheet.cell(number, column, value)
                if isinstance(value, str):
                    cell.data_type = "s"  # text is never run as a formula
                elif hasattr(value, "year"):
                    cell.number_format = "DD.MM.YYYY"
                widths[column - 1] = max(widths[column - 1], len(str(value if value is not None else "")))
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1D4ED8")
            cell.alignment = Alignment(vertical="center")
        for column, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(column)].width = min(max(width + 3, 12), 45)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    buffer = io.BytesIO()
    book.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
