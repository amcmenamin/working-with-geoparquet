# Raster Classification Utilities

Run these utilities from the **rasterbands\_to\_geoparquet** directory after
installing the project dependencies:

```powershell
uv sync
```

Both utilities select valid raster cells whose value is less than or equal to
a threshold, merge edge-connected selected cells into polygons, and export
the polygons as GeoParquet, GeoPackage, or both.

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
