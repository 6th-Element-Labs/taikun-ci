#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
assert 2 + 2 == 4
print("Synthetic test passed")
PY
