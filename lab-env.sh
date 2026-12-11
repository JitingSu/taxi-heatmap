#!/usr/bin/env bash
# Source this file in every terminal that runs the experiment.
TAXI_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TAXI_ROOT
export PGDATA="$TAXI_ROOT/.lab/pgdata"
export PGHOST="$TAXI_ROOT/.lab/socket"
export PGPORT=55432
export PGUSER="$(id -un)"
export PGDATABASE=taxi_lab
unset PGHOSTADDR PGSERVICE
export TAXI_DSN="dbname=$PGDATABASE"
export TAXI_POOL_SIZE=8
export PATH="$TAXI_ROOT/tools:$PATH"
