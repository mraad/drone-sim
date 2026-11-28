import asyncio

import pytest

from server.manager import ConnectionManager


class FakeWebSocket:
    def __init__(self):
        self.sent = asyncio.Queue()
        self.closed = False
        self.close_code = None

    async def send_json(self, data):
        await self.sent.put(data)

    async def close(self, code=1000):
        self.closed = True
        self.close_code = code


class FailingWebSocket(FakeWebSocket):
    async def send_json(self, data):
        raise ConnectionError("socket closed")


@pytest.fixture
def mgr():
    return ConnectionManager(reconnect_grace_s=0.05)


@pytest.fixture
async def connected(mgr):
    ws = FakeWebSocket()
    await mgr.register(ws)
    return mgr, ws


async def test_no_drone_raises(mgr):
    with pytest.raises(RuntimeError, match="no drone connected"):
        await mgr.send_command("move", {})


async def test_command_waits_for_a_reconnect(mgr):
    """A command sent during a brief link drop goes to the drone that reconnects."""
    mgr.reconnect_grace_s = 1.0
    old = FakeWebSocket()
    await mgr.register(old)
    mgr.unregister(old)
    task = asyncio.create_task(mgr.send_command("move", {}))
    await asyncio.sleep(0.05)
    assert not task.done()
    new = FakeWebSocket()
    await mgr.register(new)
    envelope = await asyncio.wait_for(new.sent.get(), 1)
    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "completed"})
    assert (await task)["status"] == "completed"


async def test_reconnect_that_drops_again_keeps_waiting(mgr):
    """A drone that registers and drops before the command resumes does not end the wait."""
    mgr.reconnect_grace_s = 1.0
    task = asyncio.create_task(mgr.send_command("move", {}))
    await asyncio.sleep(0.05)
    flaky = FakeWebSocket()
    await mgr.register(flaky)
    mgr.unregister(flaky)          # drops before the waiting command runs again
    await asyncio.sleep(0.05)
    assert not task.done()
    stable = FakeWebSocket()
    await mgr.register(stable)
    envelope = await asyncio.wait_for(stable.sent.get(), 1)
    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "completed"})
    assert (await task)["status"] == "completed"
    assert flaky.sent.empty()


async def test_command_envelope_and_ack(connected):
    mgr, ws = connected
    task = asyncio.create_task(mgr.send_command("move", {"direction": "forward"}))
    envelope = await asyncio.wait_for(ws.sent.get(), 1)
    assert envelope["type"] == "command"
    assert envelope["action"] == "move"
    assert envelope["params"] == {"direction": "forward"}
    assert len(envelope["id"]) == 32
    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "completed", "detail": ""})
    result = await asyncio.wait_for(task, 1)
    assert result["status"] == "completed"
    assert result["id"] == envelope["id"]
    assert mgr.pending == {}


async def test_accepted_ack_does_not_resolve(connected):
    mgr, ws = connected
    task = asyncio.create_task(mgr.send_command("turn", {"yaw_deg": 90}))
    envelope = await asyncio.wait_for(ws.sent.get(), 1)
    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "accepted"})
    assert not task.done()
    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "aborted", "detail": "pilot override"})
    result = await asyncio.wait_for(task, 1)
    assert result["status"] == "aborted"


async def test_timeout_returns_structured(connected):
    mgr, ws = connected
    mgr.handle_message({"type": "telemetry", "pos": {"x": 1}})
    result = await mgr.send_command("goto", {"x": 5}, timeout=0.05)
    assert result["status"] == "timeout"
    assert result["telemetry"]["pos"] == {"x": 1}
    assert mgr.pending == {}


async def test_timeout_includes_stalled_socket_write(mgr):
    class StalledWebSocket(FakeWebSocket):
        async def send_json(self, data):
            await asyncio.Event().wait()

    await mgr.register(StalledWebSocket())
    result = await asyncio.wait_for(mgr.send_command("move", {}, timeout=0.01), 1)
    assert result["status"] == "timeout"
    assert mgr.pending == {}


