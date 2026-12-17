# Developer Notes

How the code in **src** is organised, what each module does, and the patterns
shared between them. For using the commands, see **README.md**,
**USER\_GUIDE.md** and **COMMAND\_REFERENCE.md** in the project folder.

## Package layout

```text
src/
├── common/            shared helpers; imports nothing else from src
│   ├── raster_source.py
│   └── logging_utils.py
├── raster/            general raster utilities
│   ├── raster_to_parquet.py      + raster_to_parquet_cli.py
│   ├── raster_to_bands.py        + raster_to_bands_cli.py
│   ├── raster_polygonize.py      + raster_polygonize_cli.py
│   ├── create_single_tiff_vrt.py
│   └── classify_vrt_bands.py
├── vector/            GeoPackage post-processing
│   ├── geopackage_processing.py
│   ├── crs.py
│   ├── merge_polygons.py
│   ├── smooth_polygons.py
│   ├── split_polygons.py
│   └── reproject_geopackage.py
└── forest_typology/   the ForTy workflow
    ├── run_classify_and_export.py
    ├── classify_and_export_forest_typology.py
    ├── add_forest_class_name.py
    ├── run_identify_areas_of_change.py
    ├── identify_areas_of_change.py
    ├── merge_change_polygons.py
    ├── report_each_year_change.py
    └── config/*.yml
```

Dependencies point one way only:

```text
forest_typology ──► raster ──► common
                    vector ──► common
```

**raster** and **vector** do not import each other, and **common** imports
nothing from **src**. Keep it that way: put anything two packages need in
**common**.

Imports are absolute from the project root, for example
**from src.vector.crs import metric\_crs**. The project is installed by
**uv sync**, so this works whether code runs as a console script, with
**python -m**, or as **python src\\...\\file.py**.

## Modules

### common

**raster\_source.py**: where rasters come from.

- **DEFAULT\_DATA\_PATH**: the ForTy base URL on Source Cooperative.
- **build\_raster\_path()**: joins **data-path/version/year/location/tile-name**
  as a URL or a local path.
- **normalize\_raster\_source()**: rewrites **source.coop** URLs to
  **data.source.coop**.
- **set\_dataset\_bbox()**: writes the dataset bounding box into GeoParquet
  **geo** schema metadata.

**logging\_utils.py**: **configure\_logging(logger, log\_path, stdout=False)**
attaches a file handler (and optionally stdout) using the shared format.
**close\_logging(logger)** removes it. The modules that log wrap these in their
own **configure\_logging()** and **close\_logging()** to set the log file name.

### raster

Every raster module accepts a local path or HTTP(S) URL and reads in windows,
so whole rasters are never held in memory.

| Module | Main API | Purpose |
| --- | --- | --- |
| **raster\_to\_parquet.py** | **RasterToParquet**, **raster\_to\_geoparquet()**, **ConversionResult** | One polygon row per cell, with **band\_N** columns |
| **raster\_to\_bands.py** | **RasterToBands**, **BandSplitResult** | One GeoTIFF per band |
| **raster\_polygonize.py** | **RasterPolygonizer**, **PolygonizeResult** | Equal-value regions to GeoParquet files or GeoPackage layers |
| **create\_single\_tiff\_vrt.py** | **create\_vrt()** | Local VRT pointing at a TIFF |
| **classify\_vrt\_bands.py** | **classify\_vrt\_bands()**, **classify\_scores()**, **band\_group\_indices()**, **ClassificationResult** | Highest-scoring band or band group per pixel |

The three **\*\_cli.py** files hold only argument parsing and printing for
their module. **create\_single\_tiff\_vrt.py** and **classify\_vrt\_bands.py**
are small enough to keep **\_parser()** and **main()** in the same file.

**RasterPolygonizer** is the most widely used class. **classify\_and\_export**
calls it once per class layer per tile, with **append=True** after the first
tile so tiles on the same map sheet build up one layer. It checks option
combinations in **\_\_post\_init\_\_**, for example **append** and **overwrite**
together, or GeoPackage-only options with GeoParquet output.

### vector

| Module | Main API | Purpose |
| --- | --- | --- |
| **geopackage\_processing.py** | **process\_geopackage()**, **write\_layer()**, **logger** | Shared layer loop, safe writes and the logger all vector tools use |
| **crs.py** | **is\_metric()**, **metric\_crs()**, **simplify\_polygons\_metric()** | Metric CRS checks and gap-free coverage simplification |
| **merge\_polygons.py** | **merge\_polygons()**, **GeoPackagePolygonMerger**, **merge\_folder\_geopackages()** | Dissolve touching same-class polygons |
| **smooth\_polygons.py** | **smooth\_polygons()**, **smooth\_geometry()**, **GeoPackagePolygonSmoother** | Coverage simplification and Chaikin smoothing |
| **reproject\_geopackage.py** | **GeoPackageReprojector** | Reproject every layer |

