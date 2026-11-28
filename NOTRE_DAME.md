# Notre-Dame de Paris — Terrain, Imagery & 3D Landmark

Real-world scenery around **Notre-Dame de Paris, France**. The scene AOI is
centered at 48.8527° N, 2.3507° E. The cathedral itself is placed at
**48.853004° N, 2.349913° E** (see [Landmark placement](#landmark-placement)).
Launch it with `./notre_dame.sh`.

## Scene

| | |
|---|---|
| AOI bbox (W, S, E, N) | 2.3370, 48.8437, 2.3644, 48.8617 |
| Ground extent | ~2.0 km × 2.0 km |
| Simulator extent | 2007.0 m east–west × 1989.7 m north–south |
| DEM | Copernicus GLO-30, 99×65 source grid, 23 KB |
| Elevation range | 21.87–78.00 m; center elevation 41.71 m |
| Orthophoto | Esri World Imagery, 4096×4096 (~0.5 m/px), 5.5 MB |
| Landmark mesh | Repaired Notre-Dame STL, 137,274 triangles, 6.5 MB |

The DEM and orthophoto are clipped to identical bounds so the image, terrain,
geographic coordinates, and landmark stay aligned. The frontend loads the
cathedral only when its coordinates fall inside the active georeferenced scene.
It places the mesh on the OpenStreetMap footprint of the cathedral, seats it on
the terrain, and starts the drone over the parvis, facing the west façade.

## Landmark placement

The placement is fitted to the OpenStreetMap building footprint
(way 201611261, "Cathédrale Notre-Dame de Paris"). The fit uses only the nave
part of the outline, because the separate sacristy on the south side skews a
fit of the full outline.

| Parameter | Value | Source |
|---|---|---|
| Center | 48.853004° N, 2.349913° E | Midpoint of the nave axis in the OSM footprint |
| Axis bearing (west → east) | 115° | Principal axis of the nave, ±1° over the fit iterations |
| Length along the axis | 135 m | OSM footprint: 134.7 m. STL long axis: 136.2 m |
| Base height | Lowest terrain sample under the model base | See below |

The STL has its west façade (two towers) at −x, the crossing spire at mid-length
and the apse at +x. Its native size (136.2 m × 49.7 m nave) already matches the
OSM footprint (134.7 m × 49 m), so the scale factor is close to 1.

The DEM is a surface model, so it includes buildings and noise. At the cathedral
center it reads 39.0 m, but the parvis reads 33.7 m. If the model sat on the
center sample, it would float about 5 m above the street. The frontend therefore
seats the model on the lowest terrain sample under its base.

The previous values (48.8527° N, 2.3507° E, axis −4°, i.e. bearing 94°, and a
128 m length) put the model about 66 m east-southeast of the real building. The
−4° axis had been matched to the skewed orthophoto described in
[Regenerate the rasters](#regenerate-the-rasters).

## Implemented changes

### Scene assets

- Added `data/notre_dame_dem.tif`, a single-band Float32 COG in EPSG:4326.
- Added `data/notre_dame_ortho.tif`, a three-band JPEG-compressed COG in
  EPSG:4326 with internal 2048, 1024, and 512 pixel overviews.
- Added `static/models/notre_dame.stl`, the repaired binary STL used by the
  browser scene.
- Added the executable `notre_dame.sh` launcher with `drape`, `dem`, and `flat`
  modes.

The two GeoTIFFs have the exact same bounds and center. `data/` is ignored by
Git in this repository, so the downloaded rasters remain local unless they are
explicitly force-added.

### Backend

`server/app.py` now mounts `static/models/` at `/models`. The cathedral is
therefore served as `/models/notre_dame.stl`; this keeps the large binary out of
`index.html` while allowing `STLLoader` to load it from the same origin.

### Frontend

`static/index.html` now:

- imports three.js `STLLoader`;
- loads the cathedral only when 48.853004° N, 2.349913° E falls inside the
  active georeferenced raster;
- converts the STL from z-up to three.js y-up and recenters its footprint;
- uniformly scales the source's 136.20 m long axis to 135 m;
- turns the long axis to bearing 115°;
- seats the base on the lowest terrain sample under the model;
- applies a neutral limestone `MeshStandardMaterial` and enables cast/receive
  shadows; and
- supports a scene-specific reset point and heading. In this scene the drone
  starts at the parvis edge, 220 m from the cathedral center along its axis
  (about 150 m in front of the west façade). It flies 45 m AGL with heading 115°,
  facing the façade, so the 69 m towers fit in the chase view. Pressing `R`
  returns to this same viewpoint.

The README's bundled-scene list now includes the Notre-Dame launcher.

## Run

```bash
./notre_dame.sh          # 3D cathedral + aerial draped on DEM (default)
./notre_dame.sh dem      # 3D cathedral + colored DEM, no photo
./notre_dame.sh flat     # 3D cathedral + flat aerial, no relief
PORT=8080 ./notre_dame.sh
```

Open <http://127.0.0.1:9000> and keep exactly one simulator tab open.

## Files and attribution

| File | Source / license |
|---|---|
| `data/notre_dame_dem.tif` | Copernicus DEM GLO-30 |
| `data/notre_dame_ortho.tif` | Esri World Imagery export |
| `static/models/notre_dame.stl` | "Notre Dame de Paris" by GazdaTony, based on Chigirinsky's model, [Thingiverse 3570750](https://www.thingiverse.com/thing:3570750), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |

The cathedral STL is untextured; the simulator gives it a neutral limestone
material while preserving the downloaded geometry.

## Verification

- Both backend raster readers report identical bounds and the exact requested
  origin: 48.8527° N, 2.3507° E.
- `/models/notre_dame.stl` returns HTTP 200 with a 6,863,784-byte payload.
- The frontend module passes JavaScript syntax checking.
- A headless WebGL smoke test loaded the DEM, 4096-pixel aerial texture, and
  cathedral mesh and rendered the scene from the configured spawn point.
- Full test suite: **40 passed** (one existing Starlette deprecation warning).
- Placement fix (2026-11-16): the transformed model footprint was overlaid on the
  rebuilt orthophoto with the OSM outline. The two match along the nave, the
  towers and the round apse.

## Regenerate the rasters

The DEM uses Copernicus tile `N48_00_E002_00`, clipped to the AOI bbox above.

The orthophoto uses four Esri World Imagery exports, one per quadrant.

**Pitfall: the export endpoint changes the extent.** If the requested `size`
does not match the aspect of the `bbox`, the server expands the bbox to fit the
image. It does not stretch the image. A quadrant here is 0.0137° × 0.0090°. A
2048×2048 request in `imageSR=4326` returned 0.0137° × 0.0137°, which is 52%
taller than requested. The first version of this orthophoto assigned the
requested quadrant bounds to these taller tiles. As a result, the north and
south halves overlapped, Île de la Cité appeared twice, and the cathedral was
displaced. The skewed file is kept locally as
`data/notre_dame_ortho.skewed-mosaic.bak`.

To regenerate the orthophoto correctly:

1. Convert each quadrant bbox to EPSG:3857.
2. Request it with `bboxSR=3857&imageSR=3857&format=png24&f=json` and a `size`
   whose width/height ratio equals the metric width/height of the bbox. Here
   that is about 2112×2094, including a 64 px overlap margin.
3. Georeference each image from the `extent` in the JSON response. Do not use
   the requested bbox.
4. Mosaic the four tiles in EPSG:3857.
5. Warp the mosaic to EPSG:4326 on a 4096×4096 grid with exactly the AOI bounds.
   Write it as a JPEG-compressed tiled GeoTIFF with 2/4/8 overviews.

With this method, the returned extents match the requested extents within 0.2 m.
