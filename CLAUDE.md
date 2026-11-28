# CLAUDE.md

Drone flight sim: self-contained three.js frontend + FastAPI/FastMCP backend.
An MCP client (Claude) pilots the browser drone over WebSocket.

Full docs in `README.md`; frontend section map in `static/index.html` header.

## Commands
```bash
uv sync                                        # deps (includes rasterio/numpy/pillow for GeoTIFF)
uv run uvicorn server.app:app --port 9000      # run → http://127.0.0.1:9000
uv run pytest                                  # unit + integration
uv run pytest -m "not integration"             # unit only (no uvicorn spawn)
./notre_dame.sh [drape|dem|flat]               # Notre-Dame de Paris + 3D cathedral
./chbaniyeh.sh [drape|dem|flat]                # bundled Chbaniyeh, Lebanon scene
./scene.sh NAME [drape|dem|flat]               # any data/NAME_{dem,ortho}.tif pair (the two above wrap this)
node --test tests/test_frontend.mjs            # executor regression checks (slices CommandExecutor from index.html)
```
Terrain: `DRONE_SIM_COG=dem.tif` (3D heightfield) · `DRONE_SIM_BASEMAP=ortho.tif` (draped image). Set both → basemap draped onto the DEM relief. `?vscale=N` URL param exaggerates relief.

## Layout
- `static/index.html` — entire frontend (scene, physics, HUD, cameras, WS client); 16 sections mapped in its header. No build step, three.js via CDN import map.
- `server/manager.py` — pure-asyncio WS registry, telemetry cache, per-command ack futures. No framework imports (unit-testable with fake WS).
- `server/mcp_server.py` — FastMCP tool defs (move/change_altitude/turn/goto/fly_path/fly_spline/get_state/get_extent/stop/reset/capture_frame/place_object/remove_object).
- `server/app.py` — FastAPI: static, `/models`, `/ws`, `/api/terrain`, `/api/basemap`, `/mcp` mount, optional `/assets` (`DRONE_SIM_ASSETS` dir, extra glTF models).
- `static/models/` — landmark meshes (Notre-Dame STL); placement constants live in `index.html` section 14.
- `tests/fake_drone.py` — headless drone for integration round-trip tests.

## Gotchas
- FastAPI's lifespan enters the MCP sub-app lifespan and shuts down the drone manager — required or the MCP HTTP session manager never starts and WebSocket commands linger on exit.
- The MCP streamable HTTP endpoint is always mounted at `/mcp/`; there is no env var gate for enabling/disabling it.
- `_geo_meta` (`app.py`) is single-sourced so terrain and basemap agree; the frontend derives kx/kz from `extent_m`. Keep them consistent or the drone drifts off-map.
- Terrain elevation is row-major, row 0 = north edge (rasterio reads top-down).
- One drone at a time — a new browser tab supersedes and closes the previous. Each open tab keeps reconnecting and re-registering, so leftover tabs *thrash* the single slot (commands land on random tabs / abort mid-flight). Keep exactly one tab open.
- `fly_path` (straight) and `fly_spline` (smooth Catmull-Rom) both send one WS action `"fly_path"` with a `smooth` flag; the frontend `buildPath` picks the mode. Waypoints are `{x,z,alt}` or `{lat,lon,alt}`, `alt` absolute. `buildPath` reuses goto's extracted `approachControl` PD helper, but passes `allowReverse=false` so `c.fwd` stays ≥0 → the drone holds a forward pitch.
- With no drone connected, `send_command` waits `reconnect_grace_s` (5 s) for a tab to (re)connect before it raises "no drone connected", so brief link drops do not fail MCP calls. A drop *during* a command still resolves it as `disconnected`: only the client knows whether a command is safe to repeat.
- Command ack timeout returns `{"status":"timeout"}` (not an exception); MCP callers fall back to polling `get_state()`.
- Pilot always wins: a human keypress aborts an in-flight MCP command → `aborted` is a normal outcome, not a failure.
- Raster reads cached by (path, size, mtime) and run in a worker thread; edits to `_read_terrain`/`_read_basemap` won't re-run until the file mtime changes.
- Scenery: DEM+basemap both set → basemap draped as the DEM's texture (`loadTerrain`); DEM only → tinted heightfield; basemap only → flat plane; neither → procedural city.
- `tests/` needs the `integration` marker for tests that spawn real uvicorn.
- `tests/test_frontend.mjs` slices `class CommandExecutor` … `const executor =` out of `index.html`; helpers the executor needs must live inside the class (e.g. `toLocal`) or be stubbed in the test.
- Landmarks (`NOTRE_DAME` in section 14) load only when their lat/lon is inside the active raster, and they override the spawn point/yaw. Placement is fitted to the OSM footprint (center, axis `bearingDeg`, `lengthM`). Do not tune it by eye against the ortho.
- Bundled DEMs are surface models (buildings and noise included), so landmarks seat on the *lowest* terrain sample under their base. The center sample can float them metres up.
- Esri `export` enlarges the requested bbox to fit the image aspect. When building an ortho, match `size` to the bbox aspect and georeference from the response `extent`, or the mosaicked quadrants overlap (the original Notre-Dame ortho had this bug; see `NOTRE_DAME.md`).
- `capture`, `place_object`, `remove_object` are *passive* commands (`passive: true` in `CommandExecutor.build`): they do not abort the active maneuver, and their result rides on the `completed` ack (`sendAck`'s 4th argument). `place_object` is async (glTF load), so its ack arrives after a promise.
- `captureFrame` resizes the renderer, renders and calls `toDataURL` in one task, then restores the size. Keep those in one synchronous block: the drawing buffer is not preserved between tasks.
- `capture_frame` returns content blocks (image + JSON), so it sets `output_schema=None`; the other tools return a dict.
- `data/` is gitignored: rasters are local only, so a fresh clone or worktree falls back to the procedural city.
