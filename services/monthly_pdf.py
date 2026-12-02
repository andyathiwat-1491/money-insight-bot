"""Render a locally shaped Thai PDF of the existing monthly aggregates."""

import os
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from services.monthly_email import previous_month_summary, summarize_month
from services.spending import BANGKOK, EXPENSE_CATEGORIES, ZERO, SpendingSummary, Transaction, month_bounds

if TYPE_CHECKING:
    from fpdf import FPDF


INK = (23, 27, 54)
MUTED = (73, 82, 111)
PURPLE = (114, 74, 224)
BORDER = (231, 233, 246)
CARD_TINTS = ((239, 232, 255), (231, 239, 255), (225, 247, 240), (255, 235, 227))
CATEGORY_COLORS = (
    PURPLE, (62, 113, 232), (23, 166, 154), (239, 134, 87), (217, 88, 156),
    (87, 100, 173), (36, 165, 214), (140, 97, 168), (187, 118, 100), (138, 151, 184),
)
DASHBOARD_LABELS = (
    "รายจ่ายสุทธิ", "จำนวนรายการ", "เฉลี่ยต่อวัน", "ยอดคืนเงิน",
    "รายจ่ายสุทธิรายวัน (บาท)", "วันของเดือน", "รายจ่ายตามหมวดหมู่ก่อนหักคืนเงิน (บาท)",
    "ไม่พบรายการค่าใช้จ่ายในเดือนนี้",
)


def _label(pdf: "FPDF", x: float, y: float, width: float, height: float, text: str, *,
           size: float = 10, color: tuple[int, int, int] = INK, align: str = "L") -> None:
    pdf.set_xy(x, y)
    pdf.set_font("ReportThai", size=size)
    pdf.set_text_color(*color)
    if pdf.get_string_width(text) > width - 2:
        pdf.set_font_size(size * (width - 2) / pdf.get_string_width(text))
    pdf.cell(width, height, text, align=align)


def _panel(pdf: "FPDF", x: float, y: float, width: float, height: float,
           fill: tuple[int, int, int] = (255, 255, 255)) -> None:
    pdf.set_fill_color(*fill)
    pdf.set_draw_color(*BORDER)
    pdf.set_line_width(0.25)
    pdf.rect(x, y, width, height, style="DF", round_corners=True, corner_radius=3)


def _daily_chart(pdf: "FPDF", x: float, width: float, summary: SpendingSummary) -> None:
    _panel(pdf, x, 101, width, 71)
    _label(pdf, x + 5, 105, width - 10, 8, DASHBOARD_LABELS[4], size=14)
    days = sorted(summary.by_day)
    values = [summary.by_day[day] for day in days]
    low, high = min(ZERO, *values), max(ZERO, *values)
    chart_left, chart_right, chart_top, chart_bottom = x + 32, x + width - 10, 119, 154
    span = high - low or 1

    def y_for(amount: Decimal) -> float:
        return chart_bottom - float((amount - low) / span) * (chart_bottom - chart_top)

    ticks = {low, high, ZERO} if low < ZERO < high else {low, (high + low) / 2, high}
    for amount in sorted(ticks):
        y = y_for(amount)
        pdf.set_draw_color(*(BORDER if amount else (188, 185, 214)))
        pdf.set_line_width(0.24)
        pdf.line(chart_left, y, chart_right, y)
        _label(pdf, x + 3, y - 2.5, 27, 5, f"{amount:,.2f}", size=8, color=MUTED, align="R")

    spacing = (chart_right - chart_left) / len(days)
    points = [(chart_left + (index + 0.5) * spacing, y_for(amount)) for index, amount in enumerate(values)]
    if len(points) <= 2:
        zero_line = y_for(ZERO)
        pdf.set_fill_color(*PURPLE)
        for px, py in points:
            if py != zero_line:
                pdf.rect(px - 5.5, min(py, zero_line), 11, abs(py - zero_line), style="F")
    else:
        pdf.set_draw_color(*PURPLE)
        pdf.set_fill_color(*PURPLE)
        pdf.set_line_width(0.65)
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            pdf.line(x1, y1, x2, y2)
        for px, py in points:
            pdf.ellipse(px - 0.58, py - 0.58, 1.16, 1.16, style="F")

    tick_indexes = list(range(0, len(days), 1 if len(days) <= 7 else 5))
    if tick_indexes[-1] != len(days) - 1:
        if len(days) - 1 - tick_indexes[-1] < 3:
            tick_indexes.pop()
        tick_indexes.append(len(days) - 1)
    for index in tick_indexes:
        _label(pdf, points[index][0] - 5, 155, 10, 5, str(days[index].day), size=8, color=MUTED, align="C")
    _label(pdf, chart_left, 162, chart_right - chart_left, 5, DASHBOARD_LABELS[5], size=8, color=MUTED, align="C")


