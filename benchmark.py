#!/usr/bin/env python3
"""Replay the same workload against each experiment variant with k6."""

import argparse
import csv
import fcntl
import hashlib
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from shutil import copy2, which
from statistics import median
import subprocess
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener


PROJECT = Path(__file__).resolve().parent


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def parse_rates(value):
    try:
        rates = [positive_int(item) for item in value.split(",")]
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected comma-separated integer rates") from error
    if len(set(rates)) != len(rates):
        raise argparse.ArgumentTypeError("rates must be distinct")
    return sorted(rates)


def parse_variants(value):
    variants = [item.strip().upper() for item in value.split(",")]
    if len(set(variants)) != len(variants) or not set(variants) <= {"A", "B", "C", "D"}:
        raise argparse.ArgumentTypeError("choose distinct variants from A,B,C,D")
    return variants


def parse_args():
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rates", type=parse_rates, default="5,10,20")
    parser.add_argument("--variants", type=parse_variants, default="A,B,C,D")
    parser.add_argument("--rounds", type=positive_int, default=3)
    parser.add_argument("--warmup", type=int, default=20, help="warmup seconds per run")
    parser.add_argument("--duration", type=positive_int, default=60, help="measured seconds per run")
    parser.add_argument("--timeout", type=positive_int, default=2, help="per-request timeout seconds")
    parser.add_argument("--vus", type=positive_int, help="override preallocated VUs")
    parser.add_argument("--p95-ms", type=positive_int, default=200)
    parser.add_argument("--max-failure", type=float, default=0.01, help="failure fraction, 0 to 1")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--workload", type=Path, default=PROJECT / "workload.json")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--resume", action="store_true", help="continue an existing run in --out")
    parser.add_argument("--recover-from", type=Path, help="reuse completed runs from a separate output directory")
    parser.add_argument("--retry-from", metavar="RUN", help="first run to repeat, e.g. r02-80rps-B")
    parser.add_argument("--raw-events", action="store_true", help="also save compressed k6 metric samples")
    args = parser.parse_args()
    url = urlsplit(args.base_url)
    if args.warmup < 0 or not 0 <= args.max_failure <= 1:
        parser.error("use a nonnegative warmup and a failure fraction between 0 and 1")
    if url.scheme not in {"http", "https"} or not url.netloc or url.query or url.fragment:
        parser.error("--base-url must be an HTTP(S) base URL")
    if args.resume and args.out is None:
        parser.error("--resume requires the original --out directory")
    if args.recover_from is not None and (args.resume or args.out is None or args.retry_from is None):
        parser.error("--recover-from requires a new --out and --retry-from, without --resume")
    if args.retry_from is not None and args.recover_from is None:
        parser.error("--retry-from requires --recover-from")
    if args.out is None:
        args.out = PROJECT / "results" / timestamp
    return args


def workload_contents(path):
    contents = path.read_bytes()
    workload = json.loads(contents)
    if not isinstance(workload, list) or not workload:
        raise ValueError("workload must contain a nonempty JSON array of fixtures")
    for index, fixture in enumerate(workload):
        if not isinstance(fixture, dict):
            raise ValueError(f"fixture {index} must be a JSON object")
        zones = fixture.get("zones")
        if (
            not isinstance(zones, list)
            or len(zones) != 12
            or any(type(zone) is not int or zone <= 0 for zone in zones)
            or len(set(zones)) != 12
            or type(fixture.get("window_hours")) is not int
            or fixture.get("window_hours") not in (1, 24)
            or not isinstance(fixture.get("start"), str)
            or not isinstance(fixture.get("end"), str)
        ):
            raise ValueError(f"fixture {index} must have start, end, 12 distinct zones and a 1h or 24h window")
    return contents


def metric(summary, name, statistic, default=None):
    return summary["metrics"].get(name, {}).get("values", {}).get(statistic, default)