async def test_telemetry_get_state(mgr):
    assert mgr.get_state() == {"connected": False, "telemetry": None, "telemetry_age_s": None}
    ws = FakeWebSocket()
    await mgr.register(ws)
    mgr.handle_message({"type": "telemetry", "pos": {"x": 0, "y": 12, "z": 0}, "speed_ms": 3})
    state = mgr.get_state()
    assert state["connected"] is True
    assert state["telemetry"]["speed_ms"] == 3
    assert state["telemetry_age_s"] < 1


async def test_second_drone_supersedes(mgr):
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await mgr.register(ws1)
    await mgr.register(ws2)
    assert ws1.closed
    assert mgr.drone_ws is ws2


async def test_supersede_clears_old_telemetry_and_ignores_stale_messages(mgr):
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await mgr.register(ws1)
    mgr.handle_message({"type": "telemetry", "pos": {"x": 1}}, ws1)

    await mgr.register(ws2)
    assert mgr.latest_telemetry is None
    mgr.handle_message({"type": "telemetry", "pos": {"x": 99}}, ws1)
    assert mgr.latest_telemetry is None
    mgr.handle_message({"type": "telemetry", "pos": {"x": 2}}, ws2)
    assert mgr.latest_telemetry["pos"] == {"x": 2}

    mgr.unregister(ws2)
    await mgr.register(ws1)
    assert mgr.latest_telemetry is None


async def test_send_failure_disconnects_and_returns_structured_result(mgr):
    ws = FailingWebSocket()
    await mgr.register(ws)

    result = await mgr.send_command("move", {})

    assert result["status"] == "disconnected"
    assert mgr.drone_ws is None
    assert mgr.pending == {}


async def test_supersede_fails_pending_command(mgr):
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await mgr.register(ws1)
    task = asyncio.create_task(mgr.send_command("goto", {"x": 1, "z": 2}))
    await asyncio.wait_for(ws1.sent.get(), 1)

    await mgr.register(ws2)

    result = await asyncio.wait_for(task, 1)
    assert result["status"] == "disconnected"
    assert result["detail"] == "drone superseded by a new connection"
    assert mgr.pending == {}


async def test_unregister_fails_pending(connected):
    mgr, ws = connected
    task = asyncio.create_task(mgr.send_command("move", {}))
    await asyncio.wait_for(ws.sent.get(), 1)
    mgr.unregister(ws)
    result = await asyncio.wait_for(task, 1)
    assert result["status"] == "disconnected"
    assert mgr.drone_ws is None


async def test_shutdown_closes_drone_and_fails_pending(connected):
    mgr, ws = connected
    mgr.handle_message({"type": "telemetry", "pos": {"x": 1}})
    task = asyncio.create_task(mgr.send_command("move", {}))
    await asyncio.wait_for(ws.sent.get(), 1)

    await mgr.shutdown()

    result = await asyncio.wait_for(task, 1)
    assert len(result["id"]) == 32
    assert result["status"] == "disconnected"
    assert result["detail"] == "server shutting down"
    assert mgr.drone_ws is None
    assert mgr.pending == {}
    assert mgr.latest_telemetry is None
    assert ws.closed
    assert ws.close_code == 1001


async def test_unregister_stale_socket_keeps_current(mgr):
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await mgr.register(ws1)
    await mgr.register(ws2)
    mgr.unregister(ws1)  # stale disconnect arrives after supersede
    assert mgr.drone_ws is ws2


async def test_unregister_stale_socket_keeps_current_pending(mgr):
    ws1, ws2 = FakeWebSocket(), FakeWebSocket()
    await mgr.register(ws1)
    await mgr.register(ws2)
    task = asyncio.create_task(mgr.send_command("move", {}))
    envelope = await asyncio.wait_for(ws2.sent.get(), 1)

    mgr.unregister(ws1)  # stale disconnect arrives after command is sent to ws2
    assert not task.done()

    mgr.handle_message({"type": "ack", "id": envelope["id"], "status": "completed"})
    result = await asyncio.wait_for(task, 1)
    assert result["status"] == "completed"


async def test_unknown_ack_ignored(connected):
    mgr, ws = connected
    mgr.handle_message({"type": "ack", "id": "nope", "status": "completed"})  # no raise
