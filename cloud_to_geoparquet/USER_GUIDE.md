# User Guide

This guide covers the configuration and export options for the GeoParquet layer
extractor. Run every command from the project root (the folder that contains
`pyproject.toml`).

Two guides cover specific workflows in more depth:

- [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md): choosing
  between downloaded files, remote-only catalogs, existing local files, and
  DuckDB tables.
- [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md):
  converting a JSON STAC catalog into a STAC GeoParquet file and extracting
  layers from it.

Note: This is similar to the QGIS Plugin by Chris Holmes that supports downloading geoparquet via QGIS extent. See: https://github.com/cholmes/qgis_plugin_gpq_downloader/. See this file as a good collection of open data source: https://github.com/cholmes/qgis_plugin_gpq_downloader/blob/main/gpq_downloader/data/presets.json

Note: ArcGIS Pro addin (current OVERTURE) is also now available and supports downloading geoparquet via ArcGIS Pro extent. Also additional tools.
https://cofgisonline.maps.arcgis.com/home/item.html?id=8293d1220b7848848ce316b4fa3263b5#overview

Note: Overture also has its own download tools and library: See: https://github.com/OvertureMaps/overturemaps-py/blob/main/README.md

## Default Configuration

When no configuration options are supplied, the runner uses:

- Layer configuration: `nztopo`
- URL data path: `nztopodev`
- Layer file: `src/config/nztopo_layers.yml`
- URL file: `src/config/url_data_paths.yml`
- Layers: `airport` and `building_point`
- Export folder: `exports`
- Extents: unrestricted unless a bbox or extent is supplied

The current `nztopodev` URL is stored in `url_data_paths.yml`, rather than in
the Python source. When `GeoParquetLayer` is used directly from Python, its
default bbox is `NZ_MAINLAND`.

## Install And Run

Install the locked dependencies and view the runner options:

```powershell
uv sync
uv run python -m src.run_extract_geoparquet --help
```

Run the default export:

```powershell
uv run python -m src.run_extract_geoparquet
```

The runner writes GeoParquet files and an `extract_geoparquet.log` file under
`exports`.

Existing GeoParquet outputs are protected: the run stops with an error naming
the file. Add `--overwrite` to replace it. The new file is written to a
temporary name first, so the previous file is kept if the export fails.
`--overwrite` does not apply to `--export-format duckdb` or `--catalog-only`.

For manual runs and PyInstaller executable builds, see
[PYINSTALLER.md](PYINSTALLER.md).

## Export To DuckDB

To write layers into a DuckDB database instead, select the DuckDB format and
provide a database path:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name CHATHAM_ISLANDS `
  --export-format duckdb `
  --database-path C:\Temp\exports\nztopo.duckdb
```

This creates `airport` and `building_point` tables. Inspect the database with
the DuckDB Python API:

```powershell
uv run python -c "import duckdb; connection = duckdb.connect(r'C:\Temp\exports\nztopo.duckdb'); print(connection.execute('SHOW TABLES').fetchall())"
```

Add another layer to the same database by reusing the database path:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names coastline `
  --bbox-name CHATHAM_ISLANDS `
  --export-format duckdb `
  --database-path C:\Temp\exports\nztopo.duckdb
```

Each layer is created as a table named after the layer. If the database already
exists, new layer tables are added without removing existing tables. Exporting
a layer whose table already exists stops with an error. Geometry-type splitting
is supported only for Parquet exports.

## Create A GeoParquet Catalog

Use `--create-catalog` to export GeoParquet normally and create a
`catalog.duckdb` database in the same folder as the exported files:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name CHATHAM_ISLANDS `
  --create-catalog
