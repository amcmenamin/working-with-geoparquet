# GeoParquet Layer Query

Query a remote GeoParquet 1.1 layer with DuckDB and its `spatial` extension.
The included example retrieves airport features that intersect the approximate
mainland New Zealand bounding box.

See the `USER_GUIDE.md` file for instructions / examples on running the application and under `runtime-release\README.md` on using the release executable.

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)
- Network access to the GeoParquet URL and DuckDB extension repository

## Run

```powershell
uv sync
uv run python src/extract_geoparquet_layer.py
```

## Docker

Build the image, then mount a host folder for the exported files and logs:

```powershell
docker build -t geoparquet-export .
docker run --rm -v "${PWD}/exports:/app/exports" geoparquet-export --layer-names airport --bbox-name CHATHAM_ISLANDS
```

All runner arguments can follow the image name. Run `docker run --rm
geoparquet-export --help` to view them.

On Windows with WSL containers, build the image with:

```powershell
wslc build -t gp-extract .
```

## Use As A Class

```python
from src.extract_geoparquet_layer import GeoParquetLayer

airports = GeoParquetLayer(
	"https://d1jzh93b1t1cv.cloudfront.net/data",
	"airport",
	"CHATHAM_ISLANDS",
)
rows = airports.query_bbox()
```

The constructor's `bbox` property defaults to `"NZ_MAINLAND"`. It accepts a
defined region name such as `"CHATHAM_ISLANDS"`, or an explicit tuple in
`(west, south, east, north)` order:

```python
custom_area = GeoParquetLayer(
	"https://d1jzh93b1t1cv.cloudfront.net/data",
	"airport",
	(174.7, -41.4, 174.9, -41.2),
)
rows = custom_area.query_bbox()
```

`query_bbox()` first filters the GeoParquet 1.1 `bbox` covering using overlap
comparisons, then uses `ST_Intersects` for an exact geometry test. The source
layer must provide root-level `geometry` and `bbox` columns; `bbox` must contain
`xmin`, `ymin`, `xmax`, and `ymax` fields.

## Export GeoParquet

Set `export_folder` to choose where DuckDB writes the extracted file. The output
is named `<layer_name>.parquet` and is produced by DuckDB `COPY` with Zstandard
compression.

```python
output, copy_sql = airports.export_bbox()
print(output)  # exports/airport.parquet
print(copy_sql)  # full DuckDB COPY command
```

Use `export_new_zealand()` to export all configured mainland and offshore
regions into one file.

## Export To DuckDB

Use `--export-format duckdb` with `--database-path` to write each selected
layer to a table instead of creating a GeoParquet file:

```powershell
uv run python -m src.run_extract_geoparquet `
	--layer-names airport,building_point `
	--bbox-name CHATHAM_ISLANDS `
	--export-format duckdb `
	--database-path exports\nztopo.duckdb
```

An existing database is retained and each new layer is added as a separate
table, such as `airport` or `building_point`. The export stops with an error if
the target table already exists. `--split-geometry-types` is available only
for Parquet exports.

## Create STAC GeoParquet

Create a STAC GeoParquet file from one STAC Collection JSON:

```powershell
uv run python -m src.run_create_stac `
  stac_examples\collection.json `
  stac_examples\items.parquet
```

By default, the output contains one generated row per Collection. Each row uses
the Collection spatial extent for its geometry and bbox and includes its
absolute asset hrefs. The complete Collection JSON is also stored under the
`stac-geoparquet` metadata key.

The same command accepts a top-level local or HTTP(S) Catalog. It follows each
direct child layer Catalog, reads its direct `collection.json` child, resolves
Collection asset hrefs to absolute URLs, and stores all discovered Collections
in one file:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\items.parquet `
  --overwrite
```

Deeper historical Catalog children are not traversed by default.

Use `--href-match` to keep only starting Catalog child links whose href
contains a case-insensitive substring. Repeat it to require every supplied
substring, and use repeatable `--href-exclude` values to reject hrefs
containing any excluded substring. For example, this reads only Auckland
Collections from the LINZ imagery root Catalog:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\auckland-collections.parquet `
  --href-match auckland `
  --overwrite
```

This selects 2002 West Coast RGB Collections while excluding RGB-NIR:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\west-coast-2002-rgb.parquet `
  --href-match west-coast `
  --href-match 2002 `
  --href-exclude rgbnir `
  --overwrite
```

The filter applies only to the starting Catalog. After a child link matches,
normal traversal continues inside that Catalog, including nested links such as
`year=2026/catalog.json` when `--recursive-catalogs` is used.

For example, this selects the Airport branch from the LINZ Topographic root,
processes its direct `latest/collection.json`, and then follows its nested
Catalogs:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\airport.parquet `
  --href-match airport `
  --recursive-catalogs `
  --workers 8 `
  --overwrite
