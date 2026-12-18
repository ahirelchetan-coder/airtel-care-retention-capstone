from collections import Counter
import hashlib
import json
import os
import random
import re
import numpy as np
import pandas as pd

from mock_api import MockTicketAPI
from part_a_ingest import fetch_all
from schema_check import SCHEMA, validate_record

MISSING_TOKENS = {"", "na", "null", "none", "nan"}

OUTPUT_COLUMNS_19 = [
    "subscriber_id",
    "name",
    "phone",
    "city",
    "plan_id",
    "contract",
    "tenure_months",
    "monthly_charges_inr",
    "support_calls_30d",
    "autopay",
    "signup_date",
    "cancellation_reason",
    "retention_offer_declined",
    "churned",
    "tenure_months_imputed",
    "monthly_charges_inr_imputed",
    "support_calls_30d_imputed",
    "billing_mismatch",
    "signup_date_invalid",
]

TICKET_COLUMNS = [
    "ticket_id",
    "subscriber_id",
    "created_at",
    "category",
    "channel",
    "priority",
    "city",
    "agent_id",
    "resolution_hours",
    "text",
]


def is_missing_series(series: pd.Series) -> pd.Series:
    cleaned = series.astype(str).str.strip().str.lower()
    return series.isna() | cleaned.isin(MISSING_TOKENS)


def count_missing(series: pd.Series) -> int:
    return int(is_missing_series(series).sum())


def _is_missing_token(val) -> bool:
    if pd.isna(val):
        return True
    return str(val).strip().lower() in MISSING_TOKENS


def _normalize_spaces(val):
    if pd.isna(val):
        return np.nan
    return re.sub(r"\s+", " ", str(val)).strip()


def _clean_phone(val):
    if pd.isna(val):
        return np.nan
    digits = re.sub(r"\D+", "", str(val))
    if not digits:
        return np.nan
    return digits[-10:]


def _clean_contract(val):
    if pd.isna(val):
        return np.nan
    s = str(val).strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"-+", "-", s)
    s = s.replace("mnth-to-month", "month-to-month")
    s = re.sub(r"-+", "-", s).strip("-")
    return s if s else np.nan


def audit_subscribers(
    df: pd.DataFrame,
    plans_df: pd.DataFrame,
    output_path: str = "outputs/audit_report.csv",
) -> list[tuple[str, int]]:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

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
    audit_df.to_csv(output_path, index=False)
    return checks


