#!/usr/bin/env bash
# The same as `python3 tools/build.py`, for Linux:  ./build_switch.sh mygame.nds [name] [options]
exec python3 "$(dirname "$0")/tools/build.py" "$@"
