# DuckDB Catalog Options

## Purpose

This guide covers the **DuckDB catalog** made by **src.run\_extract\_geoparquet**:
a **.duckdb** database with one view per GeoParquet dataset, plus metadata
tables. It makes GeoParquet datasets discoverable and queryable through DuckDB
without requiring users to manage individual file paths.

It is not the **STAC GeoParquet catalog** made by **src.run\_create\_stac**,
which is a single **.parquet** file indexing STAC Collections or Items; see
[USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md) and
[Two Kinds Of Catalog](README.md#two-kinds-of-catalog). In this guide,
"catalog" always means the DuckDB catalog.

The extractor supports three DuckDB catalog workflows:

1. Export GeoParquet files and catalog the local outputs.
2. Create filtered views over remote GeoParquet without downloading files.
3. Catalog GeoParquet files that already exist in a local folder.

A fourth option copies data into physical DuckDB tables rather than creating
Parquet-backed views.

---

## Option 1: Export And Create A DuckDB Catalog

Use **--create-catalog** when the application should download filtered
GeoParquet files and register them in **catalog.duckdb**.

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name HAMILTON_URBAN_AREA `
  --create-catalog `
  --export-folder C:\Data\exports
```

Example output:

```text
C:\Data\exports\hamilton_urban_area\nztopo\
├── airport.parquet
├── building_point.parquet
└── catalog.duckdb
```

**--bbox-name** adds the lowercase **hamilton\_urban\_area** subfolder. Without it
the files are written directly under **C:\\Data\\exports\\nztopo\\**.

To rerun the same export, add **--overwrite**; existing GeoParquet files are
otherwise protected and the run stops with an error.

### Characteristics

- Creates local GeoParquet files.
- Creates one DuckDB view per file.
- Works offline after the export completes.
- Records dataset, download, and extent metadata.
- Replaces matching view definitions when rerun.
- Can catalog files created by **--split-geometry-types**.

### Best For

- Repeatable local analysis.
- Sharing a self-contained dataset folder.
- Reducing repeated remote reads.
- Workflows that require local GeoParquet files.

---

## Option 2: DuckDB Catalog Of Remote Views (No Downloads)

Use **--catalog-only** when DuckDB should query the configured HTTP or S3
GeoParquet source directly.

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name HAMILTON_URBAN_AREA `
  --catalog-only `
  --export-folder C:\Data\remote-catalog
```

Example output:

```text
C:\Data\remote-catalog\hamilton_urban_area\nztopo\
└── catalog.duckdb
```

**--bbox-name** is optional. Without **--bbox-name**, **--extent** or
**--extent-geopackage**, each view selects all rows from its remote source and
the catalog is written directly under **--export-folder**:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --catalog-only `
  --export-folder C:\Data\remote-catalog
```

```text
C:\Data\remote-catalog
└── catalog.duckdb
```

Rerunning the command replaces the matching view definitions; no
**--overwrite** is needed.

### Characteristics

- Does not create local GeoParquet files.
- Views retain spatial and **--query** filters; without a spatial option, all rows
  are selected.
- Requires network access when views are queried.
- Records remote dataset and extent metadata.
- Does not add **downloads** records.
- Cannot be combined with geometry-type splitting.

### Best For

- Exploring large remote datasets.
- Avoiding local storage costs.
- Creating lightweight catalogs.
- Accessing frequently updated remote sources.

### Query Setup

Remote views require DuckDB HTTPFS and Spatial:

```sql
INSTALL httpfs;
LOAD httpfs;
INSTALL spatial;
LOAD spatial;
SET allow_asterisks_in_http_paths = true;

SELECT * FROM airport;
```

---

## Option 3: DuckDB Catalog Of An Existing Local Folder

Use **--catalog-folder** when GeoParquet files already exist locally.

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\exports
```

Example output:

```text
C:\Data\exports
├── airport.parquet
├── building.parquet
├── road_line.parquet
├── ...
└── catalog.duckdb
```

### Characteristics

- Scans top-level files with the lowercase **.parquet** suffix.
- Uses each file stem as its view name.
- Reads extents from GeoParquet metadata.
- Falls back to calculating the geometry extent when required.
- Views store relative file paths (the file name only), so the folder can be
  moved or copied as a whole. Open the catalog from its own folder: DuckDB
  resolves relative paths against the folder it was started from. The
  **datasets** table still records absolute paths.
- Does not add **downloads** records.
- Refreshes existing matching views.
- Does not automatically remove views for deleted files. Add **--overwrite** to
  delete **catalog.duckdb** and rebuild it from the files currently in the
  folder.
- Add **--catalog-name NAME** to use a different file name, for example
  **--catalog-name nz\_topographic\_data.duckdb**. This also works with
  **--create-catalog** and **--catalog-only**.

### Example: Add STAC GeoParquet Catalogs To A DuckDB Catalog

A STAC GeoParquet catalog made by **src.run\_create\_stac** is an ordinary
GeoParquet file, so a folder of them can be added to a DuckDB catalog the same
way (see [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md)):

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder stac_examples
```

This creates the DuckDB catalog **stac\_examples\\catalog.duckdb**. Each STAC
GeoParquet file, such as **topo\_stac\_catalog.parquet**, becomes a view such as
**topo\_stac\_catalog**, with one row per STAC Collection or Item. The views
query the STAC metadata index; they do not contain the layers' feature data.
To export those layers, use **src.run\_extract\_stac\_geoparquet** (see
[USER_GUIDE.md](USER_GUIDE.md#extract-layers-from-a-stac-geoparquet-catalog)).

### Best For

- Existing GeoParquet collections.
- Retrofitting discoverability onto exported datasets.
- Creating a single SQL entry point for many files.

---

## Option 4: Physical DuckDB Tables

Use **--export-format duckdb** when data should be copied into DuckDB rather than
referenced through views.

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names airport,building_point `
  --bbox-name HAMILTON_URBAN_AREA `
  --export-format duckdb `
  --database-path C:\Data\exports\topographic.duckdb
```

### Characteristics

- Copies rows into physical DuckDB tables.
- Does not retain separate GeoParquet files.
- Stops if the target table already exists.
- Uses more database storage than view-only catalogs.
- Can provide predictable local query performance.

---

## Comparison

| Option | Local Parquet | Data In DuckDB | Network To Query | Metadata |
|---|---:|---:|---:|---|
| **--create-catalog** | Yes | Views | No | Datasets, downloads, extents |
| **--catalog-only** | No | Remote views | Yes | Datasets and extents |
| **--catalog-folder** | Already exists | Local views | No | Datasets and extents |
| **--export-format duckdb** | No | Physical tables | No | No catalog metadata tables |

---

## DuckDB Catalog Structure

```text
catalog.duckdb              (or the --catalog-name file)
├── datasets
├── downloads
├── extents
├── airport                 (view)
├── building_point          (view)
└── road_line               (view)
```

### **datasets**

One current record per view:

- View name
- Layer name
- Original source URL
- Local or remote Parquet path
- Source kind: **local** or **remote**
- Created and updated timestamps

### **downloads**

Append-only history for files exported by the application:

- View name
- Download timestamp
- Local file path
- File size
- Row count

Existing files registered with **--catalog-folder** and remote views created with
**--catalog-only** do not create download records.

### **extents**

One or more spatial extents per view:

- View name
- Extent index
- Extent name
- West, south, east, and north coordinates

Configured names such as **NZ\_MAINLAND** and **HAMILTON\_URBAN\_AREA** are retained.
Direct coordinate inputs use **EXPLICIT\_EXTENT**. GeoPackage features use
**\<layer\>\_\<index\>**, for example **study\_areas\_1**. Views with no spatial filter
record one **ALL** extent of **-180,-90,180,90**.

---

## Example Queries

List catalog datasets:

```sql
SELECT
  view_name,
  layer_name,
  source_kind,
  parquet_path,
  updated_at
FROM datasets
ORDER BY view_name;
```

Review extents:

```sql
SELECT
  view_name,
  extent_name,
  west,
  south,
  east,
  north
FROM extents
ORDER BY view_name, extent_index;
```

Review export history:

```sql
SELECT
  view_name,
  downloaded_at,
  file_size_bytes,
  row_count
FROM downloads
ORDER BY downloaded_at DESC;
```

Query a cataloged layer:

```sql
SELECT *
FROM airport
LIMIT 10;
```

---

## Decision Guide

Choose **--create-catalog** when:

- Local files are required.
- The same data will be queried repeatedly.
- The dataset folder must work offline.

Choose **--catalog-only** when:

- Avoiding downloads is the priority.
- Network access is available.
- A lightweight filtered catalog is sufficient.

Choose **--catalog-folder** when:

- GeoParquet files already exist.
- A DuckDB catalog needs to be added without recreating data.

Choose **--export-format duckdb** when:

- Physical DuckDB tables are preferred.
- Separate GeoParquet files are unnecessary.

---

## Key Message

The DuckDB catalog provides a consistent SQL interface while allowing the data
to remain in the location best suited to the workflow:

- Downloaded GeoParquet
- Remote GeoParquet
- Existing local GeoParquet
- Physical DuckDB tables
