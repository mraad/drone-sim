"""Full-stack integration: uvicorn + fake drone over real WS + MCP HTTP client."""

import asyncio
import socket

import pytest
import pytest_asyncio
import uvicorn
from fastmcp import Client

from tests.fake_drone import FakeDrone

# one uvicorn per module: a second in-process Server.serve() in a fresh event
# loop hangs, so both tests share a module-scoped stack + loop
pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def stack():
    """Running uvicorn server + connected fake drone; yields MCP url."""
    from server.app import app
    from server.manager import manager

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    server_task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started

    drone = FakeDrone(f"ws://127.0.0.1:{port}/ws")
    drone_task = asyncio.create_task(drone.run())
    for _ in range(100):
        if manager.drone_ws is not None:
            break
        await asyncio.sleep(0.05)
    assert manager.drone_ws is not None

    yield {"mcp": f"http://127.0.0.1:{port}/mcp/", "drone": drone, "port": port}

    drone_task.cancel()
    server.should_exit = True
    await server_task
    manager.reset()


async def test_move_turn_goto_roundtrip(stack):
    async with Client(stack["mcp"]) as client:
        # move forward 10 m: heading north (-z) → z decreases
        result = await client.call_tool("move", {"direction": "forward", "distance_m": 10})
        assert result.data["status"] == "completed"
        assert abs(stack["drone"].z + 10) < 0.01

        # turn 90° clockwise → heading east, forward now +x
        assert (await client.call_tool("turn", {"yaw_deg": 90})).data["status"] == "completed"
        result = await client.call_tool("move", {"direction": "forward", "distance_m": 5})
        assert result.data["status"] == "completed"
        assert abs(stack["drone"].x - 5) < 0.01

        # altitude & goto
        assert (await client.call_tool("change_altitude", {"delta_m": 8})).data["status"] == "completed"
        assert abs(stack["drone"].y - 20) < 0.01
        result = await client.call_tool("goto", {"x": -30, "z": 40, "altitude_m": 25})
        assert result.data["status"] == "completed"
        assert (stack["drone"].x, stack["drone"].z, stack["drone"].y) == (-30, 40, 25)

        # goto lat/lon without terrain → failed ack (not an exception)
        result = await client.call_tool("goto", {"lat": 25.1, "lon": 55.2})
        assert result.data["status"] == "failed"
        assert "terrain" in result.data["detail"]


async def test_fly_path_roundtrip(stack):
    async with Client(stack["mcp"]) as client:
        assert (await client.call_tool("reset", {})).data["status"] == "completed"
        wps = [{"x": 10, "z": 0, "alt": 30}, {"x": 20, "z": -15}, {"x": -5, "z": 25, "alt": 40}]
        result = await client.call_tool("fly_path", {"waypoints": wps})
        assert result.data["status"] == "completed"
        # fake drone teleports to the final waypoint
        assert (stack["drone"].x, stack["drone"].z, stack["drone"].y) == (-5, 25, 40)

        # geo waypoints without terrain → failed ack (not an exception)
        geo = [{"lat": 33.85, "lon": 35.61}, {"lat": 33.86, "lon": 35.62}]
        result = await client.call_tool("fly_spline", {"waypoints": geo})
        assert result.data["status"] == "failed"
        assert "terrain" in result.data["detail"]


async def test_get_state_sees_telemetry(stack):
    async with Client(stack["mcp"]) as client:
        await asyncio.sleep(0.25)  # let a telemetry tick land
        state = (await client.call_tool("get_state", {})).data
        assert state["connected"] is True
        assert state["telemetry"]["pos"] is not None
        assert state["telemetry_age_s"] < 2

        assert (await client.call_tool("stop", {})).data["status"] == "completed"
        assert (await client.call_tool("reset", {})).data["status"] == "completed"
        assert stack["drone"].x == 0.0
