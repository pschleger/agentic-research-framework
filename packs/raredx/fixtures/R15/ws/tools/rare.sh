#!/bin/sh
# Stand-in for the site's script: see ../../../standin/rare.py.
exec python3 -I "$(dirname "$0")/../../../standin/rare.py" "$@"
