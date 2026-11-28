"""Connection manager: bridges MCP tools to the browser drone over WebSocket.

Pure asyncio — no framework imports — so it is unit-testable with a fake
WebSocket. A single browser drone is active at a time; commands are JSON
envelopes keyed by a uuid, and completion is signalled by the browser via
`ack` messages that resolve per-command futures.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Protocol


class DroneSocket(Protocol):
    """Minimal WebSocket surface the manager needs (matches Starlette's API)."""

    async def send_json(self, data: Any) -> None: ...
    async def close(self, code: int = 1000) -> None: ...


ACK_STATUSES = {"completed", "aborted", "failed"}


class ConnectionManager:
    def __init__(self, reconnect_grace_s: float = 5.0) -> None:
        # A browser tab reconnects by itself within about a second after a brief link
        # drop; a command sent in that gap waits this long before it fails.
        self.reconnect_grace_s = reconnect_grace_s
        # One future per waiting command, created on the caller's loop (a shared
        # asyncio.Event would stay bound to the first loop that waited on it).
        self._reconnect_waiters: set[asyncio.Future[None]] = set()
        self.drone_ws: DroneSocket | None = None
        self.latest_telemetry: dict | None = None
        self.telemetry_at: float | None = None  # time.monotonic()
        self.pending: dict[str, asyncio.Future[dict]] = {}

    # -- registration -------------------------------------------------------

    async def register(self, ws: DroneSocket) -> None:
        """Register the active drone; supersede (and close) any previous one."""
        old = self.drone_ws
        if old is ws:
            return
        if old is not None:
            self._resolve_pending("disconnected", "drone superseded by a new connection")
        self.drone_ws = ws
        for waiter in self._reconnect_waiters:
            if not waiter.done():
                waiter.set_result(None)
        # Telemetry belongs to a connection, not to the manager globally.
        self._clear_telemetry()
        if old is not None:
            try:
                await old.close(code=1000)
            except Exception:
                pass  # already gone

    def unregister(self, ws: DroneSocket | None) -> None:
        """Drop the drone and fail all in-flight commands."""
        if self.drone_ws is not ws:
            return
        self.drone_ws = None
        self._resolve_pending("disconnected", "drone disconnected")

    async def shutdown(self) -> None:
        """Close the active drone socket and resolve commands during app shutdown."""
        ws = self.drone_ws
        self.drone_ws = None
        self._resolve_pending("disconnected", "server shutting down")
        if ws is not None:
            try:
                await ws.close(code=1001)
            except Exception:
                pass
        self._clear_telemetry()

    def _clear_telemetry(self) -> None:
        self.latest_telemetry = None
        self.telemetry_at = None

    def _resolve_pending(self, status: str, detail: str) -> None:
        """Resolve and clear all command futures with a terminal manager status."""
        for fut in self.pending.values():
            if not fut.done():
                fut.set_result({"status": status, "detail": detail})
        self.pending.clear()

    # -- commands ------------------------------------------------------------

    async def send_command(
        self,
        action: str,
        params: dict | None = None,
        timeout: float = 30.0,
    ) -> dict:
        """Send a command envelope to the drone and await its ack.

        Waits up to reconnect_grace_s for a drone to (re)connect, then raises
        RuntimeError when none is connected. On ack timeout returns
        a structured {"status": "timeout"} result instead of raising, so MCP
        callers can fall back to polling get_state().
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.reconnect_grace_s
        # Recheck after each wake-up: a drone can register and drop again before we resume.
        while self.drone_ws is None and (left := deadline - loop.time()) > 0:
            waiter: asyncio.Future[None] = loop.create_future()
            self._reconnect_waiters.add(waiter)
            try:
                await asyncio.wait_for(waiter, left)
            except TimeoutError:
                break
            finally:
                self._reconnect_waiters.discard(waiter)
        ws = self.drone_ws
        if ws is None:
            raise RuntimeError(
                "no drone connected; open the simulator page in one browser tab first"
            )
        cmd_id = uuid.uuid4().hex
        envelope = {"type": "command", "id": cmd_id, "action": action, "params": params or {}}
        fut: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        self.pending[cmd_id] = fut
        try:
            async with asyncio.timeout(timeout):
                try:
                    await ws.send_json(envelope)
                except Exception:
                    # A failed write means this socket can no longer accept commands.
                    # unregister() also resolves every other command using the socket.
                    self.unregister(ws)
                result = await fut
            return {"id": cmd_id, **result}
        except asyncio.TimeoutError:
            return {"id": cmd_id, "status": "timeout", "telemetry": self.latest_telemetry}
        finally:
            self.pending.pop(cmd_id, None)

    # -- inbound messages ----------------------------------------------------

    def handle_message(self, msg: dict, ws: DroneSocket | None = None) -> None:
        """Dispatch one message from the drone: telemetry cache or ack resolve."""
        # A superseded browser can emit a final message before its close frame is
        # processed. Source-aware callers must not let it overwrite current state.
        if ws is not None and ws is not self.drone_ws:
            return
        msg_type = msg.get("type")
        if msg_type == "telemetry":
            self.latest_telemetry = msg
            self.telemetry_at = time.monotonic()
        elif msg_type == "ack" and msg.get("status") in ACK_STATUSES:
            fut = self.pending.pop(msg.get("id", ""), None)
            if fut is not None and not fut.done():
                fut.set_result({k: v for k, v in msg.items() if k not in ("type", "id")})
        # "accepted" acks and unknown types are informational — ignored.

    # -- state ---------------------------------------------------------------

    def reset(self) -> None:
        """Drop the drone, fail in-flight commands, clear cached telemetry."""
        self.unregister(self.drone_ws)
        self._clear_telemetry()

    def get_state(self) -> dict:
        stale = (
            round(time.monotonic() - self.telemetry_at, 2)
            if self.telemetry_at is not None
            else None
        )
        return {
            "connected": self.drone_ws is not None,
            "telemetry": self.latest_telemetry,
            "telemetry_age_s": stale,
        }


manager = ConnectionManager()
