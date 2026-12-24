"""Top 3 funds by Sharpe ratio within a risk grade.  Usage: python recommender.py [Low|Moderate|High]"""
import sys
from pathlib import Path
import pandas as pd

HERE = Path(__file__).resolve().parent
NAME = "07_scheme_performance_clean.csv"
GRADES = ("Low", "Moderate", "High")


def recommend(risk_appetite, top_n=3):
    grade = risk_appetite.strip().title()
    if grade not in GRADES:
        raise ValueError(f"Risk appetite must be one of {GRADES}, got {risk_appetite!r}")
    path = next((p for p in (HERE / NAME, HERE / "data/processed" / NAME,
                             HERE.parent / "data/processed" / NAME) if p.exists()), None)
    if path is None:
        raise FileNotFoundError(f"{NAME} not found near {HERE}")
    df = pd.read_csv(path)
    cols = ["scheme_name", "category", "risk_grade", "sharpe_ratio", "return_3yr_pct", "expense_ratio_pct"]
    out = df[df.risk_grade == grade].nlargest(top_n, "sharpe_ratio")[cols].reset_index(drop=True)
    out.index += 1
    return out


if __name__ == "__main__":
    choice = sys.argv[1] if len(sys.argv) > 1 else input("Risk appetite (Low/Moderate/High): ")
    try:
        print(recommend(choice).to_string())
    except ValueError as e:
        sys.exit(str(e))
