#!/usr/bin/env bash
# Launch drone-sim over a bundled scene in data/: <name>_dem.tif + <name>_ortho.tif.
#   ./scene.sh NAME          → aerial draped on 3D DEM relief  (default)
#   ./scene.sh NAME dem      → 3D DEM terrain, elevation-ramp colors (no photo)
#   ./scene.sh NAME flat     → flat aerial, no relief
# DEM + basemap both set → frontend drapes the photo onto the heightfield.
set -euo pipefail
cd "$(dirname "$0")"

NAME="${1:?usage: $0 NAME [drape|dem|flat]}"
DEM="$PWD/data/${NAME}_dem.tif"
ORTHO="$PWD/data/${NAME}_ortho.tif"

case "${2:-drape}" in
  drape) export DRONE_SIM_COG="$DEM" DRONE_SIM_BASEMAP="$ORTHO" ;;
  dem)   export DRONE_SIM_COG="$DEM" ;;
  flat)  export DRONE_SIM_BASEMAP="$ORTHO" ;;
  *) echo "usage: $0 NAME [drape|dem|flat]" >&2; exit 2 ;;
esac

exec uv run uvicorn server.app:app --port "${PORT:-9000}"
