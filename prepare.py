import argparse
import csv
import hashlib
import json
import os
import random
from datetime import datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as arrow_csv
import pyarrow.parquet as pq
import psycopg


MONTH_START = datetime(2024, 1, 1)
MONTH_END = datetime(2024, 2, 1)
BOROUGHS = ("Bronx", "Brooklyn", "Manhattan", "Queens", "Staten Island")
ZONE_COUNT = 12


def read_zones(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        zones = {
            int(row["LocationID"]): row["Borough"].strip()
            for row in csv.DictReader(source)
            if row["Borough"].strip() in BOROUGHS
        }
    if len(zones) < ZONE_COUNT:
        raise ValueError("Expected the official TLC lookup with valid zones in NYC")
    return zones


def read_trips(path):
    source = pq.read_table(path, columns=["tpep_pickup_datetime", "PULocationID"])
    times = source["tpep_pickup_datetime"]
    zones = source["PULocationID"]
    if not pa.types.is_timestamp(times.type) or times.type.tz is not None:
        raise ValueError("Expected the TLC pickup time as a local timestamp without zone")
    if not pa.types.is_integer(zones.type):
        raise ValueError("Expected integer TLC pickup zone IDs")
    return pa.table({"pickup_at": pc.cast(times, pa.timestamp("us")), "zone_id": zones})


def filter_trips(trips, zones):
    pickup_at = trips["pickup_at"]
    by_time = trips.filter(pc.and_kleene(
        pc.greater_equal(pickup_at, MONTH_START), pc.less(pickup_at, MONTH_END)
    ))
    clean = by_time.filter(pc.is_in(
        by_time["zone_id"], value_set=pa.array(list(zones), type=by_time["zone_id"].type)
    ))
    return clean, {
        "source_rows": trips.num_rows,
        "dropped_missing_or_out_of_month_pickup": trips.num_rows - by_time.num_rows,
        "dropped_missing_or_non_nyc_zone_after_time_filter": by_time.num_rows - clean.num_rows,
        "loaded_rows_per_table": clean.num_rows,
    }


def make_workload(clean, zones, requests, seed):
    counts = {row["values"]: row["counts"] for row in pc.value_counts(clean["zone_id"]).to_pylist()}
    borough_zones = []
    borough_trip_counts = []
    for borough in BOROUGHS:
        ranked = sorted(
            (zone for zone, name in zones.items() if name == borough),
            key=lambda zone: (-counts.get(zone, 0), zone),
        )
        if len(ranked) >= ZONE_COUNT:
            half = len(ranked) // 2
            borough_zones.append((ranked[:half], ranked[half:]))
            borough_trip_counts.append(sum(counts.get(zone, 0) for zone in ranked))
    if not borough_zones:
        raise ValueError("No borough has enough zones for a dashboard request")
    # Use trip shares for most requests and retain coverage of quieter boroughs.
    uniform_share = sum(borough_trip_counts) / len(borough_trip_counts)
    weights = [9 * count + uniform_share for count in borough_trip_counts]

    rng = random.Random(seed)
    windows = [1] * (requests * 4 // 5) + [24] * (requests // 5)
    rng.shuffle(windows)
    cases = []
    for hours in windows:
        end = datetime(2024, 1, rng.randint(2, 31), rng.choice([2, 5, 8, 9, 12, 17, 18, 21]))
        busy, quiet = rng.choices(borough_zones, weights=weights, k=1)[0]
        selected = rng.sample(busy, ZONE_COUNT // 2) + rng.sample(quiet, ZONE_COUNT // 2)
        rng.shuffle(selected)
        cases.append({
            "start": (end - timedelta(hours=hours)).isoformat(),
            "end": end.isoformat(),
            "zones": selected,
            "window_hours": hours,
        })
    return cases


def load_database(dsn, clean):
    with psycopg.connect(dsn) as conn:
        conn.execute("CREATE SCHEMA taxi_single")
        conn.execute("CREATE SCHEMA taxi_composite")
        conn.execute("""
            CREATE TABLE taxi_single.trips (
                pickup_at timestamp without time zone NOT NULL,
                zone_id integer NOT NULL
            )
        """)
        conn.execute("CREATE TABLE taxi_composite.trips (LIKE taxi_single.trips)")

        copy_sql = "COPY taxi_single.trips (pickup_at, zone_id) FROM STDIN (FORMAT csv)"
        csv_options = arrow_csv.WriteOptions(include_header=False)
        with conn.cursor() as cursor, cursor.copy(copy_sql) as copy:
            for batch in clean.to_batches(max_chunksize=131_072):
                sink = pa.BufferOutputStream()
                arrow_csv.write_csv(batch, sink, write_options=csv_options)
                copy.write(sink.getvalue().to_pybytes())
        inserted = conn.execute("""
            INSERT INTO taxi_composite.trips (pickup_at, zone_id)
            SELECT pickup_at, zone_id FROM taxi_single.trips ORDER BY ctid
        """).rowcount
        if inserted != clean.num_rows:
            raise RuntimeError(f"Copied {inserted} rows, expected {clean.num_rows}")

        conn.execute("CREATE INDEX trips_time_idx ON taxi_single.trips (pickup_at)")
        conn.execute("CREATE INDEX trips_zone_idx ON taxi_single.trips (zone_id)")
        conn.execute("CREATE INDEX trips_time_idx ON taxi_composite.trips (pickup_at)")
        conn.execute("CREATE INDEX trips_zone_idx ON taxi_composite.trips (zone_id)")
        conn.execute("CREATE INDEX trips_zone_time_idx ON taxi_composite.trips (zone_id, pickup_at)")

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("VACUUM (ANALYZE) taxi_single.trips, taxi_composite.trips")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Load TLC January 2024 data and freeze the request workload.")
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--zones-csv", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("workload.json"))
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    dsn = os.environ.get("TAXI_DSN")
    if not dsn:
        parser.error("Set TAXI_DSN to the connection string for a dedicated experiment database")
    if args.requests < 5 or args.requests % 5:
        parser.error("--requests must be a positive multiple of 5")
    manifest_path = args.out.with_name("data_manifest.json")
    if args.out == manifest_path:
        parser.error("--out must differ from the data_manifest.json filename")

    zones = read_zones(args.zones_csv)
    clean, stats = filter_trips(read_trips(args.parquet), zones)
    if clean.num_rows == 0:
        raise SystemExit("No valid January 2024 trips after applying the filters")
    requests = make_workload(clean, zones, args.requests, args.seed)
    manifest = {
        "sources": {
            "parquet": {"file": args.parquet.name, "sha256": sha256(args.parquet)},
            "zones_csv": {"file": args.zones_csv.name, "sha256": sha256(args.zones_csv)},
        },
        "coverage": {"start": MONTH_START.isoformat(), "end_exclusive": MONTH_END.isoformat()},
        "time_interpretation": "NYC local time without time zone",
        "accepted_boroughs": BOROUGHS,
        "preserved_duplicate_records": True,
        "rows": stats,
        "workload": {
            "requests": args.requests,
            "seed": args.seed,
            "short_window_share": 0.8,
            "borough_sampling": "90% observed trip shares and 10% uniform",
            "zones_per_request": ZONE_COUNT,
        },
    }
    print(f"Loading {clean.num_rows:,} rows per table and building indexes", flush=True)
    try:
        load_database(dsn, clean)
    except psycopg.errors.DuplicateSchema as exc:
        raise SystemExit("Experiment schemas already exist. Use a fresh experiment database.") from exc
    write_json(args.out, requests)
    write_json(manifest_path, manifest)
    print(f"Saved {args.out} and {manifest_path}")


if __name__ == "__main__":
    main()
