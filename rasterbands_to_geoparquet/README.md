# Introduction

This code has been built around examining the Forest Typology (ForTy) datasets on source.coop https://source.coop/epoch/forest-typology-2020

**While it is generic, don't consider it production code - more around playing with concepts.**

# Raster Bands to GeoParquet

Convert every cell in a local or cloud-hosted TIFF into a polygon row. Each
raster band is written as a separate **band\_N** column, and the raster CRS is
preserved in the GeoParquet output.

The **RasterToParquet** conversion class is in **src/raster\_to\_parquet.py**, and
command-line handling is in **src/raster\_to\_parquet\_cli.py**.

## Install

```powershell
uv sync
```

## Cloud example

The source path is composed as:

```text
{data_path}/{version}/{year}/{location}/{tile_name}
```

For the defaults, this produces:

```text
https://data.source.coop/epoch/forest-typology-2020/v2_beta/2025/60G/raster_60G_20_16_3.tif
```

Run the conversion:

### Windows Command Prompt

```cmd
uv run rasterbands-to-geoparquet --export-path exports\forest_typology.parquet
```

Override any path component when needed:

```cmd
uv run rasterbands-to-geoparquet ^
  --data-path https://data.source.coop/epoch/forest-typology-2020/ ^
  --version v2_beta ^
  --year 2025 ^
  --location 60G ^
  --tile-name raster_60G_20_16_3.tif ^
  --export-path exports\forest_typology.parquet
```

### Linux

```bash
uv run rasterbands-to-geoparquet \
  --export-path exports/forest_typology.parquet
```

Override any path component when needed:

```bash
uv run rasterbands-to-geoparquet \
  --data-path https://data.source.coop/epoch/forest-typology-2020/ \
  --version v2_beta \
  --year 2025 \
  --location 60G \
  --tile-name raster_60G_20_16_3.tif \
  --export-path exports/forest_typology.parquet
```

## Local or direct URL input

Use **--input-path** to bypass path composition:

```powershell
uv run rasterbands-to-geoparquet `
  --input-path C:\data\source.tif `
  --export-path exports\source.parquet
```

The converter works in row batches rather than constructing the whole raster
in memory. **--row-group-size** controls the target number of rows per batch and
Parquet row group; its default is **100000**. All cells are retained, including
cells whose values equal a band's nodata value.

Source Cooperative catalogue URLs using **source.coop** are automatically changed
to the equivalent **data.source.coop** download endpoint. The example TIFF has 7
bands and 11,695,104 cells, so its output contains that many polygon rows.

## Split a raster into individual bands

**raster-to-bands** reads the raster in windows and writes one single-band
GeoTIFF per source band. For example, **raster\_60G\_20\_16\_3.tif** produces files
named **raster\_60G\_20\_16\_3\_band\_1.tif**, **raster\_60G\_20\_16\_3\_band\_2.tif**, and so
on. The **RasterToBands** class is in **src/raster\_to\_bands.py**, and its
command-line handling is in **src/raster\_to\_bands\_cli.py**.

Use the default cloud raster from Windows Command Prompt:

```cmd
uv run raster-to-bands --output-folder exports\bands
```

Use the default cloud raster from Linux:

```bash
uv run raster-to-bands --output-folder exports/bands
```

Split a local raster on Windows:

```cmd
uv run raster-to-bands ^
  --input-path C:\data\source.tif ^
  --output-folder exports\bands
```

Split a local raster on Linux:

```bash
uv run raster-to-bands \
  --input-path /data/source.tif \
  --output-folder exports/bands
```

Existing output files are protected by default. Pass **--overwrite** to replace
them.

## Create a VRT for a multi-band TIFF

The **src/create\_single\_tiff\_vrt.py** utility creates a local VRT from one
local or HTTP(S) TIFF. The VRT keeps every source band as an individual VRT
band. For a local TIFF, the default output uses the same path and filename
with a **.vrt** extension.

```cmd
uv run python src\create_single_tiff_vrt.py C:\data\source.tiff
```

This creates **C:\\data\\source.vrt**. Existing output files are protected by
default; pass **--overwrite** to replace one.

For an HTTP(S) TIFF, provide the local output path explicitly:

