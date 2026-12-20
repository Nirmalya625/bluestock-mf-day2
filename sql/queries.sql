-- Bluestock MF Capstone - 10 analytical queries (SQLite)

-- Q1: Top 5 funds by AUM
SELECT f.scheme_name, f.fund_house, p.aum_crore
FROM fact_performance p
JOIN dim_fund f ON f.amfi_code = p.amfi_code
ORDER BY p.aum_crore DESC
LIMIT 5;

-- Q2: Average NAV per month per fund
SELECT d.year_month, f.scheme_name, ROUND(AVG(n.nav), 4) AS avg_nav
FROM fact_nav n
JOIN dim_date d ON d.date_key = n.date_key
JOIN dim_fund f ON f.amfi_code = n.amfi_code
GROUP BY d.year_month, f.scheme_name
ORDER BY f.scheme_name, d.year_month;

-- Q3: SIP year-over-year growth (latest year may be partial)
WITH yearly AS (
    SELECT d.year, SUM(t.amount_inr) AS sip_amount, COUNT(*) AS sip_txns
    FROM fact_transactions t
    JOIN dim_date d ON d.date_key = t.date_key
    WHERE t.transaction_type = 'SIP'
    GROUP BY d.year
)
SELECT year, sip_amount, sip_txns,
       LAG(sip_amount) OVER (ORDER BY year) AS prev_year_amount,
       ROUND(100.0 * (sip_amount - LAG(sip_amount) OVER (ORDER BY year))
             / LAG(sip_amount) OVER (ORDER BY year), 2) AS yoy_growth_pct
FROM yearly
ORDER BY year;

-- Q4: Transactions by state
SELECT state,
       COUNT(*) AS txn_count,
       COUNT(DISTINCT investor_id) AS investors,
       ROUND(SUM(amount_inr), 0) AS total_amount_inr
FROM fact_transactions
GROUP BY state
ORDER BY txn_count DESC;

-- Q5: Funds with expense ratio below 1%
SELECT amfi_code, scheme_name, fund_house, plan, expense_ratio_pct
FROM dim_fund
WHERE expense_ratio_pct < 1
ORDER BY expense_ratio_pct;

-- Q6: Average returns and cost by category
SELECT category,
       COUNT(*) AS funds,
       ROUND(AVG(return_1yr_pct), 2) AS avg_1yr,
       ROUND(AVG(return_3yr_pct), 2) AS avg_3yr,
       ROUND(AVG(return_5yr_pct), 2) AS avg_5yr,
       ROUND(AVG(expense_ratio_pct), 2) AS avg_expense_ratio
FROM fact_performance
GROUP BY category
ORDER BY avg_3yr DESC;

-- Q7: Top 10 funds by Sharpe ratio
SELECT f.scheme_name, f.category, p.sharpe_ratio, p.return_3yr_pct, p.std_dev_ann_pct
FROM fact_performance p
JOIN dim_fund f ON f.amfi_code = p.amfi_code
ORDER BY p.sharpe_ratio DESC
LIMIT 10;

-- Q8: Net flow (inflow - redemptions) by fund house
SELECT fund_house, inflow, outflow, inflow - outflow AS net_flow
FROM (
    SELECT f.fund_house,
           SUM(CASE WHEN t.transaction_type IN ('SIP','Lumpsum') THEN t.amount_inr ELSE 0 END) AS inflow,
           SUM(CASE WHEN t.transaction_type = 'Redemption' THEN t.amount_inr ELSE 0 END) AS outflow
    FROM fact_transactions t
    JOIN dim_fund f ON f.amfi_code = t.amfi_code
    GROUP BY f.fund_house
)
ORDER BY net_flow DESC;

-- Q9: Average ticket size by age group and transaction type
SELECT age_group, transaction_type,
       COUNT(*) AS txns,
       ROUND(AVG(amount_inr), 0) AS avg_ticket_inr
FROM fact_transactions
GROUP BY age_group, transaction_type
ORDER BY age_group, transaction_type;

-- Q10: Monthly transaction trend by type
SELECT d.year_month, t.transaction_type,
       COUNT(*) AS txns,
       ROUND(SUM(t.amount_inr), 0) AS total_amount_inr
FROM fact_transactions t
JOIN dim_date d ON d.date_key = t.date_key
GROUP BY d.year_month, t.transaction_type
ORDER BY d.year_month, t.transaction_type;