**process\_geopackage(input, output, process\_layer, ...)** does the work
common to merge and smooth:

1. Choose the layers: all of them except **skip\_layers**, or **input\_layer**.
2. Refuse to replace existing output layers unless **overwrite** is set.
3. Copy any existing output to a temporary GeoPackage beside it.
4. Read each layer, call **process\_layer(frame)**, write the result to the
   temporary file.
5. Replace the output with the temporary file only after every layer succeeds.

A new per-layer tool only needs a **GeoDataFrame → GeoDataFrame** function
passed to **process\_geopackage()**.

**write\_layer()** forces the geometry column to be named **geometry**. GDAL's
GeoPackage driver would otherwise name it **geom**. Every vector tool writes
through it.

### forest\_typology

**run\_classify\_and\_export.py** is the command-line entry point: arguments,
logging, timing. The processing is in
**classify\_and\_export\_forest\_typology.py**:

| Function | Purpose |
| --- | --- |
| **load\_hrefs\_from\_catalog()** | Read TIFF URLs for one year from a STAC GeoParquet, loading only the year and href columns |
| **load\_hrefs\_for\_year()** | Same, from the references YAML |
| **validate\_references()** | Require HTTPS on an allowed host |
| **load\_layer\_configs()** | Read **forest\_typology\_layers.yml** into **LayerExportConfig** objects |
| **classify\_references\_for\_year()** | The main loop: per tile, VRT → class TIFF → one polygon layer per config |
| **geopackage\_path\_for\_raster()** | **raster\_60H\_20\_1\_9** → **raster\_60H\_\<year\>.gpkg** |
| **export\_classified\_raster()** | Call **RasterPolygonizer** for one class layer |
| **create\_vrts\_for\_year()** | Create VRTs only, without classifying |

**run\_identify\_areas\_of\_change.py** is the entry point for
**identify-areas-of-change**. It builds **TilePair**s with
**pairs\_from\_catalog()** (STAC GeoParquet: pairs by **forty:tile\_id**, keeps
the WGS84 footprint and flags differing **proj:** grids) or
**pairs\_from\_folders()** (VRTs by name), filters them with
**load\_area\_of\_interest()** and **select\_intersecting()** (footprint
intersects the area; folder footprints come from **raster\_footprint()**),
skips finished tiles, logs per-tile failures and writes the combined CSV
(**\_run\_pair()**, which returns a **PairRun**). **--each-year** gets the
catalog's years with **catalog\_years()**, pairs them with
**consecutive\_year\_pairs()** and runs each pair into
**year\_pair\_folder()** (**change-\<y1\>-\<y2\>**). **--merge** calls
**\_merge\_pair()**, which runs **merge\_change\_polygons()** on the pair's
folder and sends the merge module's log messages to the pair's log. The
processing for one tile is in **identify\_areas\_of\_change.py**:

| Function | Purpose |
| --- | --- |
| **identify\_areas\_of\_change()** | Read both sources block by block, classify in memory, write the change and transition rasters and the tile CSV. A URL source is read through a temporary VRT: GDAL reads these TIFFs about 15 times faster that way |
| **layer\_code\_lookup()** | 256-entry array mapping each class value to its layer code |
| **compare\_layer\_codes()** | Masks, change and transition arrays for one block |
| **tile\_output\_paths()** | Output file names for a tile, layer and pair of years |
| **write\_transitions\_csv()** | One row per transition code |

**report\_each\_year\_change.py** (**report-each-year-change**) reads an
**--each-year** folder: **find\_year\_pair\_folders()** finds the
**change-\<y1\>-\<y2\>** subfolders, **combine\_each\_year()** builds the
summary, transitions and by-tile tables (merged hectares, or tile sums when a
merge summary is missing), **write\_tables()** writes the CSVs and workbook,
and **draw\_charts()** the matplotlib bar charts.

**merge\_change\_polygons.py** (**merge-change-polygons**) polygonizes each
tile's change and transition rasters in their own grid
(**polygonize\_changed()**, changed cells only), reprojects them to EPSG:2193,
merges same-value polygons with **merge\_polygons()** and writes
**forest\_change\_\<layer\>**, **forest\_transition\_\<layer\>** and the
non-spatial **forest\_transition\_summary\_\<layer\>** table
(**output\_layers()**), in **forest\_change\_\<layer\>\_\<year1\>\_\<year2\>.gpkg**
(**default\_output\_path()**). Layer names for transition codes come
from the transition rasters' **layer\_code\_N** tags. **true\_area\_ha()**
divides NZTM areas by NZTM's areal scale factor at each centroid, and
**tile\_areal\_scale()** does the same for each tile's UTM grid in the
summary.