```cmd
uv run python src\create_single_tiff_vrt.py ^
  https://data.source.coop/epoch/forest-typology-2020/v2_beta/2017/60H/raster_60H_20_1_9.tif ^
  --output C:\data\raster_60H_20_1_9.vrt
```

## Polygonise equal-value regions

**raster-polygonize** reads one band at a time and merges connected cells that
have the same value. It writes one GeoParquet file per band with **band**,
**value**, and **geometry** columns. By default, cells must share an edge to be
merged (4-neighbour connectivity), and nodata regions are excluded.

Polygonise the default cloud raster from Windows Command Prompt:

```cmd
uv run raster-polygonize --output-folder exports\polygons
```

Polygonise the default cloud raster from Linux:

```bash
uv run raster-polygonize --output-folder exports/polygons
```

Polygonise a local raster:

```cmd
uv run raster-polygonize ^
  --input-path C:\data\source.tif ^
  --output-folder exports\polygons
```

## Merge polygons into classes

**merge-polygons** processes every layer in the input GeoPackage by default. In
each layer, it dissolves edge-connected polygons with the same class field.
Disconnected polygons and polygons that touch only at a point remain separate
features. Output layer names match the input names:

```cmd
uv run merge-polygons ^
  --input-path C:\data\polygons.gpkg ^
  --class-field typology ^
  --output-path C:\data\merged.gpkg
```

Existing GeoPackages are reused; **--overwrite** is required only to replace a
matching output layer.
Unrelated layers in an existing output GeoPackage are preserved. All changes
are written to a temporary GeoPackage first, so the output is replaced only
after every selected layer succeeds. Use **--input-layer** and **--output-layer**
when only one layer should be processed.
A **\<output-stem\>\_merge\_polygons.log** file is written alongside the output
GeoPackage.

To combine the same layer from multiple GeoPackages in one folder, pass the
folder as **--input-path** and provide **--input-layer**. GeoPackages without that
layer are skipped. The default output is **merged\_\<input-layer\>.gpkg** in the
same folder:

```cmd
uv run merge-polygons ^
  --input-path C:\data\polygon_tiles ^
  --input-layer forest ^
  --class-field typology
```

Use **--output-path** to choose another output filename. The output GeoPackage
is excluded from folder discovery. Each matching layer is transformed to the
metric **--processing-crs** (default **EPSG:2193**) as it is read, so GeoPackages
in different UTM zones can be combined. Merging and simplification happen in
metres, and only the final result is transformed to **--target-crs** (default
**EPSG:4167**).

Pixel-edge polygons carry a vertex at every staircase corner. Pass
**--simplify-tolerance** (metres) to coverage-simplify the merged polygons;
shared class boundaries move together, so no gaps or overlaps are introduced.
Start with the raster pixel size: tolerances below it have no effect. For 10 m
pixels, 10 m removed about 60% of vertices and 20 m about 85% in testing.
File input already in a metric CRS (such as UTM) is simplified in its own CRS.
The log records feature and vertex counts before and after simplification.

```cmd
uv run merge-polygons ^
  --input-path C:\data\polygon_tiles ^
  --input-layer forest ^
  --class-field typology ^
  --simplify-tolerance 10
```

Use **smooth-polygons** separately to simplify coverage and apply Chaikin
corner-cutting after the merge. Each layer is temporarily transformed to
**EPSG:2193**, so **--tolerance** is measured in metres, then transformed back to
its original CRS before it is saved. Use **--processing-crs** to select another
temporary CRS. One smoothing iteration is used by default; change it with
**--smoothing-iterations**. Each iteration increases the vertex count, and
smoothing classes independently can introduce small gaps or overlaps between
adjacent classes.

```cmd
uv run merge-polygons ^
  --input-path C:\data\polygons.gpkg ^
  --class-field typology ^
  --output-path C:\data\merged.gpkg
```

Then smooth the merged output:

```cmd
uv run smooth-polygons ^
  --input-path C:\data\merged.gpkg ^
  --output-path C:\data\smoothed.gpkg ^
  --tolerance 10 ^
  --smoothing-iterations 2
```

Forest typology example, run from the **src** folder:

