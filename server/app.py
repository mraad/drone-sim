"""FastAPI app: serves the frontend, drone WebSocket, MCP endpoint, terrain/basemap API.

Run:  uv run uvicorn server.app:app --port 9000
MCP:  http://127.0.0.1:9000/mcp/   (streamable HTTP transport)
DEM:  set DRONE_SIM_COG=/path/to/dem.tif  → 3D heightfield terrain
IMG:  set DRONE_SIM_BASEMAP=/path/to/ortho.tif  → aerial/satellite image
      (flat plane alone; draped onto the DEM relief when DRONE_SIM_COG is also set)
"""

from __future__ import annotations

import asyncio
import math
import os
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import anyio.to_thread
from fastapi import FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from server.manager import manager
from server.mcp_server import mcp

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

mcp_app = mcp.http_app(path="/")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run FastMCP's HTTP session manager and close drone state on shutdown."""
    # FastMCP's session manager lives in the sub-app lifespan; the parent app
    # must enter it or streamable HTTP sessions never start.
    async with mcp_app.lifespan(app):
        try:
            yield
        finally:
            await manager.shutdown()


app = FastAPI(title="drone-sim", lifespan=lifespan)
app.mount("/mcp", mcp_app)
app.mount("/models", StaticFiles(directory=STATIC_DIR / "models"), name="models")
# Extra local models for place_object, kept outside the repository.
if (_assets := os.environ.get("DRONE_SIM_ASSETS")) and Path(_assets).is_dir():
    app.mount("/assets", StaticFiles(directory=_assets), name="assets")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True, "drone_connected": manager.drone_ws is not None}


@app.websocket("/ws")
async def drone_ws(ws: WebSocket) -> None:
    await ws.accept()
    try:
        hello = await ws.receive_json()
    except WebSocketDisconnect:
        return
    if hello.get("type") != "hello" or hello.get("role") != "drone":
        await ws.close(code=4000, reason="expected hello{role:drone}")
        return
    await manager.register(ws)
    try:
        while True:
            manager.handle_message(await ws.receive_json(), ws)
    except WebSocketDisconnect:
        pass
    finally:
        manager.unregister(ws)


def _geo_meta(bounds, grid: list, elev_m: float) -> dict:
    """Bounds + origin + scene extent, single-sourced so terrain and basemap
    agree (the frontend derives kx/kz from extent_m — they must not drift)."""
    west, south, east, north = bounds
    mid_lat = (south + north) / 2.0
    return {
        "grid": grid,
        "bounds": {"west": west, "south": south, "east": east, "north": north},
        "origin": {"lat": mid_lat, "lon": (west + east) / 2.0, "elev_m": elev_m},
        # equirectangular meters-per-degree — fine at scene scale
        "extent_m": {
            "x": (east - west) * 111_320.0 * math.cos(math.radians(mid_lat)),
            "z": (north - south) * 110_540.0,
        },
    }


def _read_bounds(path: str) -> tuple:
    """Warp to EPSG:4326 and return (west, south, east, north). No pixel read."""
    import rasterio
    from rasterio.vrt import WarpedVRT

    with rasterio.open(path) as src, WarpedVRT(src, crs="EPSG:4326") as vrt:
        return tuple(vrt.bounds)  # (west, south, east, north)


def _source_key(src: str) -> tuple[str, int, int] | None:
    """(resolved path, mtime_ns, size): identifies a raster until it changes."""
    path = Path(src)
    try:
        stat = path.stat()
        return str(path.resolve()), stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def world_extent() -> dict | None:
    """Geo + local extent of the loaded world, or None if procedural (no raster).
    DEM wins over basemap: the DEM defines the relief mesh the basemap drapes onto."""
    for env_var in ("DRONE_SIM_COG", "DRONE_SIM_BASEMAP"):
        src = os.environ.get(env_var)
        key = _source_key(src) if src else None
        if key:
            # ponytail: uncached bounds read; add LRU if get_extent gets hammered
            return {"source": env_var, **_geo_meta(_read_bounds(key[0]), [0, 0], 0.0)}
    return None