```

The database contains a view for each file. Conceptually, an `airport` view is:

```sql
CREATE VIEW airport AS
SELECT *
FROM read_parquet('airport.parquet');
```

The actual catalog stores an absolute Parquet path so the view continues to
work regardless of the process working directory. Query the view and metadata
with DuckDB:

```sql
INSTALL spatial;
LOAD spatial;
SELECT * FROM airport;
SELECT * FROM datasets ORDER BY view_name;
SELECT * FROM downloads ORDER BY downloaded_at DESC;
SELECT * FROM extents ORDER BY view_name, extent_index;
```

The catalog includes:

- `datasets`: one current row per view with its layer, source URL, and file.
- `downloads`: append-only export history with file size and row count.
- `extents`: the named bounding boxes used to create each export.

The `extent_name` column retains configured names such as `NZ_MAINLAND`,
`CHATHAM_ISLANDS`, or `HAMILTON_URBAN_AREA`. Direct `--extent` values use
`EXPLICIT_EXTENT`. GeoPackage features use `<layer>_<index>`, for example
`study_areas_1`. Runs without a spatial option record one `ALL` extent of
`-180,-90,180,90`. Existing catalogs receive the column automatically the next
time they are updated; previously stored rows remain null until their view is
registered again.

If the catalog already exists, new views are added. Re-exporting an existing
view replaces its definition and current metadata while retaining its download
history. `--split-geometry-types` also registers every split output as a view.

This differs from `--export-format duckdb`, which copies rows into physical
DuckDB tables instead of retaining Parquet-backed views.

### Catalog Remote GeoParquet Without Downloading

Use `--catalog-only` when the catalog should point directly at the configured
HTTP or S3 GeoParquet source and no local Parquet export is required:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-only `
  --export-folder C:\Temp\geoparquet-catalog
```

The default command creates:

```text
C:\Temp\geoparquet-catalog\nztopodev\catalog.duckdb
```

It creates `airport` and `building_point` views using the configured remote
paths and all available rows by default. `--bbox-name`, `--extent` and
`--extent-geopackage` are optional; when one is given, its spatial filter and
any `--query` filters are retained in each view definition.

Catalog every layer in a layer configuration, with no spatial filter:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --catalog-only `
  --export-folder C:\Temp\geoparquet-catalog
```

The views read the HTTPS `nztopodev` URLs directly, and the catalog is written
to `C:\Temp\geoparquet-catalog
ztopodev\catalog.duckdb`. The `nztopodev`
subfolder is the `--url-data-path` key, so it is always added beneath
`--export-folder`.

The `datasets` table records `source_kind = 'remote'` and stores the remote
GeoParquet path. Because no local file is produced, no row is added to
`downloads`. Creating and querying the view can still make HTTP range and
metadata requests to the remote source.

Before querying remote catalog views in a new DuckDB connection, configure the
required extensions and HTTP wildcard support:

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

### Catalog Existing Local GeoParquet Files

Use `--catalog-folder` to create a catalog for GeoParquet files that already
exist locally:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\temp\topographic-data-dev-67-full
```

This creates:

```text
C:\Data\temp\topographic-data-dev-67-full\catalog.duckdb
```

Every top-level `*.parquet` file becomes a view named from its file stem. For
example:

```text
airport.parquet       -> airport
building_point.parquet -> building_point
road_line.parquet     -> road_line
```

The `datasets` table records each absolute file path with
`source_kind = 'local'`. Existing local files are not downloads, so no
`downloads` rows are added. The extent is read from the GeoParquet file-level
bbox metadata; files without that metadata fall back to calculating their
geometry extent.

Rerunning the command refreshes matching views and preserves unrelated catalog
entries. Only top-level files with a lowercase `.parquet` suffix are scanned.
Deleted files are not removed from the catalog automatically. Because views
use absolute paths, rerun the command after moving the folder.

## Select Layers

Use `--layer-names` with a comma-separated list:

```powershell
uv run python -m src.run_extract_geoparquet --layer-names airport,building_point
```

Or use `--layer-config` with a YAML file whose keys are layer names:

```powershell
uv run python -m src.run_extract_geoparquet --layer-config src/config/nztopo_layers.yml
```

The layer names and themes are defined in `src/config/nztopo_layers.yml`. Use
`--theme` with `--layer-config` to export every layer whose theme matches the
specified value:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --theme landcover `
  --bbox-name HAMILTON_URBAN_AREA
```

This selects layers such as `coastline`, `land_cover`, and `marine`, which are
configured with the `landcover` theme. Theme matching is case-sensitive.

When `--layer-names` is also provided, it supplies the source type and
`--theme` overrides that type's configured source theme. This supports source
paths where theme and type differ, such as Overture `theme=base` with
`type=land_cover`.

## Query Filters

Use `--query` to filter exported rows with a `field=value` condition. Quote
string values when needed, and repeat the option for multiple conditions:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names marine `
  --query "service='slipway'"
```

Values are read as Python literals: `'slipway'` is a string, `5` and `2.5` are
numbers, `True` and `False` are booleans, and `None` matches null values
(`IS NULL`). An unquoted value that is not a literal, such as `slipway`, is
treated as a string. Lists and other types are rejected.

## URL Data Paths

URL bases and relative data path templates are defined in
`src/config/url_data_paths.yml`:

