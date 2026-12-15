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