```

### Full Recursive LINZ Example

Add `--recursive-catalogs` to process each Catalog's direct Collections first
and then follow its child Catalog links recursively. This complete example
starts at the LINZ root Catalog, writes Collection-derived rows, and replaces
an existing output:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\all-collections.parquet `
  --catalog-depth collection `
  --recursive-catalogs `
  --overwrite
```

For an `airport` branch, traversal follows this structure:

```text
data/catalog.json
└── airport/catalog.json
    ├── latest/collection.json
    │   └── airport.parquet
    └── commit_prefix=a/catalog.json
        └── commit=a30006782f863ae93a19e1f78adffa30c89f6e8f/collection.json
            └── airport.parquet
```

The direct `latest/collection.json` is processed before the
`commit_prefix=a/catalog.json` branch, even if the Catalog links appear in a
different order. The same Collection-first ordering is applied at every nested
Catalog level.

Recursive traversal retains the existing duplicate Collection ID check and
stops if two locations publish the same ID. Catalogs or Collections that
return an HTTP error are skipped with an explicit warning; malformed accessible
STAC documents still stop the export. Starting at a large root Catalog may
issue many HTTP requests and include both current and historical Collections.
Rows with coordinates outside CRS84 bounds are skipped and reported because
they cannot be written as valid STAC GeoParquet geometry without a reliable
source CRS. Their Collection JSON remains available in file metadata.
Progress is printed while each layer Catalog and Collection is processed. The
same messages are written beside the output using its filename stem, such as
`stac_examples\items.log` for `stac_examples\items.parquet`.

### Parallel JSON Loading

JSON loading is serial by default. Use `--workers` to opt into bounded parallel
loading of independent Collection and Item documents:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/auckland/auckland-central_2023_0.06m/rgb/2193/collection.json `
  stac_examples\auckland-central-items.parquet `
  --catalog-depth item `
  --workers 8 `
  --overwrite
```

Each worker uses its own DuckDB connection. Results are merged in source-link
order so output ordering and duplicate Collection checks remain deterministic.
Start with a conservative value such as `4` or `8`; high values may trigger
remote HTTP throttling. `--workers 1` retains serial behavior.

### Choose Collection Or Item Assets

The existing `--catalog-depth` option controls where output assets come from:

| Asset behavior | Option | Output |
| --- | --- | --- |
| Process Collection assets (`true`) | `--catalog-depth collection` | One generated row per Collection, using its `assets` object |
| Process Collection assets (`false`) | `--catalog-depth item` | Follow every Collection `rel=item` link and write one row per Item, using the Item's `assets` object |

`collection` is the default.

For the LINZ GeoParquet Catalog, process assets such as
`assets.parquet.href` directly from each Collection:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  stac_examples\linz-collections.parquet `
  --catalog-depth collection `
  --overwrite
```

For the Digital Atlas Catalog, follow each Collection's `rel=item` links and
process GeoParquet assets from the linked Item JSON documents:

```powershell
uv run python -m src.run_create_stac `
  https://digital-atlas.s3.amazonaws.com/stac/public_stac/boundary_catalog/catalog.json `
  stac_examples\digital-atlas-items.parquet `
  --catalog-depth item `
  --overwrite
```

Item properties such as `proj:epsg`, timestamps, and table metadata are
flattened to top-level Parquet columns. Relative Item asset hrefs are resolved
against the Item JSON location; already absolute HTTPS and S3 hrefs are
retained.

At Item depth, add `--inherit-collection-fields` to copy every namespaced
Collection field plus `gsd`, `created`, and `updated` into each Item row. If an
Item provides the same property, the Item value takes precedence.

At Collection depth, provider-specific namespaced attributes are also flattened
to top-level Parquet columns while preserving their names. For example,
`linz:lifecycle`, `linz:region`, and `linz:slug` become queryable columns.
Quote names containing a colon in SQL, such as `"linz:region"`.

Use `--overwrite` to delete and replace an existing output file. Without that
option, the existing file is retained and a clear message is printed and
written to the sibling log. If another application has the output open, the
command reports that the file is in use without printing a Python traceback.

## Create A Local GeoParquet Catalog

Use `--create-catalog` to keep the normal GeoParquet exports and create a
`catalog.duckdb` beside them. Each exported file is registered as a DuckDB view
that reads the Parquet file:

```powershell
uv run python -m src.run_extract_geoparquet `
	--layer-names airport,building_point `
	--bbox-name CHATHAM_ISLANDS `
	--create-catalog
```

The resulting folder contains the Parquet files and catalog:

```text
catalog.duckdb
airport.parquet
building_point.parquet
```

