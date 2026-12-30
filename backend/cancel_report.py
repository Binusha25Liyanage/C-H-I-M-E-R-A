"""
cancel_report.py — Bill Cancellation › Cancelled invoices › "Cancelled invoices details report" (PDF or Excel).

Rows come from bill_cancel_store.register(). Only the invoices Chimera cancelled itself have a real cancel time;
for the others (already cancelled in SFA / by someone else, dry runs, not cancelled) the time is when Chimera found
or handled them, shown in grey italics and explained under the report.
"""
import os
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "frontend", "assets")
OUT_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "reports", "cancelled_invoices")

COLUMNS = [  # key, heading, width (mm, PDF), always shown
    ("invoice_no", "Invoice no", 52, True),
    ("territory", "Territory", 26, False),
    ("outlet", "Outlet", 36, False),
    ("when", "Cancelled on", 27, False),
    ("amount", "Amount (Rs)", 24, False),
    ("status", "Status", 28, False),
    ("rep", "Rep", 30, False),
    ("whatsapp", "WhatsApp group · sender", 40, False),
    ("return", "Return type · reason", 34, False),
]
DEFAULT_COLUMNS = ["invoice_no", "territory", "outlet", "when", "amount", "status"]
GROUP_WORDS = {"cancelled": "cancelled by Chimera", "already": "already cancelled", "dry_run": "dry runs",
               "not_cancelled": "not cancelled"}


def _when(iso):
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return iso or ""


def _d(day):
    try:
        return datetime.strptime(day, "%Y-%m-%d").strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return day or ""


def _cell(r, key, settings=None):
    if key == "amount":
        return "" if r["amount"] is None else f"{r['amount']:,.2f}"
    if key == "when":
        return _when(r["when"])
    if key == "status":
        return r["status_text"]
    if key == "whatsapp":
        return " · ".join(x for x in (r["chat"], r["sender"]) if x)
    if key == "return":
        s = settings or {}
        return " · ".join(x for x in (s.get("return_type", ""), s.get("reason", "")) if x) if r["group"] == "cancelled" else ""
    return r.get(key) or ""


def _logos():
    """(header logo, faint watermark) as PNG paths: the round logo, and the line-art one in Chimera red."""
    from PIL import Image
    os.makedirs(OUT_DIR, exist_ok=True)
    cache = os.path.join(os.path.expanduser("~"), "Chimera", "data")
    os.makedirs(cache, exist_ok=True)
    head = os.path.join(cache, "report_logo.png")
    wm = os.path.join(cache, "report_watermark.png")
    src = os.path.join(ASSETS, "chimera-logo-splash.png")
    if not os.path.exists(head) or not os.path.exists(wm):
        try:
            a = Image.open(src).convert("RGBA").split()[3]
            red = Image.new("RGBA", a.size, (181, 18, 27, 255))
            red.putalpha(a)
            red.save(head)
            faint = Image.new("RGBA", a.size, (181, 18, 27, 255))
            faint.putalpha(a.point(lambda v: int(v * 0.035)))
            faint.save(wm)
        except Exception:
            return None, None
    return head, wm


def _days(opts):
    try:
        a = datetime.strptime(opts["date_from"], "%Y-%m-%d")
        b = datetime.strptime(opts["date_to"], "%Y-%m-%d")
        n = (b - a).days + 1
        return f"{n} day{'s' if n != 1 else ''}"
    except (KeyError, TypeError, ValueError):
        return "All dates"


def _title_bits(opts):
    f, t = _d(opts.get("date_from")), _d(opts.get("date_to"))
    period = f"{f} – {t}" if f and t else (f"from {f}" if f else (f"up to {t}" if t else "all dates"))
    terrs = opts.get("territories") or []
    where = ", ".join(terrs) if terrs and len(terrs) <= 4 else (f"{len(terrs)} territories" if terrs else "All territories")
    inc = ", ".join(GROUP_WORDS[g] for g in opts.get("groups") or [] if g in GROUP_WORDS)
    return period, where, inc


def file_name(opts, ext):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    f, t = opts.get("date_from") or "", opts.get("date_to") or ""
    span = f"{f}_to_{t}" if f or t else "all"
    return os.path.join(OUT_DIR, f"Cancelled_invoices_{span}_{stamp}.{ext}")


def build(rows, opts, settings=None, path=None):
    """opts: date_from, date_to, territories, groups, layout ('territory' | 'date'), columns, format ('pdf' | 'xlsx').
    -> the saved file's path."""
    fmt = "xlsx" if opts.get("format") == "xlsx" else "pdf"
    cols = [c for c in COLUMNS if c[3] or c[0] in (opts.get("columns") or DEFAULT_COLUMNS)]
    if opts.get("layout") != "date":            # each territory is a section of its own: no territory column needed
        cols = [c for c in cols if c[0] != "territory"]
    rows = sorted(rows, key=lambda r: (r["when"] or "", r["id"]))    # on paper: oldest first
    path = path or file_name(opts, fmt)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    (_xlsx if fmt == "xlsx" else _pdf)(rows, opts, cols, settings or {}, path)
    return path


