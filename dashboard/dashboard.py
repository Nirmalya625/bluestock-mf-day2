"""Builds 4 dashboard pages (PNG + PDF). Run: python dashboard/dashboard.py"""
from pathlib import Path
import pandas as pd, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages

OUT = Path(__file__).resolve().parent
D = OUT.parent / "data/processed"
load = lambda n: pd.read_csv(D / f"{n}_clean.csv")
fund, nav, aum, sip, cat, folio, perf, tx, bench = [load(n) for n in [
    "01_fund_master", "02_nav_history", "03_aum_by_fund_house", "04_monthly_sip_inflows", "05_category_inflows",
    "06_industry_folio_count", "07_scheme_performance", "08_investor_transactions", "10_benchmark_indices"]]
nav["date"], bench["date"] = pd.to_datetime(nav.date), pd.to_datetime(bench.date)
sip["date"], aum["date"] = pd.to_datetime(sip.month), pd.to_datetime(aum.date)
plt.rcParams.update({"axes.spines.top": False, "axes.spines.right": False, "axes.titleweight": "bold", "font.size": 9})
BLUE, ORANGE = "#1f4e99", "#f28c28"

def page(title):
    f = plt.figure(figsize=(16, 9), layout="constrained")
    f.suptitle(f"Bluestock MF | {title}", fontsize=18, color=BLUE, fontweight="bold")
    return f

# 1. Industry overview
p1 = page("Industry Overview"); g = p1.add_gridspec(3, 2, height_ratios=[.6, 2, 2])
k = g[0, :].subgridspec(1, 4)
for i, (label, val) in enumerate([("Industry AUM*", "Rs 81 lakh cr"), ("Peak monthly SIP", f"Rs {sip.sip_inflow_crore.max():,.0f} cr"),
        ("Peak folios", f"{folio.total_folios_crore.max():.2f} cr"), ("Schemes*", "1,908")]):
    a = p1.add_subplot(k[i]); a.axis("off"); a.set_facecolor("#eef3fb")
    a.text(.5, .65, val, ha="center", fontsize=22, color=BLUE, fontweight="bold"); a.text(.5, .15, label, ha="center")
a = p1.add_subplot(g[1:, 0]); t = aum.groupby("date").aum_lakh_crore.sum(); a.plot(t.index, t.values, marker="o", color=BLUE)
a.set_title("AUM of the 10 AMCs in data (Rs lakh cr)")
a = p1.add_subplot(g[1:, 1]); aum[aum.date == aum.date.max()].set_index("fund_house").aum_lakh_crore.sort_values().plot.barh(ax=a, color=BLUE)
a.set_title(f"AUM by AMC, {aum.date.max():%b %Y}"); a.set_ylabel("")
p1.text(.01, .005, "*Fixed figures from the project brief")

# 2. Fund performance
p2 = page("Fund Performance"); g = p2.add_gridspec(2, 2)
a = p2.add_subplot(g[0, 0])
for c, d in perf.groupby("risk_grade"):
    a.scatter(d.std_dev_ann_pct, d.return_3yr_pct, s=d.aum_crore / d.aum_crore.max() * 500, alpha=.6, label=c)
a.set(title="Return vs risk (bubble = AUM)", xlabel="Annualised std dev %", ylabel="3-year return %"); a.legend(markerscale=.4)
a = p2.add_subplot(g[0, 1]); a.axis("off"); a.set_title("Top 10 funds by Sharpe (excluding Liquid)")
top = perf[~perf.category.str.contains("Liquid")].nlargest(10, "sharpe_ratio")
tb = a.table(cellText=[[r.scheme_name.split(" - ")[0], r.category, r.sharpe_ratio, r.return_3yr_pct, r.expense_ratio_pct] for r in top.itertuples()],
             colLabels=["Fund", "Category", "Sharpe", "3Y %", "Expense %"], colWidths=[.46, .18, .11, .11, .14], bbox=[0, 0, 1, 1])
tb.auto_set_font_size(False); tb.set_fontsize(8)
a = p2.add_subplot(g[1, :]); best = perf[perf.amfi_code.isin(fund[fund.category == "Equity"].amfi_code)].nlargest(1, "sharpe_ratio").iloc[0]
s = nav[(nav.amfi_code == best.amfi_code) & (nav.is_forward_filled == 0)].set_index("date").nav
b = bench.pivot(index="date", columns="index_name", values="close_value")[["NIFTY50", "NIFTY100"]]
for n, x in [(best.scheme_name.split(" - ")[0], s), ("Nifty 50", b.NIFTY50), ("Nifty 100", b.NIFTY100)]:
    a.plot(x / x.iloc[0] * 100, label=n)
a.set_title("Top equity fund by Sharpe vs benchmarks (start = 100)"); a.legend()

# 3. Investor analytics
p3 = page("Investor Analytics"); g = p3.add_gridspec(2, 2)
a = p3.add_subplot(g[0, 0]); (tx.groupby("state").amount_inr.sum() / 1e7).sort_values().plot.barh(ax=a, color=BLUE); a.set(title="Transaction amount by state (Rs cr)", ylabel="")
a = p3.add_subplot(g[0, 1]); m = tx.groupby("transaction_type").amount_inr.sum()
a.pie(m, labels=m.index, autopct="%1.1f%%", wedgeprops={"width": .4}, pctdistance=.8); a.set_title("Transaction type split (by value)")
a = p3.add_subplot(g[1, 0]); tx[tx.transaction_type == "SIP"].groupby("age_group").amount_inr.mean().plot.bar(ax=a, color=ORANGE, rot=0); a.set(title="Average SIP amount by age (Rs)", xlabel="")
a = p3.add_subplot(g[1, 1]); v = tx.groupby(tx.transaction_date.str[:7]).size()
a.plot(v.index, v.values, marker="o", color=BLUE); a.set_title("Monthly transaction count"); a.tick_params(axis="x", rotation=60); a.set_ylim(0)

# 4. SIP and market trends
p4 = page("SIP & Market Trends"); g = p4.add_gridspec(2, 2)
a = p4.add_subplot(g[0, :]); a.bar(sip.date, sip.sip_inflow_crore, width=22, color=BLUE); a.set_title("SIP inflow (bars, Rs cr) and Nifty 50 (line)")
n = b.NIFTY50.resample("MS").last().loc[:sip.date.max()]; r = a.twinx(); r.plot(n.index, n.values, color=ORANGE, lw=2.5)
a = p4.add_subplot(g[1, 0]); h = cat.pivot(index="category", columns="month", values="net_inflow_crore")
im = a.imshow(h, aspect="auto", cmap="Blues"); a.set_yticks(range(len(h)), h.index); a.set_xticks(range(h.shape[1]), h.columns, rotation=60); a.set_title("Net inflow by category (Rs cr)"); p4.colorbar(im, ax=a)
a = p4.add_subplot(g[1, 1]); h.sum(axis=1).nlargest(5).sort_values().plot.barh(ax=a, color=BLUE); a.set(title="Top 5 categories, FY25 net inflow (Rs cr)", ylabel="")

with PdfPages(OUT / "Dashboard.pdf") as pdf:
    for i, f in enumerate([p1, p2, p3, p4], 1):
        f.savefig(OUT / f"page{i}.png", dpi=110); pdf.savefig(f)