The catalog contains `airport` and `building_point` views plus metadata tables:

- `datasets`: current view, layer, source URL, and local Parquet path.
- `downloads`: append-only export time, file size, and row count history.
- `extents`: named bounding boxes associated with each view.

Configured bboxes retain names such as `NZ_MAINLAND` or
`HAMILTON_URBAN_AREA`. Direct `--extent` values use `EXPLICIT_EXTENT`, and
GeoPackage features use `<layer>_<index>`. Existing catalogs are migrated with
the new `extent_name` column when next updated.

Rerunning an export replaces its view definition and current metadata while
adding another `downloads` row. Existing unrelated views remain in the
database. When `--split-geometry-types` is also supplied, each split Parquet
file is registered as another view.

Catalog mode differs from `--export-format duckdb`: catalog mode retains
Parquet files and creates views over them, while DuckDB export copies the data
into physical database tables.

### Remote Catalog Without Downloads

Use `--catalog-only` to create `catalog.duckdb` without writing local Parquet
files. Each view reads the configured remote GeoParquet source and retains the
requested bbox and `--query` filters:

```powershell
uv run python -m src.run_extract_geoparquet `
	--catalog-only `
	--export-folder C:\Temp\geoparquet-catalog
```

With the default source, the database is created at
`C:\Temp\geoparquet-catalog\nztopodev\catalog.duckdb`. Its `datasets` rows use
`source_kind = 'remote'` and store the remote path. No `downloads` rows or
local Parquet files are created.

Remote views require network access. Load DuckDB HTTPFS and Spatial before
querying them:

```sql
INSTALL httpfs;
LOAD httpfs;
INSTALL spatial;
LOAD spatial;
SET allow_asterisks_in_http_paths = true;
SELECT * FROM airport;
```

`--catalog-only` cannot be combined with `--create-catalog`,
`--split-geometry-types`, or `--export-format duckdb`.

### Catalog An Existing Local Folder

Use `--catalog-folder` to scan the top-level `*.parquet` files in an existing
folder and create only `catalog.duckdb` in that folder. For example, given:

```text
C:\Data\geoparquet
├── airport.parquet
├── building.parquet
└── road.parquet
```

Run:

```powershell
uv run python -m src.run_extract_geoparquet `
	--catalog-folder C:\Data\geoparquet
```

The resulting folder is:

```text
C:\Data\geoparquet
├── catalog.duckdb
├── airport.parquet
├── building.parquet
└── road.parquet
```

This mode does not download, export, copy, or replace the Parquet files.
Each file stem becomes its view name, such as `airport.parquet` becoming
`airport`. Existing view definitions are refreshed and unrelated catalog views
remain. Local files use `source_kind = 'local'` and do not add `downloads`
rows.

The catalog derives each extent from the GeoParquet file-level bbox metadata.
If that bbox is absent, it calculates the geometry extent. Views store absolute
file paths, so moving the folder requires rerunning the command. Only
top-level files with the lowercase `.parquet` suffix are scanned; files removed
from the folder are not automatically removed from an existing catalog.

## Runner

Run the default airport and building-point exports for all configured New
Zealand regions:

```powershell
uv run python -m src.run_extract_geoparquet
```

Use `--help` to view the available options. Layer names are positional; use
`--bbox-name` for a named region or `--extent` for four explicit coordinates:

```powershell
uv run python -m src.run_extract_geoparquet --help
uv run python -m src.run_extract_geoparquet --layer-names airport --bbox-name CHATHAM_ISLANDS
uv run python -m src.run_extract_geoparquet --layer-names airport,building_point
uv run python -m src.run_extract_geoparquet --layer-names building_point --extent 174.7,-41.4,174.9,-41.2
uv run python -m src.run_extract_geoparquet --layer-names building_point --extent-geopackage C:\Temp\exports\study_areas\study_areas.gpkg --extent-layer study_area
uv run python -m src.run_extract_geoparquet --layer-config src/config/nztopo_layers.yml --export-folder data/exports
uv run python -m src.run_extract_geoparquet --layer-config src/config/nztopo_layers.yml --theme landcover
uv run python -m src.run_extract_geoparquet --layer-names land_cover --theme base --url-data-path overture --release-date 2026-09-23.1 --extent-geopackage C:\Temp\exports\study_areas\study_areas.gpkg --extent-layer study_areas
uv run python -m src.run_extract_geoparquet --layer-names buildings --url-data-path openstreetmap-layerlake --split-geometry-types
```

### Forest Typology Catalog

Export the Forest Typology STAC items that intersect `NZ_MAINLAND` from the
Source Cooperative catalog:

```powershell
uv run python -m src.run_extract_geoparquet `
	--layer-names items `
	--url-data-path forest-typology-catalogs-source_coop `
	--bbox-name NZ_MAINLAND `
	--export-folder exports
