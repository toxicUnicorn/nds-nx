#!/usr/bin/env bash
# One command for a game, until there is a window like 3ds-nx's:
#   ./nds-nx.sh <game.nds> <name> [pc|switch]
set -euo pipefail
cd "$(dirname "$0")"
rom="$1"; name="$2"; target="${3:-pc}"
python3 tools/extract_rom.py "$rom" "games/$name"
python3 -m tools.recomp "games/$name"
if [ "$target" = switch ]; then
  make -C port/switch GAME="../../games/$name"
else
  cmake -S . -B "build/$name" -DGAME="games/$name" >/dev/null
  cmake --build "build/$name"
  echo "Run: ./build/$name/nds_pc games/$name"
fi
