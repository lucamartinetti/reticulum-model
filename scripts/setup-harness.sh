#!/usr/bin/env bash
# Python environment for the replay harness: pinned dependencies of the
# reference (the reference itself runs from ref/Reticulum, see fetch-ref.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --disable-pip-version-check -r harness/requirements.txt
.venv/bin/python -c "import cryptography, serial; print('harness venv ready:', cryptography.__version__)"
