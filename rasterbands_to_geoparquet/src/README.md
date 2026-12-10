# Introduction

While this code is generic it is focused / develop to access the Global Forest Typology.

The data is available in source.coop see the home readme for more information: https://source.coop/epoch/forest-typology-2020

The classify_and_export_forest_topology.py is now the main control point.

The concept is to identify which tiffs to use
Set a probability level and classy the bands and export of a classified polygon layer
Then merge all the polygons and run smooth function.

# Source utilities

Run these utilities from the **rasterbands\_to\_geoparquet** directory after
installing the project dependencies:

```powershell
uv sync
```

## Create a VRT from one TIFF

**create\_single\_tiff\_vrt.py** creates a local VRT that exposes every source TIFF
band as an individual VRT band.

For a local TIFF, the VRT defaults to the same directory and filename with a
**.vrt** extension:

```cmd
uv run python src\create_single_tiff_vrt.py C:\data\source.tiff
```

This creates **C:\\data\\source.vrt**. A different local output can be specified:

```cmd
uv run python src\create_single_tiff_vrt.py C:\data\source.tiff ^
  --output C:\data\vrts\source.vrt
```

For an HTTP(S) TIFF, **--output** is required:

```cmd
uv run python src\create_single_tiff_vrt.py ^
  https://data.source.coop/epoch/forest-typology-2020/v2_beta/2017/60H/raster_60H_20_1_9.tif ^
  --output C:\data\raster_60H_20_1_9.vrt
```

The VRT references the source TIFF rather than copying its raster data.
Consequently, opening a VRT created from an HTTP(S) source requires continued
network access to that source.

Existing VRT files are protected by default. Pass **--overwrite** to replace an
existing output.

## Classify pixels using selected VRT bands

**classify\_vrt\_bands.py** compares selected bands for every pixel and writes the
one-based source band number with the highest score. The default output is
beside the VRT with **-class.tif** added to its name.

```cmd
uv run python src\classify_vrt_bands.py C:\data\scores.vrt ^
  --bands 1 2 4 5 6 7 ^
  --minimum-confidence 100
```

This creates **C:\\data\\scores-class.tif**. Output values are:

- **1** to **254**: the source band number with the highest selected score
- **0**: uncertain, when **--minimum-confidence** is supplied and the winning
  score is below it
- **255**: nodata, when any selected source band has value **255**

Only bands listed with **--bands** participate in classification. If scores are
tied, the first tied band in the supplied list wins. Omit
**--minimum-confidence** to disable the confidence filter. Use **--output** to
choose another local TIFF path and **--overwrite** to replace an existing file.

The resulting classes can subsequently be grouped as needed. For example:
natural = **1, 2, 7**, exotic = **3, 4**, tree crops = **5**, and other = **6**.

## Process forest typology references by year

**run\_classify\_and\_export.py** is the command-line entry point; the processing
steps are in **classify\_and\_export\_forest\_typology.py**. It reads
**items.parquet** by default,
selects one year using **forty:year**, and reads TIFF links from
**assets.data.href**. Only the top-level **forty:year** and **assets** catalog
columns are loaded; spatial columns are not required. It processes each raster
reference in sequence, creating the VRT and then an intermediate classified
TIFF:

```cmd
uv run python src\run_classify_and_export.py --year 2025 ^
  --output-folder C:\Data\forests\forest-typology-2025
```

Use **--catalog-path** to select another local catalog. The default catalog field
names can be changed with **--catalog-year-field** and **--catalog-href-field**.
Use **--hrefs-path** to explicitly fall back to the legacy references YAML.

For example, use a local catalog Parquet file explicitly:

```cmd
uv run python src\run_classify_and_export.py --year 2025 ^
  --catalog-path C:\Data\forests\forest-typology-2025\items.parquet ^
  --output-folder C:\Data\forests\forest-typology-2025
```

The command reads **forty:year** and **assets.data.href** from the Parquet file and
processes the TIFF URLs for 2025.

Each VRT uses the source TIFF stem, such as **raster\_60H\_20\_1\_9.vrt**. Existing
VRT files are reused without rebuilding them. Existing **\<source\>-class.tif**
files are also reused without reclassification. Classification defaults to
bands **1 2 4 5 6 7** and minimum confidence **130**; use **--bands** and
**--minimum-confidence** to override
them.

GeoPackage layers and their selected class values are configured in
**config/forest\_typology\_layers.yml**. The defaults export **primary\_forest** (**1, 7**),
**natural\_regen\_forest** (**2**), **plantation\_forest** (**4**), and
**crops\_agroforestry** (**5**). Use **--layers-path** to supply another layer config.

Tiles from the same map sheet are appended to each configured layer in a
shared **raster\_\<map-sheet\>\_\<year\>.gpkg**, such as **raster\_60H\_2025.gpkg**.
If a configured layer already exists when processing starts, that layer is
skipped and is not rebuilt or appended.
Intermediate class TIFFs are deleted only after every configured layer export
succeeds; pass **--keep-class-tiffs** to retain them.

Progress and errors are written to the console and to
**classify\_and\_export\_forest\_typology\_\<year\>.log** in the output folder.

Use **--help** to see all options for either utility:

```cmd
uv run python src\create_single_tiff_vrt.py --help
uv run python src\classify_vrt_bands.py --help
uv run python src\run_classify_and_export.py --help
```

## Add forest class names to GeoPackage layers

**add\_forest\_class\_name.py** reads class names from
**config/forest\_band\_class.yml** and adds a **class\_name** column to every matching
GeoPackage layer. Layers without configured metadata are preserved unchanged.
The source GeoPackage is replaced only after all layers are written
successfully.

```cmd
uv run python src\add_forest_class_name.py ^
  --input-path C:\Data\forests\forest-typology-2024\raster_60H_2024.gpkg
```

The command reports an error without changing the GeoPackage if a matching
layer already contains a **class\_name** column. Use **--classes-path** to select a
different metadata YAML file.