```

This reads
`https://data.source.coop/epoch/forest-typology-2020/v2_beta/items.parquet`
and writes
`exports/nz_mainland/forest-typology-catalogs-source_coop/items.parquet`.

Without `--layer-names`, `--theme` selects every configured layer whose theme
matches the supplied value. With `--layer-names`, it overrides the source theme
for those explicit layer types. For example, `--layer-names land_cover --theme
base` reads Overture's `theme=base/type=land_cover` path.

`--split-geometry-types` reloads each completed export and writes an additional
file for every geometry type. For example, `buildings.parquet` can produce
`buildings_point.parquet` and `buildings_polygon.parquet`. Rows with a null
geometry are written to `buildings_null.parquet`. The original mixed file is
retained.

### Overture Sources

The URL configuration keeps the remote base in `url` and the relative source
template in `data_path`. The extractor combines them into the full remote
path. Overture templates also use the layer theme from `nztopo_layers.yml`
and require a release date.

For example, extract Overture buildings intersecting the Hamilton urban area
from the Overture S3 source:

```powershell
# Overture S3
uv run python -m src.run_extract_geoparquet `
	--layer-names building `
	--url-data-path overture `
	--release-date 2024-08-20.0 `
	--bbox-name HAMILTON_URBAN_AREA

```

The resulting source path for the S3 example is
`s3://overturemaps-us-west-2/release/2024-08-20.0/theme=buildings/type=building/*`.
Use a release date present in the selected Overture source.

Supported `--bbox-name` values:

```text
NZ_MAINLAND
NORTHLAND_REGION
AUCKLAND_REGION
WAIKATO_REGION
BAY_OF_PLENTY_REGION
GISBORNE_REGION
HAWKES_BAY_REGION
TARANAKI_REGION
MANAWATU_WHANGANUI_REGION
GREATER_WELLINGTON_REGION
WEST_COAST_REGION
CANTERBURY_REGION
OTAGO_REGION
SOUTHLAND_REGION
TASMAN_REGION
NELSON_REGION
MARLBOROUGH_REGION
CHATHAM_ISLANDS
SNARES_ISLANDS
AUCKLAND_ISLANDS
CAMPBELL_ISLAND
ANTIPODES_ISLANDS
BOUNTY_ISLANDS
RAOUL_ISLAND
MACAULEY_CURTIS_ISLANDS
AUCKLAND_URBAN_AREA
GREATER_WELLINGTON_URBAN_AREA
CHRISTCHURCH_URBAN_AREA
KAITAIA_URBAN_AREA
WHANGAREI_URBAN_AREA
HAMILTON_URBAN_AREA
TAURANGA_URBAN_AREA
ROTORUA_URBAN_AREA
GISBORNE_URBAN_AREA
NAPIER_HASTINGS_URBAN_AREA
TAUPO_URBAN_AREA
NEW_PLYMOUTH_URBAN_AREA
WHANGANUI_URBAN_AREA
PALMERSTON_NORTH_URBAN_AREA
PARAPARAUMU_URBAN_AREA
WELLINGTON_URBAN_AREA
NELSON_URBAN_AREA
BLENHEIM_URBAN_AREA
GREYMOUTH_URBAN_AREA
TIMARU_URBAN_AREA
DUNEDIN_URBAN_AREA
QUEENSTOWN_URBAN_AREA
INVERCARGILL_URBAN_AREA
```

`--extent-geopackage` reads every non-null geometry in the selected
`--extent-layer`, transforms it from the GeoPackage layer's declared CRS to
EPSG:4326, and runs one export using each geometry's bbox. Outputs are numbered
per feature, such as `building_point_1.parquet` and
`building_point_2.parquet`.

Without `--bbox-name`, `--extent`, or `--extent-geopackage`, the runner
preserves the default all-regions New Zealand export. Each run logs its `COPY` SQL to
`<export-folder>/extract_geoparquet.log`.

When `--bbox-name` is used, the runner appends its lowercase name to the export
folder. For example, `--export-folder exports --bbox-name CHATHAM_ISLANDS` writes to
`exports/chatham_islands/`.

Regional bboxes are calculated from NZ Stats regional boundary data. City names
align with Stats NZ Urban Area labels; their mapped bboxes are intended for
coarse extraction, while the GeoParquet geometry predicate performs the exact
spatial test.

`query_new_zealand()` uses the class's `NZ_BBOXES` set. It includes the
mainland extent plus Chatham, Snares, Auckland, Campbell, Antipodes, Bounty,
and Kermadec Islands (Raoul, Macauley, and Curtis). Separate bboxes avoid
turning the widely dispersed islands into one large ocean-sized query area.
