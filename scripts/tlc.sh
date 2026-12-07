#!/usr/bin/env bash
# Run TLC on a model: scripts/tlc.sh specs/MC_Line.cfg [extra TLC options]
# The .tla file next to the .cfg is the model module.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cfg="$(realpath "$1")"; shift
# specs/MC_Line.held.cfg checks specs/MC_Line.tla: the model module is the
# part of the file name before the first dot.
base="$(basename "$cfg")"
tla="$(dirname "$cfg")/${base%%.*}.tla"
name="${base%.cfg}"
meta="$root/runs/$name-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$meta"
cd "$(dirname "$tla")"
exec java -XX:+UseParallelGC -Xss4m ${TLC_JAVA_OPTS:-} \
    -cp "$root/tools/tla2tools.jar:$root/tools/CommunityModules-deps.jar" \
    tlc2.TLC -workers "${TLC_WORKERS:-auto}" -metadir "$meta" -config "$cfg" \
    -deadlock -noGenerateSpecTE "$@" "$tla"
