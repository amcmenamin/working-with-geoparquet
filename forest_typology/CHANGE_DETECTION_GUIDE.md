# User Guide: Change Between Two Years

This guide compares two years of Global Forest Typology (ForTy) rasters, cell
by cell, to find where one forest class was gained or lost and what it changed
from or to. The examples track **plantation forest** from 2017 to 2025; any
layer can be tracked with **--layer** (see [Choose a layer](#choose-a-layer)).

<https://source.coop/epoch/forest-typology-2020>

For the yearly classification workflow see **USER\_GUIDE.md**. For every
option see **COMMAND\_REFERENCE.md**.

**This is concept code, not production code.** Check results in a GIS before
using them in downstream analysis.

## Overview

One command, **identify-areas-of-change**, does the whole process. For each
tile found in both years it:

1. Reads the tile's two years together, one 512 × 512 block at a time.
2. Classifies each year in memory, the same way **classify-and-export** does:
   each cell takes the layer in **forest\_typology\_layers.yml** with the
   highest score, such as **plantation\_forest** or **other\_land**, if that
   score is at least the minimum confidence. A layer with more than one band
   scores the sum of its bands: **primary\_forest** is band **1** (mature) plus
   band **7** (regrowing). The bands are class probabilities, so this is how
   they combine, and a change between mature and regrowing primary forest is
   not counted as change.
3. Maps each cell to its layer code.
4. Compares the two years for the selected layer and writes:
   - a **change raster**: was the cell gained, lost or unchanged?
   - a **transition raster**: for gained and lost cells, which layer did it
     come from or become?
   - a **CSV** of the cells and hectares for each transition.

Nothing else is written to disk unless you ask for it, so a tile takes a few
seconds and needs little space.

## Before you start

Run all commands from the **forest\_typology** directory, after installing
dependencies once:

```powershell
uv sync
```

The examples use PowerShell line continuation (**`**). Use **^** in Command
Prompt or **\\** in Linux shells.

### Get the STAC catalog

The recommended input is a STAC catalog GeoParquet listing every ForTy tile
for every year. The sibling **cloud\_to\_geoparquet** project creates it. Run
this from the **cloud\_to\_geoparquet** directory to build one for the New
Zealand mainland:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names items `
  --bbox-name NZ_MAINLAND `
  --url-data-path forest-typology-catalogs-source_coop `
  --create-catalog `
  --export-folder C:\Data\forests\catalog\nz_mainland
```

This writes
**C:\\Data\\forests\\catalog\\nz\_mainland\\forest-typology-catalogs-source\_coop\\items.parquet**,
used in every example below. It holds 371 tiles for each year from 2017 to
2025. If you already ran **classify-and-export** from a catalog, you have it.

## Choose an input

### Option A: the STAC catalog (recommended)

Give **--catalog-path**. For the two years you ask for, the command reads
these catalog fields:

| Catalog field | Used for |
| --- | --- |
| **forty:year** | Selecting the two years |
| **forty:tile\_id** | Pairing the years, such as **raster\_59G\_20\_11\_12** |
| **assets.data.href** | The TIFF URL on Source Cooperative |
| **assets.data.proj:code**, **proj:shape**, **proj:transform** | Checking that both years share a grid before anything is read |
| **geometry** | The tile footprint in WGS84, for spatial queries |

The catalog is the better choice because:

- **Any two years** from 2017 to 2025 can be compared, with nothing prepared
  in advance.
- **Nothing is set up first.** No VRTs or earlier **classify-and-export** run
  are needed; each TIFF is read straight from Source Cooperative.
- **Grids are checked up front.** A pair whose catalog grids differ is
  reported as failed without being downloaded.
- **Footprints are already there**, so spatial queries cost nothing.

Catalog URLs must use HTTPS on **data.source.coop**; add other hosts with
**--allowed-host**. Each TIFF is read through a temporary local VRT, which
GDAL reads far faster than the URL itself, and the VRT is deleted afterwards.

### Option B: a folder of VRTs for each year

Give **--year1-folder** and **--year2-folder**. Step 1 of **USER\_GUIDE.md**
(**classify-and-export**) leaves a **\<tile\>.vrt** for every tile in
**C:\\Data\\forests\\forest-typology-\<year\>**. Tiles are paired by file name:
**raster\_59G\_20\_11\_12.vrt** in the 2017 folder is compared with
**raster\_59G\_20\_11\_12.vrt** in the 2025 folder. Other files and subfolders
are ignored. Spatial queries work here too: each VRT's footprint is read from
its header, without downloading anything.

Either way, both rasters of a pair must cover the same grid: the same
coordinate system, origin, cell size and dimensions. ForTy tiles do. A pair
that does not is reported as failed.

## Run it

Every tile on the New Zealand mainland, from the catalog:

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --output-folder C:\Data\forests\change-2017-2025
```

The same from folders of VRTs:

```powershell
uv run identify-areas-of-change `
  --year1-folder C:\Data\forests\forest-typology-2017 `
  --year2-folder C:\Data\forests\forest-typology-2025 `
  --year1 2017 --year2 2025 `
  --output-folder C:\Data\forests\change-2017-2025
```

**--year1** is the earlier year. Change is always measured as year 2 minus
year 1.

Each tile takes 6 to 15 seconds, most of it reading the source over HTTPS.
All 371 mainland tiles take 40 minutes or more, so try a spatial query first.

The layer tracked is **plantation\_forest** unless you give **--layer**; see
[Choose a layer](#choose-a-layer).

### Other years

With the catalog, change **--year1** and **--year2**, and use a new output
folder so the outputs stay apart:

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2020 --year2 2025 `
  --output-folder C:\Data\forests\change-2020-2025
```

A year missing from the catalog is reported with the years it does have.

## Choose a layer

**--layer** sets which forest class is tracked. It takes a layer name from
**src\\forest\_typology\\config\\forest\_typology\_layers.yml** and defaults to
**plantation\_forest**:

| --layer | Class | Bands | Layer code |
| --- | --- | --- | --- |
| **primary\_forest** | Primary forest, mature and regrowing | 1 + 7 | 1 |
| **natural\_regen\_forest** | Naturally regenerating forest | 2 | 2 |
| **plantation\_forest** (default) | Plantation forest | 4 | 3 |
| **crops\_agroforestry** | Tree crops and agroforestry | 5 | 4 |
| **other\_land** | Other land | 6 | 5 |

Primary forest scores bands 1 and 7 together, so a change between mature and
regrowing primary forest is not counted as change.

For example, primary forest over the central North Island box:

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --bbox 176.0 -39.0 177.0 -38.0 `
  --layer primary_forest `
  --output-folder C:\Data\forests\change-central-north-island
```

### What changes with the layer

The layer decides which cells count as gained or lost, and so which
transition codes appear. Gains are **any code × 10 + the layer's code**;
losses are **the layer's code × 10 + any code**:

| --layer | Gained codes | Lost codes |
| --- | --- | --- |
| **primary\_forest** | 21, 31, 41, 51 | 12, 13, 14, 15 |
| **natural\_regen\_forest** | 12, 32, 42, 52 | 21, 23, 24, 25 |
| **plantation\_forest** | 13, 23, 43, 53 | 31, 32, 34, 35 |
| **crops\_agroforestry** | 14, 24, 34, 54 | 41, 42, 43, 45 |
| **other\_land** | 15, 25, 35, 45 | 51, 52, 53, 54 |

One tile, **raster\_59G\_20\_11\_12**, 2017 to 2025, tracked three ways:

| --layer | Gained | Lost | Largest transition |
| --- | --- | --- | --- |
| **plantation\_forest** | 1,348 ha | 1,548 ha | 35 plantation → other land, 1,547 ha |
| **natural\_regen\_forest** | 5.9 ha | 255.9 ha | 25 naturally regenerating → other land, 254.7 ha |
| **primary\_forest** | 0 ha | 19.5 ha | 15 primary → other land, 19.3 ha |

The same cells appear from both sides: the 1.18 ha of naturally regenerating
forest that became plantation is code **23** in both the plantation and the
natural regeneration runs.

### Several layers

Output names include the layer, such as
**raster\_59G\_20\_11\_12\_primary\_forest\_change\_2017\_2025.tif** and
**all\_tiles\_primary\_forest\_transitions\_2017\_2025.csv**, so several layers
can share one output folder. Each layer is a separate run that reads the tiles
again. To run them all in turn:

```powershell
foreach ($layer in "primary_forest", "natural_regen_forest", "plantation_forest") {
  uv run identify-areas-of-change `
    --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
    --year1 2017 --year2 2025 `
    --bbox 176.0 -39.0 177.0 -38.0 `
    --layer $layer `
    --output-folder C:\Data\forests\change-central-north-island
}
```

The runs share **identify\_areas\_of\_change\_2017\_2025.log**, which each run
appends to, starting with a **Layer:** line.

A layer's name must be in the layers file; any other name stops the command
and lists the names it has. To track a different grouping of bands, copy the
layers file, edit it and pass it with **--layers-path**.

## Spatial query: choose tiles by area

By default every tile found in both years is processed. To process only the
tiles that cover an area, give a bounding box or an area-of-interest file.
Both work with the catalog and with VRT folders.

### By bounding box

**--bbox MINX MINY MAXX MAXY** is a box in WGS84 longitude and latitude
(EPSG:4326): west, south, east, north. New Zealand latitudes are negative, so
the south edge is the more negative number.

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --bbox 176.0 -39.0 177.0 -38.0 `
  --output-folder C:\Data\forests\change-central-north-island
```

This one-degree box around the central North Island selects 16 of the 371
tiles. The run took about 4 minutes and logged:

```text
INFO Area of interest: bbox 176 -39 177 -38 (WGS84 bounds 176.0000, -39.0000, 177.0000, -38.0000)
INFO Tile pairs intersecting it: 16 of 371
...
INFO   gained 53 other_land -> plantation_forest: 6165829 cells, 61658.29 ha
INFO   lost   35 plantation_forest -> other_land: 9467415 cells, 94674.15 ha
INFO Tiles processed: 16, skipped: 0, failed: 0
```

In total about 61,700 ha became plantation forest and 95,100 ha stopped being
plantation forest, across the 16 whole tiles.

To find the coordinates of a box, draw it in QGIS (the **Extent** of a layer
or the map canvas, in EPSG:4326) or read them from any web map.

### By area-of-interest file

**--aoi-path** takes any vector file GDAL can read, such as a GeoPackage,
shapefile or GeoJSON, in any coordinate system. It is converted to WGS84, and
all its features are used together. For a GeoPackage with several layers, name
one with **--aoi-layer**:

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --aoi-path C:\Data\forests\aoi\study_area.gpkg `
  --aoi-layer catchments `
  --output-folder C:\Data\forests\change-study-area
```

Replace the file and layer with your own. A polygon follows an irregular
area, such as a region or catchment, more
closely than a box, so fewer tiles are selected. **--bbox** and **--aoi-path**
cannot be used together.

### By tile name

**--pattern** selects tiles by name, alone or with a spatial query. It takes
wildcards: **--pattern raster\_59G\_\*** for one map sheet, or **--pattern
raster\_59G\_20\_11\_12** for one tile.

### How tiles are selected

A tile is selected when its footprint **intersects** the area: it overlaps
the area, lies inside it, contains it, or touches its edge. This is the normal
rule for choosing tiles or scenes to cover an area, and the one STAC APIs use
for their **intersects** search. The alternatives leave gaps:

| Rule | Selects a tile when | Result |
| --- | --- | --- |
| **intersects** (used) | Any part of the tile is in the area | Full cover; edge tiles are included |
| **within** | The whole tile is inside the area | Edge tiles are dropped, leaving a gap around the area's boundary |
| **contains** | The tile contains the whole area | Only works for an area smaller than one tile |

Footprints come from the catalog's **geometry**, or in folder mode from each
VRT's header, converted to WGS84.

Selected tiles are processed **whole**, so outputs and totals cover each full
tile (about 26 × 45 km), not just your area. Clip the outputs to the area
afterwards if you need figures for the area alone.

The log reports how many tiles were selected (**Tile pairs intersecting it: 16
of 371**) before any are processed. If nothing intersects, the command stops
with an error instead of running.

## Outputs

In the output folder, for each tile and layer:

| File | Contents |
| --- | --- |
| **\<tile\>\_\<layer\>\_change\_2017\_2025.tif** | Change raster |
| **\<tile\>\_\<layer\>\_transition\_2017\_2025.tif** | Transition raster |
| **\<tile\>\_\<layer\>\_transitions\_2017\_2025.csv** | Cells and hectares per transition |

For the whole run:

| File | Contents |
| --- | --- |
| **all\_tiles\_\<layer\>\_transitions\_2017\_2025.csv** | Every tile's transitions, with a **tile** column |
| **identify\_areas\_of\_change\_2017\_2025.log** | Progress, per-tile counts, totals across all tiles, and any failures |

Rasters keep the tile's UTM coordinate system and 10 m cells.

### Change raster

A single-band **int8** raster for the selected layer:

| Value | Meaning |
| --- | --- |
| **1** | Gained: in the layer in 2025 but not in 2017 |
| **0** | No change: in the layer in both years, or in neither |
| **-1** | Lost: in the layer in 2017 but not in 2025 |
| **-128** | Nodata in either year (see [Nodata](#nodata)) |

### Transition raster

A single-band **uint8** raster that records what the gained and lost cells
changed from or to. Each layer has a code, its position in
**forest\_typology\_layers.yml**:

| Code | Layer | Class values |
| --- | --- | --- |
| **1** | primary\_forest | 1, 7 |
| **2** | natural\_regen\_forest | 2 |
| **3** | plantation\_forest | 4 |
| **4** | crops\_agroforestry | 5 |
| **5** | other\_land | 6 |

Where a cell moved into or out of the selected layer, its value is
**from\_code × 10 + to\_code**. For plantation forest (for other layers see
[What changes with the layer](#what-changes-with-the-layer)):

| Value | Meaning |
| --- | --- |
| **13**, **23**, **43**, **53** | Gained: primary forest, naturally regenerating forest, tree crops or other land became plantation forest |
| **31**, **32**, **34**, **35** | Lost: plantation forest became primary forest, naturally regenerating forest, tree crops or other land |
| **0** | The cell did not move into or out of plantation forest |
| **255** | Nodata in either year |

Changes between two other layers, such as other land becoming naturally
regenerating forest, are **0** here. Run again with that **--layer** to see
them.

The codes are also stored in the raster's metadata as **layer\_code\_1**,
**layer\_code\_2** and so on. If you change the order of the layers file, the
codes change with it.

### Transitions CSV

One row per transition code found, gains first and then losses, largest first:

| Column | Example |
| --- | --- |
| **code** | 35 |
| **direction** | lost |
| **from\_layer** / **from\_class\_name** | plantation\_forest / Plantation forest |
| **to\_layer** / **to\_class\_name** | other\_land / OtherLand |
| **cells** | 154702 |
| **hectares** | 1547.02 |

Class names come from **forest\_band\_class.yml**. Hectares are cells × cell
area; a 10 m cell is 0.01 ha.

## Example: one tile

Plantation forest on **raster\_59G\_20\_11\_12**, 2017 to 2025:

| Direction | Code | Transition | Cells | Hectares |
| --- | --- | --- | --- | --- |
| Gained | 53 | Other land → plantation forest | 134,643 | 1,346.43 |
| Gained | 23 | Naturally regenerating → plantation forest | 118 | 1.18 |
| Lost | 35 | Plantation forest → other land | 154,702 | 1,547.02 |
| Lost | 32 | Plantation forest → naturally regenerating | 111 | 1.11 |

Of the tile's 11.6 million cells, 11.2 million were unchanged and about
100,000 were nodata.

Nearly all change is between plantation forest and other land, in both
directions. This is what the plantation cycle looks like: harvested stands are
classed as other land until replanted trees are established, and stands that
were bare in 2017 have grown into plantation by 2025.

## Merge the tiles into one GeoPackage

**merge-change-polygons** turns a folder of tile outputs into one GeoPackage
in NZTM2000 (EPSG:2193), for mapping and analysis across the whole area:

```powershell
uv run merge-change-polygons `
  --input-folder C:\Data\forests\change-2017-2025\change-all `
  --year1 2017 --year2 2025
```

It writes **plantation\_forest\_change\_2017\_2025.gpkg** in the input folder
(or **--output-path**), with three layers:

| Layer | Contents |
| --- | --- |
| **forest\_change** | Polygons of gained (**value** 1) and lost (**value** -1) areas, with **direction** and **area\_ha** |
| **forest\_transition** | The same areas split by transition code (**value**, such as 35), with **direction**, **from\_layer**, **from\_class\_name**, **to\_layer**, **to\_class\_name** and **area\_ha** |
| **forest\_transition\_summary** | A table: one row per transition code, totals from the tile CSVs beside the area of the merged polygons |

The summary is also written as **plantation\_forest\_change\_2017\_2025\_summary.csv**.
For another layer, add **--layer**, matching the run that made the tiles.

How it works:

1. Each tile is polygonized in its own UTM grid, so polygon edges follow the
   10 m cells exactly. Only changed cells become polygons; every patch is
   kept, however small.
2. Every tile is reprojected to NZTM2000.
3. Polygons with the same value that touch or overlap are merged. This joins
   patches across tile edges and UTM zone boundaries, and counts the overlap
   between neighbouring tiles once wherever the tiles agree.
4. Where overlapping tiles disagree, both polygons are kept. The area where a
   gained polygon overlaps a lost one is logged.

### Areas

**area\_ha** is true (ellipsoidal) area. A map projection stretches area:
NZTM2000 by -0.08% near its central meridian (173°E) up to about +0.56% in
Fiordland and at East Cape, and each tile's UTM grid by up to about 0.1%. The
tool divides each polygon's NZTM area by NZTM's scale factor at the polygon's
centre, so polygons can be measured in NZTM without that bias.

The summary columns are:

| Column | Meaning |
| --- | --- |
| **tiles** | Tiles with this transition |
| **tile\_sum\_cells**, **tile\_sum\_ha** | Sum of the tile CSVs, in each tile's grid: the figures the tile runs report |
| **tile\_sum\_true\_ha** | The same, corrected to true area with each tile's UTM scale factor |
| **merged\_ha** | True area of the merged polygons, with overlaps counted once |
| **difference\_ha** | **merged\_ha** minus **tile\_sum\_true\_ha**: the area that was counted twice where tiles overlap |

On the 16-tile central North Island box, which has no overlapping tiles, the
tile sums and merged polygons agree to within 0.3 ha in 61,700 ha.

Merging is quick: the 16 tiles took about a minute. Add
**--simplify-tolerance 10** to smooth the cell staircase out of the polygons;
areas are then those of the simplified shapes.

## Viewing the results

In QGIS or ArcGIS Pro, load the merged GeoPackage layers, or the tile change
and transition rasters, and style them by unique value:

- Change raster: **1** green, **-1** red, **0** transparent.
- Transition raster: one colour per code, **0** transparent.

Load the year's map-sheet GeoPackage from **classify-and-export**, or imagery,
underneath for context.

## Nodata

A cell counts as nodata, and is left out of the change and transition rasters,
when in either year:

- the source raster has nodata (**255**), or
- its best layer score is below **--minimum-confidence** (default **130**), so
  the class is uncertain, or
- its class is not in any layer in the layers file.

Leaving uncertain cells out means a low-confidence classification in one year
is not counted as change.

## Rerunning

- A tile whose change raster, transition raster and CSV all exist is skipped,
  so an interrupted run can be started again with the same command. The
  combined CSV and totals include skipped tiles, but only those selected for
  this run.
- After changing **--bands**, **--minimum-confidence** or the layers file, add
  **--overwrite** to rebuild every tile.
- A tile that fails, for example because the source could not be read, is
  logged as **failed** and the run carries on. The command then ends with exit
  code **1**. Run it again to retry only the failed tiles.
- A tile found in only one year, in the catalog or the folders, is listed in
  the log as a warning and skipped.

## Checking the classification

Add **--keep-intermediate** to also write, for each tile:

- **\<tile\>\_\<year\>-class.tif**: the winning band for every cell, as written
  by **classify-vrt-bands**.
- **\<tile\>\_\<year\>\_\<layer\>.tif**: the layer mask, **1** in the layer, **0**
  not, **255** nodata.

These are useful for checking a few tiles. They are not needed for the change
outputs.

## Things to know

- **Single cells.** Isolated cells that flip between classes are often
  classifier noise rather than real change. Harvesting and planting happen in
  blocks. Treat scattered single-cell change with caution.
- **Two dates only.** Each run compares two years and says nothing about what
  happened in between. A stand harvested and replanted between the two dates
  may show as unchanged. With the catalog, shorter pairs such as 2017 to 2020
  and 2020 to 2025 narrow this down.
- **One layer at a time.** The transition raster only records cells that moved
  into or out of the selected layer.