def clean_subscribers(
    raw_df: pd.DataFrame,
    plans_df: pd.DataFrame | None = None,
    output_path: str = "data/clean/subscribers.csv",
):
    df = raw_df.copy()

    # 1. Trim all columns and collapse internal whitespace to a single space
    for col in df.columns:
        df[col] = df[col].map(_normalize_spaces)

    # 2. Convert "", NA, null, None to NaN — except cancellation_reason
    for col in df.columns:
        if col == "cancellation_reason":
            df[col] = df[col].map(lambda v: "" if _is_missing_token(v) else v)
        else:
            df[col] = df[col].map(lambda v: np.nan if _is_missing_token(v) else v)

    # 3. Normalize text fields
    if "name" in df.columns:
        df["name"] = df["name"].map(lambda v: np.nan if pd.isna(v) else str(v).title())
    if "phone" in df.columns:
        df["phone"] = df["phone"].map(_clean_phone)
    if "contract" in df.columns:
        df["contract"] = df["contract"].map(_clean_contract)
    if "city" in df.columns:
        df["city"] = df["city"].map(lambda v: np.nan if pd.isna(v) else str(v).title())

    # 4. Drop exact duplicates, then deduplicate subscriber_id by latest last_updated
    #    (tie-breaker: later row in file)
    before_exact = len(df)
    df = df.drop_duplicates().copy()
    exact_duplicates_dropped = before_exact - len(df)

    before_key_dedup = len(df)
    df["_orig_order"] = np.arange(len(df))
    if "last_updated" in df.columns:
        df["_last_updated_dt"] = pd.to_datetime(df["last_updated"], errors="coerce")
        df = df.sort_values(
            by=["_last_updated_dt", "_orig_order"],
            ascending=[True, True],
            na_position="first",
        )
    else:
        df = df.sort_values(by="_orig_order", ascending=True)

    df = df.drop_duplicates(subset=["subscriber_id"], keep="last").copy()
    stale_key_duplicates_dropped = before_key_dedup - len(df)
    df = df.drop(
        columns=[c for c in ["_orig_order", "_last_updated_dt"] if c in df.columns]
    )

    # 5. Reject rows with missing or unknown plan_id (return list; do not write file)
    valid_plans = None
    if plans_df is not None and "plan_id" in plans_df.columns:
        valid_plans = {
            _normalize_spaces(p)
            for p in plans_df["plan_id"].dropna()
            if not _is_missing_token(p)
        }

    rejected = []
    keep_mask = []
    for _, row in df.iterrows():
        plan_val = row.get("plan_id")
        sub_id = "" if pd.isna(row.get("subscriber_id")) else str(row.get("subscriber_id"))
        if pd.isna(plan_val) or str(plan_val).strip() == "":
            rejected.append(
                {
                    "entity": "subscriber",
                    "record_id": sub_id,
                    "reason": "missing_plan_id",
                }
            )
            keep_mask.append(False)
        elif valid_plans is not None and str(plan_val) not in valid_plans:
            rejected.append(
                {
                    "entity": "subscriber",
                    "record_id": sub_id,
                    "reason": "unknown_plan_id",
                }
            )
            keep_mask.append(False)
        else:
            keep_mask.append(True)

    df = df[pd.Series(keep_mask, index=df.index)].copy()
    rejected_subscribers = len(rejected)

    # 6. Convert numeric columns; invalidate out-of-range tenure and non-positive charges
    raw_tenure_missing = df["tenure_months"].isna()
    raw_charges_missing = df["monthly_charges_inr"].isna()
    raw_calls_missing = df["support_calls_30d"].isna()

    tenure_num = pd.to_numeric(df["tenure_months"], errors="coerce")
    charges_num = pd.to_numeric(df["monthly_charges_inr"], errors="coerce")
    calls_num = pd.to_numeric(df["support_calls_30d"], errors="coerce")

    total_col = "total_billed_inr" if "total_billed_inr" in df.columns else "total_billed"
    total_num = (
        pd.to_numeric(df[total_col], errors="coerce")
        if total_col in df.columns
        else pd.Series(np.nan, index=df.index)
    )

    tenure_valid = tenure_num.between(1, 72, inclusive="both")
    tenure_num = tenure_num.where(tenure_valid, np.nan)

    charges_valid = charges_num > 0
    charges_num = charges_num.where(charges_valid, np.nan)

    df["tenure_months"] = tenure_num
    df["monthly_charges_inr"] = charges_num
    df["support_calls_30d"] = calls_num

    df["tenure_months_imputed"] = raw_tenure_missing | df["tenure_months"].isna()
    df["monthly_charges_inr_imputed"] = (
        raw_charges_missing | df["monthly_charges_inr"].isna()
    )
    df["support_calls_30d_imputed"] = raw_calls_missing | df["support_calls_30d"].isna()

    # 7. Impute: tenure & support_calls by overall median; charges by plan median
    tenure_median = df["tenure_months"].median()
    calls_median = df["support_calls_30d"].median()
    overall_charges_median = df["monthly_charges_inr"].median()

    df["tenure_months"] = df["tenure_months"].fillna(tenure_median)
    df["support_calls_30d"] = df["support_calls_30d"].fillna(calls_median)

    plan_medians = df.groupby("plan_id")["monthly_charges_inr"].transform("median")
    df["monthly_charges_inr"] = (
        df["monthly_charges_inr"]
        .fillna(plan_medians)
        .fillna(overall_charges_median)
    )

    # 8. Parse signup_date; unparseable -> "" and signup_date_invalid = True
    parsed_signup = pd.to_datetime(df["signup_date"], errors="coerce")
    df["signup_date_invalid"] = parsed_signup.isna()
    df["signup_date"] = np.where(
        parsed_signup.isna(),
        "",
        parsed_signup.dt.strftime("%Y-%m-%d"),
    )

    # 9. billing_mismatch only where tenure & charges were NOT imputed
    not_imputed_pair = (
        (~df["tenure_months_imputed"])
        & (~df["monthly_charges_inr_imputed"])
        & total_num.notna()
    )
    expected_total = df["tenure_months"] * df["monthly_charges_inr"]
    df["billing_mismatch"] = not_imputed_pair & (
        (total_num - expected_total).abs() > 0.01
    )

    # 10. Cast integer columns cleanly, sort by subscriber_id, and write output
    for int_col in [
        "tenure_months",
        "support_calls_30d",
        "retention_offer_declined",
        "churned",
    ]:
        if int_col in df.columns:
            df[int_col] = (
                pd.to_numeric(df[int_col], errors="coerce").fillna(0).astype(int)
            )

    if "cancellation_reason" not in df.columns:
        df["cancellation_reason"] = ""

    df = df.sort_values(by="subscriber_id", kind="mergesort").reset_index(drop=True)

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    clean_out = df[OUTPUT_COLUMNS_19]
    clean_out.to_csv(output_path, index=False)

    stats = {
        "exact_duplicates_dropped": int(exact_duplicates_dropped),
        "stale_key_duplicates_dropped": int(stale_key_duplicates_dropped),
        "rejected_subscribers": int(rejected_subscribers),
        "imputed_tenure_months": int(df["tenure_months_imputed"].sum()),
        "imputed_monthly_charges_inr": int(df["monthly_charges_inr_imputed"].sum()),
        "imputed_support_calls_30d": int(df["support_calls_30d_imputed"].sum()),
        "billing_mismatch_flagged": int(df["billing_mismatch"].sum()),
        "signup_date_invalid_flagged": int(df["signup_date_invalid"].sum()),
    }

    return clean_out, rejected, stats