```cmd
uv run python merge_polygons.py --input-path C:\Data\forests\forest-typology-2025\bands\raster_59H_2025.gpkg --class-field value --output-path C:\Data\forests\forest-typology-2025\bands\combined\raster_59H_2025.gpkg
uv run python smooth_polygons.py --input-path C:\Data\forests\forest-typology-2025\bands\combined\raster_59H_2025.gpkg --output-path C:\Data\forests\forest-typology-2025\bands\combined\raster_59H_2025_smoothed.gpkg --tolerance 20 --smoothing-iterations 2
```

The 2024 example without optional Chaikin smoothing is:

```cmd
uv run python src\merge_polygons.py --input-path C:\Data\forests\forest-typology-2024\raster_60H_2024.gpkg --class-field value --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg
```

## Reproject a GeoPackage

**reproject-geopackage** reads every layer from an input GeoPackage, detects and
reports each layer's source spatial reference, and writes every layer in the
requested target spatial reference.

For example, transform layers from WGS 84 / UTM zone 59S (**EPSG:32759**) to
NZGD2000 (**EPSG:4167**):

```cmd
uv run reproject-geopackage ^
  --input-path C:\Data\forests\forest-typology-2025\bands\combined\raster_59H_2025.gpkg ^
  --output-path C:\Data\forests\forest-typology-2025\bands\reprojected\raster_59H_2025.gpkg ^
  --target-crs EPSG:4167
```

The source CRS is read independently for every layer; it does not need to be
supplied. Existing output GeoPackages are protected unless **--overwrite** is
used. All transformed layers are first written to a temporary GeoPackage, so
the destination is replaced only after every layer succeeds. A
**\<output-stem\>\_reproject\_geopackage.log** file is written beside the output.

The reusable **GeoPackageReprojector** class is available from
**src.reproject\_geopackage** and returns the source CRS, target CRS, and feature
count for each layer.

For a source named **source.tif**, outputs are named
**source\_band\_1.parquet**, **source\_band\_2.parquet**, and so on. Use
**--connectivity 8** to merge diagonally touching cells, **--include-nodata** to
retain nodata regions, and **--overwrite** to replace existing outputs.

Use **--values** to polygonize only exact matching raster values:

```cmd
uv run raster-polygonize ^
  --input-path C:\data\scores-class.tif ^
  --output-folder C:\data\natural ^
  --values 1 2 7
```

Each selected value remains distinct in the output **value** column; the values
are filtered, not combined into one class. If a band has no matching records,
no output file or GeoPackage layer is created for it, and the skipped band is
reported when processing finishes.

Write a single-band raster to a named layer in a GeoPackage:

```cmd
uv run raster-polygonize ^
  --input-path C:\data\scores-class.tif ^
  --output-format gpkg ^
  --output-path C:\data\polygons\classes.gpkg ^
  --output-layer-name forest_classes
```

Running the command again with a different layer name adds that layer to the
same GeoPackage and preserves existing layers. Existing layer names are
protected by default; pass **--overwrite** to replace a matching layer. For a
multi-band source, **\_band\_N** is appended to the supplied layer name.

## Classify and extract threshold polygons

The **utils/binary\_classify\_raster\_extract.py** utility classifies valid cells with
values less than or equal to **75** as **1**, treats values greater than **75** as
**0**, merges connected class-1 cells, and exports only the class-1 polygons.
Nodata cells are excluded.

Run with the configured default TIFF:

```cmd
uv run python utils\binary_classify_raster_extract.py
```

The output defaults to the TIFF folder and uses the TIFF stem. For example:

```text
raster_60G_20_16_3_band_6.tif
raster_60G_20_16_3_band_6.parquet
```

Export both GeoParquet and GeoPackage:

```cmd
uv run python utils\binary_classify_raster_extract.py --output-format both
```

Use another TIFF, threshold, or output folder:

```cmd
uv run python utils\binary_classify_raster_extract.py ^
  C:\Data\input\band.tif ^
  --threshold 75 ^
  --output-format gpkg ^
  --output-folder C:\Data\exports
```

Pass **--overwrite** to replace existing outputs.

## Test

```powershell
uv run pytest
```