```yaml
nztopodev:
  url: https://d1jzh93b1t1cv.cloudfront.net/data
  data_path: "{layer_name}/latest/{layer_name}.parquet"
overture:
  url: s3://overturemaps-us-west-2
  data_path: "release/{date}/theme={theme}/type={layer_name}/*"
```

The extractor combines `url` and `data_path` to form the full remote path. The
default is `nztopodev`. Select the configured source with
`--url-data-path`:

```powershell
# nztopodev
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --url-data-path nztopodev

# overture S3
uv run python -m src.run_extract_geoparquet `
  --layer-names building `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --bbox-name HAMILTON_URBAN_AREA
```

The Overture examples use the `building` layer, whose configured theme is
`buildings`, so the source path resolves to
`s3://overturemaps-us-west-2/release/2026-09-23.1/theme=buildings/type=building/*`.
Replace `2026-09-23.1` with a release available from the selected source.

Use `--url-path-config` when the URL keys are stored in another YAML file:

```powershell
uv run python -m src.run_extract_geoparquet `
  --url-path-config src/config/url_data_paths.yml `
  --url-data-path overture
```

### Extract Layers From A STAC GeoParquet Catalog

`run_extract_stac_geoparquet` reads a local or HTTPS STAC GeoParquet catalog,
selects its rows with DuckDB SQL, and exports features from each selected
GeoParquet asset. By default it:

- selects rows with `contains(id, 'latest')`;
- reads source URLs from `assets.parquet.href`;
- names each output `<title>.parquet`; and
- exports all configured New Zealand extents.

```powershell
uv run python -m src.run_extract_stac_geoparquet `
  stac_examples\topo_stac_catalog.parquet `
  --export-folder exports\topo
```

Select one layer and an explicit extent:

```powershell
uv run python -m src.run_extract_stac_geoparquet `
  stac_examples\topo_stac_catalog.parquet `
  --export-folder exports\topo `
  --where "title = 'land_cover_line' AND contains(id, 'latest')" `
  --extent 174.7,-41.4,174.9,-41.2
```

Use a named extent:

```powershell
uv run python -m src.run_extract_stac_geoparquet `
  https://example.test/topo_stac_catalog.parquet `
  --export-folder exports\topo `
  --bbox-name AUCKLAND_REGION
```

Use `--href-field` for catalogs whose GeoParquet asset is stored under another
dotted field path. For example:

```powershell
--href-field assets.data.href
```

Existing outputs are protected. Add `--overwrite` to replace the selected
layer files; the previous file is kept until the new one is complete.
`--bbox-name` adds a lowercase subfolder to `--export-folder`, as it does for
`src.run_extract_geoparquet`. Selected rows must have unique, filename-safe
titles.

The `--where` value is the SQL expression after `WHERE`. It runs against a
copy of the catalog with file and network access switched off, so it can
filter on any catalog column but cannot read files or URLs. Semicolons are
rejected, even inside quoted values. When the catalog is an HTTPS URL, its
asset hrefs must be `https://` or `s3://`; a remote catalog that points at a
local path is refused.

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

## Split Geometry Types

Some sources, including Overture and OpenStreetMap Layercake, can contain
multiple geometry types in one layer. Use `--split-geometry-types` to reload
each completed export and create one additional parquet file per type:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names buildings `
  --url-data-path openstreetmap-layerlake `
  --split-geometry-types
```

For an export named `buildings.parquet`, the additional files use names such
as `buildings_point.parquet` and `buildings_polygon.parquet`. Null geometries
are retained in `buildings_null.parquet`, and the original mixed export is not
removed.

## Named Bboxes

Named bboxes are defined in `src/config/nz_names_bboxes.yml`.

Use a named bbox from the runner:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --bbox-name CHATHAM_ISLANDS
```

When `--bbox-name` is used, output is placed in a lowercase subfolder such as
`exports/chatham_islands`.

Supported `--bbox-name` values:

