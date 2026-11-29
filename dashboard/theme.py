"""Visual styles for Money Insight's light dashboard."""

STYLES = """
<style>
    :root { --mi-ink: #171b36; --mi-muted: #596380; --mi-border: #e8eaf4; }
    [data-testid="stHeader"] { background: #f6f7fc; }
    .stAppDeployButton, .stDeployButton { display: none; }
    [data-testid="stMainBlockContainer"] {
        max-width: 1520px; padding: 4.15rem 2.25rem 2rem !important;
    }
    [data-testid="stSidebar"] { border-right: 1px solid #e6e8f3; }
    [data-testid="stSidebarContent"] [data-testid="stSidebarUserContent"] { padding-top: .85rem; }
    [data-testid="stSidebar"] hr { margin: .3rem 0 .45rem; }
    [data-testid="stSidebar"] [role="radiogroup"] { gap: .27rem; }
    [data-testid="stSidebar"] [role="radiogroup"] label {
        padding: .42rem .57rem; border-radius: .64rem; margin: 0; width: 100%;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
        background: #eae3ff; box-shadow: inset 3px 0 #7047df;
    }
    [data-testid="stSidebar"] [role="radiogroup"] label p { font-size: .88rem; font-weight: 600; }
    [data-testid="stVerticalBlockBorderWrapper"] > div { min-width: 0; }
    [data-testid="stVerticalBlock"][class*="st-key-panel_"] {
        background: white; border: 1px solid var(--mi-border); border-radius: 1.1rem;
        padding: 1.05rem 1.2rem .65rem; box-shadow: 0 5px 18px #23295008;
    }
    .mi-brand { display: flex; align-items: center; gap: .7rem; margin-bottom: .65rem; }
    .mi-brand-icon { display: grid; place-items: center; flex: 0 0 2.25rem; height: 2.25rem;
        background: linear-gradient(140deg,#8659f5,#5540d9); color: white;
        border-radius: .7rem; font-weight: 800; font-size: 1.28rem; }
    .mi-brand strong { display: block; color: var(--mi-ink); font-size: 1.02rem; }
    .mi-brand small { display: block; color: var(--mi-muted); font-size: .73rem; }
    .mi-hero {
        display: flex; justify-content: space-between; align-items: center; gap: 1rem;
        overflow: hidden; position: relative; isolation: isolate;
        padding: 1.55rem 1.8rem; border-radius: 1.22rem; color: #fff;
        background: radial-gradient(ellipse at 100% 10%, #8359dd 0%, transparent 65%),
                    linear-gradient(112deg,#2d205c,#5031ae 68%,#6344c9);
        box-shadow: 0 10px 25px #4f36972a;
    }
    .mi-hero::after { content: ""; position: absolute; z-index: -1; pointer-events: none;
        right: -3rem; top: -8rem; width: 24rem; height: 24rem; border-radius: 50%;
        border: 1px solid #ffffff42; box-shadow: 0 0 0 1.7rem #ffffff12, 0 0 0 3.4rem #ffffff0b;
    }
    .mi-hero h1 { color: #fff; margin: .15rem 0 .25rem; padding: 0; line-height: 1.12;
        font-size: clamp(1.8rem, 3.2vw, 2.75rem); letter-spacing: -.035em; }
    .mi-hero p { color: #f0eaff; margin: 0; font-size: .92rem; }
    .mi-period { flex: 0 0 auto; padding: .65rem .85rem; background: #25174e52;
        border: 1px solid #ffffff44; border-radius: .8rem; line-height: 1.4; }
    .mi-period small { display: block; color: #ede7ff; font-size: .72rem; }
    .mi-kpis { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: .8rem; }
    .mi-kpi { border: 1px solid var(--mi-border); border-radius: 1rem; padding: .86rem .94rem;
        background: linear-gradient(145deg,var(--mi-tint),#fff 75%);
        box-shadow: 0 5px 16px #2329500a; min-width: 0; }
    .mi-kpi-icon { display: grid; place-items: center; width: 1.85rem; height: 1.85rem;
        margin-bottom: .42rem; border-radius: .58rem; background: var(--mi-tint);
        color: var(--mi-accent); font-size: .98rem; font-weight: 800; }
    .mi-kpi-label { display: block; color: var(--mi-muted); font-size: .79rem; font-weight: 650; }
    .mi-kpi-value { display: block; color: var(--mi-ink); font-weight: 760; line-height: 1.28;
        margin: .26rem 0; font-size: clamp(1rem,1.8vw,1.55rem); overflow-wrap: anywhere; }
    .mi-kpi small { display: block; color: var(--mi-muted); font-size: .73rem; }
    @media (max-width: 1000px) { .mi-kpis { grid-template-columns: repeat(2,minmax(0,1fr)); } }
    @media (max-width: 700px) {
        [data-testid="stMainBlockContainer"] { padding: 4rem 1rem 1.5rem !important; }
        .mi-hero { align-items: flex-start; flex-direction: column; padding: 1.15rem; }
        .mi-kpis { gap: .55rem; }
        .mi-kpi { padding: .65rem; }
    }
    @media (max-width: 350px) { .mi-kpis { grid-template-columns: 1fr; } }
</style>
"""

BRAND = """
<div class="mi-brand">
    <span class="mi-brand-icon" aria-hidden="true">฿</span>
    <div><strong>Money Insight</strong><small>Spending analytics</small></div>
</div>
"""

KPI_COLORS = (
    ("#6037cb", "#efe8ff"), ("#235ccd", "#e7efff"),
    ("#087d73", "#e1f7f0"), ("#a3462c", "#ffebe3"),
)
