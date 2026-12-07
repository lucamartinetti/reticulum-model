#!/usr/bin/env bash
# Download the pinned TLA+ tools into tools/ and check their SHA-256.
# To move to a newer build: change the URL and hash together, on purpose.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p tools

fetch() {  # name url sha256
    local name=$1 url=$2 sha=$3
    if [ -f "tools/$name" ] && echo "$sha  tools/$name" | sha256sum -c --quiet 2>/dev/null; then
        return
    fi
    curl -fsSL --retry 3 -o "tools/$name.part" "$url"
    echo "$sha  tools/$name.part" | sha256sum -c --quiet || {
        echo "checksum mismatch for $name: upstream changed the file, not updating" >&2
        rm -f "tools/$name.part"; exit 1; }
    mv "tools/$name.part" "tools/$name"
    echo "fetched $name"
}

# TLC, SANY, PlusCal translator: tlaplus/tlaplus release v1.8.0 as published 2026-12-06
fetch tla2tools.jar \
    https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar \
    28db9aefb82351b746c3d87cfab58a9c82ae704ebcc9ee7544b79e68462d6f1b
# Community modules (Functions, SequencesExt, Json, IOUtils, ...): release 202612012002
fetch CommunityModules-deps.jar \
    https://github.com/tlaplus/CommunityModules/releases/download/202612012002/CommunityModules-deps-202612012002.jar \
    8271a0f6aeba89b4491c597a19ddf9c08e38405455d767af622d887892f4d71d
