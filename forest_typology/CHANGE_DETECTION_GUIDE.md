# User Guide: Change Between Two Years

This guide compares two years of Global Forest Typology (ForTy) rasters, cell
by cell, to find where one forest class was gained or lost and what it changed
from or to. The examples track **plantation forest** from 2017 to 2025.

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

### Inputs: a catalog, or a folder of VRTs for each year

The tiles to compare come from one of two places.

**A STAC catalog GeoParquet** (**--catalog-path**), such as the
**items.parquet** described in **USER\_GUIDE.md**. The catalog lists every
tile for every year from 2017 to 2025, so any two years can be compared. For
each year the command reads:

| Catalog field | Used for |
| --- | --- |
| **forty:year** | Selecting the two years |
| **forty:tile\_id** | Pairing the years, such as **raster\_59G\_20\_11\_12** |
| **assets.data.href** | The TIFF URL on Source Cooperative |
| **assets.data.proj:code**, **proj:shape**, **proj:transform** | Checking that both years share a grid before anything is read |
| **geometry** | The tile footprint, for **--bbox** and **--aoi-path** |

Catalog URLs must use HTTPS on **data.source.coop**; add other hosts with
**--allowed-host**. Each TIFF is read through a temporary local VRT, which
GDAL reads far faster than the URL itself.

**Two folders of VRTs** (**--year1-folder** and **--year2-folder**). Step 1 of
**USER\_GUIDE.md** (**classify-and-export**) leaves a **\<tile\>.vrt** for
every tile in **C:\\Data\\forests\\forest-typology-\<year\>**. Tiles are paired
by file name: **raster\_59G\_20\_11\_12.vrt** in the 2017 folder is compared
with **raster\_59G\_20\_11\_12.vrt** in the 2025 folder. Other files and
subfolders are ignored.

Either way, both rasters of a pair must cover the same grid: the same
coordinate system, origin, cell size and dimensions. ForTy tiles do. A pair
that does not is reported as failed.

## Run it

From the catalog:

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --output-folder C:\Data\forests\change-2017-2025
```

From folders of VRTs:

```powershell
uv run identify-areas-of-change `
  --year1-folder C:\Data\forests\forest-typology-2017 `
  --year2-folder C:\Data\forests\forest-typology-2025 `
  --year1 2017 --year2 2025 `
  --output-folder C:\Data\forests\change-2017-2025
```

**--year1** is the earlier year. Change is always measured as year 2 minus
year 1.

Each tile takes 6 to 12 seconds, most of it reading the source over HTTPS.
The 371 New Zealand mainland tiles take about 40 minutes or more.

To track a different layer, pass its name from **forest\_typology\_layers.yml**,
such as **--layer natural\_regen\_forest**. Output names include the layer, so
several layers can share an output folder.

## Choosing tiles

By default every tile found in both years is processed. To limit the run to an
area, give one of:

- **--bbox MINX MINY MAXX MAXY**: a box in WGS84 longitude and latitude
  (EPSG:4326), west, south, east, north. Use negative latitudes for New
  Zealand.
- **--aoi-path**: a vector file, such as a GeoPackage, shapefile or GeoJSON, in
  any coordinate system. All its features are used together. For a GeoPackage
  with several layers, name one with **--aoi-layer**.

```powershell
uv run identify-areas-of-change `
  --catalog-path C:\Data\forests\catalog\nz_mainland\forest-typology-catalogs-source_coop\items.parquet `
  --year1 2017 --year2 2025 `
  --bbox 176.0 -39.0 177.0 -38.0 `
  --output-folder C:\Data\forests\change-2017-2025
```

That box, around the central North Island, selects 16 tiles.

A tile is selected when its footprint **intersects** the area: it overlaps
the area, lies inside it, contains it, or touches its edge. This is the normal
rule for choosing tiles or scenes to cover an area, and the one STAC APIs use
for their **intersects** search. The alternatives leave gaps:

| Rule | Selects a tile when | Result |
| --- | --- | --- |
| **intersects** (used) | Any part of the tile is in the area | Full cover; edge tiles are included |
| **within** | The whole tile is inside the area | Edge tiles are dropped, leaving a gap around the area's boundary |
| **contains** | The tile contains the whole area | Only works for an area smaller than one tile |

Selected tiles are processed whole, so outputs extend beyond the area. Clip
the outputs or the CSV totals to the area afterwards if you need figures for
the area alone.

Footprints come from the catalog's geometry, or in folder mode from each VRT's
header, converted to WGS84. Reading the headers needs no download.

**--pattern** selects tiles by name instead, or as well, with wildcards, such
as **--pattern raster\_59G\_\*** for one map sheet or **--pattern
raster\_59G\_20\_11\_12** for one tile.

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
**from\_code × 10 + to\_code**. For plantation forest:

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

## Viewing the results

In QGIS or ArcGIS Pro, load the change and transition rasters and style them
by unique value:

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
- A VRT found in only one year folder is listed in the log as a warning and
  skipped.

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
- **Two dates only.** The comparison uses 2017 and 2025 and says nothing about
  what happened in between. A stand harvested and replanted between the two
  dates may show as unchanged.
- **One layer at a time.** The transition raster only records cells that moved
  into or out of the selected layer.
