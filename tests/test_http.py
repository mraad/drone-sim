import asyncio
import importlib.util
import time
from collections import OrderedDict

import anyio
import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.manager import manager
from tests.test_manager import FakeWebSocket

HAS_RASTERIO = importlib.util.find_spec("rasterio") is not None
HAS_PIL = importlib.util.find_spec("PIL") is not None


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "importmap" in r.text
    # assert the pin mechanism, not the exact version — bumps shouldn't fail this
    assert "cdn.jsdelivr.net/npm/three@" in r.text


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["drone_connected"] is False


def test_mcp_http_endpoint_always_mounted(client):
    r =client.get("/mcp/", headers={"accept": "application/json"})
    assert r.status_code != 404
    assert "jsonrpc" in r.text


def test_app_lifespan_closes_registered_drone():
    ws = FakeWebSocket()
    with TestClient(app):
        anyio.run(manager.register, ws)
        assert manager.drone_ws is ws

    assert manager.drone_ws is None
    assert ws.closed
    assert ws.close_code == 1001


def test_terrain_unconfigured(client, monkeypatch):
    monkeypatch.delenv("DRONE_SIM_COG", raising=False)
    r = client.get("/api/terrain")
    assert r.status_code == 404
    assert "DRONE_SIM_COG" in r.json()["detail"]


def test_terrain_missing_file(client, monkeypatch):
    monkeypatch.setenv("DRONE_SIM_COG", "/nonexistent/file.tif")
    assert client.get("/api/terrain").status_code == 404


def test_terrain_size_clamped(client):
    assert client.get("/api/terrain?size=9999").status_code == 422
    assert client.get("/api/terrain?size=1").status_code == 422


async def test_identical_raster_requests_share_inflight_read(monkeypatch, tmp_path):
    from server.app import _cached_raster

    path = tmp_path / "shared.tif"
    path.touch()
    monkeypatch.setenv("TEST_RASTER", str(path))
    calls = 0

    def reader(_path, size):
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return {"size": size}

    cache = OrderedDict()
    first, second = await asyncio.gather(
        _cached_raster("TEST_RASTER", 64, reader, cache, "test raster"),
        _cached_raster("TEST_RASTER", 64, reader, cache, "test raster"),
    )

    assert first == second == {"size": 64}
    assert calls == 1


@pytest.mark.skipif(not HAS_RASTERIO, reason="rasterio not installed")
def test_terrain_synthetic_geotiff(client, monkeypatch, tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    west, south, east, north = 55.25, 25.05, 55.35, 25.15  # ~Dubai
    size = 64
    y, x = np.mgrid[0:size, 0:size].astype("float64")
    elevation = 10 + 50 * np.sin(x / 10) * np.cos(y / 10)
    path = tmp_path / "test.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=1,
        dtype="float64",
        crs="EPSG:4326",
        transform=from_bounds(west, south, east, north, size, size),
    ) as dst:
        dst.write(elevation, 1)

    monkeypatch.setenv("DRONE_SIM_COG", str(path))
    r = client.get("/api/terrain?size=32")
    assert r.status_code == 200
    body = r.json()
    assert body["grid"] == [32, 32]
    assert len(body["elevation"]) == 32 * 32
    b = body["bounds"]
    assert b["west"] < b["east"] and b["south"] < b["north"]
    assert abs(body["origin"]["lat"] - 25.1) < 0.01
    assert abs(body["origin"]["lon"] - 55.3) < 0.01
    assert body["extent_m"]["x"] > 9000  # ~0.1 deg lon at lat 25 ≈ 10 km
    assert body["extent_m"]["z"] > 10000
    assert body["min"] <= body["max"]


def test_basemap_unconfigured(client, monkeypatch):
    monkeypatch.delenv("DRONE_SIM_BASEMAP", raising=False)
    r = client.get("/api/basemap")
    assert r.status_code == 404
    assert "DRONE_SIM_BASEMAP" in r.json()["detail"]


@pytest.mark.skipif(not (HAS_RASTERIO and HAS_PIL), reason="rasterio/PIL not installed")
@pytest.mark.parametrize("bands", [1, 2, 3, 4])
def test_basemap_synthetic_geotiff(client, monkeypatch, tmp_path, bands):
    import io

    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.transform import from_bounds

    west, south, east, north = 47.90, 29.30, 48.00, 29.40  # ~Kuwait
    size = 48
    rgb = np.random.default_rng(0).integers(0, 256, (bands, size, size), dtype="uint8")
    if bands in (2, 4):
        rgb[-1] = 255
    path = tmp_path / "ortho.tif"
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=bands, dtype="uint8",
        crs="EPSG:4326", transform=from_bounds(west, south, east, north, size, size),
    ) as dst:
        dst.write(rgb)

    monkeypatch.setenv("DRONE_SIM_BASEMAP", str(path))
    meta = client.get("/api/basemap?size=64")
    assert meta.status_code == 200
    body = meta.json()
    assert body["image_url"].startswith("/api/basemap.jpg?size=64&v=")
    assert body["bounds"]["west"] < body["bounds"]["east"]
    assert abs(body["origin"]["lat"] - 29.35) < 0.01
    assert body["extent_m"]["x"] > 9000 and body["extent_m"]["z"] > 10000

    img = client.get("/api/basemap.jpg?size=64")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/jpeg"
    assert "immutable" in img.headers["cache-control"]
    assert img.content[:2] == b"\xff\xd8"  # JPEG SOI marker
    with Image.open(io.BytesIO(img.content)) as image:
        assert image.size == (size, size)  # never upscale the source
        assert image.mode == "RGB"
        if bands < 3:
            pixels = np.asarray(image)
            assert np.array_equal(pixels[:, :, 0], pixels[:, :, 1])
            assert np.array_equal(pixels[:, :, 0], pixels[:, :, 2])
