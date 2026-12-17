# User Guide: Forest Typology Workflow

This guide takes one year of Global Forest Typology (ForTy) rasters from Source
Cooperative and turns them into merged, smoothed forest-class polygons.

<https://source.coop/epoch/forest-typology-2020>

For a short tour of every tool see **README.md**. For every option see
**COMMAND\_REFERENCE.md**.

## Overview

| Step | Command | Result |
| --- | --- | --- |
| 1 | **classify-and-export** | One GeoPackage per map sheet, with a layer per forest class |
| 2 | **merge-polygons** | Touching polygons of the same class dissolved into one |
| 3 | **smooth-polygons** (optional) | Simplified, rounded boundaries |
| 4 | **reproject-geopackage** | Output in the CRS you need, such as NZTM2000 |
| 5 | **add-forest-class-name** (optional) | A readable **class\_name** column on each class layer |

Check the log files and look at the output in a GIS after each step before
using the results.

### Folder layout

The examples use 2017. Each year has its own folder, and each step writes to a
subfolder named after the step:

| Folder | Written by | Contents |
| --- | --- | --- |
| **C:\\Data\\forests\\forest-typology-2017** | Step 1 | **raster\_\<map-sheet\>\_2017.gpkg**, VRTs and log |
| **...\\forest-typology-2017\\merge** | Step 2 | **forests.gpkg** |
| **...\\forest-typology-2017\\smooth** | Step 3 | **forests.gpkg** |
| **...\\forest-typology-2017\\epsg-2193** | Step 4 | **forests\_nztm.gpkg** |

