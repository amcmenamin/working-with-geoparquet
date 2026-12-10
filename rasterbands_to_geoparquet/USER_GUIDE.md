# User Guide

## Introduction

This project provides a generic workflow for working with the Global Forest
Typology (ForTy) raster data. It is primarily focused on accessing and
processing the Forest Typology dataset published on Source Cooperative:

<https://source.coop/epoch/forest-typology-2020>

The main control point for the Forest Typology workflow is
**src\\run\_classify\_and\_export.py**, which handles the command line and
logging. The processing steps are in
**src\\classify\_and\_export\_forest\_typology.py**. The workflow:

1. Identifies the TIFF references for a selected year.
2. Creates local VRT files for those TIFFs.
3. Classifies each raster using selected bands and a minimum confidence value.
4. Converts selected classification values into polygon layers in GeoPackages.
5. Merges polygons by class.
6. Simplifies and smooths polygon boundaries.
7. Reprojects the final GeoPackage to the requested coordinate reference system.

Check the generated logs and output data before using results in
downstream analysis.

## Prerequisites

Run the commands below from the **rasterbands\_to\_geoparquet** directory. Install
the project dependencies with [uv](https://docs.astral.sh/uv/):

```powershell
uv sync
```

The classification command expects a local catalog GeoParquet file containing:

- **forty:year**: the year associated with each item.
- **assets**: an object containing a **data.href** TIFF URL.

Sample command for get the stac file for New Zealand Mainland area only:

**uv run python -m src.run_extract_geoparquet --layer-names items --bbox-name NZ_MAINLAND --url-data-path forest-typology-catalogs-source_coop --create-catalog  --export-folder C:\Data\forests\catalog\nz_mainland**


The default class layer configuration is in
**src\\config\\forest\_typology\_layers.yml**. It exports the following values:

| Layer | Classification values |
| --- | --- |
| **primary\_forest** | **1**, **7** |
| **natural\_regen\_forest** | **2** |
| **plantation\_forest** | **4** |
| **crops\_agroforestry** | **5** |
| **other\_land** | **6** |

## End-to-end example

The following example processes the 2024 references in a local catalog. Adjust
the paths for your environment.

### 1. Classify and export the selected year

```powershell
uv run python src\run_classify_and_export.py `
  --year 2024 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2024
```

The command reads only the selected year and TIFF references from the catalog.
For each reference it creates or reuses a VRT, classifies the selected bands,
and polygonizes the configured classes.

By default, classification uses bands **1 2 4 5 6 7** and a minimum confidence
of **130**. Override these settings when needed:

```powershell
uv run python src\run_classify_and_export.py `
  --year 2024 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2024 `
  --bands 1 2 4 5 6 7 `
  --minimum-confidence 100
```

Expected outputs include:

- **raster\_\<map-sheet\>\_2024.gpkg**: a GeoPackage for each map sheet found in the
  selected references.
- Configured layers such as **primary\_forest** and **plantation\_forest** in each
  GeoPackage.
- **classify\_and\_export\_forest\_typology\_2024.log**: progress and error details.

Intermediate VRT files are retained for reuse. Classified TIFF files are
deleted after successful export by default. Pass **--keep-class-tiffs** to retain
them for inspection. Existing configured GeoPackage layers are skipped rather
than rebuilt; use **--overwrite** when rerunning exports that should replace
existing layers.

If a catalog is not available, the legacy references file can be used instead:

```powershell
uv run python src\run_classify_and_export.py `
  --year 2024 `
  --hrefs-path src\config\nz_forest_typology_hrefs.yml `
  --output-folder C:\Data\forests\forest-typology-2024
```

### 2. Merge and Smooth polygons

Use the **value** field to merge the polygon classes in a generated GeoPackage:

```powershell
uv run python src\merge_polygons.py `
  --input-path C:\Data\forests\forest-typology-2024\raster_60H_2024.gpkg `
  --class-field value `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg
```

The command dissolves polygons that share an edge and have the same class
value. Disconnected polygons and polygons that touch only at a point remain
separate features.

The output contains one merged layer for each input layer. A log file named
**raster\_60H\_2024\_utm\_merge\_polygons.log** is written beside the
output GeoPackage. Existing output layers are protected unless **--overwrite**
is supplied.

To combine one layer from multiple GeoPackages in a folder, use the folder as
the input path and specify the layer. Files without that layer are skipped:

```powershell
uv run python src\merge_polygons.py `
  --input-path C:\Data\forests\forest-typology-2024\tiles `
  --input-layer primary_forest `
  --class-field value
```

This writes **merged\_primary\_forest.gpkg** in the input folder by default. Use
**--output-path** to choose a different destination. Matching layers are
transformed to **EPSG:2193** (**--processing-crs**) as they are read, merged and
simplified in metres, and the result is transformed to **EPSG:4167**
(**--target-crs**) before it is written.

Add **--simplify-tolerance** to reduce the vertex count of the merged polygons.
The value is in metres; start with the raster pixel size (for example **10**).
Values below the pixel size have no effect. Shared boundaries are simplified
once, so neighbouring classes stay gap and overlap free. The log reports the
vertex counts before and after simplification.

To simplify coverage and apply Chaikin boundary smoothing, run the separate
smoothing command. Each layer is temporarily transformed to **EPSG:2193**, so
tolerance is measured in metres, then returned to its original CRS for output.
Use **--processing-crs** to select another temporary CRS:

```powershell
uv run python src\smooth_polygons.py `
  --input-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_smoothed.gpkg `
  --tolerance 10 `
  --smoothing-iterations 2
```

Smoothing increases the number of vertices and can introduce small gaps or
overlaps between neighbouring classes. Use it only when that visual effect is
acceptable.

### 3. Reproject the merged GeoPackage

Reproject the merged layers to NZGD2000 geographic coordinates:

```powershell
uv run python src\reproject_geopackage.py `
  --input-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024.gpkg `
  --target-crs EPSG:4167
```

The command reads the source CRS independently for every layer, transforms all
layers, and writes the result to the output GeoPackage. It also writes a
**raster\_60H\_2024\_reproject\_geopackage.log** file beside the output. The
original merged GeoPackage is not changed.

## Inspecting results

The console and log files report the references processed, GeoPackages and
layers exported, skipped existing layers, feature counts, and errors. A
successful run should leave:

1. One or more classified GeoPackages in the year output folder.
2. A merged GeoPackage in the **combined** folder.
3. A reprojected GeoPackage suitable for use in the target CRS.

Use the command-line help to review all available options:

```powershell
uv run python src\run_classify_and_export.py --help
uv run python src\merge_polygons.py --help
uv run python src\smooth_polygons.py --help
uv run python src\reproject_geopackage.py --help
```
