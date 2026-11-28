import asyncio
import base64
import importlib.util

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

HAS_RASTERIO = importlib.util.find_spec("rasterio") is not None

from server.manager import manager
from server.mcp_server import mcp
from tests.test_manager import FakeWebSocket

EXPECTED_TOOLS = {
    "move", "change_altitude", "turn", "goto", "fly_path", "fly_spline",
    "get_state", "get_extent", "stop", "reset",
    "capture_frame", "place_object", "remove_object",
}


@pytest.fixture(autouse=True)
def clean_manager():
    yield
    manager.reset()


@pytest.fixture
async def drone():
    """FakeWebSocket registered as drone, with an auto-acking pump."""
    ws = FakeWebSocket()
    await manager.register(ws)

    async def pump():
        while True:
            envelope = await ws.sent.get()
            manager.handle_message(
                {"type": "ack", "id": envelope["id"], "status": "completed", "detail": ""}
            )

    task = asyncio.create_task(pump())
    yield ws
    task.cancel()


async def test_tool_list():
    async with Client(mcp) as client:
        tools = {t.name for t in await client.list_tools()}
    assert tools == EXPECTED_TOOLS


async def test_move_completed(drone):
    async with Client(mcp) as client:
        result = await client.call_tool("move", {"direction": "forward", "distance_m": 5})
    assert result.data["status"] == "completed"


async def test_move_bad_distance(drone):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="distance_m"):
            await client.call_tool("move", {"direction": "forward", "distance_m": -1})


async def test_move_bad_speed(drone):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="speed_ms"):
            await client.call_tool("move", {"direction": "forward", "speed_ms": 0})


@pytest.mark.parametrize("tool, args", [("turn", {"yaw_deg": 90}), ("stop", {})])
async def test_no_drone_is_tool_error(monkeypatch, tool, args):
    """Runs twice, on two event loops, against the shared module-level manager."""
    monkeypatch.setattr(manager, "reconnect_grace_s", 0.05)
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="no drone connected"):
            await client.call_tool(tool, args)


async def test_goto_requires_one_coordinate_form(drone):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="exactly one"):
            await client.call_tool("goto", {})
        with pytest.raises(ToolError, match="exactly one"):
            await client.call_tool("goto", {"x": 1, "z": 1, "lat": 2, "lon": 2})
        with pytest.raises(ToolError, match="complete pair"):
            await client.call_tool("goto", {"x": 1, "lat": 2, "lon": 2})
        with pytest.raises(ToolError, match="valid number"):
            await client.call_tool("goto", {"x": "bad", "z": 1})
        result = await client.call_tool("goto", {"x": 10, "z": -20, "altitude_m": 30})
        assert result.data["status"] == "completed"


async def test_fly_path_completed(drone):
    wps = [{"x": 10, "z": 0, "alt": 30}, {"x": 20, "z": -20}, {"x": 0, "z": -30, "alt": 40}]
    async with Client(mcp) as client:
        assert (await client.call_tool("fly_path", {"waypoints": wps})).data["status"] == "completed"
        assert (await client.call_tool("fly_spline", {"waypoints": wps})).data["status"] == "completed"


async def test_fly_path_validates_waypoints(drone):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="at least 2"):
            await client.call_tool("fly_path", {"waypoints": [{"x": 1, "z": 1}]})
        with pytest.raises(ToolError, match="exactly one"):
            await client.call_tool("fly_path", {"waypoints": [{"x": 1, "z": 1}, {"x": 1, "z": 1, "lat": 2, "lon": 2}]})
        with pytest.raises(ToolError, match="complete pair"):
            await client.call_tool("fly_path", {"waypoints": [{"x": 1, "z": 1}, {"lat": 2, "z": 2, "lon": 3}]})
        with pytest.raises(ToolError, match="finite"):
            await client.call_tool("fly_path", {"waypoints": [{"x": 1, "z": 1}, {"x": 2, "z": "bad"}]})
        with pytest.raises(ToolError, match="speed_ms"):
            await client.call_tool("fly_path", {"waypoints": [{"x": 1, "z": 1}, {"x": 2, "z": 2}], "speed_ms": 0})


async def test_get_state_reflects_telemetry(drone):
    manager.handle_message({"type": "telemetry", "pos": {"x": 3, "y": 15, "z": -8}, "heading_deg": 90})
    async with Client(mcp) as client:
        result = await client.call_tool("get_state", {})
    assert result.data["connected"] is True
    assert result.data["telemetry"]["pos"]["y"] == 15


async def test_get_extent_no_world_is_tool_error(monkeypatch):
    monkeypatch.delenv("DRONE_SIM_COG", raising=False)
    monkeypatch.delenv("DRONE_SIM_BASEMAP", raising=False)
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="no georeferenced world"):
            await client.call_tool("get_extent", {})


