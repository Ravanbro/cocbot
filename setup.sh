#!/usr/bin/env bash
# One-shot on-device setup. No PC involved.
set -euo pipefail
export PREFIX="${PREFIX:-/data/user/0/com.oc.ide/files/usr}"
export HOME="${HOME:-/data/user/0/com.oc.ide/files}"
export PATH="$PREFIX/bin:$HOME/runtime/bin:$PATH"
PROJECT="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT"

pkg install -y python python-numpy python-pillow opencv-python android-tools tesseract

# /sdcard is mounted noexec, so the launcher must live in $PREFIX/bin.
cat > "$PREFIX/bin/cocbot" <<EOF
#!/usr/bin/env bash
export PREFIX="\${PREFIX:-$PREFIX}"
export HOME="\${HOME:-$HOME}"
export PATH="\$PREFIX/bin:\$HOME/runtime/bin:\$PATH"
export TMPDIR="\$PREFIX/tmp"
cd "$PROJECT"
exec python -m cocbot "\$@"
EOF
chmod +x "$PREFIX/bin/cocbot"
echo "installed launcher: $PREFIX/bin/cocbot"

python -m cocbot setup
python tests/test_smoke.py
echo
echo "next: cocbot doctor"
