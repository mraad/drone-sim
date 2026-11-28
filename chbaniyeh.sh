#!/usr/bin/env bash
# Launch drone-sim over Chbaniyeh, Lebanon (33.8564 N, 35.6125 E).
#   ./chbaniyeh.sh          → aerial draped on 3D DEM relief  (default)
#   ./chbaniyeh.sh dem      → 3D DEM terrain, elevation-ramp colors (no photo)
#   ./chbaniyeh.sh flat     → flat aerial, no relief
# DEM + basemap both set → frontend drapes the photo onto the heightfield.
# Relief is real (117-770 m over 4 km) — no vertical exaggeration needed.
exec "$(dirname "$0")/scene.sh" chbaniyeh "$@"
