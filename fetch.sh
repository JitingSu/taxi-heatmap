#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
mkdir -p data tools

fetch() {
  local url=$1 destination=$2
  if [[ ! -s "$destination" ]]; then
    curl -fL --retry 2 -o "$destination.part" "$url"
    mv "$destination.part" "$destination"
  fi
}

fetch https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-01.parquet \
  data/yellow_tripdata_2024-01.parquet
fetch https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv \
  data/taxi_zone_lookup.csv

case "$(uname -s):$(uname -m)" in
  Linux:x86_64)
    arch=amd64
    checksum=5ec7c7800ffedac41b9346c55fa7a4a73b4711b0d05d7226f1b8494748878263
    ;;
  Linux:aarch64)
    arch=arm64
    checksum=c8166d774ce2de960605552e2115442f4b7a9521914dc421916b4b5c1c2abb54
    ;;
  *)
    printf '%s\n' 'This installer targets Linux x86_64 or Linux aarch64.' >&2
    exit 2
    ;;
esac

package="k6-v1.5.0-linux-$arch"
archive="tools/$package.tar.gz"
fetch "https://github.com/grafana/k6/releases/download/v1.5.0/$package.tar.gz" "$archive"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c -
tar -xzf "$archive" -C tools --strip-components=1 "$package/k6"
tools/k6 version
