# Raster Bands to GeoParquet

Tools for turning multi-band rasters into vector data, built around the Global
Forest Typology (ForTy) dataset on Source Cooperative:
<https://source.coop/epoch/forest-typology-2020>

The raster tools work with any local or HTTP(S) TIFF. The Forest Typology
workflow on top of them classifies yearly ForTy tiles into forest classes and
produces merged, smoothed polygon GeoPackages.

**This is concept code, not production code.** It is tested, but check results
before using them in downstream analysis.

## Documentation

| Document | Read it for |
| --- | --- |
| **README.md** (this file) | Overview, install, and a short example of each tool |
| **USER\_GUIDE.md** | The end-to-end Forest Typology workflow, step by step |
| **CHANGE\_DETECTION\_GUIDE.md** | Finding where a forest class changed between two years, and what it became |
| **COMMAND\_REFERENCE.md** | Every command and option, with defaults and behaviour |
| **src/README\_CODE.md** | Developer notes: packages, modules, Python API, tests |
| **utils/README.md** | The standalone threshold classification scripts in **utils** |

## Install

Run everything from the **forest\_typology** directory. Install the
dependencies with [uv](https://docs.astral.sh/uv/):

```powershell
uv sync
```

Every tool is then available as **uv run \<command\>**. Add **--help** to any
command to list its options.

## Tools

| Command | What it does |
| --- | --- |
| **rasterbands-to-geoparquet** | Write every raster cell as a polygon row, with one **band\_N** column per band |
| **raster-to-bands** | Split a multi-band raster into one GeoTIFF per band |
| **raster-polygonize** | Merge connected equal-value cells into polygons (GeoParquet or GeoPackage) |
| **create-single-tiff-vrt** | Create a local VRT that points at a local or HTTP(S) TIFF |
| **classify-vrt-bands** | Classify each pixel by its highest-scoring band |
| **classify-and-export** | Forest Typology: classify a year of tiles and export class polygons |
| **add-forest-class-name** | Forest Typology: add a readable **class\_name** column to class layers |
| **identify-areas-of-change** | Forest Typology: find cells where a class changed between two years, and what it changed to |
| **merge-change-polygons** | Forest Typology: merge the change tiles into national change and transition polygons, with a summary table |
| **report-each-year-change** | Forest Typology: combine an **--each-year** run's CSVs into tables, a workbook and bar charts |
| **merge-polygons** | Dissolve touching polygons of the same class, optionally simplifying |
| **smooth-polygons** | Simplify and Chaikin-smooth polygon boundaries |
| **split-polygons** | Split polygons over a vertex limit (ArcGIS Pro: 250,000) into pieces |
| **reproject-geopackage** | Reproject every layer of a GeoPackage |

The code in **src** is grouped by purpose:

| Package | Contents |
| --- | --- |
| **src/raster** | General raster utilities (the first five commands above) |
| **src/forest\_typology** | The Forest Typology workflow and its YAML configuration |
| **src/vector** | GeoPackage post-processing: merge, smooth, reproject |
| **src/common** | Shared helpers used by the other packages |

## Quick examples

The examples use PowerShell line continuation (**`**). Use **^** in Command
Prompt or **\\** in Linux shells.

### Choosing an input raster

**rasterbands-to-geoparquet**, **raster-to-bands** and **raster-polygonize**
accept a raster in one of two ways:

- **--input-path**: a local TIFF or an HTTP(S) URL.
- Path parts that are joined as
  **{data-path}/{version}/{year}/{location}/{tile-name}**. The defaults point at
  a ForTy tile on Source Cooperative.

Catalogue URLs on **source.coop** are rewritten to the **data.source.coop**
download endpoint automatically.

### Convert raster cells to GeoParquet

```powershell
uv run rasterbands-to-geoparquet `
  --input-path C:\data\source.tif `
  --export-path exports\source.parquet
```

Every cell becomes one row, including nodata cells, so outputs can be large:
one 7-band ForTy tile produces about 11.7 million rows. The raster is read in
batches of **--row-group-size** rows (default **100000**).

### Split a raster into single-band TIFFs

```powershell
uv run raster-to-bands `
  --input-path C:\data\source.tif `
  --output-folder exports\bands
```

This writes **source\_band\_1.tif**, **source\_band\_2.tif**, and so on.

### Polygonize equal-value regions

```powershell
uv run raster-polygonize `
  --input-path C:\data\scores-class.tif `
  --output-format gpkg `
  --output-path C:\data\polygons\classes.gpkg `
  --output-layer-name forest_classes `
  --values 1 2 7
```

Without **--values**, every value is polygonized. Without **--output-format
gpkg**, one GeoParquet file per band is written to **--output-folder**.

### Create a VRT and classify its bands

```powershell
uv run create-single-tiff-vrt `
  https://data.source.coop/epoch/forest-typology-2020/v2_beta/2017/60H/raster_60H_20_1_9.tif `
  --output C:\data\raster_60H_20_1_9.vrt

uv run classify-vrt-bands C:\data\raster_60H_20_1_9.vrt `
  --bands 1 2 4 5 6 7 `
  --group 1 7 `
  --minimum-confidence 130
```

This writes **raster\_60H\_20\_1\_9-class.tif**, where each pixel holds the
number of its highest-scoring band. **--group 1 7** scores bands 1 and 7
together, as one class (primary forest). A pixel is **0** when the winning
score is below the minimum confidence, and **255** where the source has
nodata.

### Merge, smooth and reproject polygons

```powershell
uv run merge-polygons `
  --input-path C:\data\classes.gpkg `
  --class-field value `
  --output-path C:\data\merged.gpkg `
  --simplify-tolerance 10

uv run smooth-polygons `
  --input-path C:\data\merged.gpkg `
  --output-path C:\data\smoothed.gpkg `
  --smoothing-iterations 2

uv run reproject-geopackage `
  --input-path C:\data\smoothed.gpkg `
  --output-path C:\data\smoothed_4167.gpkg `
  --target-crs EPSG:4167
```

### Find change between two years

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --bbox 176.0 -39.0 177.0 -38.0 `
  --output-folder C:\Data\forests\change-2017-2025
```

For every tile in both years whose footprint intersects the WGS84 box, this
writes a change raster (gained
or lost plantation forest), a transition raster (what it changed from or to)
and a CSV of areas. Tiles can also come from two folders of VRTs, and
**--aoi-path** selects them with a vector file instead of a box. See
**CHANGE\_DETECTION\_GUIDE.md**.

See **USER\_GUIDE.md** for how these fit into the Forest Typology workflow, and
**COMMAND\_REFERENCE.md** for all options.

## Safe outputs

The tools protect existing data:

- Existing output files and layers are not replaced unless you pass
  **--overwrite**. The exception is **rasterbands-to-geoparquet**, which always
  replaces its export file.
- GeoPackage tools write to a temporary file first. The destination is
  replaced only after every layer succeeds, so a failed run leaves the
  previous output unchanged.
- The GeoPackage tools write a log file beside their output, named
  **\<output-stem\>\_\<operation\>.log**.

## Tests

```powershell
uv run pytest
```
