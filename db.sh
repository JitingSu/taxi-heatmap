#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lab-env.sh"

case "${1:-}" in
  start)
    mkdir -p -m 700 "$TAXI_ROOT/.lab" "$PGHOST"
    if [[ ! -f "$PGDATA/PG_VERSION" ]]; then
      initdb -D "$PGDATA" --encoding=UTF8 --locale=C --auth-local=peer --auth-host=scram-sha-256
    fi
    if ! grep -qFx '# taxi lab private socket' "$PGDATA/postgresql.conf"; then
      python - "$PGDATA/postgresql.conf" "$PGHOST" "$PGPORT" <<'PY'
import sys
from pathlib import Path

config, socket_dir, port = sys.argv[1:]
quoted_dir = socket_dir.replace("\\", "\\\\").replace("'", "''")
with Path(config).open("a", encoding="utf-8") as stream:
    stream.write(f"\nlisten_addresses = ''\nport = {int(port)}\n")
    stream.write(f"unix_socket_directories = '{quoted_dir}'\n")
    stream.write("unix_socket_permissions = 0700\n")
    stream.write("# taxi lab private socket\n")
PY
    fi
    if ! pg_ctl -D "$PGDATA" status >/dev/null 2>&1; then
      pg_ctl -D "$PGDATA" -l "$TAXI_ROOT/.lab/postgres.log" -w start
    fi
    if [[ "$(psql -X -d postgres -Atqc "SELECT 1 FROM pg_database WHERE datname = 'taxi_lab'")" != 1 ]]; then
      createdb "$PGDATABASE"
    fi
    psql -X -Atqc "SELECT current_database(), current_setting('server_version')"
    ;;
  status)
    pg_ctl -D "$PGDATA" status
    ;;
  stop)
    pg_ctl -D "$PGDATA" -w -m fast stop
    ;;
  *)
    printf '%s\n' 'Usage: bash db.sh {start|status|stop}' >&2
    exit 2
    ;;
esac
