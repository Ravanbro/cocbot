#!/usr/bin/env bash
set -euo pipefail
export PREFIX="${PREFIX:-/data/user/0/com.oc.ide/files/usr}"
export HOME="${HOME:-/data/user/0/com.oc.ide/files}"
export PATH="$PREFIX/bin:$HOME/runtime/bin:$PATH"
export TMPDIR="$PREFIX/tmp"
cd "$(dirname "$0")"
exec python -m cocbot "$@"
