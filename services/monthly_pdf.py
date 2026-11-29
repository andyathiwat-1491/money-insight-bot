"""Render a locally shaped Thai PDF of the existing monthly aggregates."""

import os
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from services.monthly_email import previous_month_summary, summarize_month
from services.spending import BANGKOK, EXPENSE_CATEGORIES, ZERO, SpendingSummary, Transaction, month_bounds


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

    labels = (
        "รายงานค่าใช้จ่ายรายเดือน", "สรุปค่าใช้จ่าย", "ค่าใช้จ่ายรวม", "จำนวนรายการ",
        "ค่าเฉลี่ยต่อวันปฏิทิน", "ไม่พบรายการค่าใช้จ่ายในเดือนนี้", "ค่าใช้จ่ายตามหมวดหมู่",
        "หมวดหมู่", "ยอดใช้จ่าย (บาท)", "รายละเอียดค่าใช้จ่ายรายวัน", "วันที่",
    )
    try:
        with TTFont(font) as face:
            cmap = face.getBestCmap() or {}
            required = set("".join((*labels, *EXPENSE_CATEGORIES)) + "0123456789.,- /()THBAsiaBangkok")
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
            pdf.set_text_color(18, 87, 77)
            pdf.set_font("ReportThai", size=23)
            pdf.cell(0, 13, title, new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(65, 84, 93)
            pdf.set_font("ReportThai", size=11)
            pdf.cell(0, 8, f"{start:%Y-%m-%d} - {end:%Y-%m-%d} / Asia/Bangkok",
                     new_x="LMARGIN", new_y="NEXT")
            if month_to_date:
                pdf.cell(0, 7, "Month-to-date", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(4)

        def section(title: str) -> None:
            pdf.set_text_color(18, 87, 77)
            pdf.set_font("ReportThai", size=15)
            pdf.cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")

        def row(values: tuple[str, ...], widths: tuple[float, ...], *, header: bool = False,
                shaded: bool = False, height: float = 8) -> None:
            pdf.set_font("ReportThai", size=11)
            fill_color = (221, 239, 234) if header else (244, 248, 247)
            pdf.set_fill_color(*fill_color)
            pdf.set_text_color(25, 47, 55)
            for index, (value, width) in enumerate(zip(values, widths, strict=True)):
                pdf.cell(width, height, value, align="R" if index else "L", fill=header or shaded)
            pdf.ln(height)

        heading(labels[0])
        section(labels[1])
        summary_widths = (104, pdf.epw - 104)
        row((labels[2], f"{summary.total:,.2f} THB"), summary_widths, shaded=True)
        row((labels[3], str(len(summary.transactions))), summary_widths)
        row((labels[4], f"{summary.daily_average:,.2f} THB"), summary_widths, shaded=True)
        if not summary.transactions:
            row((labels[5],), (pdf.epw,))
        pdf.ln(4)
        section(labels[6])
        row((labels[7], labels[8]), summary_widths, header=True)
        for index, category in enumerate(EXPENSE_CATEGORIES):
            row((category, f"{summary.by_category.get(category, ZERO):,.2f}"), summary_widths,
                shaded=index % 2 == 0)

        heading(labels[9])
        daily_widths = (64, 37, pdf.epw - 101)
        row((labels[10], labels[3], labels[8]), daily_widths, header=True, height=7)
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
