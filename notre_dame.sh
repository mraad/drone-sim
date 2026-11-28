#!/usr/bin/env bash
# Launch drone-sim over Notre-Dame de Paris (48.8527 N, 2.3507 E).
#   ./notre_dame.sh          → cathedral + aerial draped on DEM relief
#   ./notre_dame.sh dem      → cathedral + elevation-ramp terrain
#   ./notre_dame.sh flat     → cathedral + flat aerial imagery
exec "$(dirname "$0")/scene.sh" notre_dame "$@"