def _dashboard(pdf: "FPDF", start: date, end: date, summary: SpendingSummary, *, month_to_date: bool) -> None:
    pdf.add_page()
    x, width = pdf.l_margin, pdf.epw
    _panel(pdf, x, 16, width, 41, (52, 35, 112))
    _label(pdf, x + 7, 20, width - 14, 6, "Money Insight", size=11, color=(216, 202, 255))
    _label(pdf, x + 7, 26, width - 14, 13, "รายงานค่าใช้จ่ายรายเดือน", size=23, color=(255, 255, 255))
    period = f"{start:%Y-%m-%d} - {end:%Y-%m-%d} / Asia/Bangkok"
    if month_to_date:
        period += " / Month-to-date"
    _label(pdf, x + 7, 43, width - 14, 7, period, color=(235, 226, 255))

    metrics = (f"{summary.total:,.2f} THB", str(len(summary.transactions)),
               f"{summary.daily_average:,.2f} THB", f"{summary.refunds:,.2f} THB")
    card_width = (width - 12) / 4
    for index, (label, value, tint) in enumerate(zip(DASHBOARD_LABELS[:4], metrics, CARD_TINTS, strict=True)):
        left = x + index * (card_width + 4)
        _panel(pdf, left, 64, card_width, 30, tint)
        _label(pdf, left + 3, 68, card_width - 6, 7, label, color=MUTED)
        _label(pdf, left + 3, 77, card_width - 6, 10, value, size=14)

    _daily_chart(pdf, x, width, summary)
    _panel(pdf, x, 179, width, 90)
    _label(pdf, x + 5, 183, width - 10, 8, DASHBOARD_LABELS[6], size=14)
    if not summary.transactions:
        _label(pdf, x + 5, 192, width - 10, 6, DASHBOARD_LABELS[7], size=9, color=MUTED)
    amounts = [summary.by_category.get(category, ZERO) for category in EXPENSE_CATEGORIES]
    largest = max(amounts) or 1
    bar_width = width - 105
    for index, (category, amount, color) in enumerate(zip(EXPENSE_CATEGORIES, amounts, CATEGORY_COLORS, strict=True)):
        y = 200 + index * 6.4
        _label(pdf, x + 5, y, 48, 6, category, size=9)
        pdf.set_fill_color(243, 242, 249)
        pdf.rect(x + 54, y + 1.55, bar_width, 2.9, style="F")
        if amount:
            pdf.set_fill_color(*color)
            pdf.rect(x + 54, y + 1.55, bar_width * float(amount / largest), 2.9, style="F")
        _label(pdf, x + width - 48, y, 43, 6, f"{amount:,.2f}", size=9, align="R")

class MonthlyPdfError(RuntimeError):
    """The local PDF dependencies or font could not produce a report."""


def monthly_pdf(transactions: Iterable[Transaction], now: datetime) -> tuple[str, bytes]:
    return render_monthly_pdf(*previous_month_summary(transactions, now))


