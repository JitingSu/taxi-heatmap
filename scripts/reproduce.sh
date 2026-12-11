#!/usr/bin/env bash
set -euo pipefail

if [[ $# -gt 1 || ${1:-} == -h || ${1:-} == --help ]]; then
  printf '%s\n' 'Usage: bash scripts/reproduce.sh [NEW_OUTPUT_DIRECTORY]'
  [[ $# -le 1 ]]
  exit
fi

package_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
for tool in python initdb pg_ctl psql createdb curl tar sha256sum; do
  if ! command -v "$tool" >/dev/null; then
    printf 'Missing %s. Activate taxi-lab and install requirements.txt first.\n' "$tool" >&2
    exit 1
  fi
done

if [[ $# -eq 1 ]]; then
  mkdir -p -- "$(dirname -- "$1")"
  mkdir -- "$1"
  output=$(cd "$1" && pwd)
else
  mkdir -p "$package_root/results/reproduction"
  output=$(mktemp -d "$package_root/results/reproduction/$(date +%Y%m%d-%H%M%S)-XXXXXXXX")
fi
printf 'Results directory: %s\n' "$output"

# Limit the path length for PostgreSQL Unix sockets and use a fresh cluster.
snapshot=$(mktemp -d /tmp/taxi-repro.XXXXXXXX)
api_pid=
db_tried=0

cleanup() {
  local status=$?
  trap - EXIT
  trap '' INT TERM
  if [[ -n "$api_pid" ]]; then
    kill -TERM "$api_pid" 2>/dev/null || true
    wait "$api_pid" 2>/dev/null || true
  fi
  if (( db_tried )); then
    if bash "$snapshot/db.sh" status >/dev/null 2>&1; then
      if ! bash "$snapshot/db.sh" stop >"$output/db-stop.log" 2>&1; then
        printf 'Private database did not stop. Its files remain in %s.\n' "$snapshot" >&2
        exit 1
      fi
    fi
    if [[ -f "$snapshot/.lab/postgres.log" ]]; then
      cp "$snapshot/.lab/postgres.log" "$output/postgres.log" || true
    fi
  fi
  rm -rf -- "$snapshot" || true
  exit "$status"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for file in app.py bench.js benchmark.py db.sh diagnose.py fetch.sh lab-env.sh prepare.py verify.py requirements.txt; do
  cp "$package_root/$file" "$snapshot/"
done
if [[ -d "$package_root/data" ]]; then
  cp -R "$package_root/data" "$snapshot/"
fi
for archive in "$package_root"/tools/k6-v1.5.0-linux-*.tar.gz; do
  if [[ -f "$archive" ]]; then
    mkdir -p "$snapshot/tools"
    cp "$archive" "$snapshot/tools/"
  fi
done

cd "$snapshot"
printf '%s\n' '[1/5] Preparing TLC files and k6'
bash fetch.sh 2>&1 | tee "$output/fetch.log"
parquet=data/yellow_tripdata_2024-01.parquet
zones=data/taxi_zone_lookup.csv
workload="$output/workload.json"

# Downloads must be the same inputs used for the original measurements.
python - "$package_root/data_manifest.json" "$parquet" "$zones" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

manifest_path, parquet_path, zones_path = map(Path, sys.argv[1:])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
for key, path in (("parquet", parquet_path), ("zones_csv", zones_path)):
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != manifest["sources"][key]["sha256"]:
        raise SystemExit(f"{path.name} differs from the archived TLC input")
PY

printf '%s\n' '[2/5] Starting a private PostgreSQL cluster and importing the data'
source ./lab-env.sh
unset PGOPTIONS
db_tried=1
bash db.sh start 2>&1 | tee "$output/db-start.log"
python prepare.py --parquet "$parquet" --zones-csv "$zones" \
  --requests 1000 --seed 42 --out "$workload" 2>&1 | tee "$output/prepare.log"
if ! cmp -s "$workload" "$package_root/workload.json"; then
  printf '%s\n' 'Regenerated workload differs from the archived workload.' >&2
  exit 1
fi

printf '%s\n' '[3/5] Starting the API on a private loopback port'
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
python -m uvicorn app:app --host 127.0.0.1 --port 0 \
  --workers 1 --no-access-log --no-use-colors --timeout-graceful-shutdown 5 \
  >"$output/api.log" 2>&1 &
api_pid=$!

deadline=$((SECONDS + 45))
base_url=
while (( SECONDS < deadline )) && kill -0 "$api_pid" 2>/dev/null; do
  port=$(sed -nE 's/.*Uvicorn running on http:\/\/127\.0\.0\.1:([0-9]+).*/\1/p' "$output/api.log" | tail -n 1)
  if [[ "$port" =~ ^[1-9][0-9]*$ ]] &&
     curl --noproxy 127.0.0.1 --max-time 2 -fsS "http://127.0.0.1:$port/health" \
       >"$output/health.json" 2>/dev/null; then
    base_url="http://127.0.0.1:$port"
    break
  fi
  sleep 0.25
done
if [[ -z "$base_url" ]]; then
  printf 'API failed to start. See %s/api.log\n' "$output" >&2
  exit 1
fi

{
  date -Is
  uname -a
  if command -v lscpu >/dev/null; then lscpu; fi
  if command -v free >/dev/null; then free -h; fi
  df -T "$PGDATA" "$output"
  printf 'API %s, workers=1, connection_pool=%s\n' "$base_url" "$TAXI_POOL_SIZE"
  psql --version
  psql -X -Atqc "SELECT name, setting, unit FROM pg_settings WHERE name IN ('listen_addresses','server_version','shared_buffers','work_mem','effective_cache_size','max_connections','max_parallel_workers_per_gather') ORDER BY name"
  python -V
  python -m pip freeze
  k6 version
  sha256sum "$parquet" "$zones" "$workload" app.py bench.js benchmark.py
} >"$output/environment.txt"

printf '%s\n' '[4/5] Checking result equivalence and collecting execution plans'
python verify.py --parquet "$parquet" --zones-csv "$zones" --workload "$workload" \
  --base-url "$base_url" --out "$output/correctness.json"
python diagnose.py --workload "$workload" --output "$output/diagnosis.json"

printf '%s\n' '[5/5] Measuring A/B/C/D at 40, 80, 160 and 320 requests/s'
python benchmark.py --base-url "$base_url" --workload "$workload" \
  --variants A,B,C,D --rates 40,80,160,320 --rounds 3 --warmup 10 \
  --duration 30 --timeout 2 --p95-ms 200 --max-failure 0.01 \
  --raw-events --out "$output/formal-bounded"

printf 'Finished. See %s/formal-bounded/capacity.csv\n' "$output"
