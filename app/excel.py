"""Planilha Excel (.xlsx): aba "Clientes fechados" (só quem fechou) e aba "Resumo por campanha" (sem dados pessoais)."""
import io
import time

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

GREEN = PatternFill("solid", fgColor="075E54")
HEADER_FONT = Font(bold=True, color="FFFFFF")
BRL = 'R$ #,##0.00'
DATE = "dd/mm/yyyy hh:mm"


def _dt(ts):
    """Timestamp -> datetime local (o Excel mostra como data)."""
    import datetime
    return datetime.datetime.fromtimestamp(ts) if ts else None


def _phone(p: str) -> str:
    """5521999990000 -> +55 (21) 99999-0000"""
    if p.startswith("55") and len(p) in (12, 13):
        n = p[4:]
        return f"+55 ({p[2:4]}) {n[:-4]}-{n[-4:]}"
    return "+" + p


def _sheet(ws, headers, rows, widths, formats=None):
    ws.append(headers)
    for cell in ws[1]:
        cell.fill, cell.font = GREEN, HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for col, fmt in (formats or {}).items():
        for cell in ws[col][1:]:
            cell.number_format = fmt
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    ws.row_dimensions[1].height = 30


def build_workbook(sales: list[dict], report: list[dict], fields: list[dict]) -> bytes:
    wb = Workbook()

    # ---- Aba 1: clientes que fecharam ----
    ws = wb.active
    ws.title = "Clientes fechados"
    headers = (["Data do fechamento"] + [f["label"] for f in fields] +
               ["Telefone", "Nome no WhatsApp", "Campanha", "Serviço(s) fechado(s)", "Valor", "Atendente",
                "1º contato", "Observação"])
    rows = []
    for s in sorted(sales, key=lambda x: x["created_at"]):
        data = s.get("customer_data") or {}
        rows.append([_dt(s["created_at"])] + [data.get(f["key"], "") for f in fields] +
                    [_phone(s["phone"]), s.get("customer") or "", s["campaign"], s.get("services") or "",
                     s["value"], s.get("agent_name") or "", _dt(s.get("first_contact")), s.get("note") or ""])
    n = len(fields)
    col = lambda i: get_column_letter(i)  # noqa: E731
    widths = [18] + [24] * n + [20, 20, 30, 40, 14, 16, 18, 30]
    _sheet(ws, headers, rows, widths, {
        "A": DATE, col(n + 6): BRL, col(n + 8): DATE,
    })
    for row in ws.iter_rows(min_row=2, min_col=n + 5, max_col=n + 5):   # serviços: quebra de linha
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    if rows:
        total_row = len(rows) + 2
        ws.cell(total_row, n + 5, "TOTAL").font = Font(bold=True)
        c = ws.cell(total_row, n + 6, f"=SUM({col(n + 6)}2:{col(n + 6)}{total_row - 1})")
        c.font, c.number_format = Font(bold=True), BRL

    # ---- Aba 2: resumo por campanha (sem dados pessoais) ----
    ws2 = wb.create_sheet("Resumo por campanha")
    rows2 = [[r["campaign"], r["conversations"], r["sales"],
              (r["sales"] / r["conversations"]) if r["conversations"] else None,
              r["revenue"], r["avg_ticket"]] for r in report]
    _sheet(ws2, ["Campanha", "Conversas", "Fechamentos", "Conversão", "Faturamento", "Ticket médio"], rows2,
           [36, 12, 14, 12, 16, 16], {"D": "0.0%", "E": BRL, "F": BRL})
    if rows2:
        t = len(rows2) + 2
        ws2.cell(t, 1, "TOTAL").font = Font(bold=True)
        for colx, f in (("B", "SUM"), ("C", "SUM"), ("E", "SUM")):
            ws2[f"{colx}{t}"] = f"={f}({colx}2:{colx}{t - 1})"
            ws2[f"{colx}{t}"].font = Font(bold=True)
        ws2[f"D{t}"] = f"=IF(B{t}=0,\"\",C{t}/B{t})"
        ws2[f"D{t}"].number_format, ws2[f"E{t}"].number_format = "0.0%", BRL
    ws2.cell(len(rows2) + 4, 1, f"Gerado em {time.strftime('%d/%m/%Y %H:%M')}").font = Font(italic=True, color="667085")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
