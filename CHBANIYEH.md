# Chbaniyeh, Lebanon — Terrain & Imagery

Real-world scenery for `drone-sim`, centered on **Chbaniyeh, Lebanon**
(Mount Lebanon). Launch with `./chbaniyeh.sh`.

US-only sources (USGS 3DEP, NAIP) do not cover Lebanon, so global sources are used here.

## Location / AOI

| | |
|---|---|
| Place | Chbaniyeh, Lebanon |
| Center (lat, lon) | 33.8564, 35.6125 |
| AOI bbox (W, S, E, N) | 35.5909, 33.8384, 35.6341, 33.8744 |
| Scene extent | ~3994 m × 3979 m (≈4 km square) |
| Ground elevation | 117–770 m (≈653 m relief over 4 km — real mountain terrain) |

DEM and ortho are clipped to the **identical** bbox so they register pixel-for-pixel
(the sim derives kx/kz from `extent_m`; mismatched bounds drift the drone off-map).
Relief is strong at true 1:1 — **no vertical exaggeration** (`?vscale`) needed.

## Deliverables

| File | What | Source | Res | Size |
|---|---|---|---|---|
| `data/chbaniyeh_dem.tif` | 3D heightfield (DSM) | Copernicus GLO-30 | ~30 m (156×130) | small |
| `data/chbaniyeh_ortho.tif` | Aerial drape | Esri World Imagery (2×2 mosaic) | **~0.5 m (8000×6666)** | 22 MB |

DEM is best-available free for Lebanon (no open sub-30 m / lidar there). Ortho is the
real detail carrier: a 2×2 sub-meter mosaic, and the frontend requests a 4096-px texture
(`/api/basemap?size=4096`) so that detail actually renders on the drape.

Both COGs, EPSG:4326, verified through the sim's `_read_terrain` / `_read_basemap`
readers (bounds identical → aligned).

## Run — `./chbaniyeh.sh`

```bash
./chbaniyeh.sh          # aerial draped on 3D DEM relief   (default)
./chbaniyeh.sh dem      # 3D DEM terrain, elevation colors  (no photo)
./chbaniyeh.sh flat     # flat aerial, no relief
PORT=8080 ./chbaniyeh.sh
```
Open http://127.0.0.1:9000. Drape mode sets both `DRONE_SIM_COG` and
`DRONE_SIM_BASEMAP`; the frontend applies the photo as the heightfield texture.

Vertical-exaggeration knob (frontend, off by default): `http://127.0.0.1:9000/?vscale=3`
scales relief about the center elevation (mesh + physics together). Not needed here.

## Planet imagery — not used

Planet scenes were considered for the drape. The Planet account available had search and
preview access only, with no download, tile or basemap entitlement, so no Planet raster
could be exported. With an account that has a PlanetScope or SkySat download entitlement,
the recipe is: search the AOI, activate `ortho_visual`, download, clip to the AOI bbox
(same `-te` as below) and build a COG. Then start the server directly with
`DRONE_SIM_COG=data/chbaniyeh_dem.tif DRONE_SIM_BASEMAP=<the COG>`, because `./chbaniyeh.sh`
sets its own `DRONE_SIM_BASEMAP`.

Esri World Imagery (global, public, no token) supplies the drape instead.

## Provenance / regenerate

**DEM** — Copernicus GLO-30, clipped from the public S3 COG via `/vsicurl`:
```bash
gdalwarp -overwrite -t_srs EPSG:4326 -te 35.5909 33.8384 35.6341 33.8744 -te_srs EPSG:4326 \
  -r bilinear -of COG -co COMPRESS=DEFLATE \
  /vsicurl/https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N33_00_E035_00_DEM/Copernicus_DSM_COG_10_N33_00_E035_00_DEM.tif \
  data/chbaniyeh_dem.tif
```
Copernicus tiles are 1°×1°, named by SW corner (here N33/E035). For finer terrain use
GLO-30's ~30 m — that's the best free global DEM (no 1 m lidar outside the US/select areas).

**Ortho** — Esri World Imagery, **2×2 sub-meter mosaic** (single export caps ~4096 px;
tiling the AOI into 4 quadrants at 4000 px each → 8000 px ≈ 0.5 m/px):
```bash
B="https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export"
Q="bboxSR=4326&imageSR=4326&size=4000,3333&format=tiff&f=image"
# 4 quadrants around center (35.6125, 33.8564): NW/NE/SW/SE
curl "$B?bbox=35.5909,33.8564,35.6125,33.8744&$Q" -o NW.img
curl "$B?bbox=35.6125,33.8564,35.6341,33.8744&$Q" -o NE.img
curl "$B?bbox=35.5909,33.8384,35.6125,33.8564&$Q" -o SW.img
curl "$B?bbox=35.6125,33.8384,35.6341,33.8564&$Q" -o SE.img
# georeference each (ullr = W N E S, drop alpha), mosaic, clip to AOI → COG
gdal_translate -a_srs EPSG:4326 -a_ullr 35.5909 33.8744 35.6125 33.8564 -b 1 -b 2 -b 3 NW.img g_NW.tif
gdal_translate -a_srs EPSG:4326 -a_ullr 35.6125 33.8744 35.6341 33.8564 -b 1 -b 2 -b 3 NE.img g_NE.tif
gdal_translate -a_srs EPSG:4326 -a_ullr 35.5909 33.8564 35.6125 33.8384 -b 1 -b 2 -b 3 SW.img g_SW.tif
gdal_translate -a_srs EPSG:4326 -a_ullr 35.6125 33.8564 35.6341 33.8384 -b 1 -b 2 -b 3 SE.img g_SE.tif
gdalbuildvrt mosaic.vrt g_NW.tif g_NE.tif g_SW.tif g_SE.tif
gdalwarp -overwrite -te 35.5909 33.8384 35.6341 33.8744 -of COG -co COMPRESS=JPEG -co QUALITY=90 \
  mosaic.vrt data/chbaniyeh_ortho.tif
```
(`export` returns RGBA PNG despite `format=tiff`; `-b 1 -b 2 -b 3` drops the alpha.)

## Notes
- 30 m DEM over 4 km → 156×130 source grid; `/api/terrain` decimates to ≤512. Coarser than
  a 1 m lidar DEM, but Lebanon's relief is large so it reads well at 1:1.
- Data lives in `data/`, which is in `.gitignore`: rasters stay local.
- Raster reads cached by (path, size, mtime); editing a `.tif` won't re-read until mtime changes.
