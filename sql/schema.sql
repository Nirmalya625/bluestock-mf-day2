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

-- fact_aum: columns inferred from 03_aum_by_fund_house.csv
CREATE TABLE fact_aum (
    aum_id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT,
    fund_house TEXT,
    aum_lakh_crore REAL,
    aum_crore INTEGER,
    num_schemes INTEGER
);
