#!/usr/bin/env python
"""
Bluestock MF Capstone - Day 2 pipeline
  1. Clean the 10 raw CSVs      -> data/processed/<name>_clean.csv
  2. Write star schema          -> sql/schema.sql   (fact_aum DDL inferred from 03_aum CSV)
  3. Load into SQLite           -> bluestock_mf.db  (SQLAlchemy + df.to_sql)
  4. Verify row counts / FKs / run sql/queries.sql
  5. Generate                   -> data_dictionary.md

Run from the project root:   python day2_pipeline.py
Raw files must be in data/raw/ and start with their number: 01_*.csv ... 10_*.csv
"""
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, event

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "raw"
PROC = ROOT / "data" / "processed"
SQL_DIR = ROOT / "sql"
DB = ROOT / "bluestock_mf.db"
SCHEMA = SQL_DIR / "schema.sql"
QUERIES = SQL_DIR / "queries.sql"
DICT_MD = ROOT / "data_dictionary.md"

PROC.mkdir(parents=True, exist_ok=True)
SQL_DIR.mkdir(parents=True, exist_ok=True)


# ----------------------------------------------------------------- helpers
def log(msg=""):
    print(msg)


def find_raw(num: int) -> Path:
    hits = sorted(RAW.glob(f"{num:02d}_*.csv"))
    if not hits:
        sys.exit(f"ERROR: no file matching {num:02d}_*.csv in {RAW}")
    return hits[0]


def snake(c: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "_", str(c).strip()).strip("_").lower()


def parse_dates(s: pd.Series) -> pd.Series:
    """ISO first, then mixed formats (day-first) for whatever is left."""
    s = s.astype("string").str.strip()
    out = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    rest = out.isna() & s.notna()
    if rest.any():
        out[rest] = pd.to_datetime(s[rest], format="mixed", dayfirst=True, errors="coerce")
    return out


def to_num(s: pd.Series) -> pd.Series:
    s = s.astype("string").str.replace(r"[₹,\s]|Rs\.?", "", regex=True)
    return pd.to_numeric(s, errors="coerce")


def base_clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [snake(c) for c in df.columns]
    for c in df.columns:
        if df[c].dtype == object or str(df[c].dtype).startswith("string"):
            df[c] = df[c].astype("string").str.strip().replace("", pd.NA)
    return df


def auto_types(df: pd.DataFrame) -> pd.DataFrame:
    """Parse *date* columns; convert text columns that are >=90% numeric."""
    for c in df.columns:
        if "date" in c:
            df[c] = parse_dates(df[c])
        elif not pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_datetime64_any_dtype(df[c]):
            conv = to_num(df[c])
            nn = df[c].notna().sum()
            if nn and conv.notna().sum() / nn >= 0.9:
                df[c] = conv
    return df


def save(df: pd.DataFrame, raw_path: Path) -> Path:
    out = PROC / f"{raw_path.stem}_clean.csv"
    df.to_csv(out, index=False, date_format="%Y-%m-%d")
    return out


# ----------------------------------------------------------------- cleaners
def clean_fund_master(df):
    df = auto_types(base_clean(df))
    n0 = len(df)
    df = df.dropna(subset=["amfi_code"]).drop_duplicates("amfi_code", keep="last")
    df["amfi_code"] = df["amfi_code"].astype(int)
    log(f"  fund_master: {n0} -> {len(df)} rows")
    bad = df[(df["expense_ratio_pct"] < 0.1) | (df["expense_ratio_pct"] > 2.5)]
    log(f"  fund_master: {len(bad)} funds with expense_ratio outside 0.1-2.5%")
    return df.reset_index(drop=True)


def clean_nav(df):
    df = base_clean(df)
    n0 = len(df)
    df["amfi_code"] = pd.to_numeric(df["amfi_code"], errors="coerce")
    df["date"] = parse_dates(df["date"])
    df["nav"] = to_num(df["nav"])
    bad = df["amfi_code"].isna() | df["date"].isna() | df["nav"].isna() | (df["nav"] <= 0)
    log(f"  nav: dropped {int(bad.sum())} rows (bad code/date or NAV null/<=0)")
    df = df[~bad].copy()
    df["amfi_code"] = df["amfi_code"].astype(int)

    before = len(df)
    df = df.sort_values(["amfi_code", "date"]).drop_duplicates(["amfi_code", "date"], keep="last")
    log(f"  nav: removed {before - len(df)} duplicate (amfi_code, date) rows")

    frames = []
    for code, g in df.groupby("amfi_code"):
        idx = pd.date_range(g["date"].min(), g["date"].max(), freq="D")
        full = g.set_index("date")[["nav"]].reindex(idx)
        full["is_forward_filled"] = full["nav"].isna().astype(int)
        full["nav"] = full["nav"].ffill()
        full["amfi_code"] = code
        frames.append(full.rename_axis("date").reset_index())
    out = pd.concat(frames, ignore_index=True)[["amfi_code", "date", "nav", "is_forward_filled"]]
    log(f"  nav: {n0} raw -> {len(df)} valid -> {len(out)} after forward-fill "
        f"({int(out['is_forward_filled'].sum())} filled weekend/holiday rows)")
    return out