def _read_terrain(path: str, size: int) -> dict:
    """Blocking COG read: warp to EPSG:4326, decimate to size×size grid."""
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    with rasterio.open(path) as src, WarpedVRT(
        src, crs="EPSG:4326", resampling=Resampling.bilinear
    ) as vrt:
        data = vrt.read(
            indexes=[1],
            out_shape=(1, size, size),
            resampling=Resampling.bilinear,
        )[0].astype("float32", copy=False)
        west, south, east, north = vrt.bounds
        nodata = vrt.nodata

    mask = ~np.isfinite(data)
    if nodata is not None:
        mask |= np.isclose(data, nodata)
    if mask.all():
        raise ValueError("terrain raster contains no valid elevation data")
    valid = data[~mask]
    valid_min = float(valid.min())
    data[mask] = valid_min

    center_elev = float(data[size // 2, size // 2])
    return {
        **_geo_meta((west, south, east, north), [size, size], center_elev),
        # row-major, row 0 = north edge (rasterio reads top-down)
        "elevation": data.ravel().tolist(),
        "min": float(data.min()),
        "max": float(data.max()),
    }


def _read_basemap(path: str, size: int):
    """Blocking read: warp RGB to EPSG:4326, encode a JPEG + geo metadata.

    Returns (meta_dict, jpeg_bytes). Aspect-correct decimation so the longest
    side is `size`; the frontend stretches the plane to the true extent_m.
    """
    import io

    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    with rasterio.open(path) as src, WarpedVRT(
        src, crs="EPSG:4326", resampling=Resampling.bilinear
    ) as vrt:
        scale = min(1.0, size / max(vrt.width, vrt.height))
        ow, oh = max(1, round(vrt.width * scale)), max(1, round(vrt.height * scale))
        bands = 3 if vrt.count >= 3 else 1  # RGB or grayscale; drop alpha
        data = vrt.read(
            indexes=list(range(1, bands + 1)),
            out_shape=(bands, oh, ow),
            resampling=Resampling.bilinear,
        )
        west, south, east, north = vrt.bounds

    if data.dtype != np.uint8:
        data = np.nan_to_num(data.astype("float32"), nan=0.0, posinf=255.0, neginf=0.0)
        dmin, dmax = float(data.min()), float(data.max())
        if 0.0 <= dmin and dmax <= 1.0:
            data = data * 255.0
        elif dmax > dmin:
            data = (data - dmin) * (255.0 / (dmax - dmin))
        else:
            data = np.zeros_like(data)
        data = data.clip(0, 255)
        data = data.astype("uint8")

    arr = np.transpose(data, (1, 2, 0))  # (rows, cols, bands)
    if bands == 1:
        arr = np.repeat(arr, 3, axis=2)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=85)

    meta = {
        **_geo_meta((west, south, east, north), [ow, oh], 0.0),
        "image_url": f"/api/basemap.jpg?size={size}&v={Path(path).stat().st_mtime_ns}",
    }
    return meta, buf.getvalue()


# deterministic per (path, size, mtime) — a real warp can take seconds,
# don't repeat it on every page reload
_RASTER_CACHE_MAX = 8
_terrain_cache: OrderedDict[tuple, dict] = OrderedDict()
_basemap_cache: OrderedDict[tuple, tuple] = OrderedDict()
_raster_inflight: dict[tuple, asyncio.Task] = {}


def _cache_get(cache: OrderedDict, key: tuple):
    try:
        value = cache[key]
    except KeyError:
        return None
    cache.move_to_end(key)
    return value


def _cache_put(cache: OrderedDict, key: tuple, value):
    cache[key] = value
    if len(cache) > _RASTER_CACHE_MAX:
        cache.popitem(last=False)


async def _cached_raster(
    env_var: str, size: int, reader, cache: OrderedDict, label: str
):
    src = os.environ.get(env_var)
    if not src:
        raise HTTPException(404, f"no {label} configured; set {env_var}=/path/to/file.tif")
    source = _source_key(src)
    if source is None:
        raise HTTPException(404, f"{env_var} file not found: {src}")
    resolved = source[0]
    key = (*source, size)
    result = _cache_get(cache, key)
    if result is None:
        inflight_key = (env_var, *key)
        task = _raster_inflight.get(inflight_key)
        if task is None:
            async def read_and_cache():
                value = await anyio.to_thread.run_sync(reader, resolved, size)
                _cache_put(cache, key, value)
                return value

            task = asyncio.create_task(read_and_cache())
            _raster_inflight[inflight_key] = task

            def discard(done: asyncio.Task) -> None:
                if _raster_inflight.get(inflight_key) is done:
                    _raster_inflight.pop(inflight_key, None)

            task.add_done_callback(discard)
        try:
            # One canceled HTTP request must not cancel a shared raster warp.
            result = await asyncio.shield(task)
        except Exception as exc:
            raise HTTPException(422, f"failed to read {label}: {exc}")
    return result


@app.get("/api/terrain")
async def terrain(size: int = Query(default=256, ge=32, le=512)) -> dict:
    return await _cached_raster("DRONE_SIM_COG", size, _read_terrain, _terrain_cache, "terrain")


@app.get("/api/basemap")
async def basemap(size: int = Query(default=1024, ge=64, le=4096)) -> dict:
    meta, _ = await _cached_raster("DRONE_SIM_BASEMAP", size, _read_basemap, _basemap_cache, "basemap")
    return meta


@app.get("/api/basemap.jpg")
async def basemap_image(size: int = Query(default=1024, ge=64, le=4096)) -> Response:
    _, jpg = await _cached_raster("DRONE_SIM_BASEMAP", size, _read_basemap, _basemap_cache, "basemap")
    return Response(
        content=jpg,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
