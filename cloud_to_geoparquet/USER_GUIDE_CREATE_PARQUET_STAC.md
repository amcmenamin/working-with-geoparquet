# User Guide: Create A STAC GeoParquet Catalog

This guide covers **src.run\_create\_stac** (code in **create\_parquet\_stac.py**),
which reads STAC JSON documents (Catalogs, Collections and Items) and writes
them into a single **STAC GeoParquet catalog**: one **.parquet** file.

The output is a metadata-only index: it records where data lives (asset
hrefs), what area it covers (geometry and bbox) and when it applies
(datetimes). It does not copy the underlying rasters or GeoParquet data.

This is not the **DuckDB catalog** (**.duckdb** database of views) that
**src.run\_extract\_geoparquet** creates; see
[USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md) and
[Two Kinds Of Catalog](README.md#two-kinds-of-catalog). In this guide,
**Catalog** with a capital C means a STAC Catalog JSON document, and options
such as **--catalog-depth** and **--recursive-catalogs** refer to the STAC
Catalog being read.

Run the commands in this guide from the **cloud\_to\_geoparquet** project root.

## Contents

- [Quick Start](#quick-start)
- [STAC Concepts Used By The Tool](#stac-concepts-used-by-the-tool)
- [Command-Line Options](#command-line-options)
- [How Catalogs Are Traversed](#how-catalogs-are-traversed)
- [Collection Depth And Item Depth](#collection-depth-and-item-depth)
- [Parallel JSON Loading](#parallel-json-loading)
- [Worked Examples](#worked-examples)
- [Output File](#output-file)
- [Querying The Output](#querying-the-output)
- [Next Step: Extract The Layers](#next-step-extract-the-layers)
- [Errors, Warnings And Skipped Rows](#errors-warnings-and-skipped-rows)
- [Using The Python API](#using-the-python-api)
- [References](#references)

## Quick Start

Install dependencies and view the options:

```powershell
uv sync
uv run python -m src.run_create_stac --help
```

Convert one local Collection:

```powershell
uv run python -m src.run_create_stac `
  stac_examples\collection.json `
  stac_examples\items.parquet
```

Convert a whole remote Catalog, replacing any existing output:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\linz-collections.parquet `
  --overwrite
```

The command prints the output path when it finishes. Progress is written to
the console and to a log file beside the output (**linz-collections.log**).

The output holds only metadata. To export the features of the layers it lists,
see [Next Step: Extract The Layers](#next-step-extract-the-layers).

## STAC Concepts Used By The Tool

STAC JSON documents form a tree joined by **links**:

| Document | **type** value | What the tool uses |
| --- | --- | --- |
| Catalog | **Catalog** | **rel=child** links to Collections or further Catalogs |
| Collection | **Collection** | **id**, **extent**, **assets**, **links**, and **rel=item** links |
| Item | **Feature** | **id**, **bbox**, **geometry**, **properties**, **assets**, **links** |

A Catalog **rel=child** link can point to either a Collection or another
Catalog. The tool decides which by the file name in the href:

- An href ending in **collection.json** is treated as a **Collection**.
- Any other child href is treated as a **Catalog**.

The document's **type** is then checked after it is loaded, so a mislabelled
child stops the run with a clear error.

## Command-Line Options

```text
run_create_stac source output [--overwrite]
                              [--source-proj-code CRS]
                              [--catalog-depth {collection,item}]
                              [--recursive-catalogs]
                              [--href-match TEXT]...
                              [--href-exclude TEXT]...
                              [--inherit-collection-fields]
                              [--workers N]
```

| Argument | Description |
| --- | --- |
| **source** | Local path or HTTP(S) URL of a **collection.json** or **catalog.json**. |
| **output** | Destination **.parquet** path. Parent folders are created if needed. |
| **--overwrite** | Replace the output if it already exists. The previous file is kept until the new one is complete. Without it, an existing file is kept and the command exits with an error. |
| **--source-proj-code CRS** | CRS for non-CRS84 Collection bboxes, such as **EPSG:2193**. When omitted, a single asset **proj:code** is used when available. |
| **--catalog-depth collection** | Default. Write one row per Collection, using the Collection's **assets**. "Catalog" here means the STAC Catalog being read, not a DuckDB catalog. |
| **--catalog-depth item** | Follow each Collection's **rel=item** links and write one row per Item, using the Item's **assets**. |
| **--recursive-catalogs** | Follow child Catalog links at every level, processing each Catalog's Collections before its child Catalogs. |
| **--href-match TEXT** | Require **TEXT** in starting Catalog child hrefs, using case-insensitive matching. Repeat the option to require every term. |
| **--href-exclude TEXT** | Reject starting Catalog child hrefs containing **TEXT**. Repeat the option to reject hrefs matching any excluded term. |
| **--no-inherit-collection-fields** | At Item depth, do not inherit Collection fields. By default, namespaced Collection fields plus **gsd**, **created**, and **updated** are inherited; Item properties take precedence. |
| **--workers N** | Load independent Collection and Item JSON documents with up to **N** workers. Default: **1** (serial). |

When a Collection bbox is outside CRS84, the converter uses a single
**proj:code** declared by its assets to transform the bbox into CRS84. Use
**--source-proj-code** when the source metadata is missing or incorrect, for
example **--source-proj-code EPSG:2193** for an NZTM2000 bbox.

## How Catalogs Are Traversed

The tool first loads **source** and checks its **type**:

- **Collection**: that single Collection is used. No traversal happens.
- **Catalog**: Collections are discovered using one of the modes below.
- Anything else stops the run.

### Filtering Starting Catalog Links

Use **--href-match TEXT** and **--href-exclude TEXT** to select a subset of the
starting Catalog's **rel=child** links. Matching is a case-insensitive substring
comparison against the href string in the Catalog JSON. Every repeated
**--href-match** term must occur, while an href is rejected if any repeated
**--href-exclude** term occurs. Skipped links are reported in the log.

For example, **--href-match auckland** matches imagery hrefs such as
**./auckland/auckland-central\_2023\_0.06m/rgb/2193/collection.json**.
**--href-match nz\_topo50\_carto\_text** matches the root child
**./nz\_topo50\_carto\_text/catalog.json**.

For example, this includes hrefs containing both **west-coast** and **2002**, then
excludes RGB-NIR Collections:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\west-coast-2002-rgb.parquet `
  --href-match west-coast `
  --href-match 2002 `
  --href-exclude rgbnir `
  --overwrite
```

Only the starting Catalog is filtered. Once a child Catalog matches, its links
are traversed normally, so a descendant such as **./year=2026/catalog.json**
does not also need to contain the match text. The option has no effect when
the source itself is a Collection.

### Default Mode (No **--recursive-catalogs**)

The default mode is shallow and fast. It looks at the root Catalog's
**rel=child** links and picks one of two patterns:

1. **The root has direct Collection children.** Every child ending in
   **collection.json** is read. Child Catalogs at the root are ignored.
   This suits the LINZ imagery Catalog, which lists hundreds of
   Collections directly.

   ```text
   catalog.json
   ├── auckland/auckland-central_2023_0.06m/rgb/2193/collection.json   ← read
   ├── auckland/auckland-coast_2023_0.05m/rgb/2193/collection.json     ← read
   └── ...
   ```

2. **The root has only Catalog children ("layer Catalogs").** Each child
   Catalog is loaded, and its direct **collection.json** children are read.
   Deeper Catalogs below a layer Catalog are not followed. This suits the
   LINZ GeoParquet STAC Catalog, where each layer has a **latest** Collection plus
   historical Catalogs.

   ```text
   data/catalog.json
   └── airport/catalog.json                    ← layer Catalog
       ├── latest/collection.json              ← read
       └── commit_prefix=a/catalog.json        ← not followed
   ```

In pattern 2, every root child must be a Catalog; a root child that loads as
something else stops the run.

### Recursive Mode (**--recursive-catalogs**)

Recursive mode visits the whole tree. At **every** Catalog it runs the same
loop:

1. Split the **rel=child** links into Collections (**collection.json**) and
   Catalogs (everything else).
2. Read all the direct Collections first.
3. Then descend into each child Catalog and repeat from step 1.

Collections are always processed before child Catalogs at each level, whatever
order the links appear in the JSON. For the LINZ GeoParquet **airport** layer:

```text
data/catalog.json
└── airport/catalog.json
    ├── latest/collection.json                                    ← 1st
    │   └── assets.parquet → airport.parquet
    ├── year=2026/catalog.json                                    ← then descend
    │   └── ...
    └── commit_prefix=a/catalog.json                              ← then descend
        └── commit=a30006782f863ae93a19e1f78adffa30c89f6e8f/collection.json
            └── assets.parquet → airport.parquet
```

Each Catalog location is visited only once, so links that loop back to a
parent are skipped with a warning rather than causing an endless loop.

Recursive mode can make many HTTP requests on large Catalogs and will include
historical as well as current Collections. Start from a lower-level Catalog
(for example **data/airport/catalog.json**) when you only need one branch.

### Choosing A Mode

| Catalog shape | Example | Mode |
| --- | --- | --- |
| Root lists Collections directly | LINZ imagery **catalog.json** | Default |
| Root lists layer Catalogs, each with direct Collections | LINZ GeoParquet **data/catalog.json** (current data only) | Default |
| Root lists theme Catalogs, each with direct Collections | Digital Atlas **public\_stac/catalog.json** | Default |
| Collections sit more than one Catalog below the root | Any deeper tree | **--recursive-catalogs** |
| You want every historical version as well as **latest** | LINZ GeoParquet **data/catalog.json** | **--recursive-catalogs** |

## Collection Depth And Item Depth

**--catalog-depth** controls which documents become output rows and therefore
which **assets** are recorded.

### **--catalog-depth collection** (default)

One row per Collection. Use this when the data file hangs directly off the
Collection, as in the LINZ GeoParquet STAC Catalog:

```json
"assets": {
  "parquet": {
    "href": "./airport.parquet",
    "roles": ["data"]
  }
}
```

Each row is built from the Collection:

| Column | Source |
| --- | --- |
| **id**, **collection** | Collection **id** |
| **geometry** | Polygon built from the first **extent.spatial.bbox** |
| **bbox** | Same bbox as a struct (**xmin**, **ymin**, **xmax**, **ymax**) |
| **assets** | Collection **assets**, with hrefs made absolute |
| **links** | Collection **links**, with hrefs made absolute |
| **title**, **description**, **license**, **providers** | Copied from the Collection |
| **datetime** | Collection **updated**, else **created**, else temporal start |
| **start\_datetime**, **end\_datetime** | Temporal interval, when both ends are set |
| Namespaced attributes such as **linz:region** | Copied from the Collection as top-level columns with names preserved |

Provider-specific namespaced attributes are identified by a colon in the
Collection key. This includes LINZ fields such as **linz:lifecycle**,
**linz:geospatial\_category**, **linz:region**, and **linz:slug**. Non-namespaced
unknown attributes are retained in the embedded Collection metadata but are
not added as output columns.

### **--catalog-depth item**

One row per Item. The tool follows every **rel=item** link in each discovered
Collection. Use this when the data files hang off Items, as in the Digital
Atlas Catalog:

```json
"assets": {
  "atlas-region_admin1_simplified_parquet": {
    "href": "https://digital-atlas.s3.amazonaws.com//boundaries/atlas-region_admin1_simplified.parquet",
    "type": "application/vnd.apache.parquet",
    "geoparquet_schema": "v1.0.0",
    "file:size": 5670226
  }
}
```

or the LINZ imagery Catalog, where each Item is one COG tile:

```json
"assets": {
  "visual": {
    "href": "./BA31_2000_1625.tiff",
    "type": "image/tiff; application=geotiff; profile=cloud-optimized",
    "file:checksum": "1220...f93fde"
  }
}
```

Each row uses the Item's own **id**, **collection**, **geometry**, **bbox**, **links**
and **assets**. Every key in the Item's **properties** (for example **datetime**,
**proj:epsg**, **gsd**) becomes a top-level column.

By default, Item rows also inherit Collection metadata: all namespaced Collection 
fields (such as **linz:region** and **linz:slug**), plus **gsd**, **created**, and **updated**. 
If an Item contains a property with the same name, the Item's value is retained.
Use **--no-inherit-collection-fields** to exclude Collection metadata from Item rows.

For example, this writes Carterton RGB Item rows with the Collection metadata
inherited:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\carterton_2025.parquet `
  --href-match wellington `
  --href-match carterton_2025 `
  --href-exclude rgbnir `
  --catalog-depth item `
  --workers 8 `
  --overwrite
```

This command excludes RGB-NIR Collections. To select RGB-NIR instead, replace
**--href-exclude rgbnir** with **--href-match rgbnir**.

Notes:

- Only **rel=item** links on Collections are followed. Item links placed directly
  on a Catalog are not read.
- Relative asset hrefs such as **./BA31\_2000\_1625.tiff** are resolved against the
  Item's own URL. Absolute **https://** and **s3://** hrefs are kept as they are.
- Large imagery Collections can have tens of thousands of Items, and each Item
  is a separate HTTP request. Test item depth on a single Collection first.

## Parallel JSON Loading

Use **--workers** to opt into bounded parallel loading when a Catalog contains
many Collections or a Collection contains many Items:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/auckland/auckland-central_2023_0.06m/rgb/2193/collection.json `
  stac_examples\auckland-central-2023-tiles.parquet `
  --catalog-depth item `
  --workers 8 `
  --overwrite
```

Each worker thread keeps one DuckDB connection for the whole run, and sibling
child Catalogs are loaded in parallel during recursive traversal. Loaded
documents are merged in their original link order, preserving deterministic
output and duplicate Collection checks. The default is **--workers 1**. Start
with **4** or **8**; larger values may cause HTTP throttling or place unnecessary
load on the remote service.

## Worked Examples

### LINZ GeoParquet: Current Layers Only

One row per layer, each pointing at its **latest** GeoParquet file:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\linz-collections.parquet `
  --overwrite
```

### LINZ GeoParquet: All Versions

Adds every historical **commit=...** and **year=...** Collection:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\all-collections.parquet `
  --recursive-catalogs `
  --overwrite
```

### LINZ GeoParquet: One Layer, All Versions

This starts at the main Catalog, selects the Airport child Catalog, processes
its direct **latest/collection.json**, and then follows its nested Catalogs:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\airport.parquet `
  --href-match airport `
  --recursive-catalogs `
  --workers 8 `
  --overwrite
```

### LINZ Imagery: One Row Per Survey

The root lists Collections directly, so default mode reads each survey's
Collection:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\nz-imagery-collections.parquet `
  --overwrite
```

### LINZ Imagery: One Row Per Tile

Start from a single Collection and follow its Items. Each row's
**assets.visual.href** is the absolute URL of a COG:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/auckland/auckland-central_2023_0.06m/rgb/2193/collection.json `
  stac_examples\auckland-central-2023-tiles.parquet `
  --catalog-depth item `
  --overwrite
```

### Digital Atlas: GeoParquet Items

The boundary Catalog lists Collections directly. Those Collections link to
Items, and the Items hold the GeoParquet assets:

```text
boundary_catalog/catalog.json
└── geoBoundaries_SSA/collection.json
    └── rel=item → admin1_simplified/admin1_simplified.json
        └── assets.atlas-region_admin1_simplified_parquet
```

```powershell
uv run python -m src.run_create_stac `
  https://digital-atlas.s3.amazonaws.com/stac/public_stac/boundary_catalog/catalog.json `
  stac_examples\digital-atlas-items.parquet `
  --catalog-depth item `
  --overwrite
```

To cover every Digital Atlas theme, start from the top-level Catalog
**https://digital-atlas.s3.amazonaws.com/stac/public\_stac/catalog.json**.
Its children (such as **boundary\_catalog/catalog.json**) are treated as layer
Catalogs, and their direct Collections are read. Add **--recursive-catalogs**
only if some Collections sit deeper than that.

### Local Files

Local paths work the same way as URLs. Relative hrefs are resolved against
the local file and written as **file:///** URIs:

```powershell
uv run python -m src.run_create_stac `
  C:\Data\stac\catalog.json `
  C:\Data\stac\catalog-index.parquet `
  --recursive-catalogs
```

## Output File

Each run writes two files:

| File | Contents |
| --- | --- |
| **\<name\>.parquet** | The STAC GeoParquet catalog, ZSTD-compressed |
| **\<name\>.log** | Timestamped progress, warnings and errors for the run |

The Parquet file carries two key-value metadata entries:

| Key | Contents |
| --- | --- |
| **geo** | GeoParquet metadata, written by DuckDB. **geometry** is the primary WKB column. |
| **stac-geoparquet** | **version** (1.1.0) and a **collections** object holding the JSON of every discovered Collection, keyed by Collection id. |

The Collection JSON is kept in metadata even when a Collection's row is
skipped (see below), so no Collection information is lost. Its **rel=item**
links are left out, because at item depth each Item is already a row; this
keeps the metadata small for Collections with thousands of Items.

Each row's geometry is a Polygon built from its bbox. A bbox whose west edge is
greater than its east edge crosses the antimeridian (180°), as STAC allows. It
is written as a MultiPolygon split at 180°, so it does not wrap the wrong way
around the globe.

The file is written to a temporary name first and moved into place only when
complete, so an interrupted run never leaves a half-written output.

## Querying The Output

The output is plain GeoParquet, so DuckDB, GeoPandas, QGIS and ArcGIS Pro can
all read it. Some DuckDB examples:

List Collections and their data file:

```sql
INSTALL spatial; LOAD spatial;

SELECT id, title, assets.parquet.href AS data_href
FROM 'stac_examples/linz-collections.parquet'
ORDER BY id;
```

Namespaced Collection columns retain their original names, so quote them in
SQL:

```sql
SELECT id, "linz:region", "linz:lifecycle", "linz:slug"
FROM 'stac_examples/auckland-collections.parquet';
```

Find imagery tiles that intersect an area:

```sql
SELECT id, assets.visual.href AS cog_href
FROM 'stac_examples/auckland-central-2023-tiles.parquet'
WHERE ST_Intersects(
    geometry,
    ST_MakeEnvelope(174.75, -36.86, 174.78, -36.84)
);
```

Read the embedded Collection JSON:

```sql
SELECT decode(key) AS key, decode(value) AS value
FROM parquet_kv_metadata('stac_examples/linz-collections.parquet')
WHERE decode(key) = 'stac-geoparquet';
```

Asset column names depend on the source: **assets.parquet** for LINZ GeoParquet,
**assets.visual** for LINZ imagery, and the asset key used by each Digital Atlas
Item. Run **DESCRIBE SELECT \* FROM '\<file\>.parquet'** to see them.

### Query STAC GeoParquet Catalogs Through A DuckDB Catalog

The queries above read each STAC GeoParquet file by path. To query them by
name instead, add the folder that holds them to a DuckDB catalog with the
extractor's **--catalog-folder** option (see
[USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md#option-3-duckdb-catalog-of-an-existing-local-folder)).
This is a second, separate step; **src.run\_create\_stac** does not create a
DuckDB catalog.

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder stac_examples
```

This creates the DuckDB catalog **stac\_examples\\catalog.duckdb**, with one view
per STAC GeoParquet file. For example, **nz\_imagery\_rgbnir.parquet** becomes the
**nz\_imagery\_rgbnir** view.

The views use relative paths, so open the DuckDB catalog from its own folder
(see [Relative Paths](USER_GUIDE.md#relative-paths)):

```powershell
cd stac_examples
duckdb catalog.duckdb
```

Then query the **nz\_imagery\_rgbnir** view:

```sql
DESC nz_imagery_rgbnir;

SELECT
    "linz:geospatial_category",
    "linz:region",
    "linz:slug",
    "linz:geographic_description"
FROM nz_imagery_rgbnir
LIMIT 10;

SELECT assets.visual.href
FROM nz_imagery_rgbnir
WHERE contains(assets.visual.href, 'BQ35');

SELECT
    "linz:geospatial_category",
    "linz:region",
    "linz:slug",
    "linz:geographic_description"
FROM nz_imagery_rgbnir
WHERE "linz:region" = 'auckland';

SELECT
    "linz:geospatial_category",
    "linz:region",
    "linz:slug",
    "linz:geographic_description"
FROM nz_imagery_rgbnir
WHERE contains("linz:slug", '2024');

SELECT "linz:geographic_description"
FROM nz_imagery_rgbnir
GROUP BY "linz:geographic_description";
```

For more queries, command-line use and DuckDB shell commands, see
[README_DUCKDB_SQL.md](README_DUCKDB_SQL.md).

## Next Step: Extract The Layers

A STAC GeoParquet catalog only lists where each layer's data is. When its rows
point at GeoParquet assets, as in the LINZ GeoParquet STAC Catalog,
**src.run\_extract\_stac\_geoparquet** exports the features inside a bbox from each
selected layer:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\linz-collections.parquet `
  --overwrite

uv run python -m src.run_extract_stac_geoparquet `
  stac_examples\linz-collections.parquet `
  --export-folder exports\topo `
  --where "title IN ('airport', 'building_point')" `
  --bbox-name AUCKLAND_REGION
```

Layers stored in projected coordinates, such as NZTM2000, are skipped with a
message, because a longitude/latitude bbox cannot filter them. For every
option, see
[Extract Layers From A STAC GeoParquet Catalog](USER_GUIDE.md#extract-layers-from-a-stac-geoparquet-catalog).

## Errors, Warnings And Skipped Rows

The tool separates problems it can safely work around from ones that mean the
source is wrong.

**Logged as a warning, run continues:**

| Situation | Behaviour |
| --- | --- |
| A network error or an HTTP 408, 429 or 5xx response | The request is retried twice, then the document is skipped. |
| A Catalog, Collection or Item URL returns another HTTP error (such as 403 or 404) | That document is skipped. |
| A Catalog has already been visited | It is not visited again. |
| A Collection or Item bbox is outside CRS84 bounds (longitude -180..180, latitude -90..90), or its south is greater than its north | No row is written for it. A total is printed at the end of the run. For NZTM bboxes, rerun with **--source-proj-code EPSG:2193**. |
| Item ids are shared by more than one Collection | Reported as a count. Identify rows by **(collection, id)**. |

**Stops the run with an error:**

| Situation | Typical cause |
| --- | --- |
| **source** is not a Collection or Catalog | Pointing at an Item, or at a non-STAC JSON. |
| Invalid JSON, or JSON that is not an object | Corrupt or non-STAC file. |
| Two Collections share the same **id** | The same Collection reachable by two paths. Narrow the starting Catalog. |
| A Collection has no **extent.spatial.bbox** | Incomplete Collection. |
| An Item property has the same name as a top-level field (**id**, **geometry**, **assets**, and so on) | Non-standard Item. |
| A **collection.json** href loads as a non-Collection, or a child Catalog href loads as a non-Catalog | Mislabelled link. |
| No Collections found below the Catalog | The message gives the reason: **--href-match** or **--href-exclude** removed every starting child link (they only filter the starting Catalog's own links), the child Catalogs have no direct Collections (try **--recursive-catalogs**), or the children could not be read. |
| Output exists and **--overwrite** was not given | Add **--overwrite** or choose a new path. |
| Output is open in another application | Close it (for example in QGIS or ArcGIS Pro) and rerun. |

Check the **.log** file beside the output for the full list of what was read,
skipped and written.

## Using The Python API

Call the converter directly from Python:

```python
from src.create_parquet_stac import create_stac_geoparquet

output = create_stac_geoparquet(
    "https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json",
    "stac_examples/linz-collections.parquet",
    overwrite=True,
    catalog_depth="collection",   # or "item"
    recursive_catalogs=False,
    workers=8,
    href_match="nz_topo50_carto_text",
    source_proj_code=None,  # or "EPSG:2193" for a projected source bbox
)
print(output)
```

The function returns the output **Path** and raises **ValueError** for invalid
STAC, **FileExistsError** when the output exists without **overwrite**, and
**PermissionError** when the output is locked.

## References

STAC 1.1.0 JSON schemas:

- Catalog: https://schemas.stacspec.org/v1.1.0/catalog-spec/json-schema/catalog.json
- Collection: https://schemas.stacspec.org/v1.1.0/collection-spec/json-schema/collection.json
- Item: https://schemas.stacspec.org/v1.1.0/item-spec/json-schema/item.json

Example Catalogs used in this guide:

- LINZ GeoParquet: https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json
- LINZ imagery: https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json
- Digital Atlas: https://digital-atlas.s3.amazonaws.com/stac/public_stac/catalog.json

Related documentation:

- [README.md](README.md): project overview, setup and tests
- [USER_GUIDE.md](USER_GUIDE.md): GeoParquet layer extractor, including
  extracting layers from a STAC GeoParquet catalog
- [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md): DuckDB catalog
  options (a different kind of catalog)