TYPE_MAP = {
    "sip": "SIP", "systematic investment plan": "SIP",
    "lumpsum": "Lumpsum", "lump sum": "Lumpsum", "lump-sum": "Lumpsum",
    "one time": "Lumpsum", "one-time": "Lumpsum", "purchase": "Lumpsum",
    "redemption": "Redemption", "redeem": "Redemption", "withdrawal": "Redemption", "sell": "Redemption",
}
KYC_ALLOWED = {"verified": "Verified", "pending": "Pending", "rejected": "Rejected"}
PAY_MAP = {"upi": "UPI", "net banking": "Net Banking", "netbanking": "Net Banking",
           "cheque": "Cheque", "check": "Cheque", "mandate": "Mandate"}


def clean_transactions(df, valid_codes):
    df = base_clean(df)
    n0 = len(df)
    df = df.drop_duplicates()
    log(f"  transactions: removed {n0 - len(df)} exact duplicate rows")

    df["transaction_date"] = parse_dates(df["transaction_date"])
    df["amfi_code"] = pd.to_numeric(df["amfi_code"], errors="coerce")
    df["amount_inr"] = to_num(df["amount_inr"])

    key = df["transaction_type"].astype("string").str.lower().str.replace(r"\s+", " ", regex=True)
    df["transaction_type"] = key.map(TYPE_MAP)

    kyc = df["kyc_status"].astype("string").str.lower()
    mapped = kyc.map(KYC_ALLOWED)
    n_bad_kyc = int((mapped.isna() & kyc.notna()).sum())
    if n_bad_kyc:
        log(f"  transactions: {n_bad_kyc} kyc_status values outside {sorted(KYC_ALLOWED.values())} -> 'Unknown'")
    df["kyc_status"] = mapped.fillna("Unknown")

    for c in ("state", "city", "gender"):
        df[c] = df[c].astype("string").str.title()
    pm = df["payment_mode"].astype("string")
    df["payment_mode"] = pm.str.lower().map(PAY_MAP).fillna(pm.str.title())
    df["city_tier"] = df["city_tier"].astype("string").str.upper()
    df.loc[~df["city_tier"].isin(["T30", "B30"]), "city_tier"] = pd.NA
    df["annual_income_lakh"] = to_num(df["annual_income_lakh"]).where(lambda s: s >= 0)

    bad = (df["transaction_date"].isna() | df["amfi_code"].isna() | df["transaction_type"].isna()
           | df["amount_inr"].isna() | (df["amount_inr"] <= 0) | df["investor_id"].isna())
    log(f"  transactions: dropped {int(bad.sum())} rows (bad date/type/code or amount<=0)")
    df = df[~bad].copy()
    df["amfi_code"] = df["amfi_code"].astype(int)

    orphan = ~df["amfi_code"].isin(valid_codes)
    log(f"  transactions: dropped {int(orphan.sum())} rows whose amfi_code is not in fund master")
    df = df[~orphan]

    df = df.sort_values(["transaction_date", "investor_id", "amfi_code", "transaction_type"]).reset_index(drop=True)
    df.insert(0, "transaction_id", np.arange(1, len(df) + 1))
    log(f"  transactions: {n0} raw -> {len(df)} clean")
    return df


RETURN_COLS = ["return_1yr_pct", "return_3yr_pct", "return_5yr_pct", "benchmark_3yr_pct"]
NUM_COLS = RETURN_COLS + ["alpha", "beta", "sharpe_ratio", "sortino_ratio", "std_dev_ann_pct",
                          "max_drawdown_pct", "aum_crore", "expense_ratio_pct", "morningstar_rating"]


