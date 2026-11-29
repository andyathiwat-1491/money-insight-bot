# Money Insight dashboard

Run the dashboard with `python -m streamlit run dashboard/app.py` from the repository root. The app binds to `127.0.0.1` and uses an existing Demo SQLite file in read-only mode. Demo reset still requires an explicitly isolated database and a typed confirmation. Production reads through the user's Supabase Auth session and owner-scoped RLS. Preview and TEST remain available through their existing bot and CLI entry points.

## Navigation and filters

| Section | What it shows |
|---|---|
| Overview | Total spending, matching transaction count, average daily spending, leading category, daily trend, category mix, and recent transactions |
| Spending Trends | Daily totals for the date range and available monthly totals for the selected year |
| Category Analysis | A donut for spending shares and a ranked horizontal bar chart, with the same category colors across both |
| Transaction History | Newest-first expenses, paginated after filtering. Search by description, category, Bangkok date, or THB amount. |
| Spending Insights | Leading category, highest recorded spending day, and the number of days with recorded expenses |
| Monthly Comparison | Calendar-month totals when at least two months have matching records |

The sidebar's year, month, Bangkok date range, and categories narrow the detail views. Monthly charts use the selected year and categories across entire calendar months. Only months with matching records are shown, and the current month may be incomplete. The daily average includes every calendar day in the selected range. Overview and detail charts show empty states when no matching expenses are available. All financial values are displayed in THB.

The published screenshots use generated transactions in an isolated Demo database. [Desktop overview](images/dashboard-overview.png) · [Category analysis](images/dashboard-categories.png) · [Mobile overview](images/dashboard-mobile.png)
