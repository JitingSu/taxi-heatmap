"""Write PostgreSQL plans and index sizes for representative workload requests."""

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path

import psycopg
from psycopg import sql

from app import DEFAULT_DSN, SCHEMAS, count_statements, parse_heatmap_request


INDEX_METADATA = """
    SELECT ns.nspname, idx.relname, pg_relation_size(idx.oid), pg_get_indexdef(idx.oid)
    FROM pg_index AS pi
    JOIN pg_class AS idx ON idx.oid = pi.indexrelid
    JOIN pg_class AS tbl ON tbl.oid = pi.indrelid
    JOIN pg_namespace AS ns ON ns.oid = tbl.relnamespace
    WHERE ns.nspname = ANY(%s::text[]) AND tbl.relname = 'trips'
    ORDER BY ns.nspname, idx.relname
"""


def load_representatives(path: Path) -> dict:
    requests = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(requests, list):
        raise ValueError("The workload file must contain a JSON list of requests")
    windows = {timedelta(hours=1): "1h", timedelta(hours=24): "24h"}
    sample = {}
    for request in requests:
        zones = request["zones"]
        if isinstance(zones, list):
            zones = ",".join(map(str, zones))
        start, end, zone_ids = parse_heatmap_request(request["start"], request["end"], zones)
        window = windows.get(end - start)
        if window is not None:
            sample.setdefault(window, (start, end, zone_ids))
        if len(sample) == len(windows):
            return sample
    raise ValueError("The workload must include one 1-hour and one 24-hour request")


def collect_plans(connection: psycopg.Connection, sample: dict) -> dict:
    cases = {}
    for window, (start, end, zones) in sample.items():
        variants = {}
        for variant in SCHEMAS:
            plans = []
            for statement, params in count_statements(variant, start, end, zones):
                explain = sql.SQL("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ") + statement
                (document,) = connection.execute(explain, params).fetchone()
                plans.append(document[0])
            variants[variant] = {
                "sql_count": len(plans),
                "planning_ms": sum(plan.get("Planning Time", 0) for plan in plans),
                "execution_ms": sum(plan.get("Execution Time", 0) for plan in plans),
                "shared_hit_blocks": sum(plan["Plan"].get("Shared Hit Blocks", 0) for plan in plans),
                "shared_read_blocks": sum(plan["Plan"].get("Shared Read Blocks", 0) for plan in plans),
                "plans": plans,
            }
        cases[window] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "zones": zones,
            "variants": variants,
        }
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", type=Path, default=Path("workload.json"))
    parser.add_argument("--output", type=Path, default=Path("results/diagnosis.json"))
    arguments = parser.parse_args()
    try:
        sample = load_representatives(arguments.workload)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))

    with psycopg.connect(
        os.environ.get("TAXI_DSN", DEFAULT_DSN),
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
        prepare_threshold=None,
    ) as connection:
        rows = connection.execute(INDEX_METADATA, (sorted(set(SCHEMAS.values())),)).fetchall()
        report = {
            "postgresql_version": connection.info.server_version,
            "indexes": [
                {"schema": schema, "name": name, "size_bytes": size, "definition": definition}
                for schema, name, size, definition in rows
            ],
            "cases": collect_plans(connection, sample),
        }

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(arguments.output)


if __name__ == "__main__":
    main()