def clean_performance(df):
    df = base_clean(df)
    df = df.drop_duplicates("amfi_code", keep="last")
    df["amfi_code"] = pd.to_numeric(df["amfi_code"], errors="coerce")
    df = df.dropna(subset=["amfi_code"])
    df["amfi_code"] = df["amfi_code"].astype(int)
    for c in NUM_COLS:
        raw = df[c]
        df[c] = to_num(raw)
        coerced = int((df[c].isna() & raw.notna()).sum())
        if coerced:
            log(f"  performance: {coerced} non-numeric values in {c} -> NaN")

    notes = pd.Series([[] for _ in range(len(df))], index=df.index)

    def flag(mask, text):
        for i in df.index[mask.fillna(False)]:
            notes[i].append(text)

    for c in RETURN_COLS:
        flag(df[c].isna(), f"{c} missing")
        flag(df[c].abs() > 100, f"{c} abs>100")
    flag((df["expense_ratio_pct"] < 0.1) | (df["expense_ratio_pct"] > 2.5), "expense_ratio outside 0.1-2.5")
    flag(df["expense_ratio_pct"].isna(), "expense_ratio missing")
    flag((df["max_drawdown_pct"] > 0) | (df["max_drawdown_pct"] < -100), "max_drawdown out of range")
    flag((df["beta"] < 0) | (df["beta"] > 3), "beta out of range")
    flag(df["sharpe_ratio"] < 0, "negative sharpe_ratio")
    flag(df["std_dev_ann_pct"] <= 0, "std_dev<=0")
    flag(df["aum_crore"] <= 0, "aum<=0")
    flag(~df["morningstar_rating"].isin([1, 2, 3, 4, 5]), "morningstar_rating not 1-5")

    df["anomaly_flag"] = notes.map(lambda n: int(len(n) > 0))
    df["anomaly_notes"] = notes.map("; ".join)
    log(f"  performance: {len(df)} rows, {int(df['anomaly_flag'].sum())} flagged as anomalies")
    return df.reset_index(drop=True)


def clean_generic(df):
    df = auto_types(base_clean(df))
    n0 = len(df)
    df = df.drop_duplicates()
    log(f"  generic: {n0} -> {len(df)} rows (exact duplicates removed)")
    return df.reset_index(drop=True)


