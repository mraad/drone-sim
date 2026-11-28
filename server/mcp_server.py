"""MCP tools for piloting the browser drone.

Each tool forwards a JSON command over the drone WebSocket via the shared
ConnectionManager and (by default) awaits the browser's completion ack, so an
MCP client sees the true outcome: completed / aborted (pilot override) /
failed / timeout.
"""

from __future__ import annotations

import base64
import re
from math import isfinite
from typing import Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.utilities.types import Image

from server.manager import manager

mcp = FastMCP(
    "drone-sim",
    instructions=(
        "Pilot a simulated drone rendered in a browser at http://127.0.0.1:9000. "
        "The browser must be open (drone connected) before movement tools work. "
        "Call get_state to read position/heading/altitude telemetry."
    ),
)


async def _send(action: str, params: dict, timeout: float = 30.0) -> dict:
    try:
        return await manager.send_command(action, params, timeout=timeout)
    except RuntimeError as exc:
        raise ToolError(str(exc)) from exc


def _finite_number(name: str, value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ToolError(f"{name} must be a finite number")
    return float(value)


def _positive_number(name: str, value: object) -> float:
    value = _finite_number(name, value)
    if value <= 0:
        raise ToolError(f"{name} must be > 0")
    return value


def _coordinate_form(point: dict, label: str) -> Literal["xz", "geo"]:
    """Require one complete coordinate pair and reject partial/mixed pairs."""
    xz = (point.get("x") is not None, point.get("z") is not None)
    geo = (point.get("lat") is not None, point.get("lon") is not None)
    if all(xz) and not any(geo):
        return "xz"
    if all(geo) and not any(xz):
        return "geo"
    raise ToolError(f"{label}: provide exactly one complete pair of (x, z) or (lat, lon)")


def _point(src: dict, label: str, name_prefix: str = "") -> dict:
    """Validated {x, z} or {lat, lon} pair from src (see _coordinate_form)."""
    keys = ("x", "z") if _coordinate_form(src, label) == "xz" else ("lat", "lon")
    return {k: _finite_number(f"{name_prefix}{k}", src.get(k)) for k in keys}


@mcp.tool
async def move(
    direction: Literal["forward", "backward", "left", "right"],
    distance_m: float = 10.0,
    speed_ms: float = 5.0,
) -> dict:
    """Move the drone a distance (meters) along its body axis at speed (m/s)."""
    distance_m = _positive_number("distance_m", distance_m)
    speed_ms = _positive_number("speed_ms", speed_ms)
    return await _send(
        "move",
        {"direction": direction, "distance_m": distance_m, "speed_ms": speed_ms},
        timeout=max(30.0, distance_m / max(speed_ms, 0.1) * 3),
    )


@mcp.tool
async def change_altitude(delta_m: float) -> dict:
    """Climb (positive delta_m) or descend (negative delta_m) by meters."""
    delta_m = _finite_number("delta_m", delta_m)
    if delta_m == 0:
        raise ToolError("delta_m must be non-zero")
    return await _send("altitude", {"delta_m": delta_m})


@mcp.tool
async def turn(yaw_deg: float) -> dict:
    """Rotate by yaw_deg degrees (positive = clockwise seen from above)."""
    yaw_deg = _finite_number("yaw_deg", yaw_deg)
    return await _send("turn", {"yaw_deg": yaw_deg})


@mcp.tool
async def goto(
    x: float | None = None,
    z: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    altitude_m: float | None = None,
    timeout_s: float = 120.0,
) -> dict:
    """Fly to a location: scene coordinates (x, z) or geographic (lat, lon).

    lat/lon requires terrain loaded from a GeoTIFF (geo origin known to the
    browser). altitude_m optionally sets the target altitude.
    """
    timeout_s = _positive_number("timeout_s", timeout_s)
    point = _point({"x": x, "z": z, "lat": lat, "lon": lon}, "goto")
    if altitude_m is not None:
        altitude_m = _finite_number("altitude_m", altitude_m)
    return await _send("goto", {"alt": altitude_m, **point}, timeout=timeout_s)


def _validate_waypoints(waypoints: list[dict]) -> list[dict]:
    if not isinstance(waypoints, list) or len(waypoints) < 2:
        raise ToolError("waypoints must be a list of at least 2 points")
    validated = []
    for i, w in enumerate(waypoints):
        if not isinstance(w, dict):
            raise ToolError(f"waypoint {i} must be an object")
        point = _point(w, f"waypoint {i}", f"waypoint {i} ")
        if w.get("alt") is not None:
            point["alt"] = _finite_number(f"waypoint {i} alt", w.get("alt"))
        validated.append(point)
    return validated


async def _fly(waypoints: list[dict], speed_ms: float, smooth: bool, timeout_s: float) -> dict:
    speed_ms = _positive_number("speed_ms", speed_ms)
    timeout_s = _positive_number("timeout_s", timeout_s)
    return await _send(
        "fly_path",
        {"waypoints": _validate_waypoints(waypoints), "speed_ms": speed_ms, "smooth": smooth},
        timeout=timeout_s,
    )


@mcp.tool
async def fly_path(
    waypoints: list[dict], speed_ms: float = 5.0, timeout_s: float = 180.0
) -> dict:
    """Fly straight segments through a list of 3D waypoints.

    Each waypoint is {x, z, alt} (scene meters) or {lat, lon, alt} (geographic;
    lat/lon requires terrain loaded). alt is absolute altitude in meters and is
    optional — it carries the previous point's altitude when omitted. The drone
    starts from its current position and flies point to point; speed_ms caps the
    cruise speed. Needs at least 2 waypoints.
    """
    return await _fly(waypoints, speed_ms, False, timeout_s)


@mcp.tool
async def fly_spline(
    waypoints: list[dict], speed_ms: float = 5.0, timeout_s: float = 180.0
) -> dict:
    """Fly a smooth Catmull-Rom spline through a list of 3D waypoints.

    Same waypoint format as fly_path, but the drone follows a smooth curve through
    the points rather than cornered straight segments — good for cinematic
    fly-throughs. Needs at least 2 waypoints.
    """
    return await _fly(waypoints, speed_ms, True, timeout_s)


def _int_in_range(name: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"{name} must be an integer from {low} to {high}")
    return value


@mcp.tool(output_schema=None)  # content blocks (image + metadata), not structured output
async def capture_frame(
    camera: Literal["nadir", "chase", "fpv"] = "nadir",
    width: int = 1280,
    height: int = 720,
    fov_deg: float = 60.0,
) -> list:
    """Render one camera frame at a fixed pixel size; does not interrupt a maneuver.

    width * height is at most 3840 * 2160. camera "nadir" looks straight down from the drone, north-up, with vertical
    field of view fov_deg (the drone is hidden); "chase" and "fpv" are the pilot
    views and ignore fov_deg. Returns the JPEG image and its metadata: drone
    pos, geo, altitude_agl, heading_deg and, for nadir, ground_m_per_px (valid
    on flat ground).
    """
    width = _int_in_range("width", width, 64, 4096)
    height = _int_in_range("height", height, 64, 4096)
    # The JPEG comes back base64 in one WebSocket message; uvicorn's inbound limit is
    # 16 MiB. 4K UHD keeps even a busy frame well under it.
    if width * height > 3840 * 2160:
        raise ToolError("width * height must be at most 3840 * 2160 pixels")
    fov_deg = _finite_number("fov_deg", fov_deg)
    if not 10 <= fov_deg <= 120:
        raise ToolError("fov_deg must be from 10 to 120")
    result = await _send(
        "capture", {"camera": camera, "width": width, "height": height, "fov_deg": fov_deg}
    )
    image = result.pop("image", None)
    if result.get("status") != "completed" or not image:
        raise ToolError(f"capture {result.get('status')}: {result.get('detail', '')}")
    return [Image(data=base64.b64decode(image), format="jpeg"), result]


# "box", a file name under /models/, or a same-origin absolute path (e.g. /assets/…)
_MODEL_RE = re.compile(r"^/?[\w.-]+(/[\w.-]+)*\.(glb|gltf)$")


@mcp.tool
async def place_object(
    id: str,
    model: str = "box",
    x: float | None = None,
    z: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    heading_deg: float = 0.0,
    length_m: float | None = None,
) -> dict:
    """Put a model on the ground at (x, z) or (lat, lon); does not interrupt a maneuver.

    model is "box" (a car-sized placeholder), a .glb/.gltf file name under
    /models/, or a same-origin path such as /assets/car.glb (the server mounts
    the DRONE_SIM_ASSETS directory at /assets). length_m scales the model so its
    longer horizontal side has that length. heading_deg turns it clockwise seen
    from above. Placing an existing id replaces that object.
    """
    if not isinstance(id, str) or not re.fullmatch(r"[\w.-]{1,64}", id):
        raise ToolError("id must be 1-64 letters, digits, '_', '.' or '-'")
    if model != "box" and (".." in model or not _MODEL_RE.match(model)):
        raise ToolError('model must be "box" or a .glb/.gltf path')
    params = {
        "id": id,
        "model": model,
        "heading_deg": _finite_number("heading_deg", heading_deg),
        **_point({"x": x, "z": z, "lat": lat, "lon": lon}, "place_object"),
    }
    if length_m is not None:
        params["length_m"] = _positive_number("length_m", length_m)
    return await _send("place_object", params)


@mcp.tool
async def remove_object(id: str | None = None) -> dict:
    """Remove the placed object with this id, or all placed objects when id is omitted."""
    return await _send("remove_object", {"id": id})


@mcp.tool
async def get_state() -> dict:
    """Latest drone telemetry: position, velocity, heading, altitude, camera."""
    return manager.get_state()


@mcp.tool
async def get_extent() -> dict:
    """Bounding box of the loaded world in local meters (x=east, z=south;
    y is altitude) and geographic degrees. Errors if only the procedural
    city is loaded (set DRONE_SIM_COG or DRONE_SIM_BASEMAP)."""
    import anyio.to_thread

    from server.app import world_extent  # lazy: avoids app<->mcp import cycle

    meta = await anyio.to_thread.run_sync(world_extent)
    if meta is None:
        raise ToolError(
            "no georeferenced world loaded (set DRONE_SIM_COG or DRONE_SIM_BASEMAP)"
        )
    b, ex = meta["bounds"], meta["extent_m"]
    return {
        "source": meta["source"],
        "geographic": {
            "min_lat": b["south"], "min_lon": b["west"],
            "max_lat": b["north"], "max_lon": b["east"],
        },
        "local_m": {
            "xmin": -ex["x"] / 2, "zmin": -ex["z"] / 2,
            "xmax": ex["x"] / 2, "zmax": ex["z"] / 2,
        },
        "center": {"lat": meta["origin"]["lat"], "lon": meta["origin"]["lon"]},
    }


@mcp.tool
async def stop() -> dict:
    """Cancel any active maneuver and bring the drone to a hover."""
    return await _send("stop", {})


@mcp.tool
async def reset() -> dict:
    """Respawn the drone at the spawn point with zero velocity."""
    return await _send("reset", {})
