# Raster Classification Utilities

Run these utilities from the **forest\_typology** directory after
installing the project dependencies:

```powershell
uv sync
```

The two classification utilities select valid raster cells whose value is
less than or equal to a threshold, merge edge-connected selected cells into
polygons, and export the polygons as GeoParquet, GeoPackage, or both.

**vegetation\_to\_raster.py** goes the other way: it burns topographic
vegetation polygons into rasters on the ForTy tile grids. See
[Rasterize topographic vegetation onto the ForTy tiles](#rasterize-topographic-vegetation-onto-the-forty-tiles).

## Classify a band from a VRT

**binary\_classify\_vrt\_extract.py** opens a local VRT and processes one selected
band. The VRT can reference a remote HTTPS TIFF, allowing GDAL and Rasterio to
read the source raster without first downloading the complete TIFF.

Band 6 is selected by default:

```powershell
uv run python utils\binary_classify_vrt_extract.py `
  C:\Data\forests\forest-typology-2024\raster_58G_20_1_16.vrt `
  --threshold 75 `
  --output-format both
```

Select another one-based VRT band with **--band**:

```powershell
uv run python utils\binary_classify_vrt_extract.py `
  C:\Data\forests\forest-typology-2024\raster_58G_20_1_16.vrt `
  --band 4 `
  --threshold 75 `
  --output-format gpkg
```

By default, outputs are written beside the VRT and named using the VRT stem
and selected band. For example, selecting band 6 from
**raster\_58G\_20\_1\_16.vrt** produces:

```text
raster_58G_20_1_16_band_6.parquet
raster_58G_20_1_16_band_6.gpkg
```

Use **--output-folder** to write the results elsewhere:

```powershell
uv run python utils\binary_classify_vrt_extract.py `
  C:\Data\forests\forest-typology-2024\raster_58G_20_1_16.vrt `
  --band 6 `
  --threshold 75 `
  --output-folder C:\Data\forests\forest-typology-2024\classified `
  --output-format both
```

Use **--output-name** to override the output file stem and **--overwrite** to
replace existing output files.

## Classify a local single-band TIFF

**binary\_classify\_raster\_extract.py** provides the original workflow for a local
single-band TIFF. It always reads band 1 from that TIFF:

```powershell
uv run python utils\binary_classify_raster_extract.py `
  C:\Data\forests\bands\raster_60G_20_16_3_band_6.tif `
  --threshold 75 `
  --output-folder C:\Data\forests\classified `
  --output-format both
```

## Classification output

For either utility:

- Nodata cells are excluded.
- Values less than or equal to **--threshold** are selected.
- Selected cells are assigned **class\_value = 1**.
- Cells sharing an edge are merged into polygons.
- **--output-format geoparquet** writes a **.parquet** file.
- **--output-format gpkg** writes a **.gpkg** file.
- **--output-format both** writes both formats.

If no valid cells meet the threshold, the command reports an error and does
not create an empty output.

Review all command-line options with:

```powershell
uv run python utils\binary_classify_vrt_extract.py --help
uv run python utils\binary_classify_raster_extract.py --help
```

## Rasterize topographic vegetation onto the ForTy tiles

**vegetation\_to\_raster.py** reads the **vegetation** layer of the NZ
topographic GeoPackage and writes one single-band raster per class for each
forest typology tile in the STAC catalog:

| Class (raster and subfolder name) | type | subtype |
| --- | --- | --- |
| exotic\_coniferous | exotic | coniferous |
| exotic\_non\_coniferous | exotic | non-coniferous |
| native | native | NULL |

Other vegetation types (scrub, scattered\_scrub) are ignored.

Each output uses the same grid as the tile's ForTy raster: the same UTM zone
(EPSG:32759 or 32760), the same transform and size, and 10 m cells. A cell in
a vegetation raster therefore covers the same ground as that cell in the ForTy
probability bands. Like ForTy, the grid runs south to north (row 0 is the
southern edge).

- A cell is **1** when its centre falls inside a polygon of that class.
  Every other cell is **0**, which is the nodata value, so GIS software shows
  only the classified cells. Use **--all-touched** to mark every cell a
  polygon touches.
- Rasters are **uint8**, single band, tiled and zstd-compressed.
- The class name is the band description. The tile, **type** and **subtype**
  are stored as tags.

The GeoPackage, layer and catalog default to:

```text
C:\Data\toposource\topographic-data\topographic-data.gpkg   (layer vegetation)
C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet
```

Use **--gpkg-path**, **--layer** and **--catalog-path** to read others.

Rasterize the tiles in an area (WGS84 **--bbox**, or any vector file with
**--aoi-path**):

```powershell
uv run python utils\vegetation_to_raster.py `
  --output-folder C:\Data\forests\vegetation-raster `
  --bbox 177.8 -38.8 178.4 -38.3
```

Or one tile, or a group of tiles, by tile id:

```powershell
uv run python utils\vegetation_to_raster.py `
  --output-folder C:\Data\forests\vegetation-raster `
  --tile-pattern raster_60H_20_4_12
```

With no selection, every tile in the catalog is rasterized. A national run
(371 tiles) takes about two minutes.

The tile grids come from the latest year in the catalog. They are the same
in every year, but **--year** chooses another.

Outputs, in **--output-folder**, with a subfolder per class:

```text
exotic_coniferous\raster_60H_20_4_12_exotic_coniferous.tif
exotic_non_coniferous\raster_60H_20_4_12_exotic_non_coniferous.tif
native\raster_60H_20_4_12_native.tif
vegetation_to_raster_summary.csv      hectares per class per tile
vegetation_to_raster.log
```

The hectares are cell counts × 0.01 ha on the UTM grid, not true area.
Neighbouring tiles overlap, so the per-tile figures do not add up to a
national total.

A tile whose three rasters all exist is kept, and its hectares are re-read
into the summary, unless **--overwrite** is given. If any of the three is
missing, all three are written again.

## Compare ForTy forest with topographic vegetation

**forest\_vegetation\_difference.py** runs three steps, each a subcommand.
Every output is one **uint8** GeoTIFF per tile on that tile's ForTy grid
(nodata **0**, or **255** for the forest rasters), so a cell lines up with the same cell in every other output
and in the ForTy bands. Each step writes a CSV of hectares per tile and a log
beside its rasters, and keeps existing outputs unless **--overwrite** is given.
**--tile-pattern** limits a step to some tiles; **--workers** (default 8) sets
how many tiles run at once.

**1. forest**: the raster form of
`binary_classify_vrt_extract.py --band 6 --threshold 75`. A cell is **1**
where band 6 of the tile VRT is ≤ 75, **0** where it is above, and **255**
(nodata) where ForTy has no data. ForTy has no data over the sea and beyond
the edge of each UTM zone (a neighbouring tile covers that ground), so "not
forest" and "no data" are kept apart, as in ForTy itself.

```powershell
uv run python utils\forest_vegetation_difference.py forest `
  --vrt-folder C:\Data\forests\forest-typology-2025 `
  --output-folder C:\Data\forests\forest-nz-2025
```

Use **--band** and **--threshold** for another band or cut-off. The
**forty\_nodata\_ha** column of **forest\_summary.csv** counts cells with no
ForTy data.

**2. vegetation**: merges the three **vegetation\_to\_raster.py** class
rasters into **vegetation\raster\_60H\_20\_4\_12\_vegetation.tif** in the same folder. A
cell is **1** where any class is present, otherwise nodata.

```powershell
uv run python utils\forest_vegetation_difference.py vegetation `
  --vegetation-folder C:\Data\forests\vegetation-raster
```

**3. compare**: writes **raster\_60H\_20\_4\_12\_difference.tif** for every tile that has
both rasters:

| Value | ForTy forest raster (part 1) | Topo vegetation raster (part 2) | Meaning |
| --- | --- | --- | --- |
| 0 (nodata) | 0 or 255 | 0 | Neither source has forest or vegetation here. Transparent in GIS. |
| 1 | 1 (forest) | 0 | **ForTy only**: ForTy says forest (band 6 ≤ 75), but the topo vegetation layer has no exotic or native polygon. Possibly new planting, regrowth, scrub (not one of the three topo classes), or a ForTy false positive. |
| 2 | 0 (not forest) | 1 | **Topo only**: the topo layer maps vegetation, but ForTy has valid data that is not forest (band 6 > 75). Possibly harvested or cleared since the topo capture, or a ForTy miss. |
| 3 | 1 (forest) | 1 | **Both agree**: forest in ForTy and vegetation in topo. |
| 4 | 255 (no data) | 1 | **No comparison**: topo vegetation where ForTy has no data. Not a disagreement; see below. |

Values **1** and **2** are the differences. **3** is agreement. **0** and
**4** are left out of the comparison.

The **difference\_summary.csv** columns give the hectares of each value per
tile: **forest\_only\_ha** (1), **vegetation\_only\_ha** (2), **both\_ha** (3)
and **vegetation\_no\_forty\_ha** (4). The same value list is saved in each
raster's **values** tag (`gdalinfo` shows it). To show only the differences in
GIS, give the raster a unique-values style and hide 3 and 4.

```powershell
uv run python utils\forest_vegetation_difference.py compare `
  --forest-folder C:\Data\forests\forest-nz-2025 `
  --vegetation-folder C:\Data\forests\vegetation-raster `
  --output-folder C:\Data\forests\forest-vegetation-difference-2025
```

Value 4 is not a disagreement: ForTy has nothing to compare there, and the
neighbouring tile in the next UTM zone covers that ground. The compare step
needs forest rasters with nodata 255; rerun **forest** with **--overwrite**
if it reports otherwise.
