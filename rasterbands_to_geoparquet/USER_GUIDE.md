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
| 6 | **compare-polygons** | Where forest is found in only one of two years |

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
| **C:\\Data\\forests\\change-2017-2025** | Step 6 | **forests\_change\_nztm.gpkg** |

For another year, change the year in the folder name and in **--year**. Step 6
compares two years, so its output has a folder of its own. See
[Full workflow: 2017 and 2025](#full-workflow-2017-and-2025) for every command
in order.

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
  --year 2017 `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --output-folder C:\Data\forests\forest-typology-2017
```

For each raster in the selected year, one at a time, the command:

1. Creates a local VRT that points at the remote TIFF. No full download is needed.
2. Classifies every pixel by its highest-scoring band. Pixels whose best score
   is below the minimum confidence become **0** (uncertain).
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

## Step 6: Compare two years

**compare-polygons** shows where a forest class is found in one year but not
the other. Run steps 1 to 4 for both years first, then compare the final
GeoPackages:

```powershell
uv run compare-polygons `
  --year1-path C:\Data\forests\forest-typology-2017\epsg-2193\forests_nztm.gpkg `
  --year2-path C:\Data\forests\forest-typology-2025\epsg-2193\forests_nztm.gpkg `
  --year1 2017 `
  --year2 2025 `
  --output-path C:\Data\forests\change-2017-2025\forests_change_nztm.gpkg `
  --min-area 100
```

Every layer found in both GeoPackages is compared; add **--input-layer** to
compare just one, such as **primary\_forest**. For each layer:

- Polygons, or parts of polygons, covered in both years are removed.
- Parts found only in 2017 are kept with **year** set to **2017**: forest that
  is no longer there in 2025.
- Parts found only in 2025 are kept with **year** set to **2025**: new forest.

No output polygons overlap. Each one also has **source\_fid**, the fid of the
polygon it came from in that year's GeoPackage, the class **value**, and
**area\_m2**.

The comparison is done in metres. If the inputs are geographic, such as
Option B merge output in **EPSG:4167**, add **--working-crs EPSG:2193**. That
is also the default, so the option only matters if you want a different
projected CRS. The output stays in the year-1 CRS.

Because each year is classified, simplified and smoothed on its own, the
boundaries of unchanged forest rarely line up exactly. The comparison leaves
thin slivers along them. **--min-area** drops polygons smaller than the given
area in square metres. One ForTy pixel is 100 m², so start with **100** and
raise it if slivers remain.

The comparison is by layer, not by class value. A polygon that changes from
class **1** to **7** stays in **primary\_forest** and is not reported as
change.

## Full workflow: 2017 and 2025

The same sequence for each year: classify and export, merge each layer across
all map sheets, smooth, then project to NZTM2000. Then compare
the two years.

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

### Compare 2017 and 2025

```powershell
uv run compare-polygons `
  --year1-path C:\Data\forests\forest-typology-2017\epsg-2193\forests_nztm.gpkg `
  --year2-path C:\Data\forests\forest-typology-2025\epsg-2193\forests_nztm.gpkg `
  --year1 2017 `
  --year2 2025 `
  --output-path C:\Data\forests\change-2017-2025\forests_change_nztm.gpkg `
  --min-area 100
```

## Checking results

A successful run leaves, in each year folder:

1. Map-sheet GeoPackages, such as **raster\_60H\_2017.gpkg**.
2. **merge\\forests.gpkg**, with one layer per merged class.
3. **smooth\\forests.gpkg**, if you ran step 3.
4. **epsg-2193\\forests\_nztm.gpkg**, the final output in NZTM2000.

Comparing two years also leaves **change-2017-2025\\forests\_change\_nztm.gpkg**.

Each step writes a log file beside its output. The log records the inputs,
layers processed, feature counts, skipped items and any errors, and ends with
the start time, end time and duration.