Classification uses **classify\_scores()** from **raster/classify\_vrt\_bands.py**,
the same per-block function **classify-vrt-bands** uses, so no class TIFF is
written unless **keep\_intermediate** is set.

**add\_forest\_class\_name.py** (**GeoPackageClassNameAdder**) adds
**class\_name** from **forest\_band\_class.yml**, rewriting the GeoPackage through
a temporary file.

Configuration files, found relative to the module through **CONFIG\_FOLDER**:

| File | Used by | Contents |
| --- | --- | --- |
| **forest\_typology\_layers.yml** | **classify-and-export**, **identify-areas-of-change** | Layer name and class values; order sets the layer codes in transition rasters |
| **forest\_band\_class.yml** | **add-forest-class-name**, **identify-areas-of-change** | Display name, definition and example per layer |
| **nz\_forest\_typology\_hrefs.yml** | **classify-and-export --hrefs-path** | TIFF URLs by year |

## Shared conventions

- **Results**: classes return a frozen dataclass result, such as
  **GeoPackageProcessResult** or **PolygonizeResult**, rather than printing.
  The **main()** functions print them.
- **Safe writes**: write to a temporary file in the destination folder, then
  **os.replace()** it into place. Delete the temporary file on any error,
  including Ctrl+C (**except BaseException**).
- **Overwrite**: refuse to replace existing outputs unless **overwrite=True**.
- **Logging**: GeoPackage tools log to **\<output-stem\>\_\<operation\>.log**
  beside the output. **main()** logs start time, end time and duration, and
  closes the log in a **finally** block.
- **Exit codes**: every **main(argv=None) -> int** returns **0** on success.
  The vector tools, **add\_forest\_class\_name**, **create\_single\_tiff\_vrt**
  and **classify\_vrt\_bands** return **1** on an expected error and print it to
  stderr. **run\_classify\_and\_export** and the three raster **\*\_cli.py**
  files report bad input with **parser.error()** (exit code **2**) and let
  other errors raise. Tests call **main(\[...\])** directly.
- **CRS**: metric work defaults to **EPSG:2193** (NZTM). Output defaults to
  **EPSG:4167** (NZGD2000) where a target is needed.

## Key algorithms

**Grouped band scoring** (**classify\_scores()** with **band\_group\_indices()**).
ForTy bands are class probabilities that add up to 250, and primary forest is
split across bands 1 and 7. **band\_groups\_for\_layers()** groups the selected
bands by layer; each group's score is the sum of its bands. The winner is the
argmax of **group\_score × 256 + band\_score**, which picks the highest group
and then its highest band in one pass, so the output is still a band number.
The minimum confidence applies to the group score. With no groups it is the
plain argmax.

**Merging touching polygons** (**merge\_polygons()**). Polygonized tiles are
already one polygon per patch, so only polygons that meet a neighbour need a
union. For each class:

1. Find intersecting pairs with an STRtree.
2. Group them with union-find.
3. Union each group; leave single polygons as they are.
4. Explode multipolygons, which splits polygons touching only at a corner, and
   keep only Polygon geometries.

This avoids one large union per class. Invalid geometries are repaired with
**make\_valid()** first.

**Coverage simplification** (**simplify\_polygons\_metric()** in **crs.py**). The
single implementation behind both **merge-polygons --simplify-tolerance** and
**smooth-polygons --tolerance**; do not add another. Uses
**GeoSeries.simplify\_coverage()**, which moves each shared edge once, so
polygons in the same layer stay gap and overlap free. Layers are simplified
separately, so this does not hold between layers. It runs in the source CRS
when that is metric, otherwise in the processing CRS and back. Invalid results
are repaired, and geometries that collapse are dropped and logged.

**Chaikin smoothing** (**smooth\_geometry()**). Uses **shapelysmooth**. Each pass
replaces every corner with two points, at 25% and 75% along each edge, which
roughly doubles the vertex count. **smooth\_polygons()** simplifies first, then
smooths in the same CRS rule: the source CRS when metric, otherwise the
processing CRS.

**Splitting large polygons** (**split\_polygons.py**). **split\_geometry()**
halves a polygon across the longer side of its bounds until each piece has at
most **max\_vertices** coordinates, keeping each half's fragments together as
one MultiPolygon. Clipping a polygon with thousands of holes is slow in GEOS
(83 s for one cut of the 5.66 million vertex primary forest polygon), because
it matches every hole to a piece. So the outer ring and the holes are clipped
separately with **clip\_by\_rect()**, and each hole piece is put back into the
shell piece that contains it via an **STRtree** (0.2 s for the same cut).
Holes a cut passes through share an edge with their shell, so they are
subtracted instead, as are holes that cross their shell's edge.

