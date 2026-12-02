"""Plotly figures for Bangkok spending summaries."""

from datetime import date
from decimal import Decimal

import plotly.graph_objects as go

from services.spending import EXPENSE_CATEGORIES, ZERO, SpendingSummary

PURPLE = "#724ae0"
COLORS = dict(zip(EXPENSE_CATEGORIES, (
    "#c36413", "#235ccd", "#238347", "#bb3675", "#0084ad",
    "#6d42c1", "#b84038", "#00846f", "#aa7600", "#59677e",
), strict=True))
COLORS.update({"ค่าอินเทอร์เน็ต": "#b84038", "ค่าสินค้าทั่วไป": "#aa7600"})
EXTRA_CATEGORY_COLORS = ("#235ccd", "#bd3678", "#34853f", "#693c8c", "#9b563a", "#466d19")


def _style(figure: go.Figure, height: int = 295) -> go.Figure:
    figure.update_layout(
        template="plotly_white", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="system-ui, sans-serif", color="#485371", size=12),
        hoverlabel=dict(bgcolor="#242046", font_color="white"),
        margin=dict(l=10, r=12, t=12, b=12), height=height,
    )
    figure.update_xaxes(gridcolor="#ecedf6", zerolinecolor="#dce0ee", automargin=True)
    figure.update_yaxes(gridcolor="#ecedf6", zerolinecolor="#dce0ee", automargin=True)
    return figure


def daily_trend_chart(summary: SpendingSummary) -> go.Figure:
    days = sorted(summary.by_day)
    dates = [day.isoformat() for day in days]
    amounts = [float(summary.by_day[day]) for day in days]
    shared = dict(x=dates, y=amounts,
                  customdata=[[day.strftime("%d %b %Y"), f"{summary.by_day[day]:,.2f}"] for day in days],
                  hovertemplate="%{customdata[0]}<br>THB %{customdata[1]}<extra></extra>")
    if len(days) <= 2:
        trace = go.Bar(**shared, marker_color=PURPLE, width=.47, marker_cornerradius=6)
    else:
        trace = go.Scatter(
            **shared, mode="lines+markers", line=dict(color=PURPLE, width=3),
            marker=dict(size=6, line=dict(color="white", width=1)),
            fill="tozeroy", fillcolor="rgba(114,74,224,.12)",
        )
    figure = _style(go.Figure(trace))
    # A category axis keeps Bangkok date buckets independent of browser time zones.
    ticks = days if len(days) <= 7 else days[::5]
    if ticks and ticks[-1] != days[-1]:
        ticks = ticks + [days[-1]] if (days[-1] - ticks[-1]).days >= 3 else ticks[:-1] + [days[-1]]
    figure.update_xaxes(
        type="category", categoryorder="array", categoryarray=dates, showgrid=False,
        tickvals=[day.isoformat() for day in ticks], ticktext=[day.strftime("%d %b") for day in ticks],
    )
    figure.update_yaxes(title="THB", tickformat=",.0f", rangemode="tozero")
    return figure


def category_chart(totals: dict[str, Decimal], *, donut: bool) -> go.Figure:
    categories = sorted(totals, key=lambda category: (-totals[category], category))
    if donut:
        categories = [category for category in categories if totals[category] > 0]
    amounts = [float(totals[category]) for category in categories]
    assigned = {}
    used = set()
    for category in sorted(totals, key=lambda name: (name not in COLORS, name)):
        preferred = COLORS.get(category)
        if preferred is not None and preferred not in used:
            assigned[category] = preferred
            used.add(preferred)
            continue
        color = next((value for value in (*EXTRA_CATEGORY_COLORS, *COLORS.values()) if value not in used), None)
        if color is None:
            color = f"hsl({len(used) * 137.508 % 360:.2f}, 65%, 44%)"
        assigned[category] = color
        used.add(color)
    colors = [assigned[category] for category in categories]
    if donut:
        figure = go.Figure(go.Pie(
            labels=categories, values=amounts, sort=False, hole=.68, showlegend=True,
            marker=dict(colors=colors, line=dict(color="#ffffff", width=3)),
            customdata=[f"{totals[category]:,.2f}" for category in categories],
            textinfo="none", hovertemplate="%{label}<br>THB %{customdata} · %{percent}<extra></extra>",
        ))
        figure.update_layout(legend=dict(orientation="h", x=.5, xanchor="center", y=-.04,
                                         font=dict(size=11)))
        total = sum((totals[category] for category in categories), ZERO)
        figure.add_annotation(text=f"<b>{total:,.2f}</b><br>THB", showarrow=False, font_size=17)
    else:
        figure = go.Figure(go.Bar(
            x=amounts, y=categories, orientation="h",
            marker=dict(color=colors, cornerradius=6),
            customdata=[f"{totals[category]:,.2f}" for category in categories],
            hovertemplate="%{y}<br>THB %{customdata}<extra></extra>",
        ))
        figure.update_xaxes(title="THB", tickformat=",.0f")
        figure.update_yaxes(autorange="reversed", showgrid=False)
    return _style(figure)


def monthly_chart(totals: dict[date, Decimal], selected_month: int | None = None) -> go.Figure:
    figure = _style(go.Figure(go.Bar(
        x=[month.strftime("%b %Y") for month in totals],
        y=[float(value) for value in totals.values()],
        marker=dict(color=[PURPLE if month.month == selected_month else "#3e71e8" for month in totals],
                    cornerradius=7),
        customdata=[f"{value:,.2f}" for value in totals.values()],
        hovertemplate="%{x}<br>THB %{customdata}<extra></extra>",
    )))
    figure.update_xaxes(type="category", showgrid=False)
    figure.update_yaxes(title="THB", tickformat=",.0f", rangemode="tozero")
    return figure
