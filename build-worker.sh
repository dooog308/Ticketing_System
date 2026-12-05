#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .worker-venv
build_dir=$(mktemp -d)
trap 'rm -rf "$build_dir"' EXIT
.worker-venv/bin/python -m pip install --disable-pip-version-check -r worker-requirements.txt --target "$build_dir"
cp worker.py schema.sql seed.sql migration_v3.sql "$build_dir/"
curl --fail --silent --show-error --location https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem -o "$build_dir/global-bundle.pem"
archive="$PWD/worker-v2.zip"
rm -f "$archive"
(cd "$build_dir" && zip -q -r "$archive" .)
unzip -l worker-v2.zip | head -n 15 || true
printf 'Built %s/worker-v2.zip\n' "$PWD"