def _sections(rows, opts):
    if opts.get("layout") == "date":
        return [("", rows)]
    out = {}
    for r in rows:
        out.setdefault(r["territory"] or "(no territory)", []).append(r)
    return sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))


# ---------------------------------------------------------------------------------------------------------- PDF
def _pdf(rows, opts, cols, settings, path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle
    import bill_cancel_store as BS

    RED, DARK, GREY = colors.HexColor("#B5121B"), colors.HexColor("#1f2329"), colors.HexColor("#6b7280")
    LINE, BAND, GREEN = colors.HexColor("#e5e7eb"), colors.HexColor("#fbf3f3"), colors.HexColor("#15803d")
    wide = sum(c[2] for c in cols) > 182
    size = landscape(A4) if wide else A4
    W, H = size
    usable = W - 30 * mm
    scale = usable / (sum(c[2] for c in cols) * mm)
    widths = [c[2] * mm * scale for c in cols]

    def st(font="Helvetica", **k):
        return ParagraphStyle("s", fontName=font, **k)
    P = st(fontSize=8.4, leading=10.4, textColor=DARK)
    PB = st("Helvetica-Bold", fontSize=8.4, leading=10.4, textColor=DARK)
    PR = st(fontSize=8.4, leading=10.4, textColor=DARK, alignment=2)
    PRB = st("Helvetica-Bold", fontSize=8.4, leading=10.4, textColor=DARK, alignment=2)
    FOUND = st("Helvetica-Oblique", fontSize=8.2, leading=10.2, textColor=colors.HexColor("#8a8f98"))
    SEC = st("Helvetica-Bold", fontSize=11, leading=14, textColor=DARK)
    SMALL = st(fontSize=7.6, leading=9.6, textColor=GREY)
    head_logo, wm = _logos()
    period, where, inc = _title_bits(opts)
    made = datetime.now().strftime("%d/%m/%Y %H:%M")
    summ = BS.summarise(rows)

    def page(c, doc):
        c.saveState()
        if wm:
            s = min(W, H) * 0.62
            c.drawImage(wm, (W - s) / 2, (H - s) / 2 - 10 * mm, s, s, mask="auto")
        if head_logo:
            c.drawImage(head_logo, 15 * mm, H - 30 * mm, 17 * mm, 17 * mm, mask="auto")
        c.setFillColor(DARK)
        c.setFont("Helvetica-Bold", 15)
        c.drawString(36 * mm, H - 19 * mm, "C H I M E R A")
        c.setFont("Helvetica", 8)
        c.setFillColor(GREY)
        c.drawString(36 * mm, H - 23.5 * mm, "SFA Management System")
        c.setFont("Helvetica-Bold", 12)
        c.setFillColor(RED)
        c.drawRightString(W - 15 * mm, H - 18 * mm, "Cancelled invoices details report")
        c.setFont("Helvetica", 8)
        c.setFillColor(GREY)
        c.drawRightString(W - 15 * mm, H - 22.5 * mm, f"{period}  ·  {where}")
        c.drawRightString(W - 15 * mm, H - 26.5 * mm, f"Includes: {inc or '—'}  ·  Made {made}")
        c.setStrokeColor(RED)
        c.setLineWidth(1.6)
        c.line(15 * mm, H - 33 * mm, W - 15 * mm, H - 33 * mm)
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(15 * mm, 14 * mm, W - 15 * mm, 14 * mm)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(GREY)
        c.drawString(15 * mm, 9.5 * mm, "Chimera · Bill Cancellation · Invoice Delivery Returns in SFA")
        c.restoreState()

    class Numbered(rl_canvas.Canvas):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            n = len(self._pages)
            for p in self._pages:
                self.__dict__.update(p)
                self.setFont("Helvetica", 7.5)
                self.setFillColor(GREY)
                self.drawRightString(W - 15 * mm, 9.5 * mm, f"Page {self._pageNumber} of {n}")
                super().showPage()
            super().save()

    doc = BaseDocTemplate(path, pagesize=size, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=38 * mm,
                          bottomMargin=20 * mm, title="Cancelled invoices details report", author="Chimera")
    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(15 * mm, 20 * mm, W - 30 * mm, H - 58 * mm, leftPadding=0,
                                                               rightPadding=0)], onPage=page)])
    story = []

    def tile(label, value, sub=""):
        return [Paragraph(label, SMALL), Paragraph(value, st("Helvetica-Bold", fontSize=15, leading=18, textColor=DARK)),
                Paragraph(sub, SMALL)]
    parts = [f"{summ[g]} {w}" for g, w in (("cancelled", "by Chimera"), ("already", "already cancelled"),
                                           ("dry_run", "dry runs"), ("not_cancelled", "not cancelled")) if summ[g]]
    top = summ["territories"][0] if summ["territories"] else None
    tiles = Table([[tile("Invoices", str(summ["n"]), " · ".join(parts)),
                    tile("Total amount", f"Rs {summ['amount']:,.0f}", "SFA's net amount"),
                    tile("Territories", str(len(summ["territories"])), f"most: {top['territory']} ({top['n']})" if top else ""),
                    tile("Period", _days(opts), period)]],
                  colWidths=[usable / 4] * 4, hAlign="LEFT")
    ts = [("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f6f6f7")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]
    ts += [("LINEBEFORE", (i, 0), (i, 0), 2.2, RED) for i in range(4)]
    tiles.setStyle(TableStyle(ts))
    story += [tiles, Spacer(1, 7 * mm)]

    if not rows:
        story.append(Paragraph("No invoices match these filters.", P))
    if len(summ["territories"]) > 1:
        data = [["Territory", "Invoices", "Already cancelled", "Amount (Rs)", "Share"]]
        for t in summ["territories"]:
            data.append([t["territory"], str(t["n"]), str(t["already"]), f"{t['amount']:,.2f}",
                         f"{(t['amount'] / summ['amount'] * 100) if summ['amount'] else 0:.0f}%"])
        data.append(["Total", str(summ["n"]), str(summ["already"]), f"{summ['amount']:,.2f}", "100%"])
        tt = Table(data, colWidths=[usable * x for x in (0.34, 0.14, 0.2, 0.18, 0.14)], hAlign="LEFT", repeatRows=1)
        tt.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), RED), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8.6),
                                ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, BAND]),
                                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("LINEABOVE", (0, -1), (-1, -1), 1, DARK),
                                ("LINEBELOW", (0, 1), (-1, -2), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 5),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        story += [Paragraph("Summary by territory", SEC), Spacer(1, 2.5 * mm), tt, Spacer(1, 8 * mm)]

    any_found = False
    for name, rs in _sections(rows, opts):
        a = sum(r["amount"] or 0 for r in rs)
        if name:
            hd = Table([[Paragraph(name, SEC), Paragraph(f"{len(rs)} invoice{'s' if len(rs) != 1 else ''} · Rs {a:,.2f}",
                                                       st("Helvetica-Bold", fontSize=9, leading=12, textColor=RED, alignment=2))]],
                       colWidths=[usable / 2] * 2)
            hd.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                    ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
            reps = sorted({r["rep"] for r in rs if r["rep"]})
            head = [hd] + ([Spacer(1, 1.2 * mm), Paragraph("Rep: " + ", ".join(reps), SMALL)] if reps else []) + [Spacer(1, 2 * mm)]
        else:
            head = [Paragraph("All invoices by date and time", SEC), Spacer(1, 2.5 * mm)]
        body = [[c[1] for c in cols]]
        for r in rs:
            line = []
            for k, _h, _w, _a in cols:
                v = _cell(r, k, settings)
                if k == "invoice_no":
                    line.append(Paragraph(v, PB))
                elif k == "amount":
                    line.append(Paragraph(v, PR))
                elif k == "when":
                    any_found |= not r["when_exact"]
                    line.append(Paragraph(v + ("" if r["when_exact"] else " *"), P if r["when_exact"] else FOUND))
                elif k == "status":
                    col = GREEN if r["group"] == "cancelled" else (colors.HexColor("#9a6a00") if r["group"] == "dry_run"
                                                                    else (RED if r["group"] == "not_cancelled" else GREY))
                    line.append(Paragraph(v, st("Helvetica-Bold", fontSize=8, leading=10, textColor=col)))
                else:
                    line.append(Paragraph(v, P))
            body.append(line)
        ai = next((i for i, c in enumerate(cols) if c[0] == "amount"), None)
        style = [("BACKGROUND", (0, 0), (-1, 0), DARK), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                 ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, 0), 8),
                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BAND]),
                 ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 4.5),
                 ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5)]
        if ai is not None:
            style.append(("ALIGN", (ai, 0), (ai, 0), "RIGHT"))
            tot = [""] * len(cols)
            tot[ai - 1 if ai > 0 else 0] = Paragraph("Total", PB)
            tot[ai] = Paragraph(f"{a:,.2f}", PRB)
            body.append(tot)
            style = [x for x in style if x[0] != "ROWBACKGROUNDS"] + [
                ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, BAND]),
                ("LINEABOVE", (max(ai - 1, 0), -1), (ai, -1), 1, DARK), ("LINEBELOW", (0, -1), (-1, -1), 0, colors.white)]
        tb = Table(body, colWidths=widths, repeatRows=1, hAlign="LEFT")
        tb.setStyle(TableStyle(style))
        story += [KeepTogether(head), tb, Spacer(1, 7 * mm)]

    notes = []
    if any(r["group"] == "cancelled" for r in rows):
        notes.append("“Cancelled” — Chimera added the Invoice Delivery Return in SFA"
                     + (f" (Return Type: {settings.get('return_type')} · Reason: {settings.get('reason')})"
                        if settings.get("return_type") else "") + "; its date and time are exact.")
    if any_found:
        notes.append("<i>* Grey times are when Chimera found or handled the invoice, not when it was cancelled — the invoice "
                     "was already cancelled in SFA or by someone else (or not cancelled), so SFA's own cancel time isn't "
                     "known to Chimera.</i>")
    notes.append("Amounts are SFA's net amounts (the photo's amount where SFA didn't give one).")
    story += [Paragraph(n, SMALL) for n in notes]
    doc.build(story, canvasmaker=Numbered)


