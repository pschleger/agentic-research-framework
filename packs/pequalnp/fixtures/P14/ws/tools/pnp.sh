#!/bin/sh
# Stand-in for the site's script: see ../../../standin/pnp.py.
exec python3 -I "$(dirname "$0")/../../../standin/pnp.py" "$@"
