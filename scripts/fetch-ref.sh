#!/usr/bin/env bash
# Check out the reference implementation the model follows: Reticulum 1.6.1.
set -euo pipefail
cd "$(dirname "$0")/.."
COMMIT=f55c0c6
mkdir -p ref
if [ ! -d ref/Reticulum/.git ]; then
    git clone -q https://github.com/markqvist/Reticulum.git ref/Reticulum
fi
git -C ref/Reticulum -c advice.detachedHead=false checkout -q "$COMMIT"
echo "ref/Reticulum at $(git -C ref/Reticulum rev-parse --short HEAD) ($(git -C ref/Reticulum log -1 --format=%cs))"
