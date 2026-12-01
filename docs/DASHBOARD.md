# Money Insight dashboard

Run the dashboard with `python -m streamlit run dashboard/app.py` from the repository root. It binds to `127.0.0.1` and reads Production through the signed-in user's Supabase Auth session and owner-scoped RLS. Connection failures show an error and empty selections show an empty state.

## Navigation and filters

| Section | What it shows |
|---|---|
| Overview | Total spending, matching transaction count, average daily spending, leading category, daily trend, category mix, and recent transactions |
| Spending Trends | Daily totals for the date range and available monthly totals for the selected year |
| Category Analysis | A donut for spending shares and a ranked horizontal bar chart, with the same category colors across both |
| Transaction History | Newest-first expenses, paginated after filtering. Search by description, category, Bangkok date, or THB amount. |
| Spending Insights | Leading category, highest recorded spending day, and the number of days with recorded expenses |
| Monthly Comparison | Calendar-month totals when at least two months have matching records |

The sidebar's year, month, Bangkok date range, and categories narrow the detail views. Net spending subtracts verified, processed refunds on their own Bangkok booking date. The expense count and category shares use gross expenses. Category ranking lists refunds separately and transaction history shows refund rows as credits. Monthly charts show net totals for the selected year and categories across whole calendar months with recorded activity. The daily average includes every calendar day in the selected range. All financial values are displayed in THB.
