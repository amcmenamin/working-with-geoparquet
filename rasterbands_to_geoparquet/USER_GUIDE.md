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
| 4 | **reproject-geopackage** | Output in the CRS you need, such as NZGD2000 |
| 5 | **add-forest-class-name** (optional) | A readable **class\_name** column on each class layer |

Check the log files and look at the output in a GIS after each step before
using the results.

## Before you start

Run all commands from the **rasterbands\_to\_geoparquet** directory, after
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
  --year 2024 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2024
```

For each raster in the selected year, one at a time, the command:

1. Creates a local VRT that points at the remote TIFF. No full download is needed.
2. Classifies every pixel by its highest-scoring band. Pixels whose best score
   is below the minimum confidence become **0** (uncertain).
3. Polygonizes the classes into layers in that raster's map-sheet GeoPackage.
4. Deletes the intermediate classified TIFF.

### Classification settings

By default the command compares bands **1 2 4 5 6 7** and needs a winning score
of at least **130**. Change these with **--bands** and **--minimum-confidence**:

```powershell
uv run classify-and-export `
  --year 2024 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2024 `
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

### Outputs

In the output folder:

- **raster\_\<map-sheet\>\_2024.gpkg**: one GeoPackage per map sheet, such as
  **raster\_60H\_2024.gpkg**. Every tile on that sheet is appended to the same
  layers. Polygons keep the tile's UTM coordinate system and have a **value**
  column holding the class.
- **\<tile\>.vrt**: one VRT per tile, kept so reruns are faster.
- **classify\_and\_export\_forest\_typology\_2024.log**: progress, skipped layers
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
  --year 2024 `
  --hrefs-path src\forest_typology\config\nz_forest_typology_hrefs.yml `
  --output-folder C:\Data\forests\forest-typology-2024
```

Every reference must be an HTTPS URL on **data.source.coop**. Use
**--allowed-host** to allow other hosts.

## Step 2: Merge polygons

Polygonizing tile by tile leaves a seam wherever a forest crosses a tile edge.
**merge-polygons** dissolves polygons that share an edge and have the same
class. Polygons that are separate, or that touch only at a corner, stay
separate.

There are two ways to run it. Choose one.

### Option A: one map sheet at a time

Give a GeoPackage file. Every layer is merged and keeps its name:

```powershell
uv run merge-polygons `
  --input-path C:\Data\forests\forest-typology-2024\raster_60H_2024.gpkg `
  --class-field value `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg `
  --simplify-tolerance 10
```

The **other\_land** layer is skipped by default: it is the largest layer, by far
the slowest to merge, and not used downstream. To include it, add
**--skip-layers** with no names. To skip other layers too, list them, for example
**--skip-layers other\_land crops\_agroforestry**.

The output stays in the source UTM coordinate system, so reproject it in step 4.
Alternatively, add **--target-crs EPSG:4167** to write the merged output
directly in NZGD2000.

### Option B: one layer across all map sheets

Give the folder and a layer name. That layer is read from every GeoPackage in
the folder; files without it are skipped:

```powershell
uv run merge-polygons `
  --input-path C:\Data\forests\forest-typology-2024 `
  --input-layer primary_forest `
  --class-field value `
  --simplify-tolerance 10
```

This writes **merge\\merged\_primary\_forest.gpkg** inside the input folder,
creating the **merge** folder if needed. To write somewhere else, give
**--output-path** either a folder, which receives
**merged\_\<input-layer\>.gpkg**, or a full **.gpkg** file path:

```powershell
uv run merge-polygons `
  --input-path C:\Data\forests\forest-typology-2017 `
  --output-path C:\Data\forests\forest-typology-2017\merge `
  --input-layer crops_agroforestry `
  --class-field value `
  --simplify-tolerance 10
```

Run it once per layer you need. To collect all the layers in one database,
give every run the same **.gpkg** file. The first run creates it and later runs
add their layer:

```powershell
foreach ($layer in "primary_forest", "natural_regen_forest", "plantation_forest") {
  uv run merge-polygons `
    --input-path C:\Data\forests\forest-typology-2017 `
    --output-path C:\Data\forests\forest-typology-2017\merge\data.gpkg `
    --input-layer $layer `
    --class-field value `
    --simplify-tolerance 10
}
```

A layer that already exists in the database is not replaced unless you add
**--overwrite**; other layers are always kept. Only GeoPackages directly in the
input folder are read, and the output is never read, so earlier results are
never merged again.

Map sheets in different UTM zones are
combined by transforming them to **EPSG:2193** for the merge
(**--processing-crs**). The result is written in **EPSG:4167**
(**--target-crs**), so step 4 is not needed for this option.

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
Layers already in metres, such as the UTM output of step 2, are processed as
they are. Other layers are transformed to **EPSG:2193** (**--processing-crs**)
for processing and back again.

Simplify in step 2 rather than here: a simplified layer smooths faster and
gives a smaller file. **--tolerance** runs the same simplification, for layers
that were not simplified when merged.

```powershell
uv run smooth-polygons `
  --input-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_utm.gpkg `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_smoothed.gpkg `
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

## Step 4: Reproject

Reproject the result to the coordinate system you need, such as NZGD2000:

```powershell
uv run reproject-geopackage `
  --input-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024_smoothed.gpkg `
  --output-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024.gpkg `
  --target-crs EPSG:4167
```

The source coordinate system is read from each layer, so it does not need to be
given. The input GeoPackage is not changed. A
**\<output-stem\>\_reproject\_geopackage.log** file is written beside the output.

## Step 5: Add class names (optional)

**add-forest-class-name** adds a **class\_name** column, such as "Plantation
forest", to every layer whose name is listed in
**src\\forest\_typology\\config\\forest\_band\_class.yml**:

```powershell
uv run add-forest-class-name `
  --input-path C:\Data\forests\forest-typology-2024\combined\raster_60H_2024.gpkg
```

Run this last. It changes the GeoPackage in place, and **merge-polygons** drops
any column other than the class field. Other layers are left unchanged. The
command stops without changing anything if a layer already has a **class\_name**
column.

## Checking results

A successful run leaves:

1. Map-sheet GeoPackages in the year output folder.
2. Merged (and optionally smoothed) GeoPackages, for example in a **combined**
   folder.
3. A final GeoPackage in the target coordinate system.

Each step writes a log file beside its output. The log records the inputs,
layers processed, feature counts, skipped items and any errors, and ends with
the start time, end time and duration.