# ----------------------------------------------------------------- schema
SCHEMA_SQL = """\
-- Bluestock MF Capstone - SQLite star schema
PRAGMA foreign_keys = ON;

-- ============ DIMENSIONS ============
CREATE TABLE dim_fund (
    amfi_code           INTEGER PRIMARY KEY,
    fund_house          TEXT NOT NULL,
    scheme_name         TEXT NOT NULL,
    category            TEXT,
    sub_category        TEXT,
    plan                TEXT CHECK (plan IN ('Direct','Regular')),
    launch_date         TEXT,
    benchmark           TEXT,
    expense_ratio_pct   REAL,
    exit_load_pct       REAL,
    min_sip_amount      REAL,
    min_lumpsum_amount  REAL,
    fund_manager        TEXT,
    risk_category       TEXT,
    sebi_category_code  TEXT
);

CREATE TABLE dim_date (
    date_key     INTEGER PRIMARY KEY,          -- YYYYMMDD
    full_date    TEXT NOT NULL UNIQUE,         -- YYYY-MM-DD
    year         INTEGER NOT NULL,
    quarter      INTEGER NOT NULL,
    month        INTEGER NOT NULL,
    month_name   TEXT NOT NULL,
    year_month   TEXT NOT NULL,                -- YYYY-MM
    day          INTEGER NOT NULL,
    day_of_week  INTEGER NOT NULL,             -- 0 = Monday
    day_name     TEXT NOT NULL,
    week_of_year INTEGER NOT NULL,
    is_weekend   INTEGER NOT NULL CHECK (is_weekend IN (0,1))
);

-- ============ FACTS ============
CREATE TABLE fact_nav (
    amfi_code         INTEGER NOT NULL,
    date_key          INTEGER NOT NULL,
    nav               REAL NOT NULL CHECK (nav > 0),
    is_forward_filled INTEGER NOT NULL DEFAULT 0 CHECK (is_forward_filled IN (0,1)),
    PRIMARY KEY (amfi_code, date_key),
    FOREIGN KEY (amfi_code) REFERENCES dim_fund(amfi_code),
    FOREIGN KEY (date_key)  REFERENCES dim_date(date_key)
);

CREATE TABLE fact_transactions (
    transaction_id     INTEGER PRIMARY KEY,
    investor_id        TEXT NOT NULL,
    date_key           INTEGER NOT NULL,
    amfi_code          INTEGER NOT NULL,
    transaction_type   TEXT NOT NULL CHECK (transaction_type IN ('SIP','Lumpsum','Redemption')),
    amount_inr         REAL NOT NULL CHECK (amount_inr > 0),
    state              TEXT,
    city               TEXT,
    city_tier          TEXT CHECK (city_tier IN ('T30','B30')),
    age_group          TEXT,
    gender             TEXT,
    annual_income_lakh REAL,
    payment_mode       TEXT,
    kyc_status         TEXT CHECK (kyc_status IN ('Verified','Pending','Rejected','Unknown')),
    FOREIGN KEY (amfi_code) REFERENCES dim_fund(amfi_code),
    FOREIGN KEY (date_key)  REFERENCES dim_date(date_key)
);

CREATE TABLE fact_performance (
    amfi_code          INTEGER PRIMARY KEY,
    scheme_name        TEXT,
    fund_house         TEXT,
    category           TEXT,
    plan               TEXT,
    return_1yr_pct     REAL,
    return_3yr_pct     REAL,
    return_5yr_pct     REAL,
    benchmark_3yr_pct  REAL,
    alpha              REAL,
    beta               REAL,
    sharpe_ratio       REAL,
    sortino_ratio      REAL,
    std_dev_ann_pct    REAL,
    max_drawdown_pct   REAL,
    aum_crore          REAL,
    expense_ratio_pct  REAL,
    morningstar_rating INTEGER,
    risk_grade         TEXT,
    anomaly_flag       INTEGER NOT NULL DEFAULT 0 CHECK (anomaly_flag IN (0,1)),
    anomaly_notes      TEXT,
    FOREIGN KEY (amfi_code) REFERENCES dim_fund(amfi_code)
);

CREATE INDEX idx_nav_date      ON fact_nav(date_key);
CREATE INDEX idx_txn_date      ON fact_transactions(date_key);
CREATE INDEX idx_txn_fund      ON fact_transactions(amfi_code);
CREATE INDEX idx_txn_type      ON fact_transactions(transaction_type);
CREATE INDEX idx_txn_state     ON fact_transactions(state);
"""


def aum_ddl(df: pd.DataFrame) -> str:
    cols = ["    aum_id INTEGER PRIMARY KEY AUTOINCREMENT"]
    for c in df.columns:
        dt = df[c].dtype
        if pd.api.types.is_integer_dtype(dt):
            t = "INTEGER"
        elif pd.api.types.is_float_dtype(dt):
            t = "REAL"
        else:
            t = "TEXT"
        cols.append(f"    {c} {t}")
    if "amfi_code" in df.columns:
        cols.append("    FOREIGN KEY (amfi_code) REFERENCES dim_fund(amfi_code)")
    return ("\n-- fact_aum: columns inferred from 03_aum_by_fund_house.csv\n"
            "CREATE TABLE fact_aum (\n" + ",\n".join(cols) + "\n);\n")


def build_dim_date(dates: pd.Series) -> pd.DataFrame:
    start = pd.Timestamp(year=int(dates.min().year), month=1, day=1)
    end = pd.Timestamp(year=int(dates.max().year), month=12, day=31)
    d = pd.DataFrame({"full": pd.date_range(start, end, freq="D")})
    out = pd.DataFrame({
        "date_key": d["full"].dt.strftime("%Y%m%d").astype(int),
        "full_date": d["full"].dt.strftime("%Y-%m-%d"),
        "year": d["full"].dt.year,
        "quarter": d["full"].dt.quarter,
        "month": d["full"].dt.month,
        "month_name": d["full"].dt.month_name(),
        "year_month": d["full"].dt.strftime("%Y-%m"),
        "day": d["full"].dt.day,
        "day_of_week": d["full"].dt.dayofweek,
        "day_name": d["full"].dt.day_name(),
        "week_of_year": d["full"].dt.isocalendar().week.astype(int),
        "is_weekend": (d["full"].dt.dayofweek >= 5).astype(int),
    })
    return out


def date_key(s: pd.Series) -> pd.Series:
    return s.dt.strftime("%Y%m%d").astype(int)


