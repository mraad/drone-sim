"""Headless Python stand-in for the browser drone.

Connects to /ws, sends hello + 10 Hz telemetry, and executes commands with
trivial kinematics (teleport-at-speed) so integration tests can validate the
full MCP → WebSocket → drone → ack round trip without a browser.
"""

from __future__ import annotations

import asyncio
import json
import math
import time


class FakeDrone:
    def __init__(self, url: str):
        self.url = url
        self.x = 0.0
        self.y = 12.0
        self.z = 0.0
        self.yaw = 0.0  # rad, matches frontend convention (heading = -yaw)
        self.ws = None

    async def run(self) -> None:
        import websockets

        async with websockets.connect(self.url) as ws:
            self.ws = ws
            await ws.send(json.dumps({"type": "hello", "role": "drone", "version": 1}))
            telemetry = asyncio.create_task(self._telemetry_loop())
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "command":
                        asyncio.create_task(self._execute(msg))
            finally:
                telemetry.cancel()

    async def _telemetry_loop(self) -> None:
        while True:
            await self.ws.send(
                json.dumps(
                    {
                        "type": "telemetry",
                        "t": time.monotonic(),
                        "pos": {"x": self.x, "y": self.y, "z": self.z},
                        "vel": {"x": 0, "y": 0, "z": 0},
                        "yaw": self.yaw,
                        "heading_deg": (-math.degrees(self.yaw)) % 360,
                        "speed_ms": 0.0,
                        "vspeed_ms": 0.0,
                        "altitude_agl": self.y,
                        "geo": None,
                        "active_cmd": None,
                        "camera": "chase",
                    }
                )
            )
            await asyncio.sleep(0.1)

    async def _ack(self, cmd_id: str, status: str, detail: str = "") -> None:
        await self.ws.send(
            json.dumps(
                {
                    "type": "ack",
                    "id": cmd_id,
                    "status": status,
                    "detail": detail,
                    "pos": {"x": self.x, "y": self.y, "z": self.z},
                }
            )
        )

    async def _execute(self, cmd: dict) -> None:
        cmd_id, action, p = cmd["id"], cmd["action"], cmd.get("params", {})
        await self._ack(cmd_id, "accepted")
        await asyncio.sleep(0.05)  # simulate flight time
        if action == "move":
            dist = float(p.get("distance_m", 10))
            direction = p.get("direction", "forward")
            fwd = (-math.sin(self.yaw), -math.cos(self.yaw))  # body -Z in world
            right = (math.cos(self.yaw), -math.sin(self.yaw))
            dx, dz = {
                "forward": fwd,
                "backward": (-fwd[0], -fwd[1]),
                "right": right,
                "left": (-right[0], -right[1]),
            }[direction]
            self.x += dx * dist
            self.z += dz * dist
        elif action == "altitude":
            self.y = max(0.3, self.y + float(p.get("delta_m", 0)))
        elif action == "turn":
            self.yaw -= math.radians(float(p.get("yaw_deg", 0)))
        elif action == "goto":
            if p.get("lat") is not None:
                await self._ack(cmd_id, "failed", "goto lat/lon requires terrain (no geo origin loaded)")
                return
            self.x, self.z = float(p["x"]), float(p["z"])
            if p.get("alt") is not None:
                self.y = float(p["alt"])
        elif action == "fly_path":
            wps = p.get("waypoints", [])
            if any(w.get("lat") is not None for w in wps):
                await self._ack(cmd_id, "failed", "fly_path lat/lon requires terrain (no geo origin loaded)")
                return
            last = wps[-1]  # teleport to the final waypoint (final-arrival emulation)
            self.x, self.z = float(last["x"]), float(last["z"])
            if last.get("alt") is not None:
                self.y = float(last["alt"])
        elif action == "reset":
            self.x, self.y, self.z, self.yaw = 0.0, 12.0, 0.0, 0.0
        elif action != "stop":
            await self._ack(cmd_id, "failed", f"unknown action {action}")
            return
        await self._ack(cmd_id, "completed")


if __name__ == "__main__":
    import sys

    url = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:9000/ws"
    asyncio.run(FakeDrone(url).run())
