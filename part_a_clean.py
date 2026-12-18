import os
import numpy as np
import pandas as pd

MISSING_TOKENS = {"", "na", "null", "none", "nan"}


def is_missing_series(series: pd.Series) -> pd.Series:
    cleaned = series.astype(str).str.strip().str.lower()
    return series.isna() | cleaned.isin(MISSING_TOKENS)


def count_missing(series: pd.Series) -> int:
    return int(is_missing_series(series).sum())


def main() -> None:
    os.makedirs("outputs", exist_ok=True)

    df = pd.read_csv("data/raw_subscribers.csv", dtype=str, keep_default_na=False)
    plans_df = pd.read_csv("data/plans.csv", dtype=str, keep_default_na=False)

    valid_plan_ids = set(plans_df["plan_id"].astype(str).str.strip()) - MISSING_TOKENS

    df_no_exact_dups = df.drop_duplicates()

    tenure_num = pd.to_numeric(df["tenure_months"], errors="coerce")
    charges_num = pd.to_numeric(df["monthly_charges_inr"], errors="coerce")

    total_col = "total_billed_inr" if "total_billed_inr" in df.columns else "total_billed"
    total_num = pd.to_numeric(df[total_col], errors="coerce")

    tenure_missing = is_missing_series(df["tenure_months"])
    charges_missing = is_missing_series(df["monthly_charges_inr"])
    plan_missing = is_missing_series(df["plan_id"])
    signup_missing = is_missing_series(df["signup_date"])

    tenure_in_range = tenure_num.between(1, 72, inclusive="both")
    charges_positive = charges_num > 0
    billing_mask = (
        tenure_in_range
        & charges_positive
        & tenure_num.notna()
        & charges_num.notna()
        & total_num.notna()
    )
    expected_total = tenure_num * charges_num
    billing_mismatch = billing_mask & ((total_num - expected_total).abs() > 0.01)

    parsed_signup = pd.to_datetime(df["signup_date"], errors="coerce")
    unparseable_signup = (~signup_missing) & parsed_signup.isna()

    plan_trimmed = df["plan_id"].astype(str).str.strip()
    unknown_plan = (~plan_missing) & (~plan_trimmed.isin(valid_plan_ids))

    checks = [
        ("rows", int(len(df))),
        ("exact_duplicate_rows", int(df.duplicated().sum())),
        (
            "key_duplicate_rows_after_exact",
            int(df_no_exact_dups["subscriber_id"].duplicated().sum()),
        ),
        ("missing_tenure_months", count_missing(df["tenure_months"])),
        ("missing_monthly_charges_inr", count_missing(df["monthly_charges_inr"])),
        ("missing_support_calls_30d", count_missing(df["support_calls_30d"])),
        ("missing_plan_id", count_missing(df["plan_id"])),
        ("contract_distinct_raw", int(df["contract"].nunique(dropna=False))),
        ("city_distinct_raw", int(df["city"].nunique(dropna=False))),
        (
            "tenure_out_of_range",
            int(((~tenure_missing) & (~tenure_in_range)).sum()),
        ),
        (
            "monthly_charges_not_positive",
            int(((~charges_missing) & (~charges_positive)).sum()),
        ),
        ("billing_total_mismatch", int(billing_mismatch.sum())),
        ("unparseable_signup_date", int(unparseable_signup.sum())),
        ("unknown_plan_id", int(unknown_plan.sum())),
    ]

    audit_df = pd.DataFrame(checks, columns=["check", "value"])
    output_path = os.path.join("outputs", "audit_report.csv")
    audit_df.to_csv(output_path, index=False)

    print(audit_df.to_string(index=False))


if __name__ == "__main__":
    main()