For another year, change the year in the folder name and in **--year**. See
[Full workflow: 2017 and 2025](#full-workflow-2017-and-2025) for every command
in order.

### After this workflow

Step 1 leaves a VRT for every tile in each year folder. To find where a forest
class changed between two years, and what it changed to, see
**CHANGE\_DETECTION\_GUIDE.md**.

## Before you start

Run all commands from the **forest\_typology** directory, after
installing dependencies once:

```powershell
uv sync
```

The examples use PowerShell line continuation (**`**). Use **^** in Command
Prompt or **\\** in Linux shells.

### Get a catalog of the rasters

Step 1 reads the list of rasters for a year from a STAC catalog GeoParquet file.
The catalog needs two columns:

- **forty:year**: the year of each item.
- **assets**: an object with a **data.href** TIFF URL.

The sibling **cloud\_to\_geoparquet** project creates this catalog. Run this from
the **cloud\_to\_geoparquet** directory to build one for the New Zealand mainland:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names items `
  --bbox-name NZ_MAINLAND `
  --url-data-path forest-typology-catalogs-source_coop `
  --create-catalog `
  --export-folder C:\Data\forests\catalog\nz_mainland
```

## Step 1: Classify and export a year

```powershell
uv run classify-and-export `
  --year 2017 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2017
```

For each raster in the selected year, one at a time, the command:

1. Creates a local VRT that points at the remote TIFF. No full download is needed.
2. Classifies every pixel by its highest-scoring class. A class with more than
   one band, such as primary forest (bands **1** and **7**), scores the sum of
   its bands. Pixels whose best score is below the minimum confidence become
   **0** (uncertain).
3. Polygonizes the classes into layers in that raster's map-sheet GeoPackage.
4. Deletes the intermediate classified TIFF.

Make sure **--year** matches the year in **--output-folder**, so that each
year's results stay in their own folder.

### Classification settings

By default the command compares bands **1 2 4 5 6 7** and needs a winning score
of at least **130**. Change these with **--bands** and **--minimum-confidence**:

```powershell
uv run classify-and-export `
  --year 2017 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2017 `
  --bands 1 2 4 5 6 7 `
  --minimum-confidence 100
```

The classes exported, and the layer each goes into, are set in
**src\\forest\_typology\\config\\forest\_typology\_layers.yml**:

| Layer | Class values |
| --- | --- |
| **primary\_forest** | **1**, **7** |
| **natural\_regen\_forest** | **2** |
| **plantation\_forest** | **4** |
| **crops\_agroforestry** | **5** |
| **other\_land** | **6** |

Use **--layers-path** to supply a different layer file.

The bands are class probabilities: for every pixel the seven scores add up to
250. Primary forest is split across band **1** (mature) and band **7**
(regrowing), so a layer with more than one value competes with the sum of
those bands' scores, and the minimum confidence applies to the sum. Where it
wins, the pixel holds whichever of its bands scored higher, so the **value**
column of the **primary\_forest** layer is **1** or **7**. Adding the bands
together mostly affects pixels that neither band would make confident on its
own: in a sample of 10 tiles, 0.02% of pixels changed from uncertain to
primary forest, and none changed from one class to another.

Class TIFFs from earlier runs are reused. Add **--overwrite** to rebuild them
with this rule.

### Outputs

In the output folder:

- **raster\_\<map-sheet\>\_2017.gpkg**: one GeoPackage per map sheet, such as
  **raster\_60H\_2017.gpkg**. Every tile on that sheet is appended to the same
  layers. Polygons keep the tile's UTM coordinate system and have a **value**
  column holding the class.
- **\<tile\>.vrt**: one VRT per tile, kept so reruns are faster.
- **classify\_and\_export\_forest\_typology\_2017.log**: progress, skipped layers
  and errors. Progress is also printed to the console.

Pass **--keep-class-tiffs** to keep the **\<tile\>-class.tif** files for
inspection.

### Rerunning

Reruns pick up where they left off:

- Existing VRTs and class TIFFs are reused.
- A layer that already exists in a map-sheet GeoPackage when the run starts is
  skipped entirely. It is not rebuilt or appended to.

To rebuild after changing **--bands**, **--minimum-confidence** or the layer
file, add **--overwrite**. Class TIFFs are then rebuilt, and each existing
layer is replaced by the new results. VRTs are still reused, because they only
point at the source TIFF. If no tile has polygons for an existing layer, that
layer is left as it was and a warning is logged.

### Without a catalog

The older references file lists TIFF URLs by year. Use it in place of the
catalog with **--hrefs-path**:

```powershell
uv run classify-and-export `
  --year 2017 `
  --hrefs-path src\forest_typology\config\nz_forest_typology_hrefs.yml `
  --output-folder C:\Data\forests\forest-typology-2017
```

Every reference must be an HTTPS URL on **data.source.coop**. Use
**--allowed-host** to allow other hosts.

## Step 2: Merge polygons

Polygonizing tile by tile leaves a seam wherever a forest crosses a tile edge.
**merge-polygons** dissolves polygons that share an edge and have the same
class. Polygons that are separate, or that touch only at a corner, stay
separate.

There are two ways to run it. Option B is the usual choice: it merges across
all map sheets and UTM zones, and the later steps follow it.

### Option A: one map sheet at a time

Give a GeoPackage file. Every layer is merged and keeps its name:

```powershell
uv run merge-polygons `
  --input-path C:\Data\forests\forest-typology-2017\raster_60H_2017.gpkg `
  --class-field value `
  --output-path C:\Data\forests\forest-typology-2017\merge\raster_60H_2017_utm.gpkg `
  --simplify-tolerance 10
```

The **other\_land** layer is skipped by default: it is the largest layer, by far
the slowest to merge, and not used downstream. To include it, add
**--skip-layers** with no names. To skip other layers too, list them, for example
**--skip-layers other\_land crops\_agroforestry**.

The output stays in the source UTM coordinate system, so reproject it in step 4.
Alternatively, add **--target-crs EPSG:2193** to write the merged output
directly in NZTM2000.

### Option B: one layer across all map sheets

Give the year folder and a layer name. That layer is read from every
GeoPackage in the folder; files without it are skipped. To collect all the
layers in one database, give every run the same **.gpkg** file. The first run
creates it and later runs add their layer:

```powershell
uv run merge-polygons `
  --input-path C:\Data\forests\forest-typology-2017 `
  --input-layer primary_forest `
  --output-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
  --class-field value `
  --simplify-tolerance 10
```

Run it once per layer you need, or loop over the layers:

```powershell
foreach ($layer in "primary_forest", "natural_regen_forest", "plantation_forest", "crops_agroforestry") {
  uv run merge-polygons `
    --input-path C:\Data\forests\forest-typology-2017 `
    --input-layer $layer `
    --output-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
    --class-field value `
    --simplify-tolerance 10
}
```

The output layer keeps the input layer's name. Use **--output-layer** to give
it a different name.

Without **--output-path**, each layer is written to its own file,
**merge\\merged\_\<input-layer\>.gpkg**, inside the input folder. If
**--output-path** is a folder rather than a **.gpkg** file, that folder
receives **merged\_\<input-layer\>.gpkg**. The **merge** folder is created if
needed.

A layer that already exists in the database is not replaced unless you add
**--overwrite**; other layers are always kept. Only GeoPackages directly in the
input folder are read, and the output is never read, so earlier results are
never merged again.

Map sheets in different UTM zones are combined by transforming them to
**EPSG:2193** for the merge (**--processing-crs**). The result is written in
**EPSG:4167** (NZGD2000) by default. Reproject it in step 4, or add
**--target-crs EPSG:2193** to write NZTM2000 directly.

### Reducing vertices

Polygons traced from pixels have a vertex at every staircase corner.
**--simplify-tolerance** (in metres) removes them. Classes in the same layer,
such as values **1** and **7** in **primary\_forest**, are simplified together,
so no gaps or overlaps appear between them. Each layer is simplified on its
own, so boundaries between layers, such as **primary\_forest** and
**plantation\_forest**, can move slightly apart or overlap.

- Start with the pixel size. ForTy pixels are 10 m, so try **10**.
- Values below the pixel size have no effect.
- In testing, **10** removed about 60% of vertices and **20** about 85%.

The log, **\<output-stem\>\_merge\_polygons.log**, records feature and vertex
counts before and after.

The merged output keeps only the class field and geometry.

## Step 3: Smooth boundaries (optional)

**smooth-polygons** rounds off stepped boundaries with Chaikin corner-cutting.
Layers already in metres, such as the Option A UTM output of step 2, are
processed as they are. Other layers, such as the Option B output in
**EPSG:4167**, are transformed to **EPSG:2193** (**--processing-crs**) for
processing and back again.

Simplify in step 2 rather than here: a simplified layer smooths faster and
gives a smaller file. **--tolerance** runs the same simplification, for layers
that were not simplified when merged.

```powershell
uv run smooth-polygons `
  --input-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2017\smooth\forests.gpkg `
  --smoothing-iterations 2
```

| Setting | Effect |
| --- | --- |
| **--smoothing-iterations 0** | No smoothing; only **--tolerance** simplification |
| **--smoothing-iterations 1** (default) | Slightly rounded corners |
| **--smoothing-iterations 2** | Noticeably rounder boundaries |
| **--smoothing-iterations 3** or more | Very smooth; loses more detail |
| **--tolerance** | Simplifies before smoothing, exactly as **--simplify-tolerance** does in step 2. Leave at **0** if you used that, because simplifying twice compounds the effect |

Things to know before smoothing:

- Each iteration roughly doubles the number of vertices.
- Classes are smoothed independently, so small gaps or overlaps can appear
  between neighbouring classes. Skip this step if your analysis needs a clean
  coverage.
- **--processing-crs** must be a projected CRS in metres.

### Polygons too big for ArcGIS Pro

ArcGIS Pro recommends no more than 250,000 vertices per polygon. Merged
national classes go well over that, and smoothing doubles the count with each
iteration. In the 2025 smoothed output, ten polygons are over the limit; the
largest primary forest polygon has 5.66 million vertices. QGIS handles them,
but ArcGIS Pro may draw or edit them slowly or fail.

Add **--max-vertices 250000** to split them as the last part of smoothing:

```powershell
uv run smooth-polygons `
  --input-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2017\smooth\forests.gpkg `
  --smoothing-iterations 2 `
  --max-vertices 250000
```

Or split a GeoPackage you have already smoothed:

```powershell
uv run split-polygons `
  --input-path C:\Data\forests\forest-typology-2025\smooth\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2025\smooth\forests_split.gpkg
```

Each big polygon becomes a few pieces cut along straight north-south or
east-west lines. The pieces keep the attributes, and the total area does not
change. To show one class without the cut lines, style it with no outline, or
dissolve by **value** in the GIS.

## Step 4: Reproject

Reproject the result to the coordinate system you need, such as NZTM2000
(**EPSG:2193**, metres):

```powershell
uv run reproject-geopackage `
  --input-path C:\Data\forests\forest-typology-2017\smooth\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2017\epsg-2193\forests_nztm.gpkg `
  --target-crs EPSG:2193
```

If you skipped step 3, use **merge\\forests.gpkg** as the input.

The source coordinate system is read from each layer, so it does not need to be
given. The input GeoPackage is not changed. A
**\<output-stem\>\_reproject\_geopackage.log** file is written beside the output.

## Step 5: Add class names (optional)

**add-forest-class-name** adds a **class\_name** column, such as "Plantation
forest", to every layer whose name is listed in
**src\\forest\_typology\\config\\forest\_band\_class.yml**:

```powershell
uv run add-forest-class-name `
  --input-path C:\Data\forests\forest-typology-2017\epsg-2193\forests_nztm.gpkg
```

Run this last. It changes the GeoPackage in place, and **merge-polygons** drops
any column other than the class field. Other layers are left unchanged. The
command stops without changing anything if a layer already has a **class\_name**
column.

## Full workflow: 2017 and 2025

The same sequence for each year: classify and export, merge each layer across
all map sheets, smooth, then project to NZTM2000.

### 2017

```powershell
uv run classify-and-export `
  --year 2017 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2017

foreach ($layer in "primary_forest", "natural_regen_forest", "plantation_forest", "crops_agroforestry") {
  uv run merge-polygons `
    --input-path C:\Data\forests\forest-typology-2017 `
    --input-layer $layer `
    --output-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
    --class-field value `
    --simplify-tolerance 10
}

uv run smooth-polygons `
  --input-path C:\Data\forests\forest-typology-2017\merge\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2017\smooth\forests.gpkg `
  --smoothing-iterations 2

uv run reproject-geopackage `
  --input-path C:\Data\forests\forest-typology-2017\smooth\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2017\epsg-2193\forests_nztm.gpkg `
  --target-crs EPSG:2193
```

### 2025

```powershell
uv run classify-and-export `
  --year 2025 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2025

foreach ($layer in "primary_forest", "natural_regen_forest", "plantation_forest", "crops_agroforestry") {
  uv run merge-polygons `
    --input-path C:\Data\forests\forest-typology-2025 `
    --input-layer $layer `
    --output-path C:\Data\forests\forest-typology-2025\merge\forests.gpkg `
    --class-field value `
    --simplify-tolerance 10
}

uv run smooth-polygons `
  --input-path C:\Data\forests\forest-typology-2025\merge\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2025\smooth\forests.gpkg `
  --smoothing-iterations 2

uv run reproject-geopackage `
  --input-path C:\Data\forests\forest-typology-2025\smooth\forests.gpkg `
  --output-path C:\Data\forests\forest-typology-2025\epsg-2193\forests_nztm.gpkg `
  --target-crs EPSG:2193
```

## Checking results

A successful run leaves, in each year folder:

1. Map-sheet GeoPackages, such as **raster\_60H\_2017.gpkg**.
2. **merge\\forests.gpkg**, with one layer per merged class.
3. **smooth\\forests.gpkg**, if you ran step 3.
4. **epsg-2193\\forests\_nztm.gpkg**, the final output in NZTM2000.

Each step writes a log file beside its output. The log records the inputs,
layers processed, feature counts, skipped items and any errors, and ends with
the start time, end time and duration.