@pytest.mark.skipif(not HAS_RASTERIO, reason="rasterio not installed")
async def test_get_extent_from_basemap(monkeypatch, tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    west, south, east, north = 47.90, 29.30, 48.00, 29.40  # ~Kuwait
    size = 32
    path = tmp_path / "ortho.tif"
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=1,
        dtype="uint8", crs="EPSG:4326",
        transform=from_bounds(west, south, east, north, size, size),
    ) as dst:
        dst.write(np.zeros((size, size), dtype="uint8"), 1)

    monkeypatch.delenv("DRONE_SIM_COG", raising=False)
    monkeypatch.setenv("DRONE_SIM_BASEMAP", str(path))
    async with Client(mcp) as client:
        result = await client.call_tool("get_extent", {})

    d = result.data
    assert d["source"] == "DRONE_SIM_BASEMAP"
    g = d["geographic"]
    assert abs(g["min_lat"] - south) < 1e-6 and abs(g["max_lat"] - north) < 1e-6
    assert abs(g["min_lon"] - west) < 1e-6 and abs(g["max_lon"] - east) < 1e-6
    lm = d["local_m"]
    assert lm["xmin"] == -lm["xmax"] and lm["zmin"] == -lm["zmax"]  # center-origin
    assert 9000 < 2 * lm["xmax"] < 12000  # ~0.1 deg lon at lat 29 ≈ 10 km
    assert abs(d["center"]["lat"] - (south + north) / 2) < 1e-6


@pytest.mark.skipif(not HAS_RASTERIO, reason="rasterio not installed")
async def test_get_extent_prefers_dem_over_basemap(monkeypatch, tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    def write(name, bounds):
        p = tmp_path / name
        with rasterio.open(
            p, "w", driver="GTiff", width=8, height=8, count=1,
            dtype="uint8", crs="EPSG:4326",
            transform=from_bounds(*bounds, 8, 8),
        ) as dst:
            dst.write(np.zeros((8, 8), dtype="uint8"), 1)
        return str(p)

    dem = write("dem.tif", (10.0, 10.0, 10.1, 10.1))
    ortho = write("ortho.tif", (20.0, 20.0, 20.1, 20.1))
    monkeypatch.setenv("DRONE_SIM_COG", dem)
    monkeypatch.setenv("DRONE_SIM_BASEMAP", ortho)
    async with Client(mcp) as client:
        result = await client.call_tool("get_extent", {})

    assert result.data["source"] == "DRONE_SIM_COG"
    assert abs(result.data["geographic"]["min_lon"] - 10.0) < 1e-6


async def _reply(ws, **result):
    """Answer the next command like the browser would, with extra ack fields."""
    envelope = await ws.sent.get()
    manager.handle_message({"type": "ack", "id": envelope["id"], "detail": "", **result})
    return envelope


async def test_capture_frame_returns_image_and_metadata():
    ws = FakeWebSocket()
    await manager.register(ws)
    jpeg = b"\xff\xd8fake-jpeg\xff\xd9"
    reply = asyncio.create_task(_reply(
        ws, status="completed", image=base64.b64encode(jpeg).decode(), format="jpeg",
        width=320, height=240, altitude_agl=50.0, ground_m_per_px=0.24,
    ))
    async with Client(mcp) as client:
        result = await client.call_tool("capture_frame", {"width": 320, "height": 240})
    envelope = await reply
    assert envelope["action"] == "capture"
    assert envelope["params"] == {"camera": "nadir", "width": 320, "height": 240, "fov_deg": 60.0}
    image, meta = result.content
    assert image.type == "image" and image.mimeType == "image/jpeg"
    assert base64.b64decode(image.data) == jpeg
    assert '"ground_m_per_px":0.24' in meta.text.replace(" ", "")
    assert "image" not in meta.text.replace("image/jpeg", "")


async def test_capture_frame_failure_is_an_error():
    ws = FakeWebSocket()
    await manager.register(ws)
    reply = asyncio.create_task(_reply(ws, status="failed", detail='bad camera "x"'))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="capture failed: bad camera"):
            await client.call_tool("capture_frame", {})
    await reply


@pytest.mark.parametrize("args, match", [
    ({"width": 10}, "width"),
    ({"height": 5000}, "height"),
    ({"fov_deg": 170}, "fov_deg"),
    ({"width": 4096, "height": 4096}, "3840"),
])
async def test_capture_frame_validation(drone, args, match):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match=match):
            await client.call_tool("capture_frame", args)


async def test_place_object_forwards_validated_params(drone):
    async with Client(mcp) as client:
        result = await client.call_tool(
            "place_object",
            {"id": "car-1", "model": "/assets/car.glb", "lat": 48.853, "lon": 2.35, "length_m": 4.5},
        )
    assert result.data["status"] == "completed"


@pytest.mark.parametrize("args, match", [
    ({"id": "", "x": 0, "z": 0}, "id"),
    ({"id": "a b", "x": 0, "z": 0}, "id"),
    ({"id": "a", "model": "../secret.glb", "x": 0, "z": 0}, "model"),
    ({"id": "a", "model": "https://example.com/car.glb", "x": 0, "z": 0}, "model"),
    ({"id": "a", "model": "car.obj", "x": 0, "z": 0}, "model"),
    ({"id": "a", "x": 0}, "place_object"),
    ({"id": "a", "x": 0, "z": 0, "length_m": 0}, "length_m"),
])
async def test_place_object_validation(drone, args, match):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match=match):
            await client.call_tool("place_object", args)


async def test_remove_object(drone):
    async with Client(mcp) as client:
        result = await client.call_tool("remove_object", {})
    assert result.data["status"] == "completed"