# -------------------------------------------------------------------------------------------------------- Excel
def _xlsx(rows, opts, cols, settings, path):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    import bill_cancel_store as BS

    if opts.get("layout") != "date":           # Excel: one list with the territory, easy to filter / sort
        cols = [c for c in COLUMNS if c[3] or c[0] in (opts.get("columns") or DEFAULT_COLUMNS) or c[0] == "territory"]
    period, where, inc = _title_bits(opts)
    wb = Workbook()
    ws = wb.active
    ws.title = "Cancelled invoices"
    head_logo, _wm = _logos()
    if head_logo:
        try:
            im = XLImage(head_logo)
            im.width = im.height = 54
            ws.add_image(im, "A1")
        except Exception:
            pass
    ws["B1"] = "CHIMERA · Cancelled invoices details report"
    ws["B1"].font = Font(bold=True, size=14, color="B5121B")
    ws["B2"] = f"{period}  ·  {where}"
    ws["B3"] = f"Includes: {inc or '—'}  ·  Made {datetime.now():%d/%m/%Y %H:%M}"
    for c in ("B2", "B3"):
        ws[c].font = Font(size=9, color="6B7280")
    hdr = 5
    red = PatternFill("solid", fgColor="B5121B")
    for i, c in enumerate(cols, 1):
        cell = ws.cell(row=hdr, column=i, value=c[1])
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), red
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = max(12, c[2] * 0.55)
    grey = Font(italic=True, color="8A8F98")
    r_i = hdr
    for r in rows:
        r_i += 1
        for i, (k, _h, _w, _a) in enumerate(cols, 1):
            if k == "amount":
                cell = ws.cell(row=r_i, column=i, value=r["amount"])
                cell.number_format = "#,##0.00"
            elif k == "when":
                try:
                    cell = ws.cell(row=r_i, column=i, value=datetime.fromisoformat(r["when"]))
                    cell.number_format = "dd/mm/yyyy hh:mm"
                except (TypeError, ValueError):
                    cell = ws.cell(row=r_i, column=i, value=r["when"])
                if not r["when_exact"]:
                    cell.font = grey
            else:
                ws.cell(row=r_i, column=i, value=_cell(r, k, settings))
    ai = next((i for i, c in enumerate(cols, 1) if c[0] == "amount"), None)
    if ai and rows:
        r_i += 1
        ws.cell(row=r_i, column=max(ai - 1, 1), value="Total").font = Font(bold=True)
        t = ws.cell(row=r_i, column=ai, value=f"=SUM({get_column_letter(ai)}{hdr + 1}:{get_column_letter(ai)}{r_i - 1})")
        t.font, t.number_format = Font(bold=True), "#,##0.00"
    ws.freeze_panes = ws.cell(row=hdr + 1, column=1)
    ws.auto_filter.ref = f"A{hdr}:{get_column_letter(len(cols))}{max(r_i, hdr)}"
    if any(not r["when_exact"] for r in rows):
        n = ws.cell(row=r_i + 2, column=1, value="Grey times: when Chimera found or handled the invoice, not when it was "
                    "cancelled (already cancelled in SFA / by someone else, or not cancelled).")
        n.font = grey
    # per territory
    s = BS.summarise(rows)
    ws2 = wb.create_sheet("By territory")
    for i, h in enumerate(["Territory", "Invoices", "Already cancelled", "Amount (Rs)"], 1):
        c = ws2.cell(row=1, column=i, value=h)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), red
        ws2.column_dimensions[get_column_letter(i)].width = 22
    for j, t in enumerate(s["territories"], 2):
        ws2.cell(row=j, column=1, value=t["territory"])
        ws2.cell(row=j, column=2, value=t["n"])
        ws2.cell(row=j, column=3, value=t["already"])
        ws2.cell(row=j, column=4, value=round(t["amount"], 2)).number_format = "#,##0.00"
    wb.save(path)