def clean_tickets(
    valid_ids: set[str],
    output_path: str = "data/clean/tickets.csv",
):
    rows, _stats = fetch_all(MockTicketAPI(), sleep=lambda s: None)
    df = pd.DataFrame(rows, columns=TICKET_COLUMNS)

    rejected = []
    if not df.empty:
        keep_mask = []
        for _, row in df.iterrows():
            sub_id = (
                ""
                if pd.isna(row.get("subscriber_id"))
                else str(row.get("subscriber_id")).strip()
            )
            ticket_id = (
                ""
                if pd.isna(row.get("ticket_id"))
                else str(row.get("ticket_id")).strip()
            )
            if sub_id not in valid_ids:
                rejected.append(
                    {
                        "entity": "ticket",
                        "record_id": ticket_id,
                        "reason": "orphan_subscriber",
                    }
                )
                keep_mask.append(False)
            else:
                keep_mask.append(True)

        df = df[pd.Series(keep_mask, index=df.index)].copy()

        parsed_created = pd.to_datetime(df["created_at"], errors="coerce")
        df["created_at"] = parsed_created.dt.strftime("%Y-%m-%dT%H:%M:%S").fillna("")

        df = df.sort_values(by="ticket_id", kind="mergesort").reset_index(drop=True)

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    df.to_csv(output_path, index=False)
    return df, rejected


def clean_usage(
    valid_ids: set[str],
    input_path: str = "data/monthly_usage.csv",
    output_path: str = "data/clean/monthly_usage.csv",
):
    df = pd.read_csv(input_path, dtype=str, keep_default_na=False)

    for col in df.columns:
        df[col] = df[col].map(_normalize_spaces)

    rejected = []
    keep_mask = []
    for _, row in df.iterrows():
        sub_id = (
            ""
            if pd.isna(row.get("subscriber_id"))
            else str(row.get("subscriber_id")).strip()
        )
        month = "" if pd.isna(row.get("month")) else str(row.get("month")).strip()
        if sub_id not in valid_ids:
            rejected.append(
                {
                    "entity": "monthly_usage",
                    "record_id": f"{sub_id}|{month}",
                    "reason": "orphan_subscriber",
                }
            )
            keep_mask.append(False)
        else:
            keep_mask.append(True)

    clean_df = df[pd.Series(keep_mask, index=df.index)].copy().reset_index(drop=True)

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    clean_df.to_csv(output_path, index=False)
    return clean_df, rejected


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_validation_report(
    raw_df: pd.DataFrame,
    clean_df: pd.DataFrame,
    output_path: str = "outputs/validation_report.csv",
) -> pd.DataFrame:
    raw_records = raw_df.astype(str).to_dict(orient="records")
    raw_counts = Counter()
    raw_rows_with_violation = 0
    for rec in raw_records:
        violations = validate_record(rec, SCHEMA)
        if violations:
            raw_rows_with_violation += 1
        for field, rule in violations:
            raw_counts[(field, rule)] += 1

    clean_records = clean_df.astype(str).to_dict(orient="records")
    clean_counts = Counter()
    clean_rows_with_violation = 0
    for rec in clean_records:
        violations = validate_record(rec, SCHEMA)
        if violations:
            clean_rows_with_violation += 1
        for field, rule in violations:
            clean_counts[(field, rule)] += 1

    rows = []
    for (field, rule), count in sorted(raw_counts.items()):
        rows.append(
            {
                "stage": "raw",
                "field": field,
                "rule": rule,
                "violations": int(count),
            }
        )

    rows.append(
        {
            "stage": "raw",
            "field": "ALL",
            "rule": "rows_with_any_violation",
            "violations": int(raw_rows_with_violation),
        }
    )

    for (field, rule), count in sorted(clean_counts.items()):
        rows.append(
            {
                "stage": "clean",
                "field": field,
                "rule": rule,
                "violations": int(count),
            }
        )

    rows.append(
        {
            "stage": "clean",
            "field": "ALL",
            "rule": "rows_with_any_violation",
            "violations": int(clean_rows_with_violation),
        }
    )

    report_df = pd.DataFrame(rows, columns=["stage", "field", "rule", "violations"])
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    report_df.to_csv(output_path, index=False)
    return report_df