def run_result(summary, args, variant, rate, round_number, vus, raw_name):
    expected = rate * args.duration
    attempted = int(metric(summary, "bench_attempts", "count", 0))
    successful = int(metric(summary, "bench_successes", "count", 0))
    dropped = int(metric(summary, "dropped_iterations{scenario:measure}", "count", 0))
    if not 0 <= successful <= attempted or dropped < 0:
        raise ValueError(
            f"inconsistent k6 counts in {raw_name}.json "
            f"(nominal {expected}, attempted {attempted}, successful {successful}, dropped {dropped})"
        )

    # k6 can dispatch a tick as the measurement window closes. Retain observed
    # iterations while still charging any shortfall against the nominal load.
    scheduled = attempted + dropped
    accounted = max(expected, scheduled)
    failure_rate = (accounted - successful) / accounted
    p95 = metric(summary, "bench_latency_ms", "p(95)")
    return {
        "variant": variant,
        "round": round_number,
        "offered_rps": rate,
        "duration_s": args.duration,
        "preallocated_vus": vus,
        "expected_requests": expected,
        "accounted_requests": accounted,
        "extra_scheduled_requests": accounted - expected,
        "attempted_requests": attempted,
        "successful_requests": successful,
        "started_failures": attempted - successful,
        "dropped_iterations": dropped,
        "other_unstarted_requests": accounted - scheduled,
        "failure_rate": failure_rate,
        "successful_rps": successful / args.duration,
        "p95_ms": p95,
        "p95_1h_ms": metric(summary, "bench_latency_1h_ms", "p(95)"),
        "p95_24h_ms": metric(summary, "bench_latency_24h_ms", "p(95)"),
        "successful_1h": metric(summary, "bench_latency_1h_ms", "count", 0),
        "successful_24h": metric(summary, "bench_latency_24h_ms", "count", 0),
        "mean_sql_calls": metric(summary, "bench_sql_count", "avg"),
        "p95_sql_ms": metric(summary, "bench_sql_ms", "p(95)"),
        "p95_pool_wait_ms": metric(summary, "bench_pool_wait_ms", "p(95)"),
        "passes_slo": p95 is not None and p95 <= args.p95_ms and failure_rate <= args.max_failure,
        "raw_summary": f"raw/{raw_name}.json",
    }


def run_name(variant, rate, round_number):
    return f"r{round_number:02d}-{rate}rps-{variant}"


def read_run_result(path, args, variant, rate, round_number):
    summary = json.loads(path.read_text(encoding="utf-8"))
    vus = args.vus or max(4, rate * (args.timeout + 1))
    return run_result(summary, args, variant, rate, round_number, vus, path.stem)


def run_k6(k6, args, out, variant, rate, round_number, lock_fd):
    raw_name = run_name(variant, rate, round_number)
    summary_path = out / "raw" / f"{raw_name}.json"
    log_path = summary_path.with_suffix(".log")
    vus = args.vus or max(4, rate * (args.timeout + 1))
    env = os.environ.copy()
    env.update(
        K6_NO_USAGE_REPORT="true",
        BENCH_WORKLOAD=str(out / "workload.json"),
        BENCH_SUMMARY=str(summary_path),
        BENCH_BASE_URL=args.base_url.rstrip("/"),
        BENCH_VARIANT=variant,
        BENCH_RATE=str(rate),
        BENCH_WARMUP=str(args.warmup),
        BENCH_DURATION=str(args.duration),
        BENCH_TIMEOUT=str(args.timeout),
        BENCH_VUS=str(vus),
    )
    command = [k6, "run", "--quiet", "--no-color"]
    if args.raw_events:
        command.extend(["--out", f"json={out / 'raw' / (raw_name + '.jsonl.gz')}"])
    command.append(str(PROJECT / "bench.js"))

    print(f"Round {round_number}, {variant}, {rate} requests/s", flush=True)
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run(
            command, env=env, stdout=log, stderr=subprocess.STDOUT, check=False, pass_fds=(lock_fd,)
        )
    if result.returncode or not summary_path.is_file():
        raise RuntimeError(f"k6 did not complete successfully. See {log_path}")
    return read_run_result(summary_path, args, variant, rate, round_number)


def aggregate(runs, required_rounds):
    grouped = defaultdict(list)
    for row in runs:
        grouped[row["variant"], row["offered_rps"]].append(row)
    aggregates = []
    for (variant, rate), rows in sorted(grouped.items()):
        passes = sum(row["passes_slo"] for row in rows)
        report = {
            "variant": variant,
            "offered_rps": rate,
            "rounds": len(rows),
            "passing_rounds": passes,
            "all_rounds_pass": passes == required_rounds,
        }
        for field in ("successful_rps", "failure_rate", "p95_ms", "p95_1h_ms", "p95_24h_ms"):
            values = [row[field] for row in rows if row[field] is not None]
            report[f"median_{field}"] = median(values) if values else None
            report[f"min_{field}"] = min(values, default=None)
            report[f"max_{field}"] = max(values, default=None)
        aggregates.append(report)
    return aggregates


def capacity(aggregates, variants):
    rows = []
    for variant in variants:
        tested = [row for row in aggregates if row["variant"] == variant]
        passing = [row for row in tested if row["all_rounds_pass"]]
        best = max(passing, key=lambda row: row["offered_rps"], default=None)
        rows.append(
            {
                "variant": variant,
                "highest_tested_offered_rps": max(row["offered_rps"] for row in tested),
                "highest_passing_offered_rps": best["offered_rps"] if best else None,
                "median_successful_rps_at_highest_passing_rate": best["median_successful_rps"] if best else None,
            }
        )
    return rows