| Group | Names |
| --- | --- |
| Mainland | `NZ_MAINLAND` |
| Regions | `NORTHLAND_REGION`, `AUCKLAND_REGION`, `WAIKATO_REGION`, `BAY_OF_PLENTY_REGION`, `GISBORNE_REGION`, `HAWKES_BAY_REGION`, `TARANAKI_REGION`, `MANAWATU_WHANGANUI_REGION`, `GREATER_WELLINGTON_REGION`, `WEST_COAST_REGION`, `CANTERBURY_REGION`, `OTAGO_REGION`, `SOUTHLAND_REGION`, `TASMAN_REGION`, `NELSON_REGION`, `MARLBOROUGH_REGION` |
| Offshore islands | `CHATHAM_ISLANDS`, `SNARES_ISLANDS`, `AUCKLAND_ISLANDS`, `CAMPBELL_ISLAND`, `ANTIPODES_ISLANDS`, `BOUNTY_ISLANDS`, `RAOUL_ISLAND`, `MACAULEY_CURTIS_ISLANDS` |
| Urban areas | `AUCKLAND_URBAN_AREA`, `GREATER_WELLINGTON_URBAN_AREA`, `CHRISTCHURCH_URBAN_AREA`, `KAITAIA_URBAN_AREA`, `WHANGAREI_URBAN_AREA`, `HAMILTON_URBAN_AREA`, `TAURANGA_URBAN_AREA`, `ROTORUA_URBAN_AREA`, `GISBORNE_URBAN_AREA`, `NAPIER_HASTINGS_URBAN_AREA`, `TAUPO_URBAN_AREA`, `NEW_PLYMOUTH_URBAN_AREA`, `WHANGANUI_URBAN_AREA`, `PALMERSTON_NORTH_URBAN_AREA`, `PARAPARAUMU_URBAN_AREA`, `WELLINGTON_URBAN_AREA`, `NELSON_URBAN_AREA`, `BLENHEIM_URBAN_AREA`, `GREYMOUTH_URBAN_AREA`, `TIMARU_URBAN_AREA`, `DUNEDIN_URBAN_AREA`, `QUEENSTOWN_URBAN_AREA`, `INVERCARGILL_URBAN_AREA` |

Regional bboxes are calculated from Stats NZ regional boundary data. Urban area
names follow Stats NZ Urban Area labels. These bboxes are for coarse
selection; the exact spatial test uses each feature's geometry.

When no `--bbox-name`, `--extent` or `--extent-geopackage` is given, the runner
selects all rows from each configured source. Use `--bbox-name` or `--extent`
when only one area should be selected.

Bboxes are longitude/latitude degrees. Layers stored in projected
coordinates, such as `nz_topo50_grid` in NZTM metres, cannot be filtered by
`--bbox-name`, `--extent` or `--extent-geopackage`. The runner reads the
source GeoParquet `geo` metadata bbox and skips such layers with a message,
instead of silently returning no rows; the remaining layers still run, and a
summary of skipped layers is printed at the end. Run skipped layers without a
spatial option. The check uses the coordinate values, not the declared CRS, so it
also catches files whose CRS metadata is wrong.

To add another set of named bboxes, create a file following the
`<name>_names_bboxes.yml` naming pattern in `src/config`.

## Explicit Extents

Use `--extent` when the bbox is not already named. Coordinates must be in
`west,south,east,north` order:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --extent 174.7,-41.4,174.9,-41.2
```

## GeoPackage Extents

Use `--extent-geopackage` with `--extent-layer` to run one export for every
non-null geometry in a GeoPackage layer:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --extent-geopackage C:\Temp\exports\study_areas\study_areas.gpkg `
  --extent-layer study_area
```

Both options are required together: `--extent-geopackage` is the `.gpkg`
file and `--extent-layer` is the layer inside it. The layer must have a
declared coordinate reference system. Each geometry is transformed to
EPSG:4326 and its bbox becomes the export extent. Only the bbox is used, not
the polygon outline, so features inside the bbox but outside an irregular
polygon are included. Features are numbered in read order, and numbered files
prevent them from overwriting one another, for example
`airport_1.parquet`, `airport_2.parquet`, and `airport_3.parquet`.

With `--catalog-only` or `--create-catalog`, each feature becomes its own view
(`airport_1`, `airport_2`, ...) in one `catalog.duckdb`, and its `extents` row
is named `<extent-layer>_<index>`, for example `study_area_1`.

Export the Overture land-cover layer once for each study-area feature:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names land_cover `
  --theme base `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --extent-geopackage C:\Temp\exports\study_areas\study_areas.gpkg `
  --extent-layer study_areas `
  --export-folder C:\Temp\exports\overture_land_cover
```

This writes numbered outputs such as
`C:\Temp\exports\overture_land_cover\overture\land_cover_1.parquet`.
The remote source resolves to
`release/2026-09-23.1/theme=base/type=land_cover/*`.

## Python Export API

Query one bbox:

```python
from src.extract_geoparquet_layer import GeoParquetLayer

layer = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    bbox="NZ_MAINLAND",
)
rows = layer.query_bbox()
```