Smoothed polygons can be invalid, and **clip\_by\_rect()** on a
self-intersecting ring can return the whole rectangle. So each invalid ring is
repaired on its own first (about 30 s for the biggest outer ring, against over
six minutes for **make\_valid()** on the whole polygon with its holes). A
repaired outer ring can come back with holes of its own; they join the
polygon's holes, otherwise their area is counted as forest. The pieces' total
area is checked against the input's and a warning is logged if they differ.
**split\_polygons()** applies this to the features of a GeoDataFrame over the
limit and copies their attributes to each piece.

## Python API examples

```python
from pathlib import Path

from src.vector.merge_polygons import GeoPackagePolygonMerger, merge_polygons
from src.vector.smooth_polygons import GeoPackagePolygonSmoother, smooth_polygons

# GeoDataFrame in, GeoDataFrame out
merged = merge_polygons(gdf, "value")
smoothed = smooth_polygons(merged, tolerance=0.0, iterations=2)
simplified_only = smooth_polygons(merged, tolerance=10.0, iterations=0)

# GeoPackage in, GeoPackage out
GeoPackagePolygonMerger(
    input_path=Path("classes.gpkg"),
    output_path=Path("merged.gpkg"),
    class_field="value",
    simplify_tolerance=10.0,
).merge()

GeoPackagePolygonSmoother(
    input_path=Path("merged.gpkg"),
    output_path=Path("smoothed.gpkg"),
    iterations=2,
).smooth()
```

```python
from src.raster.raster_polygonize import RasterPolygonizer

result = RasterPolygonizer(
    output_format="gpkg",
    output_path=Path("classes.gpkg"),
    output_layer_name="primary_forest",
    values=(1, 7),
).polygonize("raster_60H_20_1_9-class.tif")
```

The main classes are also exported from **src** itself, for example
**from src import RasterPolygonizer, GeoPackageReprojector**.

## Tests

```powershell
uv run pytest
```

| Test file | Covers |
| --- | --- |
| **test\_main.py** | **raster\_to\_parquet**, **common/raster\_source** |
| **test\_raster\_to\_bands.py** | **raster\_to\_bands** |
| **test\_raster\_polygonize.py** | **raster\_polygonize**, **raster\_polygonize\_cli** |
| **test\_create\_single\_tiff\_vrt.py** | **create\_single\_tiff\_vrt** |
| **test\_classify\_vrt\_bands.py** | **classify\_vrt\_bands** |
| **test\_classify\_and\_export\_forest\_typology.py** | **forest\_typology** processing and **run\_classify\_and\_export** |
| **test\_add\_forest\_class\_name.py** | **add\_forest\_class\_name** |
| **test\_identify\_areas\_of\_change.py** | **identify\_areas\_of\_change** |
| **test\_merge\_change\_polygons.py** | **merge\_change\_polygons**: layers, attributes, cross-tile joins, overlap counted once, summary |
| **test\_report\_each\_year\_change.py** | **report\_each\_year\_change**: pair folders, merged and tile-sum totals, tables, workbook and charts |
| **test\_run\_identify\_areas\_of\_change.py** | **run\_identify\_areas\_of\_change**: folder and catalog pairing, grid check, bbox and AOI selection, skip, failures, combined CSV |
| **test\_split\_polygon\_scripts.py** | **merge\_polygons**, **smooth\_polygons**, **crs**, folder merge |
| **test\_merge\_and\_smooth\_polygons.py** | Merge and smooth used together |
| **test\_reproject\_geopackage.py** | **reproject\_geopackage** |
| **test\_binary\_classify\_\*.py** | The scripts in **utils** |

Tests build small rasters and GeoPackages in **tmp\_path**, and patch network
and heavy steps with **monkeypatch** using full module paths, such as
**src.forest\_typology.classify\_and\_export\_forest\_typology.create\_vrt**.

## Adding a command

1. Put the module in the package that matches its purpose.
2. Give it **\_parser()** and **main(argv=None) -> int**.
3. Register it in **\[project.scripts\]** in **pyproject.toml**, then run
   **uv sync**.
4. Add tests that call **main(\[...\])** and the underlying class.
5. Document it in **COMMAND\_REFERENCE.md**, and in **README.md** if users
   need to know about it.

## Known issues

None recorded. Add issues here as they are found, and remove them once fixed.