def selected_month_pdf(transactions: Iterable[Transaction], year: int, month: int) -> tuple[str, bytes]:
    start, end = month_bounds(year, month)
    return render_monthly_pdf(start, end, summarize_month(transactions, start, end))


def render_monthly_pdf(
    start: date, end: date, summary: SpendingSummary, *, month_to_date: bool = False,
) -> tuple[str, bytes]:
    configured_font = os.environ.get("SPENDING_PDF_THAI_FONT")
    font = (
        Path(configured_font) if configured_font else
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts" / "LeelawUI.ttf"
    )
    try:
        from fpdf import FPDF
        from fpdf.errors import FPDFException
        from fontTools.ttLib import TTFont, TTLibError
    except ImportError as error:
        raise MonthlyPdfError("Local PDF dependencies unavailable.") from error

    report_title = "รายงานค่าใช้จ่ายรายเดือน"
    daily_title = "รายละเอียดค่าใช้จ่ายรายวัน"
    table_labels = ("วันที่", "จำนวนรายการ", "ยอดสุทธิ (บาท)")
    try:
        with TTFont(font) as face:
            cmap = face.getBestCmap() or {}
            required = set("".join((report_title, daily_title, *table_labels, *DASHBOARD_LABELS, *EXPENSE_CATEGORIES))
                           + "0123456789.,- /()THBAsiaBangkokMoney Insight")
            if month_to_date:
                required.update("Month-to-date")
            if any(ord(character) not in cmap for character in required):
                raise MonthlyPdfError("Local PDF font lacks required glyphs.")
            if face["OS/2"].fsType & 0x0302:
                raise MonthlyPdfError("Local PDF font does not permit subset embedding.")

        pdf = FPDF(format="A4")
        pdf.set_margins(18, 16)
        pdf.set_auto_page_break(True, margin=16)
        pdf.add_font("ReportThai", fname=font)
        pdf.set_text_shaping(True, language="tha")
        pdf.set_title(f"Money Insight | {start:%Y-%m}")

        def heading(title: str) -> None:
            pdf.add_page()
            pdf.set_text_color(*INK)
            pdf.set_font("ReportThai", size=23)
            pdf.cell(0, 13, title, new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(65, 84, 93)
            pdf.set_font("ReportThai", size=11)
            pdf.cell(0, 8, f"{start:%Y-%m-%d} - {end:%Y-%m-%d} / Asia/Bangkok",
                     new_x="LMARGIN", new_y="NEXT")
            if month_to_date:
                pdf.cell(0, 7, "Month-to-date", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(4)

        def row(values: tuple[str, ...], widths: tuple[float, ...], *, header: bool = False,
                shaded: bool = False, height: float = 8) -> None:
            pdf.set_font("ReportThai", size=11)
            fill_color = CARD_TINTS[0] if header else (247, 246, 252)
            pdf.set_fill_color(*fill_color)
            pdf.set_text_color(25, 47, 55)
            for index, (value, width) in enumerate(zip(values, widths, strict=True)):
                pdf.cell(width, height, value, align="R" if index else "L", fill=header or shaded)
            pdf.ln(height)

        _dashboard(pdf, start, end, summary, month_to_date=month_to_date)
        heading(daily_title)
        daily_widths = (64, 37, pdf.epw - 101)
        row(table_labels, daily_widths, header=True, height=7)
        counts: Counter[date] = Counter(
            transaction.occurred_at.astimezone(BANGKOK).date() for transaction in summary.transactions
        )
        for index, (day, amount) in enumerate(summary.by_day.items()):
            row((day.isoformat(), str(counts[day]), f"{amount:,.2f}"), daily_widths,
                shaded=index % 2 == 0, height=7)
        suffix = "-month-to-date" if month_to_date else ""
        return f"money-insight-monthly-{start:%Y-%m}{suffix}.pdf", bytes(pdf.output())
    except (OSError, ValueError, KeyError, TTLibError, FPDFException) as error:
        raise MonthlyPdfError("Local PDF font or renderer unavailable.") from error