def write_csv(path, rows):
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def schedule(args):
    for round_number in range(1, args.rounds + 1):
        for rate_index, rate in enumerate(args.rates):
            offset = (round_number - 1 + rate_index) % len(args.variants)
            for variant in args.variants[offset:] + args.variants[:offset]:
                yield variant, rate, round_number


def check_api(base_url):
    url = base_url.rstrip("/") + "/health"
    try:
        with build_opener(ProxyHandler({})).open(url, timeout=10) as response:
            healthy = json.load(response) == {"status": "ok"}
    except (OSError, ValueError) as error:
        raise RuntimeError(f"API health check failed at {url}. Restore the API before resuming.") from error
    if not healthy:
        raise RuntimeError(f"API health check failed at {url}. Restore the API before resuming.")


def run(args):
    k6 = which("k6")
    if k6 is None:
        raise RuntimeError("k6 is required on PATH")
    out = args.out.resolve()
    source = args.recover_from.resolve() if args.recover_from else None
    if args.resume:
        source = out
    if source is not None and not (source / "config.json").is_file():
        raise ValueError(f"No saved benchmark configuration in {source}")
    if not args.resume:
        out.mkdir(parents=True, exist_ok=False)

    with (out / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(f"Another benchmark is still using {out}") from error
        run_batch(k6, args, out, source, lock.fileno())


def read_completed(source, args, cases):
    runs_path = source / "runs.csv"
    if not runs_path.is_file():
        return {}
    with runs_path.open(encoding="utf-8", newline="") as file:
        recorded = {row.get("raw_summary") for row in csv.DictReader(file)}
    completed = {}
    for case in cases:
        relative = f"raw/{run_name(*case)}.json"
        if relative in recorded:
            try:
                completed[case] = read_run_result(source / relative, args, *case)
            except (OSError, KeyError, TypeError, ValueError) as error:
                print(f"Repeating {relative}: saved result is unreadable ({error})", flush=True)
    return completed


def run_batch(k6, args, out, source, lock_fd):
    saved_workload = out / "workload.json"
    contents = workload_contents(source / "workload.json" if source else args.workload)
    config = {
        key: value for key, value in vars(args).items()
        if key not in {"resume", "recover_from", "retry_from"}
    }
    config.update(
        out=str(out),
        workload=str(args.workload.resolve()),
        workload_sha256=hashlib.sha256(contents).hexdigest(),
        k6_version=subprocess.check_output([k6, "version"], text=True).strip(),
        bench_js_sha256=hashlib.sha256((PROJECT / "bench.js").read_bytes()).hexdigest(),
        app_py_sha256=hashlib.sha256((PROJECT / "app.py").read_bytes()).hexdigest(),
    )

    config_path = out / "config.json"
    runs_path = out / "runs.csv"
    plan = list(schedule(args))
    completed = {}

    if source is not None:
        previous = json.loads((source / "config.json").read_text(encoding="utf-8"))
        changed = [
            key for key, value in config.items()
            if key not in {"base_url", "out", "workload"}
            and not (key in {"bench_js_sha256", "app_py_sha256"} and key not in previous)
            and previous.get(key) != value
        ]
        if changed:
            raise ValueError("Use the original benchmark settings. Changed: " + ", ".join(changed))
        eligible = plan
        if args.retry_from is not None:
            cutoff = next((index for index, case in enumerate(plan) if run_name(*case) == args.retry_from), None)
            if cutoff is None:
                raise ValueError(f"Unknown --retry-from run: {args.retry_from}")
            eligible = plan[:cutoff]
        completed = read_completed(source, args, eligible)

    if args.resume:
        print(f"Resuming {out}: {len(completed)} of {len(plan)} runs already completed.", flush=True)
    else:
        (out / "raw").mkdir()
        saved_workload.write_bytes(contents)
        if args.recover_from:
            config.update(recovered_from=str(source), retry_from_run=args.retry_from)
            for case in completed:
                for artifact in (source / "raw").glob(f"{run_name(*case)}.*"):
                    copy2(artifact, out / "raw" / artifact.name)
            if completed:
                write_csv(runs_path, list(completed.values()))
            print(f"Recovered {len(completed)} of {len(plan)} runs from {source}.", flush=True)
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    if len(completed) < len(plan):
        check_api(args.base_url)
    for case in plan:
        if case not in completed:
            result = run_k6(k6, args, out, *case, lock_fd)
            check_api(args.base_url)
            completed[case] = result
            write_csv(runs_path, [completed[entry] for entry in plan if entry in completed])

    aggregates = aggregate([completed[entry] for entry in plan], args.rounds)
    write_csv(out / "aggregate.csv", aggregates)
    write_csv(out / "capacity.csv", capacity(aggregates, args.variants))
    print(f"Results written to {out}")


if __name__ == "__main__":
    try:
        run(parse_args())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