def run_imputation_experiment(
    clean_df: pd.DataFrame,
    output_path: str = "outputs/imputation_experiment.csv",
    sample_size: int = 200,
    seed: int = 7,
) -> pd.DataFrame:
    eligible = (
        clean_df[~clean_df["monthly_charges_inr_imputed"].astype(bool)]
        .sort_values(by="subscriber_id", kind="mergesort")
        .reset_index(drop=True)
    )

    n = len(eligible)
    k = min(sample_size, n)
    rng = random.Random(seed)
    holdout_idx = set(rng.sample(range(n), k))

    holdout_mask = eligible.index.isin(holdout_idx)
    train_df = eligible[~holdout_mask]
    test_df = eligible[holdout_mask]

    actual = test_df["monthly_charges_inr"].astype(float)

    global_mean_val = float(train_df["monthly_charges_inr"].astype(float).mean())
    global_median_val = float(train_df["monthly_charges_inr"].astype(float).median())
    plan_medians = (
        train_df.groupby("plan_id")["monthly_charges_inr"]
        .median()
        .to_dict()
    )

    global_mean_pred = pd.Series(global_mean_val, index=test_df.index)
    global_median_pred = pd.Series(global_median_val, index=test_df.index)
    plan_median_pred = test_df["plan_id"].map(plan_medians).fillna(global_median_val)

    results = [
        {
            "strategy": "global_mean",
            "mae_inr": float((actual - global_mean_pred).abs().mean()),
        },
        {
            "strategy": "global_median",
            "mae_inr": float((actual - global_median_pred).abs().mean()),
        },
        {
            "strategy": "plan_median",
            "mae_inr": float((actual - plan_median_pred).abs().mean()),
        },
    ]

    exp_df = pd.DataFrame(results, columns=["strategy", "mae_inr"])
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    exp_df.to_csv(output_path, index=False)
    return exp_df


if __name__ == "__main__":
    os.makedirs("outputs", exist_ok=True)
    raw_df = pd.read_csv("data/raw_subscribers.csv", dtype=str, keep_default_na=False)
    plans_df = pd.read_csv("data/plans.csv", dtype=str, keep_default_na=False)

    checks = audit_subscribers(raw_df, plans_df)
    print(pd.DataFrame(checks, columns=["check", "value"]).to_string(index=False))

    clean_path = "data/clean/subscribers.csv"

    # Run 1
    clean_df, rejected_list, stats = clean_subscribers(
        raw_df, plans_df=plans_df, output_path=clean_path
    )
    sha256_run1 = sha256_file(clean_path)

    # Run 2 (repeatability check)
    clean_df_2, _, _ = clean_subscribers(
        raw_df, plans_df=plans_df, output_path=clean_path
    )
    sha256_run2 = sha256_file(clean_path)
    assert sha256_run1 == sha256_run2, "Subscribers cleaning is not repeatable!"

    valid_ids = set(clean_df["subscriber_id"].astype(str).str.strip())
    clean_tickets_df, ticket_rejected = clean_tickets(valid_ids)
    clean_usage_df, usage_rejected = clean_usage(valid_ids)

    all_rejected = rejected_list + ticket_rejected + usage_rejected
    rejected_df = pd.DataFrame(all_rejected, columns=["entity", "record_id", "reason"])
    rejected_df.to_csv("outputs/rejected_rows.csv", index=False)

    validation_df = write_validation_report(raw_df, clean_df)
    experiment_df = run_imputation_experiment(clean_df)

    clean_log = {
        "exact_duplicates_dropped": stats["exact_duplicates_dropped"],
        "stale_key_duplicates_dropped": stats["stale_key_duplicates_dropped"],
        "rejected_subscribers": stats["rejected_subscribers"],
        "imputed_tenure_months": stats["imputed_tenure_months"],
        "imputed_monthly_charges_inr": stats["imputed_monthly_charges_inr"],
        "imputed_support_calls_30d": stats["imputed_support_calls_30d"],
        "billing_mismatch_flagged": stats["billing_mismatch_flagged"],
        "signup_date_invalid_flagged": stats["signup_date_invalid_flagged"],
        "subscribers_out": int(len(clean_df)),
        "tickets_out": int(len(clean_tickets_df)),
        "usage_rows_out": int(len(clean_usage_df)),
        "rejected_tickets": int(len(ticket_rejected)),
        "rejected_usage_rows": int(len(usage_rejected)),
        "sha256_run1": sha256_run1,
        "sha256_run2": sha256_run2,
    }

    with open("outputs/clean_log.json", "w", encoding="utf-8") as f:
        json.dump(clean_log, f, indent=2)

    print(json.dumps(clean_log, indent=2))
    print("\nImputation Experiment:\n", experiment_df.to_string(index=False))