Export one bbox:

```python
output_path, copy_sql = layer.export_bbox()
```

Export the configured New Zealand mainland and offshore regions:

```python
output_path, copy_sql = layer.export_new_zealand()
```

Split an existing export by geometry type:

```python
split_paths = layer.split_geometry_types(output_path)
```

Set a different output folder with `export_folder`:

```python
layer = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    export_folder="data/exports",
)
```

## Docker

Build the image:

```powershell
docker build -t geoparquet-export .
```

Run the default export with a host output folder:

```powershell
docker run --rm `
  -v "${PWD}/exports:/app/src/exports" `
  geoparquet-export
```

Pass runner options after the image name:

```powershell
docker run --rm `
  -v "${PWD}/exports:/app/src/exports" `
  geoparquet-export `
  --layer-names airport,water `
  --bbox-name CHATHAM_ISLANDS
```

## Windows WSL Containers

WSL 2.9.3 or later includes `wslc.exe`, a container CLI that does not require
Docker. Update WSL and verify the installation from PowerShell:

```powershell
wsl --update
wsl --version
wslc version
```

From the project root, build the image with `wslc`:

```powershell
wslc build -t gp-extract .
```

Run the image interactively and pass runner options:

```powershell
wslc run --rm -it gp-extract args...
```

See Microsoft's [Get started with containers on WSL](https://learn.microsoft.com/en-us/windows/wsl/tutorials/wsl-containers)
guide for installation and troubleshooting details.

## Output And Logging

Each exported layer is written below a folder named for the selected
`url_data_path`, as `<export-folder>/<url_data_path>/<layer_name>.parquet`.
The runner also logs the generated DuckDB `COPY` SQL to:

```text
<export-folder>/extract_geoparquet.log
```

Named bbox runs use a lowercase bbox subfolder below the selected export
folder. Explicit and GeoPackage extents use the export folder directly.

## Example Runs

Run one layer for the Chatham Islands using the default NZ URL configuration:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names island `
  --bbox-name CHATHAM_ISLANDS `
  --url-data-path nztopodev `
  --export-folder C:\temp\exports
```

Run all layers from the NZ layer configuration for the Chatham Islands:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --bbox-name CHATHAM_ISLANDS `
  --url-data-path nztopodev `
  --export-folder C:\temp\exports
```

Run all configured layers without a spatial filter:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --url-data-path nztopodev `
  --export-folder C:\temp\exports
```

Run the Overture buildings layer for the Hamilton urban area from S3:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names building `
  --bbox-name HAMILTON_URBAN_AREA `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --export-folder C:\temp\exports
```

The `building` layer resolves to the Overture `buildings` theme. Replace the
release date with one available from the selected Overture source.

The same example runs from Windows Command Prompt use `^` for line
continuation:

Run one layer for the Chatham Islands:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-names island ^
  --bbox-name CHATHAM_ISLANDS ^
  --url-data-path nztopodev ^
  --export-folder C:\temp\exports
```

Run all configured layers for the Chatham Islands:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-config src/config/nztopo_layers.yml ^
  --bbox-name CHATHAM_ISLANDS ^
  --url-data-path nztopodev ^
  --export-folder C:\temp\exports
```

Run all configured layers without a spatial filter:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-config src/config/nztopo_layers.yml ^
  --url-data-path nztopodev ^
  --export-folder C:\temp\exports
```

Run the Overture buildings layer for the Hamilton urban area from S3:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-names building ^
  --bbox-name HAMILTON_URBAN_AREA ^
  --url-data-path overture ^
  --release-date 2026-09-23.1 ^
  --export-folder C:\temp\exports
```

The same commands can be run from Linux or macOS shells. Bash uses `\` for
line continuation and Linux paths use `/`:

Run all configured layers for the Chatham Islands:

```bash
uv run python -m src.run_extract_geoparquet \
  --layer-config src/config/nztopo_layers.yml \
  --bbox-name CHATHAM_ISLANDS \
  --url-data-path nztopodev \
  --export-folder /tmp/geoparquet-exports
```

Run all configured layers without a spatial filter:

```bash
uv run python -m src.run_extract_geoparquet \
  --layer-config src/config/nztopo_layers.yml \
  --url-data-path nztopodev \
  --export-folder /tmp/geoparquet-exports
```

Without `--bbox-name`, `--extent`, or `--extent-geopackage`, these runs export
all rows. Use one of those options when only one area should be exported.
