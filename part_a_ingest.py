import json
import os
import time

import requests

from mock_api import MockTicketAPI


def fetch_all(api, per_page=50, sleep=time.sleep):
    token = os.environ.get("CARE_API_TOKEN", "demo-key")
    headers = {"Authorization": "Bearer " + token}
    rows = []
    page = 1
    failures = 0
    stats = {
        "api_calls": 0,
        "pages_with_data": 0,
        "rate_limited_429": 0,
        "timeouts": 0,
        "simulated_wait_seconds": 0,
    }

    while True:
        stats["api_calls"] += 1
        try:
            resp = api.get(page=page, per_page=per_page, headers=headers)
        except requests.exceptions.Timeout:
            stats["timeouts"] += 1
            failures += 1
            if failures >= 5:
                raise RuntimeError(
                    f"Exceeded 5 consecutive timeouts on page {page}"
                )
            wait = 2 ** (failures - 1)
            sleep(wait)
            stats["simulated_wait_seconds"] += wait
            continue

        if resp.status_code == 429:
            stats["rate_limited_429"] += 1
            failures += 1
            if failures >= 5:
                raise RuntimeError(
                    f"Exceeded 5 consecutive rate limits (429) on page {page}"
                )
            retry_after_header = resp.headers.get("Retry-After")
            if retry_after_header is not None and str(retry_after_header).strip() != "":
                wait = int(retry_after_header)
            else:
                wait = 2 ** (failures - 1)
            sleep(wait)
            stats["simulated_wait_seconds"] += wait
            continue

        if not resp.ok:
            raise RuntimeError(
                "API call failed with status %d: %s" % (resp.status_code, resp.json())
            )

        data = resp.json()
        if not data:
            break

        failures = 0
        stats["pages_with_data"] += 1
        rows.extend(data)
        page += 1

    seen = set()
    unique_rows = []
    for row in rows:
        ticket_id = row.get("ticket_id")
        if ticket_id not in seen:
            seen.add(ticket_id)
            unique_rows.append(row)

    stats["raw_rows_fetched"] = len(rows)
    stats["unique_tickets"] = len(unique_rows)
    stats["duplicates_removed"] = len(rows) - len(unique_rows)

    return unique_rows, stats


if __name__ == "__main__":
    os.makedirs("outputs", exist_ok=True)

    rows, stats = fetch_all(MockTicketAPI(), sleep=lambda s: None)

    auth_api = MockTicketAPI()
    auth_resp = auth_api.get(page=1, per_page=50, headers={})
    auth_failure_status = auth_resp.status_code

    report = {
        "raw_rows_fetched": stats["raw_rows_fetched"],
        "unique_tickets": stats["unique_tickets"],
        "duplicates_removed": stats["duplicates_removed"],
        "api_calls": stats["api_calls"],
        "pages_with_data": stats["pages_with_data"],
        "rate_limited_429": stats["rate_limited_429"],
        "timeouts": stats["timeouts"],
        "simulated_wait_seconds": stats["simulated_wait_seconds"],
        "auth_failure_status": auth_failure_status,
        "auth_failure_retried": False,
    }

    report_path = os.path.join("outputs", "ingest_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(json.dumps(report, indent=2))
