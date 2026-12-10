# User Guide

This guide covers the configuration and export options for the GeoParquet layer
extractor. Run every command from the project root (the folder that contains
**pyproject.toml**).

Two guides cover specific workflows in more depth:

- [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md): DuckDB
  catalogs made by this extractor, choosing between downloaded files, remote
  views, existing local files, and DuckDB tables.
- [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md):
  converting a STAC Catalog (JSON) into a STAC GeoParquet catalog with
  **src.run\_create\_stac**.

In this guide, **DuckDB catalog** means the **.duckdb** database of views that
this extractor creates, and **STAC GeoParquet catalog** means the **.parquet**
index that **src.run\_create\_stac** creates. See
[Two Kinds Of Catalog](README.md#two-kinds-of-catalog).

Note: This is similar to the QGIS Plugin by Chris Holmes that supports downloading geoparquet via QGIS extent. See: https://github.com/cholmes/qgis_plugin_gpq_downloader/. See this file as a good collection of open data source: https://github.com/cholmes/qgis_plugin_gpq_downloader/blob/main/gpq_downloader/data/presets.json

Note: ArcGIS Pro addin (current OVERTURE) is also now available and supports downloading geoparquet via ArcGIS Pro extent. Also additional tools.
https://cofgisonline.maps.arcgis.com/home/item.html?id=8293d1220b7848848ce316b4fa3263b5#overview

Note: Overture also has its own download tools and library: See: https://github.com/OvertureMaps/overturemaps-py/blob/main/README.md

## Default Configuration

When no configuration options are supplied, the runner uses:

- Layer configuration: **nztopo**
- URL data path: **nztopo**
- Layer file: **src/config/nztopo\_layers.yml**
- URL file: **src/config/url\_data\_paths.yml**
- Layers: **airport** and **building\_point**
- Export folder: **exports**
- Extents: unrestricted unless a bbox or extent is supplied

The current **nztopo** URL is stored in **url\_data\_paths.yml**, rather than in
the Python source. When **GeoParquetLayer** is used directly from Python, its
default bbox is **NZ\_MAINLAND**.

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

The runner writes GeoParquet files and an **extract\_geoparquet.log** file under
**exports**.

Existing GeoParquet outputs are protected: the run stops with an error naming
the file. Add **--overwrite** to replace it. The new file is written to a
temporary name first, so the previous file is kept if the export fails.
**--overwrite** does not apply to **--export-format duckdb** or **--catalog-only**.

If DuckDB cannot read or query one configured remote layer, the runner prints
and logs the error, continues with the remaining layers, and prints a failure
list at the end. The process exits with status 1 when any layer failed.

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

This creates **airport** and **building\_point** tables. Inspect the database with
the DuckDB Python API:

```powershell
uv run python -c "import duckdb; connection = duckdb.connect(r'C:\data\exports\nztopo.duckdb'); print(connection.execute('SHOW TABLES').fetchall())"
```

Add another layer to the same database by reusing the database path:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names coastline `
  --bbox-name CHATHAM_ISLANDS `
  --export-format duckdb `
  --database-path C:\data\exports\nztopo.duckdb
```

Each layer is created as a table named after the layer. If the database already
exists, new layer tables are added without removing existing tables. Exporting
a layer whose table already exists stops with an error. Geometry-type splitting
is supported only for Parquet exports.

## Create A DuckDB Catalog

Use **--create-catalog** to export GeoParquet normally and create a DuckDB
catalog, a **catalog.duckdb** database of views, in the same folder as the
exported files:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name CHATHAM_ISLANDS `
  --create-catalog
```

The database contains a view for each file. Conceptually, an **airport** view is:

```sql
CREATE VIEW airport AS
SELECT *
FROM read_parquet('airport.parquet');
```

By default the catalog stores an absolute Parquet path, so the view works
whichever folder DuckDB is started from, but breaks if the files are moved.

Add **--use-relative-paths** to store only the file name, as in the example
above. The catalog can then be moved or copied together with its Parquet
files, but DuckDB must be started from the catalog's folder (see
[Relative Paths](#relative-paths)). This applies only to files written in
the same folder as the catalog.

Query the view and metadata with DuckDB:

```sql
INSTALL spatial;
LOAD spatial;
SELECT * FROM airport;
SELECT * FROM datasets ORDER BY view_name;
SELECT * FROM downloads ORDER BY downloaded_at DESC;
SELECT * FROM extents ORDER BY view_name, extent_index;
```

The catalog includes:

- **datasets**: one current row per view with its layer, source URL, and file.
- **downloads**: append-only export history with file size and row count.
- **extents**: the named bounding boxes used to create each export.

The **extent\_name** column retains configured names such as **NZ\_MAINLAND**,
**CHATHAM\_ISLANDS**, or **HAMILTON\_URBAN\_AREA**. Direct **--extent** values use
**EXPLICIT\_EXTENT**. GeoPackage features use **\<layer\>\_\<index\>**, for example
**study\_areas\_1**. Runs without a spatial option record one **ALL** extent of
**-180,-90,180,90**. Existing catalogs receive the column automatically the next
time they are updated; previously stored rows remain null until their view is
registered again.

If the catalog already exists, new views are added. Re-exporting an existing
view replaces its definition and current metadata while retaining its download
history. **--split-geometry-types** also registers every split output as a view.

This differs from **--export-format duckdb**, which copies rows into physical
DuckDB tables instead of retaining Parquet-backed views.

### DuckDB Catalog Of Remote GeoParquet (No Downloads)

Use **--catalog-only** when the DuckDB catalog should point directly at the configured
HTTP or S3 GeoParquet source and no local Parquet export is required:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-only `
  --export-folder C:\data\geoparquet-catalog
```

The default command creates:

```text
C:\data\geoparquet-catalog\nztopo\catalog.duckdb
```

It creates **airport** and **building\_point** views using the configured remote
paths and all available rows by default. **--bbox-name**, **--extent** and
**--extent-geopackage** are optional; when one is given, its spatial filter and
any **--query** filters are retained in each view definition.

Catalog every layer in a layer configuration, with no spatial filter:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --catalog-only `
  --export-folder C:\data\geoparquet-catalog
```

The views read the HTTPS **nztopo** URLs directly, and the catalog is
written to **C:\\data\\geoparquet-catalog\\nztopo\\catalog.duckdb**. The
**nztopo** subfolder is the **--url-data-path** key, so it is always added
beneath **--export-folder**.

The **datasets** table records **source\_kind = 'remote'** and stores the remote
GeoParquet path. Because no local file is produced, no row is added to
**downloads**. Creating and querying the view can still make HTTP range and
metadata requests to the remote source.

Before querying the remote views of a DuckDB catalog in a new DuckDB connection, configure the
required extensions and HTTP wildcard support:

```sql
INSTALL httpfs;
LOAD httpfs;
INSTALL spatial;
LOAD spatial;
SET allow_asterisks_in_http_paths = true;

SELECT * FROM airport;
```

**--catalog-only** cannot be combined with **--create-catalog**,
**--split-geometry-types**, or **--export-format duckdb**.

### DuckDB Catalog Of Existing Local GeoParquet Files

Use **--catalog-folder** to create a DuckDB catalog for GeoParquet files that
already exist locally:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\export
```

This creates:

```text
C:\Data\export\catalog.duckdb
```

Every top-level **\*.parquet** file becomes a view named from its file stem. For
example:

```text
airport.parquet       -> airport
building_point.parquet -> building_point
road_line.parquet     -> road_line
```

Views use relative paths: each view reads its file by name only, for example
**read\_parquet('airport.parquet')**. **--catalog-folder** always works this way, so
**--use-relative-paths** is not needed. See [Relative Paths](#relative-paths)
for how to open the catalog.

The **datasets** table still records each absolute file path, with
**source\_kind = 'local'**. Existing local files are not downloads, so no
**downloads** rows are added. The extent is read from the GeoParquet file-level
bbox metadata; files without that metadata fall back to calculating their
geometry extent.

Rerunning the command refreshes matching views and preserves unrelated catalog
entries. Only top-level files with a lowercase **.parquet** suffix are scanned.
Deleted files are not removed from the catalog automatically. The views keep
working if you move or copy the whole folder, but the paths in the **datasets**
table then point to the old location; rerun with **--overwrite** to refresh
them.

### Relative Paths

DuckDB resolves a relative path against the folder it was started from, not
the folder that holds the catalog. Open a catalog with relative paths from its
own folder:

```powershell
cd C:\Data\toposource\nz_latest
duckdb nz_topographic_data.duckdb
```

Started from another folder, **duckdb C:\\Data\\toposource\\nz\_latest\\nz\_topographic\_data.duckdb**
opens the catalog, but querying a view fails with a "No files found" error. The
same applies to Python, QGIS and other tools: set the working directory to the
catalog's folder first.

### Name The DuckDB Catalog File

The DuckDB catalog is called **catalog.duckdb** unless you give **--catalog-name**. It
works with **--catalog-folder**, **--create-catalog** and **--catalog-only**:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\toposource\nz_latest `
  --catalog-name nz_topographic_data.duckdb `
  --overwrite
```

This creates **C:\\Data\\toposource\\nz\_latest\\nz\_topographic\_data.duckdb**.

- Give a file name only, not a path. The catalog is always written in the
  folder that holds the GeoParquet files, so its relative view paths still
  work.
- **.duckdb** is added when the name has no extension: **--catalog-name
  nz\_topographic\_data** gives **nz\_topographic\_data.duckdb**.
- **--overwrite** deletes and rebuilds the catalog with this name; other
  **.duckdb** files in the folder are left alone.

## Select Layers

Use **--layer-names** with a comma-separated list:

```powershell
uv run python -m src.run_extract_geoparquet --layer-names airport,building_point
```

Or use **--layer-config** with a YAML file whose keys are layer names:

```powershell
uv run python -m src.run_extract_geoparquet --layer-config src/config/nztopo_layers.yml
```

The layer names and themes are defined in **src/config/nztopo\_layers.yml**. Use
**--theme** with **--layer-config** to export every layer whose theme matches the
specified value:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --theme landcover `
  --bbox-name HAMILTON_URBAN_AREA
```

This selects layers such as **coastline**, **land\_cover**, and **marine**, which are
configured with the **landcover** theme. Theme matching is case-sensitive.

When **--layer-names** is also provided, it supplies the source type and
**--theme** overrides that type's configured source theme. This supports source
paths where theme and type differ, such as Overture **theme=base** with
**type=land\_cover**.

## Query Filters

Use **--query** to filter exported rows with a **field=value** condition. Quote
string values when needed, and repeat the option for multiple conditions:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names marine `
  --query "service='slipway'"
```

Values are read as Python literals: **'slipway'** is a string, **5** and **2.5** are
numbers, **True** and **False** are booleans, and **None** matches null values
(**IS NULL**). An unquoted value that is not a literal, such as **slipway**, is
treated as a string. Lists and other types are rejected.

Column names that contain characters such as **:**, like the STAC fields
**forty:cell** or **linz:region**, can be given as they are or in double
quotes. The tool quotes them in the SQL. For example, to keep one MGRS cell
and year of the Forest Typology STAC items:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names items `
  --url-data-path forest-typology-catalogs-source_coop `
  --query forty:cell=59G `
  --query year=2025 `
  --export-folder exports
```

Windows PowerShell 5.1 removes double quotes inside an argument, so
**--query '"forty:cell"=59G'** reaches the tool as **forty:cell=59G**; both
forms work. **--query** tests equality only; for other conditions, such as
**contains()**, use DuckDB directly.

## URL Data Paths

URL bases and relative data path templates are defined in
**src/config/url\_data\_paths.yml**:

```yaml
nztopo:
  url: https://d1jzh93b1t1cv.cloudfront.net/data
  data_path: "{layer_name}/latest/{layer_name}.parquet"
overture:
  url: s3://overturemaps-us-west-2
  data_path: "release/{date}/theme={theme}/type={layer_name}/*"
```

The extractor combines **url** and **data\_path** to form the full remote path. The
default is **nztopo**. Select the configured source with
**--url-data-path**:

```powershell
# nztopo
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --url-data-path nztopo

# overture S3
uv run python -m src.run_extract_geoparquet `
  --layer-names building `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --bbox-name HAMILTON_URBAN_AREA
```

The Overture examples use the **building** layer, whose configured theme is
**buildings**, so the source path resolves to
**s3://overturemaps-us-west-2/release/2026-09-23.1/theme=buildings/type=building/\***.
Replace **2026-09-23.1** with a release available from the selected source.

Use **--url-path-config** when the URL keys are stored in another YAML file:

```powershell
uv run python -m src.run_extract_geoparquet `
  --url-path-config src/config/url_data_paths.yml `
  --url-data-path overture
```

### Forest Typology STAC Items

Export the Forest Typology STAC items that intersect **NZ\_MAINLAND** from the
Source Cooperative STAC GeoParquet file (**items.parquet**):

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names items `
  --url-data-path forest-typology-catalogs-source_coop `
  --bbox-name NZ_MAINLAND `
  --export-folder exports
```

This reads
**https://data.source.coop/epoch/forest-typology-2020/v2\_beta/items.parquet**
and writes
**exports/nz\_mainland/forest-typology-catalogs-source\_coop/items.parquet**.

## Extract Layers From A STAC GeoParquet Catalog

**src.run\_extract\_stac\_geoparquet** is the second step after
**src.run\_create\_stac**:

```text
STAC Catalog (JSON) ─► src.run_create_stac ─► STAC GeoParquet catalog (.parquet)
                                               └─► src.run_extract_stac_geoparquet ─► GeoParquet layer files
```

It reads a local or HTTPS STAC GeoParquet catalog (the **.parquet** file made by
**src.run\_create\_stac**, not a DuckDB catalog), selects rows with a DuckDB
**WHERE** expression, and exports the features inside a bbox from each selected
row's GeoParquet asset. Instead of the layer and URL configuration used by
**src.run\_extract\_geoparquet**, the layers and their URLs come from the STAC
GeoParquet catalog.

### Options

```text
run_extract_stac_geoparquet catalog --export-folder FOLDER
                            [--where SQL] [--href-field FIELD]
                            [--bbox-name NAME | --extent WEST,SOUTH,EAST,NORTH]
                            [--geoparquet-version {1.0,1.1,2.0}]
                            [--antimeridian-bbox] [--overwrite]
```

| Argument | Description |
| --- | --- |
| **catalog** | Local path or HTTPS URL of the STAC GeoParquet catalog. |
| **--export-folder FOLDER** | Required. Folder for the exported layers and the log. |
| **--where SQL** | DuckDB expression that selects catalog rows. Default: **contains(id, 'latest')**. |
| **--href-field FIELD** | Dotted path of the column that holds each layer's GeoParquet URL. Default: **assets.parquet.href**. |
| **--bbox-name NAME** | Export one named extent (see [Named Bboxes](#named-bboxes)). Adds a lowercase subfolder, as **src.run\_extract\_geoparquet** does. |
| **--extent WEST,SOUTH,EAST,NORTH** | Export one explicit CRS84 extent. |
| **--geoparquet-version** | GeoParquet version to write. Default: **1.1**. See [GeoParquet Version](#geoparquet-version). |
| **--antimeridian-bbox** | Write a **west \> east** file bbox for data that wraps 180°. See [Antimeridian Bbox](#antimeridian-bbox). |
| **--overwrite** | Replace existing outputs. Each file is replaced only once its new export is complete. |

Without **--bbox-name** or **--extent**, every layer is exported for all the
configured New Zealand extents (the mainland and outlying islands) in one
file. There is no option to export without a bbox, and no **--extent-geopackage**.

### Examples

Export every **latest** layer for all New Zealand extents:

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

Use a named extent with a remote STAC GeoParquet catalog:

```powershell
uv run python -m src.run_extract_stac_geoparquet `
  https://example.test/topo_stac_catalog.parquet `
  --export-folder exports\topo `
  --bbox-name AUCKLAND_REGION
```

Use **--href-field** when the GeoParquet asset has another name, for example
**--href-field assets.data.href**. Run **DESC SELECT \* FROM '\<catalog\>.parquet'**
in DuckDB to see the asset names.

### Selecting Rows With **--where**

The **--where** value is the SQL expression after **WHERE**, and can use any
column of the STAC GeoParquet catalog, such as **id**, **title** or
**"linz:geospatial\_category"**. Check a selection first by running it in DuckDB:

```sql
SELECT id, title
FROM 'stac_examples/topo_stac_catalog.parquet'
WHERE contains(id, 'latest');
```

The expression runs against a copy of the catalog with file and network
access switched off, so it can filter rows but cannot read files or URLs.
Semicolons are rejected, even inside quoted values. A query that selects no
rows stops the run with an error.

Each selected row must have an **id**, a value in the **--href-field** column, and
a **title** that is a safe file name (letters, digits, **.**, **\_** and **-**).
Titles must be unique, because each becomes the output file name.

When the catalog is an HTTPS URL, its asset hrefs must be **https://** or
**s3://**; a remote STAC GeoParquet catalog that points at a local path is
refused.

### Output And Log

Outputs are written directly into the export folder, named from each row's
**title**, with no URL data path subfolder:

```text
exports\topo\
├── airport.parquet
├── land_cover_line.parquet
└── extract_stac_geoparquet.log
```

With **--bbox-name AUCKLAND\_REGION**, they go in **exports\\topo\\auckland\_region\\**
instead. The log records the catalog, the **WHERE** expression, each exported
layer with its source URL, the **COPY** SQL, and any skipped layers.

Existing outputs are protected: the run stops at the first output that already
exists unless **--overwrite** is given.

### Projected Layers Are Skipped

Bboxes are longitude/latitude degrees, so they match no rows in a layer stored
in projected coordinates such as NZTM2000 (EPSG:2193). Before exporting, the
tool reads each source's GeoParquet bbox. A projected layer is skipped with a
message, and the run continues with the other layers:

```text
Skipped nztopo50_grid: its source uses projected coordinates, so a longitude/latitude bbox would match no rows (https://.../nztopo50_grid.parquet)
Skipped 1 projected layer(s) that cannot use a bbox filter: nztopo50_grid. ...
```

Because this tool always applies a bbox, it cannot export these layers.
Export them with **src.run\_extract\_geoparquet** without a spatial option, or
download the source file directly. To find them in advance, query the
projection of each asset (see
[README_DUCKDB_SQL.md](README_DUCKDB_SQL.md#find-each-layers-projection-epsg-code)).

### Add The Outputs To A DuckDB Catalog

This tool does not create a DuckDB catalog. To query the exported layers as
views, run **src.run\_extract\_geoparquet** with **--catalog-folder** on the output
folder afterwards (see
[DuckDB Catalog Of Existing Local GeoParquet Files](#duckdb-catalog-of-existing-local-geoparquet-files)):

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder exports\topo `
  --catalog-name topo_layers.duckdb
```

## Split Geometry Types

Some sources, including Overture and OpenStreetMap Layercake, can contain
multiple geometry types in one layer. Use **--split-geometry-types** to reload
each completed export and create one additional parquet file per type:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names buildings `
  --url-data-path openstreetmap-layerlake `
  --split-geometry-types
```

For an export named **buildings.parquet**, the additional files use names such
as **buildings\_point.parquet** and **buildings\_polygon.parquet**. Null geometries
are retained in **buildings\_null.parquet**, and the original mixed export is not
removed.

## GeoParquet Version

Use **--geoparquet-version** to choose the GeoParquet metadata written with each
export. The default is **1.1**.

| Value | Output | Notes |
| --- | --- | --- |
| **1.0** | DuckDB's own GeoParquet 1.0.0 output | The **bbox** column is written but not declared, so only readers that know its name can use it. |
| **1.1** (default) | GeoParquet 1.1.0 | DuckDB's 1.0.0 output with the **bbox** column declared as a **covering**, and **orientation** and **edges** copied from the source. Readers such as GDAL/QGIS and GeoPandas can use the covering to skip row groups. |
| **2.0** | GeoParquet 2.0.0 | DuckDB's **GEOPARQUET\_VERSION 'V2'** writer. The CRS and a bbox per row group are stored in the native Parquet **GEOMETRY** type. The **bbox** column is still written, so 1.x readers can use it. |

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names road_line `
  --geoparquet-version 2.0
```

DuckDB cannot write GeoParquet 1.1 directly. For **1.1**, each export is
written by DuckDB and then copied once locally with the upgraded **geo**
metadata; geometries and other columns are unchanged. This adds a local write
per file, which is noticeable only for very large layers such as **contour**.
Use **1.0** to skip it. Support for GeoParquet 2.0 and the native Parquet
**GEOMETRY** type is newer, so test **2.0** output in the tools that will read it.

The option applies to GeoParquet exports and **--split-geometry-types** files.
It cannot be combined with **--export-format duckdb**, **--catalog-only** or
**--catalog-folder**. **src.run\_extract\_stac\_geoparquet** accepts the same option.

## Antimeridian Bbox

Layers that include the Chatham Islands (about -176.5 degrees) and mainland
New Zealand (about 166 to 178.5 degrees) get a GeoParquet **geo** bbox such as
**-176.82,-46.91,178.54,-34.42**. Read west to east, that spans about 355
degrees of longitude, so readers treat the file as covering almost the whole
world.

Add **--antimeridian-bbox** to write the bbox as **west \> east**, which crosses
180 degrees and spans only the data:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --antimeridian-bbox
```

```text
Exported airport to exports\nztopo\airport.parquet
Wrote antimeridian bbox for airport: 167.6368324,-46.90131874,-176.4462348,-35.06312295
```

Only the file-level **geo** bbox changes. Geometries and the per-row **bbox**
column are unchanged, so bbox filtering is not affected. It works with every
**--geoparquet-version**, and a **2.0** file keeps its native geometry type. The bbox is written
only when the CRS is geographic and the wrapped bbox is less than half the
width of the plain one; other files are left as they are. Files created by
**--split-geometry-types** are handled the same way.

The flag is opt-in because some readers do not support **west \> east**
bboxes. Test the output in the tools that will read it. **--catalog-folder**
records the plain extent for these files, calculated from the geometries.
The flag applies to GeoParquet exports only, not **--export-format duckdb**,
**--catalog-only** or **--catalog-folder**.

**utils/check\_geoparquet\_files.py** reports layers that would benefit, and
validates bboxes that cross the antimeridian.

## Named Bboxes

Named bboxes are defined in **src/config/nz\_names\_bboxes.yml**.

Use a named bbox from the runner:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --bbox-name CHATHAM_ISLANDS
```

When **--bbox-name** is used, output is placed in a lowercase subfolder such as
**exports/chatham\_islands**.

Supported **--bbox-name** values:

| Group | Names |
| --- | --- |
| Mainland | **NZ\_MAINLAND** |
| Regions | **NORTHLAND\_REGION**, **AUCKLAND\_REGION**, **WAIKATO\_REGION**, **BAY\_OF\_PLENTY\_REGION**, **GISBORNE\_REGION**, **HAWKES\_BAY\_REGION**, **TARANAKI\_REGION**, **MANAWATU\_WHANGANUI\_REGION**, **GREATER\_WELLINGTON\_REGION**, **WEST\_COAST\_REGION**, **CANTERBURY\_REGION**, **OTAGO\_REGION**, **SOUTHLAND\_REGION**, **TASMAN\_REGION**, **NELSON\_REGION**, **MARLBOROUGH\_REGION** |
| Offshore islands | **CHATHAM\_ISLANDS**, **SNARES\_ISLANDS**, **AUCKLAND\_ISLANDS**, **CAMPBELL\_ISLAND**, **ANTIPODES\_ISLANDS**, **BOUNTY\_ISLANDS**, **RAOUL\_ISLAND**, **MACAULEY\_CURTIS\_ISLANDS** |
| Urban areas | **AUCKLAND\_URBAN\_AREA**, **GREATER\_WELLINGTON\_URBAN\_AREA**, **CHRISTCHURCH\_URBAN\_AREA**, **KAITAIA\_URBAN\_AREA**, **WHANGAREI\_URBAN\_AREA**, **HAMILTON\_URBAN\_AREA**, **TAURANGA\_URBAN\_AREA**, **ROTORUA\_URBAN\_AREA**, **GISBORNE\_URBAN\_AREA**, **NAPIER\_HASTINGS\_URBAN\_AREA**, **TAUPO\_URBAN\_AREA**, **NEW\_PLYMOUTH\_URBAN\_AREA**, **WHANGANUI\_URBAN\_AREA**, **PALMERSTON\_NORTH\_URBAN\_AREA**, **PARAPARAUMU\_URBAN\_AREA**, **WELLINGTON\_URBAN\_AREA**, **NELSON\_URBAN\_AREA**, **BLENHEIM\_URBAN\_AREA**, **GREYMOUTH\_URBAN\_AREA**, **TIMARU\_URBAN\_AREA**, **DUNEDIN\_URBAN\_AREA**, **QUEENSTOWN\_URBAN\_AREA**, **INVERCARGILL\_URBAN\_AREA** |

Regional bboxes are calculated from Stats NZ regional boundary data. Urban area
names follow Stats NZ Urban Area labels. These bboxes are for coarse
selection; the exact spatial test uses each feature's geometry.

When no **--bbox-name**, **--extent** or **--extent-geopackage** is given, the runner
selects all rows from each configured source. Use **--bbox-name** or **--extent**
when only one area should be selected.

Bboxes are longitude/latitude degrees. Layers stored in projected
coordinates, such as **nz\_topo50\_grid** in NZTM metres, cannot be filtered by
**--bbox-name**, **--extent** or **--extent-geopackage**. The runner reads the
source GeoParquet **geo** metadata bbox and skips such layers with a message,
instead of silently returning no rows; the remaining layers still run, and a
summary of skipped layers is printed at the end. Run skipped layers without a
spatial option. The check uses the coordinate values, not the declared CRS, so it
also catches files whose CRS metadata is wrong.

To add another set of named bboxes, create a file following the
**\<name\>\_names\_bboxes.yml** naming pattern in **src/config**.

## Explicit Extents

Use **--extent** when the bbox is not already named. Coordinates must be in
**west,south,east,north** order:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --extent 174.7,-41.4,174.9,-41.2
```

## GeoPackage Extents

Use **--extent-geopackage** with **--extent-layer** to run one export for every
non-null geometry in a GeoPackage layer:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport `
  --extent-geopackage C:\data\exports\study_areas\study_areas.gpkg `
  --extent-layer study_area
```

Both options are required together: **--extent-geopackage** is the **.gpkg**
file and **--extent-layer** is the layer inside it. The layer must have a
declared coordinate reference system. Each geometry is transformed to
EPSG:4326 and its bbox becomes the export extent. Only the bbox is used, not
the polygon outline, so features inside the bbox but outside an irregular
polygon are included. Features are numbered in read order, and numbered files
prevent them from overwriting one another, for example
**airport\_1.parquet**, **airport\_2.parquet**, and **airport\_3.parquet**.

With **--catalog-only** or **--create-catalog**, each feature becomes its own view
(**airport\_1**, **airport\_2**, ...) in one **catalog.duckdb**, and its **extents** row
is named **\<extent-layer\>\_\<index\>**, for example **study\_area\_1**.

Export the Overture land-cover layer once for each study-area feature:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names land_cover `
  --theme base `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --extent-geopackage C:\data\exports\study_areas\study_areas.gpkg `
  --extent-layer study_areas `
  --export-folder C:\data\exports\overture_land_cover
```

This writes numbered outputs such as
**C:\\data\\exports\\overture\_land\_cover\\overture\\land\_cover\_1.parquet**.
The remote source resolves to
**release/2026-09-23.1/theme=base/type=land\_cover/\***.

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

Set a different output folder with **export\_folder**:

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

WSL 2.9.3 or later includes **wslc.exe**, a container CLI that does not require
Docker. Update WSL and verify the installation from PowerShell:

```powershell
wsl --update
wsl --version
wslc version
```

From the project root, build the image with **wslc**:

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
**url\_data\_path**, as **\<export-folder\>/\<url\_data\_path\>/\<layer\_name\>.parquet**.
The runner also logs the generated DuckDB **COPY** SQL to:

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
  --url-data-path nztopo `
  --export-folder C:\data\exports
```

Run all layers from the NZ layer configuration for the Chatham Islands:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --bbox-name CHATHAM_ISLANDS `
  --url-data-path nztopo `
  --export-folder C:\data\exports
```

Run all configured layers without a spatial filter:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --url-data-path nztopo `
  --export-folder C:\data\exports
```

Run the Overture buildings layer for the Hamilton urban area from S3:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names building `
  --bbox-name HAMILTON_URBAN_AREA `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --export-folder C:\data\exports
```

The **building** layer resolves to the Overture **buildings** theme. Replace the
release date with one available from the selected Overture source.

The same example runs from Windows Command Prompt use **^** for line
continuation:

Run one layer for the Chatham Islands:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-names island ^
  --bbox-name CHATHAM_ISLANDS ^
  --url-data-path nztopo ^
  --export-folder C:\data\exports
```

Run all configured layers for the Chatham Islands:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-config src/config/nztopo_layers.yml ^
  --bbox-name CHATHAM_ISLANDS ^
  --url-data-path nztopo ^
  --export-folder C:\data\exports
```

Run all configured layers without a spatial filter:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-config src/config/nztopo_layers.yml ^
  --url-data-path nztopo ^
  --export-folder C:\data\exports
```

Run the Overture buildings layer for the Hamilton urban area from S3:

```cmd
uv run python -m src.run_extract_geoparquet ^
  --layer-names building ^
  --bbox-name HAMILTON_URBAN_AREA ^
  --url-data-path overture ^
  --release-date 2026-09-23.1 ^
  --export-folder C:\data\exports
```

The same commands can be run from Linux or macOS shells. Bash uses **\\** for
line continuation and Linux paths use **/**:

Run all configured layers for the Chatham Islands:

```bash
uv run python -m src.run_extract_geoparquet \
  --layer-config src/config/nztopo_layers.yml \
  --bbox-name CHATHAM_ISLANDS \
  --url-data-path nztopo \
  --export-folder /tmp/geoparquet-exports
```

Run all configured layers without a spatial filter:

```bash
uv run python -m src.run_extract_geoparquet \
  --layer-config src/config/nztopo_layers.yml \
  --url-data-path nztopo \
  --export-folder /tmp/geoparquet-exports
```

Without **--bbox-name**, **--extent**, or **--extent-geopackage**, these runs export
all rows. Use one of those options when only one area should be exported.
