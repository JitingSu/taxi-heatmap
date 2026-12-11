import argparse
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import pyarrow as pa
import pyarrow.compute as pc

from prepare import MONTH_END, MONTH_START, ZONE_COUNT, read_trips, read_zones, write_json


def choose_cases(workload, trips, valid_zones):
    cases = []
    for hours in (1, 24):
        matching = [query for query in workload if query["window_hours"] == hours]
        if not matching:
            raise ValueError(f"Workload is missing a {hours}h window")
        for index, query in enumerate(matching[:2], start=1):
            cases.append((f"{hours}h_{index}", query))

    valid_ids = pa.array(sorted(valid_zones), type=trips["zone_id"].type)
    pickup_at = trips["pickup_at"]
    valid = pc.and_kleene(
        pc.and_kleene(pc.greater_equal(pickup_at, MONTH_START), pc.less(pickup_at, MONTH_END)),
        pc.is_in(trips["zone_id"], value_set=valid_ids),
    )
    anchor_row = trips.filter(valid).slice(0, 1).to_pylist()
    if not anchor_row:
        raise ValueError("No valid pickup found for the time boundary check")
    stamp = anchor_row[0]["pickup_at"]
    zone = anchor_row[0]["zone_id"]
    selected = [zone, *[candidate for candidate in sorted(valid_zones) if candidate != zone][:ZONE_COUNT - 1]]
    for label, start, end in (
        ("includes_start", stamp, stamp + timedelta(seconds=1)),
        ("excludes_end", stamp - timedelta(seconds=1), stamp),
        ("all_zero", MONTH_END, MONTH_END + timedelta(hours=1)),
    ):
        cases.append((label, {"start": start.isoformat(), "end": end.isoformat(), "zones": selected}))
    return cases


def independent_counts(trips, case):
    start = max(datetime.fromisoformat(case["start"]), MONTH_START)
    end = min(datetime.fromisoformat(case["end"]), MONTH_END)
    totals = Counter()
    if start < end:
        pickup_at = trips["pickup_at"]
        within_window = pc.and_kleene(pc.greater_equal(pickup_at, start), pc.less(pickup_at, end))
        matching = pc.filter(trips["zone_id"], within_window)
        totals.update(matching.to_pylist())
    return [{"zone_id": zone, "count": totals[zone]} for zone in case["zones"]]


def query_api(base_url, variant, case):
    query = urlencode({
        "start": case["start"],
        "end": case["end"],
        "zones": ",".join(str(zone) for zone in case["zones"]),
    })
    with urlopen(f"{base_url.rstrip('/')}/heatmap/{variant}?{query}", timeout=10) as response:
        payload = json.load(response)
        return payload["counts"], response.headers.get("X-SQL-Count")


def main():
    parser = argparse.ArgumentParser(description="Verify A/B/C/D against independent Parquet counts.")
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--zones-csv", type=Path, required=True)
    parser.add_argument("--workload", type=Path, default=Path("workload.json"))
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--out", type=Path, default=Path("correctness.json"))
    args = parser.parse_args()

    workload = json.loads(args.workload.read_text(encoding="utf-8"))
    trips = read_trips(args.parquet)
    zones = read_zones(args.zones_csv)
    cases = choose_cases(workload, trips, zones)
    results = []
    failures = 0
    for label, case in cases:
        expected = independent_counts(trips, case)
        checks = {}
        for variant in "ABCD":
            expected_sql_count = str(ZONE_COUNT if variant in "AC" else 1)
            try:
                actual, sql_count = query_api(args.base_url, variant, case)
                passed = actual == expected and sql_count == expected_sql_count
                details = {"passed": passed, "sql_count": sql_count}
                if not passed:
                    details["counts"] = actual
                    details["expected_sql_count"] = expected_sql_count
            except (URLError, TimeoutError, KeyError, ValueError) as exc:
                passed = False
                details = {"passed": False, "error": str(exc)}
            checks[variant] = details
            failures += int(not passed)
        results.append({"case": label, "request": case, "expected": expected, "variants": checks})

    write_json(args.out, {"passed": failures == 0, "failures": failures, "cases": results})
    print(f"{len(cases) * 4 - failures}/{len(cases) * 4} checks passed. Saved {args.out}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