def iso(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.strftime("%Y-%m-%d")
    return df


# ----------------------------------------------------------------- data dictionary
DEFS = {
    "amfi_code": "AMFI scheme code - unique identifier of a mutual fund scheme",
    "date": "NAV date (calendar day)",
    "nav": "Net Asset Value per unit, INR",
    "is_forward_filled": "1 if NAV was carried forward from the previous trading day (weekend/holiday), else 0",
    "fund_house": "Asset management company (AMC) managing the scheme",
    "scheme_name": "Full scheme name",
    "category": "SEBI broad category (Equity / Debt / ...) or fund category",
    "sub_category": "SEBI sub-category (Large Cap, Gilt, Liquid, ...)",
    "plan": "Direct or Regular plan",
    "launch_date": "Scheme launch date",
    "benchmark": "Benchmark index the scheme is measured against",
    "expense_ratio_pct": "Total expense ratio (annual fee), % of AUM",
    "exit_load_pct": "Exit load charged on early redemption, %",
    "min_sip_amount": "Minimum SIP instalment, INR",
    "min_lumpsum_amount": "Minimum lumpsum investment, INR",
    "fund_manager": "Lead fund manager",
    "risk_category": "SEBI riskometer category",
    "sebi_category_code": "Internal SEBI category code",
    "transaction_id": "Surrogate key assigned during cleaning",
    "investor_id": "Anonymised investor identifier",
    "transaction_date": "Date of the transaction",
    "transaction_type": "SIP / Lumpsum / Redemption (standardised)",
    "amount_inr": "Transaction amount, INR (> 0)",
    "state": "Investor state",
    "city": "Investor city",
    "city_tier": "T30 = top-30 cities, B30 = beyond top-30",
    "age_group": "Investor age bucket",
    "gender": "Investor gender",
    "annual_income_lakh": "Investor annual income, INR lakh",
    "payment_mode": "UPI / Net Banking / Cheque / Mandate",
    "kyc_status": "KYC status: Verified / Pending / Rejected (Unknown = invalid source value)",
    "return_1yr_pct": "1-year return, %",
    "return_3yr_pct": "3-year return, %",
    "return_5yr_pct": "5-year return, %",
    "benchmark_3yr_pct": "Benchmark 3-year return, %",
    "alpha": "Excess return versus benchmark",
    "beta": "Sensitivity to benchmark movements",
    "sharpe_ratio": "Return per unit of total risk",
    "sortino_ratio": "Return per unit of downside risk",
    "std_dev_ann_pct": "Annualised standard deviation of returns, %",
    "max_drawdown_pct": "Largest peak-to-trough fall, % (negative)",
    "aum_crore": "Assets under management, INR crore",
    "morningstar_rating": "Morningstar star rating (1-5)",
    "risk_grade": "Risk grade label",
    "anomaly_flag": "1 if any validation rule failed for this row (added during cleaning)",
    "anomaly_notes": "Which validation rules failed (added during cleaning)",
}


SOURCES = {
    1: "AMFI India scheme list / mfdata.in (expense ratio) - provided with the Bluestock brief",
    2: "mfapi.in historical NAV (real AMFI values as anchor, simulated forward) - business days only in the raw file",
    3: "AMFI quarterly AUM reports",
    4: "AMFI Monthly Notes (industry SIP data)",
    5: "AMFI category-wise net inflows, FY 2024-25",
    6: "AMFI published folio milestones",
    7: "Computed from NAV history and benchmark data (see brief, section 3.1)",
    8: "Synthetic transactions for 5,000 investors using real geographic/demographic distributions",
    9: "Top equity holdings as of Dec 2025 (provided dataset)",
    10: "NSE / BSE daily index closing values",
}

FILE_DEFS = {
    1: {
        "amfi_code": "AMFI unique scheme code (e.g. 125497 = HDFC Top 100 Direct)",
        "fund_house": "AMC name (e.g. SBI Mutual Fund, HDFC Mutual Fund)",
        "scheme_name": "Full official AMFI scheme name",
        "category": "Equity / Debt / Hybrid",
        "sub_category": "Large Cap / Mid Cap / Small Cap / Liquid / etc.",
        "plan": "Regular or Direct",
        "launch_date": "Fund launch date (YYYY-MM-DD)",
        "benchmark": "Official benchmark index of the scheme",
        "expense_ratio_pct": "Annual expense ratio, % (valid range checked: 0.1-2.5)",
        "exit_load_pct": "Exit load, % (0 for Liquid/Index funds)",
        "fund_manager": "Name of primary fund manager",
        "risk_category": "SEBI risk category: Low / Moderate / High / Very High",
        "sebi_category_code": "Internal code: EC01 = Large Cap, EC03 = Small Cap, DC01 = Liquid",
    },
    2: {
        "amfi_code": "Foreign key to fund master",
        "date": "NAV date. Raw file has business days only; cleaned file has every calendar day (weekends/holidays forward-filled)",
        "nav": "NAV in Rs. per unit (validated > 0)",
        "is_forward_filled": "1 = NAV carried forward from previous trading day (added during cleaning), 0 = original value",
    },
    3: {
        "date": "Quarter-end reporting date of the AUM snapshot",
        "fund_house": "AMC name",
        "aum_lakh_crore": "AUM in Rs. lakh crore",
        "aum_crore": "AUM in Rs. crore (= aum_lakh_crore x 100,000)",
        "num_schemes": "Number of schemes managed by the fund house",
    },
    4: {
        "month": "Month, YYYY-MM",
        "sip_inflow_crore": "Total SIP inflows, Rs. crore",
        "active_sip_accounts_crore": "Actively contributing SIP accounts, crore",
        "new_sip_accounts_lakh": "New SIP registrations in the month, lakh accounts",
        "sip_aum_lakh_crore": "Total SIP assets under management, Rs. lakh crore",
        "yoy_growth_pct": "Year-over-year growth in SIP inflows, %",
    },
    5: {
        "month": "Month, YYYY-MM (FY 2024-25: Apr 2024 - Mar 2025)",
        "category": "Fund category (Large Cap, Mid Cap, Small Cap, Flexi Cap, ELSS, Liquid, Gilt, Hybrid, ...)",
        "net_inflow_crore": "Net inflow (subscriptions minus redemptions) for the category, Rs. crore",
    },
    6: {
        "month": "Milestone month, YYYY-MM (not every month is present)",
        "total_folios_crore": "Total mutual fund folios, crore",
        "equity_folios_crore": "Equity scheme folios, crore",
        "debt_folios_crore": "Debt scheme folios, crore",
        "hybrid_folios_crore": "Hybrid scheme folios, crore",
        "others_folios_crore": "Other scheme folios, crore",
    },
    7: {
        "amfi_code": "Foreign key to fund master (one row per scheme)",
        "return_1yr_pct": "1-year absolute return, %",
        "return_3yr_pct": "3-year CAGR, %",
        "return_5yr_pct": "5-year CAGR, %",
        "benchmark_3yr_pct": "Benchmark index 3-year CAGR for comparison, %",
        "alpha": "Return above benchmark (return_3yr_pct - benchmark_3yr_pct)",
        "beta": "Sensitivity to market (1.0 = moves with the market)",
        "sharpe_ratio": "Risk-adjusted return; higher is better, > 1 is good. Negative values are flagged",
        "sortino_ratio": "Like Sharpe but penalises only downside volatility",
        "std_dev_ann_pct": "Annualised standard deviation of daily returns, %",
        "max_drawdown_pct": "Worst peak-to-trough decline, % (negative value)",
        "morningstar_rating": "1-5 star rating (simulated, based on Sharpe)",
        "anomaly_flag": "1 if any validation rule failed for the row (added during cleaning)",
        "anomaly_notes": "Which rules failed: non-numeric/missing returns, expense ratio outside 0.1-2.5, negative Sharpe, etc. (added during cleaning)",
    },
    8: {
        "transaction_id": "Surrogate primary key (added during cleaning)",
        "investor_id": "Unique investor identifier (INV000001 - INV005000)",
        "transaction_date": "Date of the SIP / Lumpsum / Redemption",
        "amfi_code": "Fund in which the transaction occurred (foreign key to fund master)",
        "transaction_type": "SIP / Lumpsum / Redemption (standardised)",
        "amount_inr": "Transaction amount in Rs. (validated > 0)",
        "state": "Investor's state (12 Indian states)",
        "city": "Investor's city",
        "city_tier": "T30 (top 30 cities) or B30 (beyond top 30) per AMFI classification",
        "age_group": "18-25 / 26-35 / 36-45 / 46-55 / 56+",
        "gender": "Male / Female",
        "annual_income_lakh": "Annual income, Rs. lakh",
        "payment_mode": "UPI / Net Banking / Mandate / Cheque",
        "kyc_status": "Verified (~92%) / Pending (~8%); other values become 'Unknown'",
    },
    9: {
        "amfi_code": "Fund holding the stock (foreign key to fund master)",
        "stock_symbol": "Exchange ticker of the stock",
        "stock_name": "Company name",
        "sector": "Sector of the stock (Banking, IT, Pharma, ...)",
        "weight_pct": "Weight of the stock in the fund's portfolio, %",
        "market_value_cr": "Market value of the holding, Rs. crore",
        "current_price_inr": "Stock price, Rs.",
        "portfolio_date": "Portfolio disclosure date (Dec 2025)",
    },
    10: {
        "date": "Trading date",
        "index_name": "Index identifier (NIFTY50, NIFTY100, NIFTY_MIDCAP150, BSE_SMALLCAP, ...)",
        "close_value": "Daily closing value of the index, points",
    },
}


def sql_type(dt):
    if pd.api.types.is_integer_dtype(dt):
        return "INTEGER"
    if pd.api.types.is_float_dtype(dt):
        return "REAL"
    if pd.api.types.is_datetime64_any_dtype(dt):
        return "DATE"
    return "TEXT"


def dict_section(title, src_name, df, target_table, n):
    lines = [f"### {title}", "",
             f"- **Source file:** `{src_name}` -> cleaned `data/processed/{Path(src_name).stem}_clean.csv`",
             f"- **Source reference:** {SOURCES[n]}",
             f"- **Warehouse table:** `{target_table}`",
             f"- **Rows (clean):** {len(df):,}", "",
             "| Column | Type | Business definition | Nulls |", "|---|---|---|---|"]
    for c in df.columns:
        d = FILE_DEFS.get(n, {}).get(c) or DEFS.get(c) or c.replace("_", " ").capitalize()
        lines.append(f"| `{c}` | {sql_type(df[c].dtype)} | {d} | {int(df[c].isna().sum())} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------- main
def main():
    files = {n: find_raw(n) for n in range(1, 11)}
    log("== 1. CLEANING ==")
    cleaned = {}
    src_rows = {}

    for n, p in files.items():
        raw = pd.read_csv(p, dtype=str, keep_default_na=False, na_values=["", "NA", "N/A", "null", "NULL", "nan"])
        src_rows[n] = len(raw)
        log(f"[{n:02d}] {p.name}: {len(raw):,} rows")
        if n == 1:
            df = clean_fund_master(raw)
            valid_codes = set(df["amfi_code"])
        elif n == 2:
            df = clean_nav(raw)
        elif n == 8:
            df = clean_transactions(raw, valid_codes)
        elif n == 7:
            df = clean_performance(raw)
        else:
            df = clean_generic(raw)
        cleaned[n] = df
        save(df, p)

    log("\n== 2. SCHEMA ==")
    schema_text = SCHEMA_SQL + aum_ddl(cleaned[3])
    SCHEMA.write_text(schema_text, encoding="utf-8")
    log(f"wrote {SCHEMA}")

    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript(schema_text)
    con.close()

    log("\n== 3. LOAD ==")
    engine = create_engine(f"sqlite:///{DB.as_posix()}")

    @event.listens_for(engine, "connect")
    def _fk(dbapi_con, _rec):
        dbapi_con.execute("PRAGMA foreign_keys=ON")

    nav, txn = cleaned[2], cleaned[8]
    dim_date = build_dim_date(pd.concat([nav["date"], txn["transaction_date"]]))

    fact_nav = nav.assign(date_key=date_key(nav["date"]))[["amfi_code", "date_key", "nav", "is_forward_filled"]]
    fact_txn = txn.assign(date_key=date_key(txn["transaction_date"])).drop(columns=["transaction_date"])
    fact_txn = fact_txn[["transaction_id", "investor_id", "date_key", "amfi_code", "transaction_type", "amount_inr",
                         "state", "city", "city_tier", "age_group", "gender", "annual_income_lakh",
                         "payment_mode", "kyc_status"]]
    perf = cleaned[7]
    perf = perf[perf["amfi_code"].isin(valid_codes)]

    loads = [
        ("dim_fund", iso(cleaned[1]), len(cleaned[1])),
        ("dim_date", dim_date, len(dim_date)),
        ("fact_nav", fact_nav, len(nav)),
        ("fact_transactions", fact_txn, len(txn)),
        ("fact_performance", perf, len(cleaned[7])),
        ("fact_aum", iso(cleaned[3]), len(cleaned[3])),
    ]
    for name, df, _ in loads:
        df.to_sql(name, engine, if_exists="append", index=False, chunksize=5000)
        log(f"loaded {name}: {len(df):,} rows")

    log("\n== 4. VERIFY ==")
    src_map = {"dim_fund": 1, "fact_nav": 2, "fact_aum": 3, "fact_transactions": 8, "fact_performance": 7}
    log(f"{'table':<20}{'source csv':>12}{'clean csv':>12}{'in db':>10}  status")
    con = sqlite3.connect(DB)
    ok = True
    for name, df, clean_n in loads:
        db_n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        src = src_rows.get(src_map.get(name), "-")
        status = "OK" if db_n == clean_n else "MISMATCH"
        ok &= db_n == clean_n
        log(f"{name:<20}{src!s:>12}{clean_n:>12}{db_n:>10}  {status}")
    log("(fact_nav: clean > source because weekend/holiday NAVs were forward-filled; "
        "fact_transactions/fact_performance may be < source if invalid rows were dropped - see cleaning log)")
    fk = con.execute("PRAGMA foreign_key_check").fetchall()
    log(f"foreign key violations: {len(fk)}")

    if QUERIES.exists():
        log("\n== 5. QUERY SMOKE TEST ==")
        text = QUERIES.read_text(encoding="utf-8")
        for stmt in [s.strip() for s in text.split(";") if re.search(r"\bSELECT\b|\bWITH\b", s, re.I)]:
            title = re.search(r"--\s*(Q\d+[^\n]*)", stmt)
            try:
                res = pd.read_sql_query(stmt, con)
                log(f"  {title.group(1) if title else 'query'}: {len(res)} rows")
            except Exception as e:  # noqa: BLE001
                ok = False
                log(f"  FAILED {title.group(1) if title else stmt[:40]}: {e}")
    con.close()

    log("\n== 6. DATA DICTIONARY ==")
    parts = ["# Data Dictionary - Bluestock MF Capstone", "",
             "Generated by `day2_pipeline.py`. Definitions follow the dataset schema reference in "
             "`Bluestock_MF_Capstone_Project.pdf`; columns marked 'added during cleaning' were created by the pipeline.", "",
             "## Star schema", "",
             "| Table | Grain | Keys |", "|---|---|---|",
             "| `dim_fund` | one row per scheme | PK `amfi_code` |",
             "| `dim_date` | one row per calendar day | PK `date_key` (YYYYMMDD) |",
             "| `fact_nav` | scheme x day NAV | PK (`amfi_code`,`date_key`); FK -> dim_fund, dim_date |",
             "| `fact_transactions` | one investor transaction | PK `transaction_id`; FK -> dim_fund, dim_date |",
             "| `fact_performance` | one row per scheme | PK/FK `amfi_code` -> dim_fund |",
             "| `fact_aum` | AUM by fund house | PK `aum_id` |", "",
             "## Source datasets", ""]
    titles = {1: "Fund master", 2: "NAV history", 3: "AUM by fund house", 4: "Monthly SIP inflows",
              5: "Category inflows", 6: "Industry folio count", 7: "Scheme performance",
              8: "Investor transactions", 9: "Portfolio holdings", 10: "Benchmark indices"}
    tables = {1: "dim_fund", 2: "fact_nav", 3: "fact_aum", 7: "fact_performance", 8: "fact_transactions"}
    for n in range(1, 11):
        parts.append(dict_section(f"{n:02d} - {titles[n]}", files[n].name, cleaned[n],
                                  tables.get(n, "(cleaned CSV only, not loaded)"), n))
    parts += ["### dim_date (generated)", "",
              "| Column | Type | Definition |", "|---|---|---|",
              "| `date_key` | INTEGER | YYYYMMDD surrogate key |", "| `full_date` | TEXT | ISO date |",
              "| `year`,`quarter`,`month`,`day` | INTEGER | Calendar parts |",
              "| `month_name`,`day_name` | TEXT | Names |", "| `year_month` | TEXT | YYYY-MM |",
              "| `day_of_week` | INTEGER | 0 = Monday |", "| `week_of_year` | INTEGER | ISO week |",
              "| `is_weekend` | INTEGER | 1 for Sat/Sun |", ""]
    DICT_MD.write_text("\n".join(parts), encoding="utf-8")
    log(f"wrote {DICT_MD}")

    log("\nDONE - all checks passed" if ok and not fk else "\nDONE - REVIEW WARNINGS ABOVE")


if __name__ == "__main__":
    main()
